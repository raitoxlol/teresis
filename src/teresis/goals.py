"""Local recurring responsibilities. All operations run inside the project's grant check."""
from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import clients, handoff, rendering, secrets, threats
from .schema import _execute_schema


SCHEMA = """
CREATE TABLE IF NOT EXISTS goals (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, outcome TEXT NOT NULL, metric TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'active', revision INTEGER NOT NULL DEFAULT 1,
 version INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, interval INTEGER NOT NULL,
 next_due REAL, daily_cap INTEGER NOT NULL, timezone TEXT NOT NULL, learning INTEGER NOT NULL,
 updated REAL NOT NULL, release TEXT
);
CREATE INDEX IF NOT EXISTS goals_scope ON goals(scope,status,updated DESC);
CREATE INDEX IF NOT EXISTS goals_due ON goals(scope,next_due) WHERE status='active';
CREATE TABLE IF NOT EXISTS goal_tasks (
 task TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,
 goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 revision INTEGER NOT NULL, digest TEXT NOT NULL, version INTEGER NOT NULL,
 progress TEXT NOT NULL DEFAULT '{}', updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS goal_tasks_goal ON goal_tasks(goal,updated DESC);
CREATE TABLE IF NOT EXISTS goal_events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
 goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE, revision INTEGER NOT NULL,
 task TEXT REFERENCES memories(id) ON DELETE CASCADE, kind TEXT NOT NULL, actor TEXT,
 origin TEXT, event_id TEXT, fingerprint TEXT, received REAL NOT NULL, detail TEXT NOT NULL,
 UNIQUE(goal,origin,event_id)
);
CREATE INDEX IF NOT EXISTS goal_events_goal ON goal_events(goal,seq);
CREATE INDEX IF NOT EXISTS goal_events_task ON goal_events(task,kind,seq);
CREATE TABLE IF NOT EXISTS goal_check_rules (
 goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 release TEXT NOT NULL, subject TEXT NOT NULL, check_id TEXT NOT NULL, width INTEGER NOT NULL,
 source TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE, source_revision TEXT NOT NULL,
 family TEXT NOT NULL, condition TEXT NOT NULL, exception TEXT,
 PRIMARY KEY(goal,release,subject,check_id,width)
);
CREATE INDEX IF NOT EXISTS goal_check_source ON goal_check_rules(source);
CREATE TABLE IF NOT EXISTS goal_checks (
 goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE, revision INTEGER NOT NULL,
 release TEXT NOT NULL, subject TEXT NOT NULL, digest TEXT NOT NULL, check_id TEXT NOT NULL,
 width INTEGER NOT NULL, result TEXT NOT NULL DEFAULT 'pending', observed REAL, receipt TEXT,
 PRIMARY KEY(goal,release,subject,check_id,width)
);
CREATE TABLE IF NOT EXISTS goal_followups (
 id TEXT PRIMARY KEY, goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 revision INTEGER NOT NULL, release TEXT, subject TEXT NOT NULL, digest TEXT,
 criterion TEXT NOT NULL, created REAL NOT NULL, resolved REAL, task TEXT REFERENCES memories(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS goal_followup_task ON goal_followups(task);
CREATE INDEX IF NOT EXISTS goal_pending ON goal_followups(goal,revision,resolved);
"""
_READ = {"list", "show", "history", "queue", "metrics"}
_CLIENT = {"list", "show", "history", "progress", "release"}
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,127}")


def installed(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='goals'").fetchone() is not None


def identifier(value, label="id"):
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError(f"invalid {label}")
    return value


def clean(value, label, limit=300):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise ValueError(f"{label} requires 1–{limit} characters")
    if secrets.contains_secret(value) or threats.first_threat(value):
        raise ValueError(f"{label} failed the memory content checks")
    return rendering.prompt_text(value)


def number(value, field, low=0, high=2**53-1):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"invalid {field}")
    return value


