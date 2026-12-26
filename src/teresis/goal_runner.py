"""Owner-run local checks. Dispatch and publication each hold a short transaction."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time
import uuid
from zoneinfo import ZoneInfo

from . import goals
from .schema import _execute_schema

_SCHEMA = """
CREATE TABLE IF NOT EXISTS goal_jobs (
 id TEXT PRIMARY KEY, goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 version INTEGER NOT NULL, revision INTEGER NOT NULL, capture INTEGER NOT NULL, kind TEXT NOT NULL, event_id TEXT NOT NULL,
 payload TEXT NOT NULL, due REAL NOT NULL, max_cost INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'ready', attempt INTEGER NOT NULL DEFAULT 0,
 lease TEXT, expires REAL, billing_day TEXT, reserved INTEGER NOT NULL DEFAULT 0,
 UNIQUE(goal,kind,event_id)
);
CREATE INDEX IF NOT EXISTS goal_jobs_due ON goal_jobs(state,due);
CREATE INDEX IF NOT EXISTS goal_jobs_cost ON goal_jobs(goal,billing_day);
"""


def _owner(project):
    if project.client:
        raise PermissionError("runner configuration belongs to the local owner")


def _install(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='goal_jobs' AND type='table'").fetchone():
        _execute_schema(c, _SCHEMA)
    elif not c.execute("SELECT 1 FROM pragma_table_info('goal_jobs') WHERE name='capture'").fetchone():
        c.execute("ALTER TABLE goal_jobs ADD COLUMN capture INTEGER NOT NULL DEFAULT 0")


def _queue(c, goal, kind, key, payload, due, cost=0):
    goals.check_event_fields(key, payload)
    _install(c)
    encoded = json.dumps(payload, sort_keys=True, allow_nan=False, separators=(",", ":"))
    row = c.execute("SELECT * FROM goal_jobs WHERE goal=? AND kind=? AND event_id=?",
                    (goal["id"], kind, key)).fetchone()
    if row:
        if (row["payload"], row["due"], row["max_cost"]) != (encoded, due, cost):
            raise ValueError("conflicting work for an existing event")
        return row["id"]
    job = uuid.uuid4().hex
    c.execute("INSERT INTO goal_jobs(id,goal,version,revision,capture,kind,event_id,payload,due,max_cost) VALUES(?,?,?,?,?,?,?,?,?,?)",
              (job, goal["id"], goal["version"], goal["revision"], goal["learning"], kind, key, encoded, due, cost))
    return job


def schedule(project, goal, data):
    _owner(project)
    due = goals.stamp(data.get("due"))
    reason = goals.clean(data.get("reason"), "reason")
    cost = goals.number(data.get("max_cost", 0), "maximum cost")
    key = goals.identifier(data.get("event_id"))
    return {"job": _queue(project.store._conn, goal, "review", key, {"reason": reason}, due, cost)}


def queue(project, goal):
    _owner(project)
    c = project.store._conn
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='goal_jobs' AND type='table'").fetchone():
        return {"jobs": []}
    rows = c.execute("SELECT id,kind,due,state,attempt,expires,max_cost,reserved,billing_day FROM goal_jobs "
                     "WHERE goal=? ORDER BY due DESC,id LIMIT 100", (goal["id"],))
    return {"jobs": [dict(r) for r in rows]}


def ingest(project, source):
    """Read one owner-selected batch, never commands or paths from a stored event."""
    _owner(project)
    with Path(source).open("rb") as stream:
        raw = stream.read(1024*1024+1)
    if len(raw) > 1024*1024:
        raise ValueError("check batch exceeds 1 MiB")
    batch = json.loads(raw)
    if not isinstance(batch, list) or len(batch) > 100:
        raise ValueError("expected up to 100 local check results")
    with project._access(write=True):
        for item in batch:
            if not isinstance(item, dict):
                raise ValueError("expected a check object")
            goal = goals.load(project, item.get("id"))
            from .learning.worker import settings
            goal["learning"] = goal["learning"] and settings(project)["capture"]
            origin = goals.identifier(item.get("origin"))
            key = goals.identifier(item.get("event_id"))
            due = goals.stamp(item.get("observed_at"))
            kind = "preview" if "widths" in item else "receipt"
            if kind == "preview":
                widths = item["widths"]
                if (item.get("check") != "captions" or not isinstance(widths, list)
                        or not 1 <= len(widths) <= 500 or "result" in item):
                    raise ValueError("expected measured caption widths for the captions check")
                goals.number(item.get("width"), "viewport width", 1, 100000)
                for value in widths:
                    goals.number(value, "caption width", high=1000000)
            _queue(project.store._conn, goal, kind, json.dumps([origin, key]), item, due)
    return len(batch)


def _prepare(project, c, now):
    _install(c)
    c.execute("UPDATE goal_jobs SET state=CASE WHEN reserved>0 THEN 'unknown' WHEN attempt>=3 THEN 'failed' "
              "ELSE 'ready' END WHERE state='claimed' AND expires<=? AND goal IN "
              "(SELECT id FROM goals WHERE scope=?)", (now, project.scope))
    c.execute("UPDATE goal_jobs SET state='cancelled' WHERE state='ready' AND EXISTS "
              "(SELECT 1 FROM goals g WHERE g.id=goal_jobs.goal AND g.scope=? AND "
              "(g.status='closed' OR (g.revision!=goal_jobs.revision AND goal_jobs.kind NOT IN ('preview','receipt'))))", (project.scope,))
    due = c.execute("SELECT * FROM goals WHERE scope=? AND status='active' AND next_due<=? "
                    "ORDER BY next_due,id LIMIT 16", (project.scope, now)).fetchall()
    for goal in due:
        stamp = goal["next_due"]
        if not c.execute("SELECT 1 FROM goal_jobs WHERE goal=? AND revision=? AND kind='periodic' "
                         "AND state IN ('ready','claimed')", (goal["id"], goal["revision"])).fetchone():
            _queue(c, goal, "periodic", f"{goal['version']}/{stamp}",
                   {"reason": "Review progress against " + goal["metric"]}, stamp)
        missed = int((now - stamp) // goal["interval"]) + 1
        c.execute("UPDATE goals SET next_due=? WHERE id=?", (stamp + missed*goal["interval"], goal["id"]))


def claim(project, *, allow_paid=False):
    """A local host can request a bounded reservation before work starts."""
    _owner(project)
    with project._access(write=True):
        c, now = project.store._conn, project.store._read_time()
        if not goals.installed(c):
            return None
        _prepare(project, c, now)
        rows = c.execute(
            "SELECT j.*,g.daily_cap,g.timezone,g.version AS configuration FROM goal_jobs j JOIN goals g ON j.goal=g.id "
            "WHERE j.state='ready' AND g.scope=? AND g.status='active' AND j.due<=? AND (j.max_cost=0 OR ?) "
            "ORDER BY j.due,j.id", (project.scope, now, int(allow_paid)))
        for row in rows:
            tz = timezone.utc if row["timezone"] == "UTC" else ZoneInfo(row["timezone"])
            day = datetime.fromtimestamp(now, tz).date().isoformat()
            if row["max_cost"]:
                used = c.execute("SELECT coalesce(sum(reserved),0) FROM goal_jobs WHERE goal=? AND billing_day=?",
                                 (row["goal"], day)).fetchone()[0]
                if used + row["max_cost"] > row["daily_cap"]:
                    continue
            lease = uuid.uuid4().hex
            c.execute("UPDATE goal_jobs SET state='claimed',attempt=attempt+1,version=?,lease=?,expires=?,"
                      "reserved=max_cost,billing_day=? WHERE id=?", (row["configuration"], lease, now+60, day, row["id"]))
            return dict(id=row["id"], goal=row["goal"], lease=lease, kind=row["kind"],
                        max_cost=row["max_cost"], payload=json.loads(row["payload"]))
    return None


def _evaluate(job):
    """The only computed fixture is a deterministic comparison of measured widths."""
    if job["kind"] == "preview":
        data = dict(job["payload"])
        data["measured"] = max(data.pop("widths"))
        data["result"] = "pass" if data["measured"] <= data["width"] else "fail"
        return data
    return job["payload"]


def finish(project, ticket, *, cost=None):
    """Use persisted input for publication, never the caller's copy of a leased payload."""
    _owner(project)
    with project._access(write=True):
        c, now = project.store._conn, project.store._read_time()
        goal = goals.load(project, ticket.get("goal"))
        row = c.execute("SELECT * FROM goal_jobs WHERE id=? AND goal=? AND lease=?",
                        (ticket.get("id"), goal["id"], ticket.get("lease"))).fetchone()
        if not row:
            raise ValueError("work claim was replaced")
        if cost is None and not row["max_cost"]:
            cost = 0
        goals.number(cost, "actual cost", high=row["max_cost"])
        result = dict(id=row["id"], status=row["state"])
        if row["state"] in ("done", "cancelled"):
            if row["reserved"] != cost:
                raise ValueError("payment already settled at another amount")
            return result
        if row["state"] != "claimed" or now >= row["expires"]:
            raise ValueError("expired claim requires reconciliation")
        current = goal["status"] == "active" and row["version"] == goal["version"]
        payload = json.loads(row["payload"])
        state = "done" if current else "cancelled"
        if row["kind"] in ("receipt", "preview"):
            from .goal_checks import receipt
            receipt(project, goal, _evaluate({"kind": row["kind"], "payload": payload}), capture=row["capture"])
        elif current:
            reason = payload["reason"]
            if row["kind"] == "periodic":
                c.execute("UPDATE goal_followups SET resolved=? WHERE goal=? AND criterion='Scheduled review' "
                          "AND resolved IS NULL AND task IS NULL", (now, goal["id"]))
            criterion = "Scheduled review" if row["kind"] == "periodic" else "Owner review"
            c.execute("INSERT INTO goal_followups(id,goal,revision,subject,criterion,created) VALUES(?,?,?,?,?,?)",
                      (row["id"], goal["id"], goal["revision"], reason, criterion, now))
        c.execute("UPDATE goal_jobs SET state=?,reserved=? WHERE id=?", (state, cost, row["id"]))
        goals.event(project, goal, "job", dict(job=row["id"], status=state, cost=cost))
        return dict(result, status=state)


