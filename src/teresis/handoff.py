"""A handoff is a local contract on one exact task memory. Its artifact is UTF-8 text."""
from __future__ import annotations

import hashlib
import re
import uuid

from . import secrets, threats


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
"""


def digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def live_memory(store, scope, memory_id):
    if not isinstance(memory_id, str) or not memory_id:
        raise ValueError("expected a memory ID")
    row = store.get(memory_id)
    if (row is None or row.scope != scope or row.superseded_by or row.deleted_at is not None
            or (row.expires_at is not None and row.expires_at <= store.clock())):
        raise ValueError("no active memory with that ID in this scope")
    return row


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


def _submit(conn, task_id, content):
    if not isinstance(content, str) or not 1 <= len(content) <= 4000:
        raise ValueError("content must be 1 to 4000 characters")
    if threats.first_threat(content) or secrets.redact_secrets(content)[1]:
        raise ValueError("artifact refused by memory content checks")
    sha = digest(content)
    prior = _artifact(conn, task_id, sha=sha)
    if prior:
        if digest(prior["content"]) == sha:
            return prior
        if prior["status"] != "failed":
            raise ValueError("stored artifact failed digest readback")
        conn.execute("UPDATE handoff_artifacts SET sha256=? WHERE artifact_id=?",
                     (f"tampered:{prior['artifact_id']}", prior["artifact_id"]))
    current = _artifact(conn, task_id)
    if current and current["status"] != "failed":
        raise ValueError("a different artifact is already awaiting verification or verified")
    aid = uuid.uuid4().hex
    conn.execute("INSERT INTO handoff_artifacts(artifact_id,task_id,content,sha256,status) "
                 "VALUES (?,?,?,?,'artifact_verified')", (aid, task_id, content, sha))
    saved = _artifact(conn, task_id, artifact_id=aid)
    if digest(saved["content"]) != sha:
        raise ValueError("stored artifact failed digest readback")
    return saved


def _verify(conn, offer, aid, client):
    if client == offer["accepted_by"]:
        raise PermissionError("verification requires a client other than the submitting worker")
    if not isinstance(aid, str):
        raise ValueError("expected an artifact ID")
    saved = _artifact(conn, offer["task_id"], artifact_id=aid)
    live_ok = digest(saved["content"]) == saved["sha256"] == offer["expected_sha256"]
    if saved["checked_by"] is None or (saved["status"] == "task_verified" and not live_ok):
        conn.execute("UPDATE handoff_artifacts SET checked_by=?, status=? WHERE artifact_id=?",
                     (client, "task_verified" if live_ok else "failed", aid))
        saved = _artifact(conn, offer["task_id"], artifact_id=aid)
    return saved


def run(store, scope, client, operation, args):
    """Caller holds the grant-checked transaction. Retries bind to immutable IDs and bytes."""
    from .decisions import support

    task_id = args.get("id")
    if operation == "resume" and task_id is None:
        rows = store._q("SELECT m.id, m.content, h.task_sha256 FROM handoffs h JOIN memories m ON h.task_id=m.id "
                        "WHERE m.scope=? AND m.superseded_by IS NULL AND m.deleted_at IS NULL "
                        "AND (m.expires_at IS NULL OR m.expires_at>?) ORDER BY m.id",
                        (scope, store.clock()))
        active = [r["id"] for r in rows if r["task_sha256"] == digest(r["content"])]
        if len(active) != 1:
            raise ValueError("resume without id requires exactly one active handoff in scope")
        task_id = active[0]
    task = live_memory(store, scope, task_id)
    conn = store._conn
    if operation == "offer":
        expected = args["expected_sha256"]
        if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
            raise ValueError("expected_sha256 must be a lowercase SHA-256 hex digest")
        conn.execute("INSERT INTO handoffs(task_id,task_sha256,expected_sha256,offered_by) VALUES (?,?,?,?) "
                     "ON CONFLICT(task_id) DO NOTHING", (task_id, digest(task.content), expected, client))
    offer = conn.execute("SELECT * FROM handoffs WHERE task_id=?", (task_id,)).fetchone()
    if not offer or offer["task_sha256"] != digest(task.content):
        raise ValueError("no current handoff for this task text")
    if operation == "offer" and offer["expected_sha256"] != expected:
        raise ValueError("this task already has a different acceptance digest")
    supported = support(store, task_id)
    if operation in ("accept", "submit", "verify") and supported is False:
        raise ValueError("the declared task basis needs recheck")
    worker = offer["accepted_by"]
    if operation == "accept":
        if worker and worker != client:
            raise ValueError("another worker already accepted this task")
        if worker is None:
            conn.execute("UPDATE handoffs SET accepted_by=? WHERE task_id=?", (client, task_id))
            worker = client

    if operation == "submit":
        if worker != client:
            raise PermissionError("only the worker who accepted the task may submit its artifact")
        current = _submit(conn, task_id, args["content"])
    elif operation == "verify":
        current = _verify(conn, offer, args["artifact_id"], client)
    else:
        current = _artifact(conn, task_id, artifact_id=args.get("artifact_id"))
    if current:
        artifact = dict(current)
        if (digest(artifact["content"]) != artifact["sha256"]
                or (artifact["status"] == "task_verified" and artifact["sha256"] != offer["expected_sha256"])):
            artifact["status"] = "failed"
    else:
        artifact = {"status": "planned", "artifact_id": None}
    return {"id": task_id, "task": task.content, "offered_by": offer["offered_by"],
            "accepted_by": worker, "needs_recheck": supported is False, "expected_sha256": offer["expected_sha256"],
            **artifact}
