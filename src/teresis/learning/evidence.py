"""Owner-reviewed evidence stays out of ordinary memory search and sync."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import uuid
from collections import defaultdict

from .. import decisions, goals, handoff, lessons, provenance, strength
from ..schema import _execute_schema


SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_samples (
 id TEXT PRIMARY KEY, goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 revision INTEGER NOT NULL, event TEXT NOT NULL, fingerprint TEXT NOT NULL,
 kind TEXT NOT NULL, task TEXT NOT NULL, family TEXT NOT NULL, facet TEXT NOT NULL,
 source TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE, source_revision TEXT NOT NULL,
 payload TEXT NOT NULL, created REAL NOT NULL, image BLOB, UNIQUE(goal,event)
);
CREATE INDEX IF NOT EXISTS learn_by_source ON learn_samples(source);
CREATE TABLE IF NOT EXISTS learn_versions (
 id TEXT PRIMARY KEY, goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 revision INTEGER NOT NULL, kind TEXT NOT NULL, family TEXT NOT NULL, facet TEXT NOT NULL,
 payload TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL, tasks INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS learn_active ON learn_versions(goal,revision,status,family);
CREATE TABLE IF NOT EXISTS learn_links (
 sample TEXT NOT NULL REFERENCES learn_samples(id) ON DELETE CASCADE,
 version TEXT NOT NULL REFERENCES learn_versions(id) ON DELETE CASCADE,
 PRIMARY KEY(version,sample)
);
CREATE INDEX IF NOT EXISTS learn_reverse ON learn_links(sample);
CREATE TRIGGER IF NOT EXISTS learn_remove BEFORE DELETE ON learn_samples BEGIN
 DELETE FROM learn_versions WHERE id IN (SELECT version FROM learn_links WHERE sample=OLD.id);
END;
CREATE TABLE IF NOT EXISTS learn_dirty (
 goal TEXT PRIMARY KEY REFERENCES goals(id) ON DELETE CASCADE, generation TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS learn_rescan AFTER DELETE ON learn_samples BEGIN
 INSERT OR REPLACE INTO learn_dirty(goal,generation)
 SELECT OLD.goal,hex(randomblob(16)) WHERE EXISTS(SELECT 1 FROM goals WHERE id=OLD.goal);
END;
"""


