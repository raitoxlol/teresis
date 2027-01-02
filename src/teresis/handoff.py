"""A handoff is a local contract on one exact task memory. Its artifact is UTF-8 text."""
from __future__ import annotations

import hashlib
import json
import re
import uuid

from . import hermes_capture, lessons, provenance, rendering, secrets, threats
from .memory import Memory


_ATTEMPTS = "CREATE INDEX IF NOT EXISTS handoff_attempts ON handoff_artifacts(task_id, attempt);"
SCHEMA = """
CREATE TABLE IF NOT EXISTS handoffs (
    task_id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
    task_sha256 TEXT NOT NULL, expected_sha256 TEXT NOT NULL, offered_by TEXT NOT NULL, accepted_by TEXT
);
CREATE TABLE IF NOT EXISTS handoff_artifacts (
    attempt INTEGER PRIMARY KEY, artifact_id TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL REFERENCES handoffs(task_id) ON DELETE CASCADE,
    content TEXT NOT NULL, sha256 TEXT NOT NULL, checked_by TEXT,
    status TEXT NOT NULL, UNIQUE(task_id, sha256)
);
CREATE TRIGGER IF NOT EXISTS handoff_subject_edit AFTER UPDATE OF content ON memories
WHEN OLD.content<>NEW.content AND EXISTS (SELECT 1 FROM handoffs WHERE task_id=OLD.id)
BEGIN
    UPDATE handoffs SET task_sha256='' WHERE task_id=OLD.id;
END;
""" + _ATTEMPTS + "\n"

_FEEDBACK = """
CREATE TABLE IF NOT EXISTS handoff_feedback (
    artifact_id TEXT PRIMARY KEY REFERENCES handoff_artifacts(artifact_id) ON DELETE CASCADE,
    feedback TEXT NOT NULL
)
"""

# Digest offers always contain exactly 64 lowercase hex digits. For a review
# offer the same non-null column instead binds the latest submission, so even
# replacing both an artifact's content and its own hash invalidates approval.
_REVIEW = "review:"
_DONE = ("task_verified", "approved")


def digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _sha(value, name):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError(f"{name} must be a lowercase SHA-256 hex digest")
    return value


def live_memory(store, scope, memory_id):
    if not isinstance(memory_id, str) or not memory_id:
        raise ValueError("expected a memory ID")
    row = store.get(memory_id)
    if (row is None or row.scope != scope or row.superseded_by is not None or row.deleted_at is not None
            or (row.expires_at is not None and row.expires_at <= store._read_time())):
        raise ValueError("no active memory with that ID in this scope")
    return row


def _safe_task(task):
    return (task.kind != "episode" and task.source != hermes_capture.NATIVE
            and isinstance(task.meta, dict) and not task.meta.get("capture_id") and not task.meta.get("native_digest")
            and isinstance(task.content, str)
            and 1 <= len(task.id) <= 128 and rendering.prompt_label(task.id) == task.id
            and not threats.first_threat(task.id) and not provenance.wrapper_shaped(task.id)
            and not secrets.contains_secret(task.id)
            and provenance.injectable(task.kind, task.content, task.meta, task.source)[0]
            and not secrets.contains_secret(task.content))


def _task_text(task):
    return lessons.summary(task.content, task.kind, task.meta)


def _mode(offer):
    return "review" if offer["expected_sha256"].startswith(_REVIEW) else "digest"


def _binding(saved):
    return _REVIEW + digest(f"{saved['artifact_id']}:{saved['sha256']}:{saved['status']}")


def _bind(conn, offer, saved):
    offer["expected_sha256"] = _binding(saved)
    conn.execute("UPDATE handoffs SET expected_sha256=? WHERE task_id=?", (offer["expected_sha256"], offer["task_id"]))


def _same_bytes(saved):
    return isinstance(saved["content"], str) and digest(saved["content"]) == saved["sha256"]