def reconcile(project, goal, data):
    _owner(project)
    c = project.store._conn
    job = goals.identifier(data.get("job"))
    row = c.execute("SELECT * FROM goal_jobs WHERE id=? AND goal=? AND state='unknown'", (job, goal["id"])).fetchone()
    if not row:
        raise ValueError("no unknown charge for this job")
    cost = goals.number(data.get("cost"), "cost", high=row["reserved"])
    c.execute("UPDATE goal_jobs SET state='reconciled',reserved=? WHERE id=?", (cost, job))
    goals.event(project, goal, "reconciled", dict(job=job, cost=cost))
    return {"id": job, "status": "reconciled"}


def tick(project, *, source=None):
    _owner(project)
    done, failed = [], []
    if source is not None:
        try:
            ingest(project, source)
        except (OSError, ValueError, RecursionError) as exc:
            failed.append(dict(id="inbox", reason=str(exc)))
    for _ in range(32):
        job = claim(project)
        if not job:
            break
        try:
            done.append(finish(project, job))
        except ValueError as exc:
            with project._access(write=True):
                project.store._conn.execute(
                    "UPDATE goal_jobs SET state='failed' WHERE id=? AND lease=? AND state='claimed'",
                    (job["id"], job["lease"]))
            failed.append(dict(id=job["id"], reason=str(exc)))
    from . import learning
    proposed = []
    for goal in learning.pending(project):
        try:
            proposed.extend(learning.process(project, goal)["created"])
        except ValueError as exc:
            failed.append(dict(id=goal["id"], reason=str(exc)))
    return {"completed": done, "failed": failed, "proposals": proposed}


def watch(project, *, source=None, interval=5):
    """Foreground host for the CLI. No worker is started on memory reads."""
    while True:
        result = tick(project, source=source)
        if any(result.values()):
            print(json.dumps(result), flush=True)
        time.sleep(interval)