def installed(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='learn_samples' AND type='table'").fetchone())


def _source(project, mid):
    m = handoff.live_memory(project.store, project.scope, mid)
    if (m.kind in ("candidate", "episode") or not provenance.injectable(m.kind, m.content, m.meta, m.source)[0]
            or decisions.support(project.store, mid) is False):
        raise ValueError("expected a current, shareable source in this project")
    return m


def _live(project, row):
    try:
        memory = _source(project, row["source"])
    except ValueError:
        return False
    if memory.revision != row["source_revision"] or (memory.meta or {}).get("stale_count"):
        return False
    reports = (memory.meta or {}).get("wrong_here")
    if isinstance(reports, dict) and reports:
        c = project.store._conn
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='local_keys'").fetchone():
            return False
        key = c.execute("SELECT value FROM local_keys WHERE name='reporter'").fetchone()
        if not key:
            return False
        place = reports.get(strength.tag(project.scope, bytes(key[0])), {})
        if not isinstance(place, dict) or "" in place or strength.tag(project.client, bytes(key[0])) in place:
            return False
    if row["kind"] == "attempt":
        proof = json.loads(row["payload"])
        failed_again = project.store._conn.execute(
            "SELECT 1 FROM goal_checks WHERE goal=? AND revision=? AND subject=? AND check_id=? AND width=? "
            "AND result='fail' AND observed>=?", (row["goal"], row["revision"], proof["subject"],
                                                proof["check_id"], proof["width"], proof["verified"])).fetchone()
        if failed_again:
            return False
    return True


def _attempt(project, goal, data):
    runs = []
    for key in ("failed", "passed"):
        row = project.store._conn.execute(
            "SELECT detail FROM goal_events WHERE goal=? AND revision=? AND id=? AND kind='receipt'",
            (goal["id"], goal["revision"], goals.identifier(data.get(key)))).fetchone()
        if not row:
            raise ValueError("missing verified attempt")
        runs.append(json.loads(row["detail"]))
    failed, passed = runs
    if (failed["result"] != "fail" or passed["result"] != "pass" or failed["observed_at"] >= passed["observed_at"]
            or any(failed[k] != passed[k] for k in ("subject", "check", "width"))
            or any(r["status"] != "current" or not r.get("capture") for r in runs)):
        raise ValueError("expected an earlier failure and later pass on the same check")
    how = data.get("how")
    if not isinstance(how, list) or not 1 <= len(how) <= 12:
        raise ValueError("supply one to twelve observed steps")
    check = passed["check"] + (f" at {passed['width']}px" if passed["width"] else "")
    fields = dict(when=goals.clean(data.get("when"), "when"), how=[goals.clean(s, "step") for s in how],
                  check=[check], source=data["failed"] + " / " + data["passed"])
    if data.get("exception"):
        fields["exception"] = goals.clean(data["exception"], "exception")
    return dict(lesson=lessons.normalize("lesson", fields), verified=passed["observed_at"],
                measurements=[r["measured"] for r in runs] if all("measured" in r for r in runs) else [],
                check_id=passed["check"], subject=passed["subject"], width=passed["width"],
                failed=data["failed"], passed=data["passed"])


def _choice(data):
    vote = data.get("vote", "selected")
    if vote not in ("selected", "both", "neither", "unknown", "only_here"):
        raise ValueError("unknown choice")
    fields = dict(vote=vote, selected=goals.clean(data.get("selected"), "selected", 150),
                  alternative=goals.clean(data.get("alternative"), "alternative", 150))
    if fields["selected"].casefold() == fields["alternative"].casefold():
        raise ValueError("the choices must be different")
    for key in ("example", "exception", "reason", "region", "extractor"):
        if data.get(key):
            fields[key] = goals.clean(data[key], key)
    image = None
    if "image" in data:
        if data.get("retain_local") is not True or not isinstance(data["image"], str) or len(data["image"]) > 2_800_000:
            raise ValueError("confirm local retention of an image up to 2 MiB")
        image = base64.b64decode(data["image"], validate=True)
        if len(image) > 2**21 or not image.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            raise ValueError("expected a PNG or JPEG reference up to 2 MiB")
        fields["digest"] = hashlib.sha256(image).hexdigest()
    return fields, image


def capture(project, goal, kind, data):
    c = project.store._conn
    if "version" in data:
        goals.check_version(goal, data)
    if "revision" in data and goals.number(data["revision"], "revision") != goal["revision"]:
        raise ValueError("goal revision changed since review")
    _execute_schema(c, SCHEMA)
    mid = goals.identifier(data.get("source"), "source")
    source = _source(project, mid)
    if data.get("source_revision", source.revision) != source.revision:
        raise ValueError("source revision changed since review")
    family = goals.clean(data.get("family"), "task family", 80).casefold()
    task = goals.identifier(data.get("task"), "root task")
    key = goals.identifier(data.get("event_id"), "event ID")
    image = None
    if kind == "choice":
        payload, image = _choice(data)
        facet = goals.clean(data.get("facet"), "attribute", 80).casefold()
    else:
        payload = _attempt(project, goal, data)
        facet = payload["check_id"]
    encoded = json.dumps(payload, sort_keys=True)
    group = (goal["id"], goal["revision"], kind, family, facet)
    fp = hashlib.sha256(json.dumps([group, task, mid, source.revision, encoded]).encode()).hexdigest()
    prev = c.execute("SELECT id,fingerprint FROM learn_samples WHERE goal=? AND event=?", (goal["id"], key)).fetchone()
    if prev:
        if prev["fingerprint"] != fp:
            raise ValueError("a different observation already has this ID")
        return {"sample": prev["id"]}
    sample = uuid.uuid4().hex
    c.execute("INSERT INTO learn_samples(id,goal,revision,event,fingerprint,kind,task,family,facet,source,"
              "source_revision,payload,created,image) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (sample, goal["id"], goal["revision"], key, fp, kind, task, family, facet, mid, source.revision,
               encoded, project.store._read_time(), image))
    c.execute("UPDATE learn_versions SET status='superseded' WHERE status IN ('tested','active') AND id IN "
              "(SELECT l.version FROM learn_links l JOIN learn_samples s ON s.id=l.sample "
              "WHERE s.goal=? AND s.revision=? AND s.kind=? AND s.family=? AND s.facet=? AND s.task=?)",
              (*group, task))
    if kind == "attempt" or payload["vote"] == "selected":
        for row in c.execute("SELECT * FROM learn_versions WHERE goal=? AND revision=? AND kind=? AND family=? "
                             "AND facet=? AND status IN ('tested','active')", group).fetchall():
            previous = json.loads(row["payload"])
            if kind == "attempt" or any(previous.get(k) != payload.get(k) for k in ("selected", "exception")):
                c.execute("UPDATE learn_versions SET status='superseded' WHERE id=?", (row["id"],))
    c.execute("INSERT OR REPLACE INTO learn_dirty VALUES(?,?)", (goal["id"], sample))
    return {"sample": sample}


