"""Match an assignment to current checks. No title matching, transcript search or model call."""
from __future__ import annotations

from . import goals, handoff
from .schema import _execute_schema

_SCHEMA = """
CREATE TABLE IF NOT EXISTS goal_check_tasks (
 goal TEXT NOT NULL, release TEXT NOT NULL, subject TEXT NOT NULL, check_id TEXT NOT NULL,
 width INTEGER NOT NULL, task TEXT NOT NULL REFERENCES goal_tasks(task) ON DELETE CASCADE,
 priority INTEGER NOT NULL DEFAULT 1, observed REAL, previous_receipt TEXT,
 PRIMARY KEY(goal,release,subject,check_id,width),
 FOREIGN KEY(goal,release,subject,check_id,width)
   REFERENCES goal_checks(goal,release,subject,check_id,width) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS goal_checks_by_task
 ON goal_check_tasks(task,goal,release,priority,observed DESC,subject,check_id,width);
CREATE TRIGGER IF NOT EXISTS goal_check_priority AFTER UPDATE OF result,observed ON goal_checks BEGIN
 UPDATE goal_check_tasks SET priority=CASE NEW.result WHEN 'fail' THEN 0 WHEN 'pending' THEN 1
   WHEN 'pass' THEN 2 ELSE 3 END, observed=NEW.observed,
   previous_receipt=CASE WHEN OLD.receipt IS NOT NULL AND OLD.result!=NEW.result
                    THEN OLD.receipt ELSE previous_receipt END
 WHERE goal=NEW.goal AND release=NEW.release AND subject=NEW.subject AND check_id=NEW.check_id AND width=NEW.width;
END;
"""


def installed(c):
    return c.execute("SELECT 1 FROM sqlite_master WHERE name='goal_check_tasks'").fetchone() is not None


def bind(project, goal, release, items, keys):
    # A check can inform an existing offer without making that offer depend on
    # the lifetime of a failure. Only explicit follow-up offers end on resolution.
    rows = []
    validated = set()
    c = project.store._conn
    for item, (subject, _, check, width) in zip(items, keys):
        if "task" not in item:
            continue
        task = goals.identifier(item["task"], "task")
        if task not in validated:
            if not goals.supported_task(project, goal, task):
                raise ValueError("expected a live task linked to this goal revision")
            validated.add(task)
        rows.append((goal["id"], release, subject, check, width, task, goal["release"]))
    if rows:
        _execute_schema(c, _SCHEMA)
        # Carry exactly one comparison across a release boundary. A new goal
        # revision, different assignment, changed width or withdrawal breaks it.
        c.executemany(
            "INSERT INTO goal_check_tasks(goal,release,subject,check_id,width,task,previous_receipt) "
            "VALUES(?1,?2,?3,?4,?5,?6,(SELECT k.receipt FROM goal_check_tasks b JOIN goal_checks k "
            "USING(goal,release,subject,check_id,width) WHERE b.goal=?1 AND b.release=?7 AND b.subject=?3 "
            "AND b.check_id=?4 AND b.width=?5 AND b.task=?6 AND k.result IN ('pass','fail')))", rows)


# Check IDs cannot contain spaces. The original follow-up schema stores this
# canonical criterion, including width, and only permits one digest per key.
_CRITERION = "check_id || CASE WHEN width=0 THEN '' ELSE ' at ' || width || 'px' END"


def criterion(check, width):
    return f"{check} at {width}px" if width else check


def assigned(project, goal, issue):
    c = project.store._conn
    if not issue["release"] or not installed(c):
        return None
    row = c.execute("SELECT task FROM goal_check_tasks WHERE goal=? AND release=? AND subject=? AND "
                    + _CRITERION + "=?", (issue["goal"], issue["release"], issue["subject"],
                                          issue["criterion"])).fetchone()
    if row and goals.supported_task(project, goal, row[0], allow_wait=True):
        return row[0]
    return None