def stamp(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value < 2**40:
        raise ValueError("invalid event time")
    return value


def check_version(row, data):
    if number(data.get("version"), "version") != row["version"]:
        raise ValueError("changed since review, refresh before saving")


def load(project, gid):
    identifier(gid)
    c = project.store._conn
    row = installed(c) and c.execute("SELECT * FROM goals WHERE scope=? AND id=?", (project.scope, gid)).fetchone()
    if not row:
        raise ValueError("no such goal in this project")
    return dict(row)


def check_event_fields(key, payload, origin=None):
    # Replacing credentials would change the identity of a retried event.
    # Reject the whole event before persisting any nested keys or values.
    *_, kinds = secrets.redact_fields(key=key, meta=payload, source=origin)
    if kinds:
        raise ValueError("goal event failed the memory content checks")


def event(project, goal, kind, detail, *, task=None, origin=None, key=None, fingerprint=None):
    check_event_fields(key, detail, origin)
    eid = uuid.uuid4().hex
    project.store._conn.execute(
        "INSERT INTO goal_events(id,goal,revision,task,kind,actor,origin,event_id,fingerprint,received,detail)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (eid, goal["id"], goal["revision"], task, kind, project.client, origin, key,
         fingerprint, project.store._read_time(), json.dumps(detail, ensure_ascii=False)))
    return eid


def replay(project, goal, data, origin):
    key = identifier(data.get("event_id"), "event ID")
    payload = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(payload.encode()).hexdigest()
    row = project.store._conn.execute(
        "SELECT fingerprint,detail FROM goal_events WHERE goal=? AND origin=? AND event_id=?",
        (goal["id"], origin, key)).fetchone()
    if row and row["fingerprint"] != fingerprint:
        raise ValueError("event ID already used for a different report")
    return (json.loads(row["detail"]) if row else None), dict(origin=origin, key=key, fingerprint=fingerprint)


def _configure(project, op, data):
    c = project.store._conn
    now = project.store._read_time()
    if op == "create":
        _execute_schema(c, SCHEMA)
        old = dict(status="active", revision=1, version=0, interval=0, daily_cap=0,
                   timezone="UTC", metric="Owner review", learning=False)
        gid = identifier(data.get("id", uuid.uuid4().hex))
    else:
        gid = data.get("id")
        old = load(project, gid)
        check_version(old, data)
    config = {k: data.get(k, old.get(k)) for k in ("outcome", "metric", "interval", "daily_cap", "timezone", "learning")}
    if op not in ("create", "edit") and data.keys() - {"id", "version"}:
        raise ValueError("use edit to change goal settings")
    if data.keys() - config.keys() - {"id", "version"}:
        raise ValueError("unknown goal setting")
    status = {"activate": "active", "pause": "paused", "close": "closed"}.get(op, old["status"])
    if old["status"] == "closed" and op != "activate":
        raise ValueError("reopen this goal first")
    interval = number(config["interval"], "interval", high=366*86400)
    if 0 < interval < 60:
        raise ValueError("minimum check interval is 60 seconds")
    cap = number(config["daily_cap"], "daily cap")
    zone = identifier(config["timezone"], "timezone")
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        if zone != "UTC":
            raise ValueError("unknown time zone") from exc
    if "learning" in data and type(data["learning"]) is not bool:
        raise ValueError("learning must be a boolean")
    outcome, metric = clean(config["outcome"], "outcome"), clean(config["metric"], "metric")
    if op == "create":
        if c.execute("SELECT 1 FROM goals WHERE id=?", (gid,)).fetchone():
            raise ValueError("goal ID is in use")
        c.execute("INSERT INTO goals(id,scope,outcome,metric,created,interval,next_due,daily_cap,timezone,learning,updated)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?)", (gid, project.scope, outcome, metric, now, interval,
                                                      now + interval if interval else None, cap, zone, config["learning"], now))
    else:
        revised = old["status"] == "closed" or (outcome, metric) != (old["outcome"], old["metric"])
        due = old["next_due"]
        if interval != old["interval"] or revised:
            due = now + interval if interval else None
        c.execute("UPDATE goals SET outcome=?,metric=?,status=?,version=version+1,revision=revision+?,"
                  "interval=?,next_due=?,daily_cap=?,timezone=?,learning=?,updated=?,release=? WHERE id=?",
                  (outcome, metric, status, int(revised), interval, due, cap, zone, config["learning"], now,
                   None if revised else old["release"], gid))
    goal = load(project, gid)
    if op == "activate" and old["status"] == "paused" and goal["release"]:
        from .goal_checks import reconcile
        reconcile(project, goal)
    event(project, goal, op, {k: goal[k] for k in ("outcome", "metric", "status", "version")})
    return goal