def _preference(examples):
    """A penalized pairwise logit for one named contrast, with leave-one-task-out validation."""
    decisive = [x for x in examples if x["vote"] == "selected"]
    if len(decisive) < 2:
        return None
    last = decisive[-1]
    pair = {last["selected"], last["alternative"]}
    same = [x for x in decisive if {x["selected"], x["alternative"]} == pair]
    if len(same) < 2 or any(x.get("exception") != last.get("exception") for x in same):
        return None
    wins = sum(x["selected"] == last["selected"] for x in same)
    if wins != len(same):
        return None
    # Solve wins - n * sigmoid(weight) - weight = 0, unit L2 penalty.
    weight = 0.0
    for _ in range(8):
        p = 1 / (1 + math.exp(-weight))
        weight += (wins - len(same)*p - weight) / (1 + len(same)*p*(1-p))
    return dict(last, score=round(1/(1+math.exp(-weight)), 4), replayed=len(same),
                majority=wins / len(same))


def draft(project, goal):
    """Read and compute outside the publication transaction. No mutation during capture."""
    c = project.store._conn
    row = c.execute("SELECT generation FROM learn_dirty WHERE goal=?", (goal["id"],)).fetchone()
    if not row:
        return None, []
    groups = defaultdict(dict)
    for sample in c.execute("SELECT id,source,source_revision,task,kind,family,facet,payload,goal,revision "
                            "FROM learn_samples WHERE goal=? AND revision=? ORDER BY rowid",
                            (goal["id"], goal["revision"])):
        group = sample["kind"], sample["family"], sample["facet"]
        # A withdrawn or stale correction must not reveal an older vote for the same task.
        groups[group].pop(sample["task"], None)
        groups[group][sample["task"]] = dict(sample)
    drafts = []
    for group, tasks in groups.items():
        samples = [s for s in tasks.values() if _live(project, s)]
        if not samples:
            continue
        if group[0] == "choice":
            if len({s["source"] for s in samples}) != len(samples):
                continue
            samples = [s for s in samples if json.loads(s["payload"])["vote"] == "selected"]
            if not samples:
                continue
            chosen = json.loads(samples[-1]["payload"])
            pair = {chosen["selected"], chosen["alternative"]}
            samples = [s for s in samples if {json.loads(s["payload"])[k] for k in ("selected","alternative")} == pair]
        examples = [json.loads(s["payload"]) for s in samples]
        if group[0] == "choice":
            body = _preference(examples)
        else:
            from .procedures import replay
            body = examples[-1]
            if not replay(body):
                continue
        if body:
            drafts.append((group, samples, body))
    return row[0], drafts


def publish_drafts(project, goal, generation, drafts):
    c = project.store._conn
    row = c.execute("SELECT generation FROM learn_dirty WHERE goal=?", (goal["id"],)).fetchone()
    if not row or generation != row[0]:
        return []
    created = []
    for group, samples, body in drafts:
        if not all(_live(project, s) for s in samples):
            continue
        version = hashlib.sha256(json.dumps([s["id"] for s in samples]).encode()).hexdigest()[:24]
        added = c.execute("INSERT OR IGNORE INTO learn_versions VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (version, goal["id"], goal["revision"], *group, json.dumps(body),
                           "tested", project.store._read_time(), len(samples)))
        if added.rowcount:
            c.executemany("INSERT INTO learn_links VALUES(?,?)", [(s["id"], version) for s in samples])
            created.append(version)
    c.execute("DELETE FROM learn_dirty WHERE goal=? AND generation=?", (goal["id"], generation))
    return created


def sources(project, version):
    rows = project.store._conn.execute(
        "SELECT s.id,s.source,s.source_revision,s.kind,s.payload,s.goal,s.revision FROM learn_links l "
        "JOIN learn_samples s ON s.id=l.sample WHERE l.version=?", (version,)).fetchall()
    if rows and all(_live(project, row) for row in rows):
        return [{"id": r["source"], "revision": r["source_revision"], "sample": r["id"]} for r in rows]
    return []