def _intact(offer, saved):
    if not _same_bytes(saved):
        return False
    if saved["status"] == "failed":
        return True  # A rejected attempt is no longer bound by the current offer.
    review = _mode(offer) == "review"
    if review and offer["expected_sha256"] != _binding(saved):
        return False
    if saved["status"] == "artifact_verified":
        return saved["checked_by"] is None
    if not saved["checked_by"] or saved["checked_by"] == offer["accepted_by"]:
        return False
    if review:
        return saved["status"] == "approved" and saved["checked_by"] == offer["offered_by"]
    return saved["status"] == "task_verified" and saved["sha256"] == offer["expected_sha256"]


def _artifact(conn, task_id, *, artifact_id=None, sha=None):
    sql = "SELECT artifact_id,sha256,status,checked_by,content FROM handoff_artifacts WHERE task_id=?"
    if artifact_id is not None:
        if not isinstance(artifact_id, str):
            raise ValueError("expected an artifact ID")
        row = conn.execute(sql + " AND artifact_id=?", (task_id, artifact_id)).fetchone()
        if not row:
            raise ValueError("no such artifact for this task")
        return row
    if sha is not None:
        return conn.execute(sql + " AND sha256=?", (task_id, sha)).fetchone()
    return conn.execute(sql + " ORDER BY attempt DESC LIMIT 1", (task_id,)).fetchone()


def _submit(conn, offer, content):
    if not isinstance(content, str) or not 1 <= len(content) <= 4000:
        raise ValueError("content must be 1 to 4000 characters")
    if threats.first_threat(content) or secrets.contains_secret(content):
        raise ValueError("artifact refused by memory content checks")
    task_id = offer["task_id"]
    sha = digest(content)
    current = _artifact(conn, task_id)
    if current and not _intact(offer, current) and current["status"] != "failed":
        # An integrity failure reported by a read must also allow recovery by
        # the submitting worker, without requiring approval of damaged bytes.
        conn.execute("UPDATE handoff_artifacts SET status='failed' WHERE artifact_id=?", (current["artifact_id"],))
        current = None
    prior = _artifact(conn, task_id, sha=sha)
    if prior:
        if _same_bytes(prior):
            return prior
        if prior["status"] != "failed":
            raise ValueError("stored artifact failed digest readback")
        conn.execute("UPDATE handoff_artifacts SET sha256=? WHERE artifact_id=?",
                     (f"tampered:{prior['artifact_id']}", prior["artifact_id"]))
    if current and current["status"] != "failed":
        raise ValueError("a different artifact is already awaiting verification or verified")
    conn.execute(_ATTEMPTS)  # Also upgrade pre-inbox workflow databases on the next submission.
    aid = uuid.uuid4().hex
    conn.execute("INSERT INTO handoff_artifacts(artifact_id,task_id,content,sha256,status) "
                 "VALUES (?,?,?,?,'artifact_verified')", (aid, task_id, content, sha))
    saved = _artifact(conn, task_id, artifact_id=aid)
    if saved["status"] != "artifact_verified" or saved["sha256"] != sha or not _same_bytes(saved):
        raise ValueError("stored artifact failed digest readback")
    if _mode(offer) == "review":
        _bind(conn, offer, saved)
    return saved


def _verify(conn, offer, aid, client):
    if _mode(offer) != "digest":
        raise ValueError("review offers require approve or reject")
    if client == offer["accepted_by"]:
        raise PermissionError("verification requires a client other than the submitting worker")
    if not isinstance(aid, str):
        raise ValueError("expected an artifact ID")
    saved = _artifact(conn, offer["task_id"], artifact_id=aid)
    live_ok = _same_bytes(saved) and saved["sha256"] == offer["expected_sha256"]
    if saved["checked_by"] is None or (saved["status"] == "task_verified" and not live_ok):
        conn.execute("UPDATE handoff_artifacts SET checked_by=?, status=? WHERE artifact_id=?",
                     (client, "task_verified" if live_ok else "failed", aid))
        saved = _artifact(conn, offer["task_id"], artifact_id=aid)
    return saved


def _feedback(conn, aid):
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoff_feedback'").fetchone():
        row = conn.execute("SELECT feedback FROM handoff_feedback WHERE artifact_id=?", (aid,)).fetchone()
        if row:
            return row["feedback"]
    return None