_OPEN_ISSUE = (
    "SELECT max(f.resolved IS NULL AND f.revision=g.revision AND (f.release IS NULL OR f.release IS g.release)) "
    "FROM goal_followups f JOIN goals g ON g.id=f.goal WHERE f.task=")


def _resolved(c, task):
    open_issue = c.execute(_OPEN_ISSUE + "?", (task,)).fetchone()[0]
    return open_issue == 0  # NULL means no linked issue was ever required.


def inbox_bindings(c, scope):
    """Batch the same guard as a direct action. _tasks validates each offer against live content."""
    if not installed(c) or not c.execute("SELECT 1 FROM sqlite_master WHERE name='handoffs'").fetchone():
        return {}
    return {r["task"]: r for r in c.execute(
        "SELECT t.task,t.goal,g.release,json_extract(t.progress,'$.waiting') AS waiting,"
        "(g.status!='active' OR t.revision!=g.revision OR t.digest!=h.task_sha256 OR "
        "(" + _OPEN_ISSUE + "t.task) IS 0) AS stopped "
        "FROM goals g JOIN goal_tasks t ON t.goal=g.id JOIN handoffs h ON h.task_id=t.task WHERE g.scope=?",
        (scope,))}


def check_submission(store, task, client, version):
    c = store._conn
    if not installed(c):
        return
    row = c.execute("SELECT * FROM goal_tasks WHERE task=?", (task,)).fetchone()
    if row and (version is not None or c.execute(
            "SELECT 1 FROM goal_events WHERE task=? AND kind IN ('release','transfer') "
            "AND json_extract(detail,'$.previous')=? LIMIT 1", (task, client)).fetchone()):
        check_version(row, {"version": version})


def record_action(store, task, client, operation, artifact):
    c = store._conn
    if not installed(c):
        return
    row = c.execute("SELECT g.* FROM goals g JOIN goal_tasks t ON t.goal=g.id WHERE t.task=?", (task,)).fetchone()
    if row:
        from .project import Project
        project = Project(store, row["scope"], client)
        if artifact["status"] in handoff._DONE:
            c.execute("UPDATE goal_followups SET resolved=? WHERE task=? AND release IS NULL AND resolved IS NULL",
                      (store._read_time(), task))
        event(project, row, operation, {"artifact": artifact["artifact_id"], "status": artifact["status"]}, task=task)


def guard(store, task, *, allow_wait=False):
    """Check the current goal even on the original handoff API."""
    c = store._conn
    if installed(c):
        row = c.execute("SELECT g.status,g.revision,t.revision AS bound,t.digest,t.progress FROM goal_tasks t "
                        "JOIN goals g ON g.id=t.goal WHERE t.task=?", (task.id,)).fetchone()
        if row and (row["status"] != "active" or row["revision"] != row["bound"]
                    or row["digest"] != handoff.digest(task.content) or _resolved(c, task.id)):
            raise ValueError("the goal is stopped or the task needs a fresh review")
        if row and json.loads(row["progress"]).get("waiting"):
            if not allow_wait:
                raise ValueError("task is waiting for a decision")
            return "waiting"
    return None


def supported_task(project, goal, task, family=None, *, allow_wait=False):
    """Match the current binding, decision premises and workflow state in the caller's snapshot."""
    store = project.store
    link = store._conn.execute(
        "SELECT json_extract(e.detail,'$.family') FROM goal_tasks t JOIN goal_events e ON e.task=t.task "
        "WHERE t.goal=? AND t.revision=? AND t.task=? AND e.kind='link' ORDER BY e.seq DESC LIMIT 1",
        (goal["id"], goal["revision"], identifier(task, "task"))).fetchone()
    if not link or family is not None and link[0] and link[0] != family:
        return False
    try:
        guard(store, handoff.live_memory(store, project.scope, task), allow_wait=allow_wait)
    except ValueError:
        return False
    return any(item["id"] == task and not item["needs_recheck"] and not handoff._done(item)
               for item in handoff._tasks(store, project.scope, task))