def link_followup(project, goal, issue_id, task):
    c = project.store._conn
    issue = c.execute("SELECT * FROM goal_followups WHERE id=? AND goal=? AND revision=?"
                      " AND resolved IS NULL AND (release IS NULL OR release=?)",
                      (goals.identifier(issue_id), goal["id"], goal["revision"], goal["release"])).fetchone()
    if not issue:
        raise ValueError("follow-up is no longer available")
    bound = issue["task"] or assigned(project, goal, issue)
    if bound:
        if bound != task:
            raise ValueError("follow-up is no longer available")
        return
    # An explicit replacement takes over the issue even if an unsupported
    # predecessor later becomes eligible again. Keep its historical receipts.
    if issue["release"] and installed(c):
        c.execute("DELETE FROM goal_check_tasks WHERE goal=? AND release=? AND subject=? AND "
                  + _CRITERION + "=?", (goal["id"], issue["release"], issue["subject"], issue["criterion"]))
    c.execute("UPDATE goal_followups SET task=? WHERE id=?", (task, issue["id"]))


def _matches(c, task, gid, release, *, first=False):
    """Return only current registrations or failures explicitly linked by the owner."""
    sql = ("SELECT k.*,NULL AS previous_receipt FROM goal_followups f JOIN goal_checks k "
           "ON k.goal=f.goal AND k.release=f.release AND k.subject=f.subject AND k.digest=f.digest "
           "AND f.criterion=" + _CRITERION +
           " WHERE f.task=? AND f.goal=? AND f.release=? AND f.resolved IS NULL")
    args = (task, gid, release)
    if installed(c):
        # Switches only need the head of the index even on a 1,000-check release.
        # Steering still withdraws every registration. Read actual results from goal_checks.
        order = " AND priority<3 ORDER BY priority,observed DESC,subject,check_id,width LIMIT 1" if first else ""
        sql += (" UNION ALL SELECT k.*,b.previous_receipt FROM (SELECT * FROM goal_check_tasks WHERE task=? AND goal=? AND release=?"
                + order + ") b CROSS JOIN goal_checks k USING(goal,release,subject,check_id,width)")
        args *= 2
    return sql, args


def withdraw(c, task, goal, now):
    if not goal["release"]:
        return []
    sql, args = _matches(c, task, goal["id"], goal["release"])
    rows = c.execute("SELECT subject,check_id,width FROM (" + sql + ") WHERE result!='withdrawn'", args).fetchall()
    c.executemany("UPDATE goal_checks SET result='withdrawn' WHERE goal=? AND release=? AND subject=? "
                  "AND check_id=? AND width=?", [(goal["id"], goal["release"], *row) for row in rows])
    c.executemany("UPDATE goal_followups SET resolved=? WHERE goal=? AND release=? AND subject=? "
                  "AND criterion=? AND resolved IS NULL",
                  [(now, goal["id"], goal["release"], subject, criterion(check, width))
                   for subject, check, width in rows])
    return [list(row) for row in rows]


def evidence(c, task, gid, release, artifact_id=None):
    """Most urgent check first. Project only the matched receipt, never runner input or private history."""
    if not release:
        return None
    sql, args = _matches(c, task, gid, release, first=True)
    row = c.execute("WITH ranked AS (SELECT * FROM (" + sql + ") WHERE result!='withdrawn' "
                    "ORDER BY CASE result WHEN 'fail' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END,"
                    "observed DESC,subject,check_id,width LIMIT 1) "
                    "SELECT r.*,e.seq,json_extract(e.detail,'$.measured') AS measured,"
                    "json_extract(t.progress,'$.next_check') AS upcoming,"
                    "json_extract(p.detail,'$.result') AS prior FROM ranked r "
                    "JOIN goal_tasks t ON t.task=? AND t.goal=r.goal AND t.revision=r.revision "
                    "LEFT JOIN goal_events e ON e.id=r.receipt AND e.goal=r.goal "
                    "AND e.revision=r.revision AND e.kind='receipt' "
                    "LEFT JOIN goal_events p ON p.id=r.previous_receipt AND p.goal=r.goal AND p.revision=r.revision "
                    "AND p.kind='receipt' AND json_extract(p.detail,'$.observed_at')<r.observed", (*args, task)).fetchone()
    if not row:
        return None
    value = {k: row[k] for k in ("release", "subject", "digest", "width", "result", "receipt", "measured")}
    value.update(check=row["check_id"], observed_at=row["observed"])
    if row["prior"] and row["prior"] != row["result"]:
        value.update(previous_receipt=row["previous_receipt"],
                     change="regression" if row["result"] == "fail" else "recovered")
    if row["seq"] and row["upcoming"] and not artifact_id:
        # Transfers and status-only reports carry forward the old reminder.
        # Compare to the last report at receipt time, even when clocks tie.
        before = c.execute("SELECT json_extract(detail,'$.reported.next_check') FROM goal_events "
                           "WHERE task=? AND kind='progress' AND revision=? AND seq<? ORDER BY seq DESC LIMIT 1",
                           (task, row["revision"], row["seq"])).fetchone()
        if not before or before[0] != row["upcoming"]:
            value["newer_plan"] = True
    if artifact_id:
        artifact = handoff._artifact(c, task)
        if not artifact or artifact["artifact_id"] != artifact_id:
            return None  # explicitly requested an earlier attempt
        value["artifact"] = ("unavailable" if not handoff._same_bytes(artifact) else
                             "matches" if artifact["sha256"] == row["digest"] else "different")
    return value