def _review(conn, offer, client, operation, args):
    if _mode(offer) != "review":
        raise ValueError("digest offers require verify")
    if client != offer["offered_by"] or client == offer["accepted_by"]:
        raise PermissionError("only the offering client may review another worker's artifact")
    if not offer["accepted_by"]:
        raise ValueError("no worker has accepted this task")
    note = args.get("feedback")
    if "feedback" in args:
        if not isinstance(note, str) or not 1 <= len(note) <= 1000 or not note.strip():
            raise ValueError("feedback must be 1 to 1000 characters")
        if (threats.first_threat(note) or secrets.contains_secret(note) or provenance.structural_injected(note)
                or provenance.wrapper_shaped(note) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", note)):
            raise ValueError("feedback refused by memory content checks")
    aid = args.get("artifact_id")
    if not isinstance(aid, str) or not aid:
        raise ValueError("expected an artifact ID")
    sha = _sha(args.get("sha256"), "sha256")
    task_id = offer["task_id"]
    saved = _artifact(conn, task_id, artifact_id=aid)
    if saved["sha256"] != sha or not _intact(offer, saved):
        raise ValueError("the stored artifact does not match the reviewed bytes")
    status = "approved" if operation == "approve" else "failed"
    if saved["checked_by"] == client and saved["status"] == status:
        if operation == "reject" and note != _feedback(conn, aid):
            raise ValueError("this artifact was rejected with different feedback")
        return saved
    if (saved["status"] != "artifact_verified" or saved["checked_by"] is not None
            or _artifact(conn, task_id)["artifact_id"] != aid):
        raise ValueError("only the current unreviewed artifact may be approved or rejected")
    conn.execute("UPDATE handoff_artifacts SET checked_by=?, status=? WHERE artifact_id=?", (client, status, aid))
    if note is not None:
        conn.execute(_FEEDBACK)
        conn.execute("INSERT INTO handoff_feedback VALUES (?,?)", (aid, note))
    saved = _artifact(conn, task_id, artifact_id=aid)
    if (saved["status"] != status or saved["checked_by"] != client or saved["sha256"] != sha
            or not _same_bytes(saved) or (note is not None and _feedback(conn, aid) != note)):
        raise ValueError("stored review failed readback")
    _bind(conn, offer, saved)
    return saved


def _checked_title(store, row):
    """Reuse only content checks on identical inputs. Never cache text, grants or workflow state."""
    task = Memory(row["id"], row["scope"], row["kind"], row["task"],
                  source=row["source"], meta=json.loads(row["meta"] or "{}"))
    title = rendering.trim(rendering.prompt_text(_task_text(task)), 160)
    key = hashlib.sha256(json.dumps([task.id, task.scope, task.kind, task.source, row["meta"],
                                     row["task_sha256"], title], ensure_ascii=False).encode()).digest()
    checked = store._checked_offers
    if key in checked:
        checked.move_to_end(key)
    else:
        if not _safe_task(task) or threats.first_threat(title) or secrets.contains_secret(title):
            return None
        checked[key] = None
        if len(checked) > 2048:
            checked.popitem(last=False)
    return title


def _tasks(store, scope, task_id=None, *, states=None):
    """Stream safe, current offers and their latest attempt in deterministic order."""
    from .decisions import support_reader

    if not store._q("SELECT 1 FROM sqlite_master WHERE type='table' AND name='handoffs'"):
        return
    now = store._read_time()
    support = support_reader(store, now) if states is None else states.get
    # Drive the join from the small set of offers. Otherwise the timeline
    # index can make SQLite visit every ordinary memory in the project.
    ids = (task_id,) if isinstance(task_id, str) else task_id or ()
    target = "AND h.task_id IN (" + ",".join("?" for _ in ids) + ")" if ids else ""
    rows = store._conn.execute(f"""
        SELECT h.*, m.id, m.scope, m.kind, m.source, m.meta, m.content AS task,
               a.artifact_id, a.content, a.sha256, a.status, a.checked_by
        FROM handoffs h CROSS JOIN memories m ON h.task_id=m.id
        LEFT JOIN handoff_artifacts a ON a.attempt=(
            SELECT MAX(attempt) FROM handoff_artifacts WHERE task_id=h.task_id)
        WHERE m.scope=? AND m.superseded_by IS NULL AND m.deleted_at IS NULL
          AND (m.expires_at IS NULL OR m.expires_at>?)
        {target} ORDER BY m.created_at, m.id
    """, (scope, now, *ids))
    for row in rows:
        if not isinstance(row["task"], str) or row["task_sha256"] != digest(row["task"]):
            continue
        title = _checked_title(store, row)
        if title is None:
            continue
        status = "planned"
        if row["artifact_id"] is not None:
            status = row["status"] if _intact(row, row) else "failed"
        blocked = support(row["id"]) is False
        yield {"id": row["id"], "task": None if blocked else title,
               "mode": _mode(row), "status": status, "accepted_by": row["accepted_by"],
               "offered_by": row["offered_by"], "needs_recheck": blocked, "artifact_id": row["artifact_id"]}


def _done(item):
    return item["status"] in _DONE and not item["needs_recheck"]


def _action(item, client, writable):
    if item.get("stopped"):
        return "wait"
    if item["needs_recheck"]:
        return "inspect"
    if _done(item):
        return "done"
    if not writable:
        return "read"
    if item.get("waiting"):
        return "wait"
    worker = item["accepted_by"]
    reviewer = item["mode"] == "review" and item["offered_by"] == client
    if not worker:
        return "wait" if reviewer else "accept"
    if item["status"] == "artifact_verified":
        if item["mode"] == "review":
            return "review" if reviewer else "wait"
        return "wait" if worker == client else "verify"
    if worker == client:
        return "retry" if item["status"] == "failed" else "submit"
    return "wait"


def inbox(store, scope, client, *, writable, state="open", limit=20, offset=0, states=None, visible=None):
    """Caller holds the grant-checked read snapshot. Never expose artifact text or digests."""
    if state not in ("open", "done", "all"):
        raise ValueError("state must be open, done or all")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer from 1 to 100")
    if type(offset) is not int or not 0 <= offset < 2**63:
        raise ValueError("offset must be a nonnegative integer")
    items = []
    total = used = 0
    next_step = None
    from . import continuation, goals
    linked = goals.inbox_bindings(store._conn, scope)
    for item in _tasks(store, scope, states=states):
        if visible is not None and not visible(item["id"]):
            continue
        binding = linked.get(item["id"])
        if binding and not _done(item):
            if binding["stopped"]:
                item.update(needs_recheck=True, task=None, stopped=True)
            elif binding["waiting"]:
                item["waiting"] = True
        if state != "all" and _done(item) != (state == "done"):
            continue
        total += 1
        item["action"] = _action(item, client, writable)
        continuing = binding and item["action"] in ("submit", "retry")
        if binding and binding["release"] and item["action"] in ("submit", "retry", "review", "verify"):
            check = continuation.evidence(store._conn, item["id"], binding["goal"], binding["release"], item["artifact_id"])
            item["action"] = continuation.action(item["action"], check)
            if check:
                item["finding"] = continuation.finding(check)
        if ((next_step is None or (continuing and next_step["action"] == "accept")
                or (item["action"] == "repair" and next_step["action"] in ("check", "submit", "retry")))
                and item["action"] not in ("read", "wait", "done")):
            next_step = {"kind": "handoff", "id": item["id"], "action": item["action"]}
        if total <= offset or len(items) >= limit or used >= 18_000:
            continue
        used += len(json.dumps(item, ensure_ascii=False)) + 2
        if used <= 18_000:
            items.append(item)
    end = offset + len(items)
    page = {"items": items, "total": total, "more": end < total, "next_offset": end if end < total else None}
    if next_step:
        page["next"] = next_step
    return page


def _implicit_id(store, scope):
    pending = sole = None
    for index, item in enumerate(_tasks(store, scope)):
        sole = item["id"] if index == 0 else None
        if not _done(item):
            if pending is not None:
                raise ValueError("multiple pending handoffs in scope; resume with an explicit id")
            pending = item["id"]
    if pending or sole:
        return pending or sole
    raise ValueError("resume without id requires one pending handoff or one active handoff in scope")


def run(store, scope, client, operation, args):
    """Caller holds the grant-checked transaction. Retries bind to immutable IDs and bytes."""
    from .decisions import support

    if "feedback" in args and operation != "reject":
        raise ValueError("feedback is only accepted when rejecting an artifact")
    task_id = args.get("id")
    if operation == "resume" and task_id is None:
        task_id = _implicit_id(store, scope)
    task = live_memory(store, scope, task_id)
    if not _safe_task(task):
        raise ValueError("no active task with that ID in this scope")
    conn = store._conn
    if operation in ("offer", "offer_review"):
        expected = _REVIEW if operation == "offer_review" else _sha(args.get("expected_sha256"), "expected_sha256")
        conn.execute("INSERT INTO handoffs(task_id,task_sha256,expected_sha256,offered_by) VALUES (?,?,?,?) "
                     "ON CONFLICT(task_id) DO NOTHING", (task_id, digest(task.content), expected, client))
    offer = conn.execute("SELECT * FROM handoffs WHERE task_id=?", (task_id,)).fetchone()
    if not offer or offer["task_sha256"] != digest(task.content):
        raise ValueError("no current handoff for this task text")
    offer = dict(offer)
    mode = _mode(offer)
    if operation == "offer" and offer["expected_sha256"] != expected:
        raise ValueError("this task already has a different acceptance digest")
    if operation == "offer_review" and (mode != "review" or client != offer["offered_by"]):
        raise ValueError("this task already has a different offer")
    supported = support(store, task_id)
    if operation in ("accept", "submit", "verify", "approve", "reject") and supported is False:
        raise ValueError("the declared task basis needs recheck")
    if operation == "resume":
        from . import goals
        try:
            goals.guard(store, task)
        except ValueError:
            return dict(id=task_id, task=None, mode=mode, offered_by=offer["offered_by"],
                        accepted_by=offer["accepted_by"], needs_recheck=True, status="blocked",
                        expected_sha256=None, artifact_id=None)
    if operation in ("accept", "submit", "verify", "approve", "reject"):
        from . import goals
        goals.guard(store, task)
    before = conn.total_changes
    worker = offer["accepted_by"]
    if operation == "accept":
        if mode == "review" and client == offer["offered_by"]:
            raise PermissionError("the offering client cannot accept its own review task")
        if worker and worker != client:
            raise ValueError("another worker already accepted this task")
        if worker is None:
            conn.execute("UPDATE handoffs SET accepted_by=? WHERE task_id=?", (client, task_id))
            worker = client

    if operation == "submit":
        if worker != client:
            raise PermissionError("only the worker who accepted the task may submit its artifact")
        goals.check_submission(store, task_id, client, args.get("task_version"))
        current = _submit(conn, offer, args["content"])
    elif operation == "verify":
        current = _verify(conn, offer, args["artifact_id"], client)
    elif operation in ("approve", "reject"):
        current = _review(conn, offer, client, operation, args)
    else:
        current = _artifact(conn, task_id, artifact_id=args.get("artifact_id"))
    if current:
        artifact = dict(current)
        if not _intact(offer, artifact):
            artifact["status"] = "failed"
            artifact.pop("content")
        elif mode == "review" and artifact["status"] == "failed" and operation in ("submit", "resume", "reject"):
            if note := _feedback(conn, artifact["artifact_id"]):
                artifact["feedback"] = note
    else:
        artifact = {"status": "planned", "artifact_id": None}
    if conn.total_changes != before and operation in ("accept", "submit", "verify", "approve", "reject"):
        goals.record_action(store, task_id, client, operation, artifact)
    if operation == "resume" and supported is not False and artifact["status"] not in _DONE and goals.installed(conn):
        from . import continuation
        link = conn.execute("SELECT g.id,g.release FROM goal_tasks t JOIN goals g ON g.id=t.goal WHERE t.task=?",
                            (task_id,)).fetchone()
        if link and (check := continuation.evidence(conn, task_id, link["id"], link["release"], artifact["artifact_id"])):
            artifact["evidence"] = check
    return {"id": task_id, "task": _task_text(task), "offered_by": offer["offered_by"], "mode": mode,
            "accepted_by": worker, "needs_recheck": supported is False,
            "expected_sha256": offer["expected_sha256"] if mode == "digest" else None,
            **artifact}