def _work(project, goal, op, data):
    from . import continuation
    store, gid = project.store, goal["id"]
    c, now = store._conn, store._read_time()
    task = identifier(data.get("task"), "task")
    item = next(handoff._tasks(store, project.scope, task), None)
    if not item or item["needs_recheck"] or handoff._done(item):
        raise ValueError("expected an open, supported handoff in this project")
    offer = c.execute("SELECT * FROM handoffs WHERE task_id=?", (task,)).fetchone()
    row = c.execute("SELECT * FROM goal_tasks WHERE task=?", (task,)).fetchone()
    if row and _resolved(c, task):
        raise ValueError("the linked follow-up is no longer current")
    if op == "link":
        family = clean(data["family"], "family", 80).casefold() if data.get("family") else None
        if "revision" in data and number(data["revision"], "revision") != goal["revision"]:
            raise ValueError("the goal revision changed, review the offer again")
        if row and row["goal"] != gid:
            raise ValueError("task already belongs to another goal")
        if row and not row["revision"]:
            raise ValueError("use a new offer for a changed brief")
        if data.get("followup"):
            continuation.link_followup(project, goal, data["followup"], task)
        if row and row["revision"] == goal["revision"] and row["digest"] == offer["task_sha256"]:
            return dict(task=task, version=row["version"])
        version = row["version"] + 1 if row else 1
        if row:
            if offer["accepted_by"] or item["artifact_id"]:
                raise ValueError("offer a fresh task for a changed goal")
            check_version(row, data)
        c.execute("INSERT INTO goal_tasks(task,goal,revision,digest,version,updated) VALUES(?,?,?,?,?,?) "
                  "ON CONFLICT(task) DO UPDATE SET revision=excluded.revision,digest=excluded.digest,"
                  "version=excluded.version,progress='{}',updated=excluded.updated",
                  (task, gid, goal["revision"], offer["task_sha256"], version, now))
        event(project, goal, op, {"version": version, "family": family}, task=task)
        return dict(task=task, version=version)
    if not row or row["goal"] != gid or row["revision"] != goal["revision"] or row["digest"] != offer["task_sha256"]:
        raise ValueError("task binding needs review")
    if project.client and offer["accepted_by"] != project.client:
        raise PermissionError("only the current worker may report progress or release the task")
    if op == "progress":
        if data.keys() - {"id", "task", "event_id", "version", "done", "failed", "next_check", "waiting"}:
            raise ValueError("unknown progress field")
        prior, identity = replay(project, goal, data, "progress/" + (project.client or "@owner"))
        if prior:
            return prior
    check_version(row, data)
    response = dict(task=task, version=row["version"] + 1)
    if op == "steer":
        # Offers are immutable. Retire this assignment and ask for a new reviewed offer.
        brief = clean(data.get("brief"), "updated task brief")
        response["followup"] = uuid.uuid4().hex
        withdrawn = continuation.withdraw(c, task, goal, now)
        c.execute("UPDATE goal_tasks SET revision=0,progress='{}' WHERE task=?", (task,))
        c.execute("UPDATE goal_followups SET resolved=? WHERE task=? AND resolved IS NULL", (now, task))
        c.execute("INSERT INTO goal_followups(id,goal,revision,subject,criterion,created) VALUES(?,?,?,?,?,?)",
                  (response["followup"], gid, goal["revision"], brief, "Review changed brief", now))
        if withdrawn:
            # Keep the change in coverage even if the owner later erases the original task.
            event(project, goal, "withdraw", dict(release=goal["release"], checks=withdrawn))
        event(project, goal, op, dict(response, brief=brief), task=task)
    elif op == "progress":
        fields = json.loads(row["progress"])
        if not data.keys() & {"done", "failed", "next_check", "waiting"}:
            raise ValueError("include completed work, a failure, a check or a pending question")
        for key in ("done", "failed", "next_check", "waiting"):
            if key in data:
                if data[key] is None:
                    fields.pop(key, None)
                else:
                    fields[key] = clean(data[key], key)
        response["reported"] = fields
        c.execute("UPDATE goal_tasks SET progress=? WHERE task=?", (json.dumps(fields), task))
        event(project, goal, op, response, task=task, **identity)
    else:
        if item["status"] not in ("planned", "failed"):
            raise ValueError("finish reviewing the current artifact before transferring")
        target = clients.clean_id(data.get("to")) if op == "transfer" else None
        if target:
            if not clients.load_or_deny(store, target).can_write(project.scope):
                raise PermissionError("worker needs a project write grant")
            if item["mode"] == "review" and item["offered_by"] == target:
                raise PermissionError("the reviewer cannot take over the assignment")
        c.execute("UPDATE handoffs SET accepted_by=? WHERE task_id=?", (target, task))
        response.update(previous=offer["accepted_by"], owner=target)
        event(project, goal, op, response, task=task)
    c.execute("UPDATE goal_tasks SET version=?,updated=? WHERE task=?", (response["version"], now, task))
    c.execute("UPDATE goals SET updated=? WHERE id=?", (now, gid))
    return response