def action(usual, evidence):
    if not evidence:
        return usual
    if usual in ("submit", "retry", "review", "verify") and evidence.get("artifact") in ("different", "unavailable"):
        return "check"
    if usual in ("submit", "retry"):
        if evidence.get("newer_plan"):
            return "check"
        return {"fail": "repair", "pending": "check"}.get(evidence["result"], usual)
    return usual


def finding(e):
    subject, check, width = e["subject"], e["check"], e["width"]
    result, measured = e["result"], e["measured"]
    if e.get("artifact") == "different":
        return f"{subject} · {check} covers a different revision. The submitted draft needs a fresh check"
    if e.get("artifact") == "unavailable":
        return f"{subject} · the submitted draft could not be verified against this check"
    if e.get("change"):
        subject = e["change"].capitalize() + " · " + subject
    if measured is not None:
        excess = measured - width
        outcome = f"{excess} px over" if excess > 0 else "passed"
        return f"{subject} · widest caption {measured} px at {width} px ({outcome})"
    target = f"{check} at {width} px" if width else check
    status = {"pending": "pending", "pass": "passed", "fail": "failed"}[result]
    return f"{subject} · {target} {status}"


def suggestion(e):
    if e.get("newer_plan"):
        return "Verify the newer reported plan against the current draft."
    if e.get("artifact") in ("different", "unavailable"):
        return "Check the current draft before continuing."
    if e["result"] == "pending":
        return "Check the registered revision before submitting."
    if e["result"] == "fail":
        if e["measured"] is not None:
            return f"Fix the overflow and recheck the updated draft at {e['width']} px."
        return "Investigate the failure and rerun the check on the updated revision."
    return "Confirm the current revision matches the checked one before submitting."


def assignments(project, gid=None, task=None, *, limit=4):
    """Select only live offers already owned by this client, without accepting work."""
    c = project.store._conn
    if not goals.installed(c) or not c.execute("SELECT 1 FROM sqlite_master WHERE name='handoffs'").fetchone():
        return []
    rows = c.execute(
        "SELECT t.goal,t.task FROM goals g JOIN goal_tasks t ON t.goal=g.id JOIN handoffs h ON h.task_id=t.task "
        "WHERE g.scope=? AND g.status='active' AND t.revision=g.revision AND h.accepted_by=? "
        "AND (? IS NULL OR t.goal=?) AND (? IS NULL OR t.task=?) ORDER BY t.updated DESC,t.task",
        (project.scope, project.client, gid, gid, task, task))
    choices = []
    for row in rows:
        offer = next(handoff._tasks(project.store, project.scope, row["task"]), None)
        if not offer or offer["needs_recheck"] or handoff._done(offer):
            continue
        try:
            goals.guard(project.store, handoff.live_memory(project.store, project.scope, row["task"]), allow_wait=True)
        except ValueError:
            continue
        choices.append(dict(row, title=offer["task"]))
        if len(choices) == limit:
            break
    return choices