def _history(project, goal, data):
    c = project.store._conn
    since = 0
    if data.get("cursor"):
        row = c.execute("SELECT seq FROM goal_events WHERE goal=? AND id=?",
                        (goal["id"], identifier(data["cursor"]))).fetchone()
        if not row:
            return dict(reset=True, events=[], cursor=None)
        since = row["seq"]
    limit = number(data.get("limit", 20), "limit", 1, 100)
    direction = "DESC" if data.get("latest") is True else "ASC"
    rows = c.execute(f"SELECT * FROM goal_events WHERE goal=? AND seq>? ORDER BY seq {direction} LIMIT ?",
                     (goal["id"], since, limit+1)).fetchall()
    events = []
    for row in (reversed(rows[:limit]) if direction == "DESC" else rows[:limit]):
        obj = {k: row[k] for k in ("id", "kind", "task", "revision", "actor", "received", "event_id")}
        if not project.client:
            obj["detail"] = json.loads(row["detail"])
        events.append(obj)
    return dict(events=events, more=len(rows) > limit, cursor=events[-1]["id"] if events else data.get("cursor"))


def _view(project, goal, *, writable, limit=12, task=None, focus=None):
    from . import continuation, goal_checks
    c = project.store._conn
    result = dict(goal)
    tasks = []
    sql = ("SELECT t.*, (SELECT json_extract(e.detail,'$.family') FROM goal_events e "
           "WHERE e.task=t.task AND e.kind='link' ORDER BY seq DESC LIMIT 1) AS family "
           "FROM goal_tasks t WHERE t.goal=?")
    if task:
        links = c.execute(sql + " AND t.task=?", (goal["id"], task)).fetchall()
    else:
        links = c.execute(sql + " ORDER BY t.updated DESC,t.task LIMIT ?", (goal["id"], limit + 1)).fetchall()
        if focus:
            selected = c.execute(sql + " AND t.task=?", (goal["id"], focus)).fetchone()
            if selected:
                links = [selected] + [r for r in links if r["task"] != focus]
    if len(links) > limit:
        result["more_tasks"] = True
        links = links[:limit]
    if links:
        items = {r["id"]: r for r in handoff._tasks(project.store, project.scope, [t["task"] for t in links])}
        for row in links:
            item = items.get(row["task"])
            if not item:
                continue
            blocked = (row["revision"] != goal["revision"] or row["digest"] != handoff.digest(handoff.live_memory(project.store, project.scope, row["task"]).content)
                       or item["needs_recheck"] or goal["status"] != "active" or _resolved(c, row["task"]))
            task = dict(id=row["task"], version=row["version"], owner=item["accepted_by"],
                        needs_recheck=blocked, status=item["status"])
            if not blocked and not handoff._done(item):
                reported = json.loads(row["progress"])
                if reported.get("waiting"):
                    reported.pop("next_check", None)
                task.update(title=item["task"], reported=reported)
                if check := continuation.evidence(c, row["task"], goal["id"], goal["release"], item["artifact_id"]):
                    task.update(evidence=check, finding=continuation.finding(check))
                    if (not check.get("newer_plan") and (check["result"] == "pass"
                            or check["measured"] is not None or item["artifact_id"])):
                        reported.pop("next_check", None)
                    if (writable and not reported.get("waiting") and item["status"] in ("planned", "failed")
                            and (not project.client or item["accepted_by"] == project.client)):
                        task["suggestion"] = continuation.suggestion(check)
                if row["family"]:
                    task["family"] = row["family"]
            tasks.append(task)
    result.update(tasks=tasks, **goal_checks.summary(project, goal, limit))
    pending = [t for t in tasks if "reported" in t]
    if (pending and all(t["reported"].get("waiting") for t in pending) and not result["followups"]
            and (goal["next_due"] is None or goal["next_due"] > project.store._read_time())
            and not result.get("more_tasks")):
        result["display_status"] = "waiting"
    if project.client:
        for key in ("daily_cap", "timezone", "learning"):
            result.pop(key, None)
    return result


def resume(project, limit):
    with project._access() as writable:
        return _resume(project, number(limit, "limit", 1, 50), writable=writable)


def _resume(project, limit, *, writable, focus=None):
    c = project.store._conn
    if not installed(c):
        return []
    # Merge the two live ranges of goals_scope in update order. SQLite only
    # needs to sort equal timestamps by id before it can stop at the limit.
    rows = c.execute("SELECT * FROM goals WHERE scope=? AND status='active' "
                     "UNION ALL SELECT * FROM goals WHERE scope=? AND status='paused' "
                     "ORDER BY updated DESC,id LIMIT ?",
                     (project.scope, project.scope, limit)).fetchall()
    selected = None
    if focus:
        selected = c.execute("SELECT g.* FROM goals g JOIN goal_tasks t ON t.goal=g.id "
                             "WHERE t.task=? AND g.scope=? AND g.status='active'", (focus, project.scope)).fetchone()
        if selected:
            rows = [selected] + [r for r in rows if r["id"] != selected["id"]]
    return [_view(project, dict(row), writable=writable, limit=min(3, limit), focus=focus if row is selected else None)
            for row in rows[:limit]]


def run(project, operation: str, data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(operation, str):
        raise ValueError("invalid goal request")
    if project.client and operation not in _CLIENT:
        raise PermissionError("use the local owner interface to manage a goal")
    with project._access(write=operation not in _READ) as writable:
        if operation == "list":
            return {"goals": resume(project, number(data.get("limit", 8), "limit", 1, 50))}
        if operation in ("create", "edit", "close", "pause", "activate"):
            return _configure(project, operation, data)
        goal = load(project, data.get("id"))
        if operation == "show":
            return _view(project, goal, writable=writable, task=identifier(data["task"], "task") if "task" in data else None)
        if operation == "history":
            return _history(project, goal, data)
        if operation == "metrics":
            from .goal_checks import metrics
            return metrics(project, goal, data)
        if operation in ("queue", "schedule", "reconcile"):
            from . import goal_runner
            if operation == "queue":
                return goal_runner.queue(project, goal)
            if operation == "reconcile":
                return goal_runner.reconcile(project, goal, data)
            if goal["status"] != "active":
                raise ValueError("goal is not active")
            return goal_runner.schedule(project, goal, data)
        if operation == "delete":
            check_version(goal, data)
            c = project.store._conn
            if c.execute("SELECT 1 FROM goal_tasks WHERE goal=?", (goal["id"],)).fetchone():
                c.execute("UPDATE handoffs SET task_sha256='' WHERE task_id IN "
                          "(SELECT task FROM goal_tasks WHERE goal=?)", (goal["id"],))
            c.execute("DELETE FROM goals WHERE id=?", (goal["id"],))
            return {"deleted": goal["id"]}
        if operation == "receipt":
            from .goal_checks import receipt
            return receipt(project, goal, data)
        if goal["status"] != "active":
            raise ValueError("goal is not active")
        if operation == "manifest":
            from .goal_checks import manifest
            return manifest(project, goal, data)
        if operation in ("link", "progress", "release", "transfer", "steer"):
            return _work(project, goal, operation, data)
        raise ValueError("unknown goal operation")
