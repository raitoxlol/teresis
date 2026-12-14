"""Release coverage and artifact-bound outcomes for persistent goals."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
import uuid

from . import continuation, goals, handoff


def _key(item):
    if not isinstance(item, dict):
        raise ValueError("invalid check")
    return (goals.clean(item.get("subject"), "subject", 128),
            handoff._sha(item.get("digest"), "artifact digest"),
            goals.identifier(item.get("check"), "check name"),
            goals.number(item.get("width", 0), "width", high=100000))


def manifest(project, goal, data):
    """Freeze the denominator before testing a release."""
    goals.check_version(goal, data)
    c, gid = project.store._conn, goal["id"]
    release = goals.identifier(data.get("release"), "release")
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ValueError("declare between 1 and 1000 release checks")
    keys = [_key(item) for item in items]
    deadline = goals.stamp(data["observe_until"]) if "observe_until" in data else None
    if deadline is not None and deadline < project.store._read_time():
        raise ValueError("observation window must end after registration")
    complete = data.get("complete", True)
    exclusions = data.get("exclusions", {})
    if type(complete) is not bool or not isinstance(exclusions, dict) or len(exclusions) > 1000:
        raise ValueError("supply a coverage flag and excluded subjects with reasons")
    exclusions = {goals.clean(k, "excluded subject", 128): goals.clean(v, "exclusion reason")
                  for k, v in exclusions.items()}
    if exclusions.keys() & {s for s, _, _, _ in keys}:
        raise ValueError("an excluded subject is still in the manifest")
    population = sorted((s, k, w) for s, d, k, w in keys)
    fingerprint = hashlib.sha256(json.dumps([population, sorted(exclusions)]).encode()).hexdigest()
    if len({(s, k, w) for s, d, k, w in keys}) != len(keys):
        raise ValueError("duplicate check in release")
    if c.execute("SELECT 1 FROM goal_checks WHERE goal=? AND release=?", (gid, release)).fetchone():
        raise ValueError("release already registered")
    c.executemany("INSERT INTO goal_checks(goal,revision,release,subject,digest,check_id,width)"
                  " VALUES(?,?,?,?,?,?,?)", [(gid, goal["revision"], release, *row) for row in keys])
    continuation.bind(project, goal, release, items, keys)
    for item, key in zip(items, keys):
        if "learn" in item:
            from .learning.procedures import bind
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='goal_check_rules'").fetchone():
                from .schema import _execute_schema
                _execute_schema(c, goals.SCHEMA)
            bind(project, goal, release, key, item["learn"])
    c.execute("UPDATE goals SET release=?,updated=? WHERE id=?", (release, project.store._read_time(), gid))
    goals.event(project, goal, "manifest", dict(release=release, checks=len(keys), complete=complete,
                exclusions=exclusions, observe_until=deadline, population=fingerprint))
    return {"release": release, "checks": len(keys)}


def receipt(project, goal, data, *, capture=True):
    """Receipt identity is independent of the surface that forwarded the event."""
    c, gid = project.store._conn, goal["id"]
    origin = goals.identifier(data.get("origin"), "origin")
    prior, identity = goals.replay(project, goal, data, "runner/" + origin)
    if prior:
        return prior
    release = goals.identifier(data.get("release"), "release")
    subject, digest, check, width = _key(data)
    observed = goals.stamp(data.get("observed_at"))
    now = project.store._read_time()
    result = data.get("result")
    if result not in ("pass", "fail") or observed > now:
        raise ValueError("expected an observed pass or fail")
    key = gid, release, subject, digest, check, width
    where = "goal=? AND release=? AND subject=? AND digest=? AND check_id=? AND width=?"
    row = c.execute("SELECT * FROM goal_checks WHERE " + where, key).fetchone()
    if not row:
        raise ValueError("receipt does not match a registered release check")
    current = (row["result"] != "withdrawn" and release == goal["release"] and goal["status"] == "active"
               and row["revision"] == goal["revision"]
               and (row["observed"] is None or observed > row["observed"]))
    from .learning.worker import settings
    capture = capture and settings(project)["capture"]
    detail = dict(status="current" if current else "historical", release=release, subject=subject,
                  capture=bool(capture and goal["learning"] and data.get("capture", True) is True),
                  digest=digest, check=check, width=width, observed_at=observed, result=result)
    if "measured" in data:
        measured = goals.number(data["measured"], "measured width", high=1000000)
        if check != "captions" or not width or (measured <= width) != (result == "pass"):
            raise ValueError("result contradicts the measured caption width")
        detail["measured"] = measured
    eid = goals.event(project, dict(goal, revision=row["revision"]), "receipt", detail, **identity)
    if current:
        _apply(project, goal, detail, eid, row)
    return detail


def reconcile(project, goal):
    """Bring late, valid evidence forward after a pause, preserving the original receipt."""
    c = project.store._conn
    for row in c.execute("SELECT * FROM goal_checks WHERE goal=? AND revision=? AND release=? AND result!='withdrawn'",
                         (goal["id"], goal["revision"], goal["release"])).fetchall():
        recent = c.execute(
            "SELECT id,detail FROM goal_events WHERE goal=? AND revision=? AND kind='receipt' "
            "AND json_extract(detail,'$.release')=? AND json_extract(detail,'$.subject')=? "
            "AND json_extract(detail,'$.check')=? AND json_extract(detail,'$.width')=? "
            "ORDER BY json_extract(detail,'$.observed_at') DESC,seq DESC LIMIT 1",
            (goal["id"], goal["revision"], goal["release"], row["subject"], row["check_id"], row["width"])).fetchone()
        if recent:
            payload = json.loads(recent["detail"])
            if row["observed"] is None or row["observed"] < payload["observed_at"]:
                _apply(project, goal, payload, recent["id"], row)


def _apply(project, goal, detail, eid, row):
    c, gid, now = project.store._conn, goal["id"], project.store._read_time()
    release, observed, result = detail["release"], detail["observed_at"], detail["result"]
    subject, digest, check, width = _key(detail)
    key = gid, release, subject, digest, check, width
    where = "goal=? AND release=? AND subject=? AND digest=? AND check_id=? AND width=?"
    if result == "fail" and c.execute("SELECT 1 FROM sqlite_master WHERE name='learn_versions'").fetchone():
        c.execute("UPDATE learn_versions SET status='superseded' WHERE goal=? AND revision=? AND kind='attempt' "
                  "AND facet=? AND json_extract(payload,'$.subject')=? AND json_extract(payload,'$.width')=? "
                  "AND json_extract(payload,'$.verified')<=? AND status IN ('active','tested')",
                  (gid, goal["revision"], check, subject, width, observed))
    c.execute("UPDATE goal_checks SET result=?,observed=?,receipt=? WHERE " + where,
              (result, observed, eid, *key))
    c.execute("UPDATE goals SET updated=? WHERE id=?", (now, gid))
    criterion = continuation.criterion(check, width)
    fields = (gid, goal["revision"], release, subject, digest, criterion)
    if result == "fail" and row["result"] != "fail":
        c.execute("INSERT INTO goal_followups(id,goal,revision,release,subject,digest,criterion,created)"
                  " VALUES(?,?,?,?,?,?,?,?)", (uuid.uuid4().hex, *fields, now))
    elif result == "pass":
        c.execute("UPDATE goal_followups SET resolved=? WHERE goal=? AND revision=? AND release=?"
                  " AND subject=? AND digest=? AND criterion=? AND resolved IS NULL", (now, *fields))
        if goal["learning"] and detail.get("capture") and "measured" in detail:
            from .learning.procedures import observe
            observe(project, goal, detail, eid)


def summary(project, goal, limit):
    c = project.store._conn
    coverage = None
    if goal["release"]:
        coverage = {"pass": 0, "fail": 0, "pending": 0}
        coverage.update(dict(c.execute("SELECT result,count(*) FROM goal_checks WHERE goal=? AND release=?"
                                      " GROUP BY result", (goal["id"], goal["release"]))))
    pending = []
    if goal["status"] == "active":
        pending = [dict(row) for row in c.execute(
            "SELECT id,subject,criterion,created,task,release,goal FROM goal_followups WHERE goal=? AND revision=? "
            "AND resolved IS NULL AND (release IS NULL OR release=?) ORDER BY created DESC,id LIMIT ?",
            (goal["id"], goal["revision"], goal["release"], limit))]
        for issue in pending:
            issue["task"] = issue["task"] or continuation.assigned(project, goal, issue)
            del issue["release"], issue["goal"]
    return {"coverage": coverage, "followups": pending}


def metrics(project, goal, data):
    """Reconstruct what an owner could have known, including late arrivals and missing results."""
    now = project.store._read_time()
    cutoff = goals.stamp(data.get("as_of", now))
    revision = goals.number(data.get("revision", goal["revision"]), "revision", 1, goal["revision"])
    if cutoff > now:
        raise ValueError("a future verdict cannot be observed")
    c = project.store._conn
    manifests, observations, withdrawn = {}, {}, set()
    for row in c.execute("SELECT kind,detail FROM goal_events WHERE goal=? AND revision=? AND received<=? "
                         "AND kind IN ('manifest','receipt','steer','withdraw') ORDER BY seq", (goal["id"], revision, cutoff)):
        detail = json.loads(row["detail"])
        release = detail.get("release")
        if row["kind"] == "manifest":
            manifests[release] = detail
        elif row["kind"] in ("steer", "withdraw"):
            withdrawn.update((release, s) for s in detail.get("withdrawn", []))
            withdrawn.update((release, *key) for key in detail.get("checks", []))
        elif detail["observed_at"] <= cutoff:
            key = release, detail["subject"], detail["check"], detail["width"]
            if key not in observations or observations[key]["observed_at"] < detail["observed_at"]:
                observations[key] = detail
    reports = []
    previous = None
    for release, manifest_data in manifests.items():
        deadline = manifest_data.get("observe_until")
        open_window = deadline is not None and cutoff < deadline
        missing = "pending" if open_window or deadline is None else "missed"
        counts = Counter()
        for subject, check, width in c.execute("SELECT subject,check_id,width FROM goal_checks "
                                               "WHERE goal=? AND release=?", (goal["id"], release)):
            receipt = observations.get((release, subject, check, width))
            result = receipt["result"] if receipt else missing
            removed = (release, subject) in withdrawn or (release, subject, check, width) in withdrawn
            counts["withdrawn" if removed else result] += 1
        population = manifest_data.get("population")
        changed = previous is not None and previous != population
        previous = population
        if not manifest_data.get("complete") or counts["withdrawn"] or sum(counts.values()) != manifest_data["checks"]:
            verdict = "unknown"
        elif open_window:
            verdict = "provisional"
        else:
            verdict = next((s for s in ("fail", "missed", "pending") if counts[s]), "pass")
        reports.append(dict(release=release, counts=dict(counts), total=manifest_data["checks"], verdict=verdict,
                            observe_until=deadline, exclusions=manifest_data.get("exclusions", {}),
                            coverage_changed=changed or bool(counts["withdrawn"])))
    return dict(as_of=cutoff, revision=revision, releases=reports,
                passed=sum(r["verdict"] == "pass" for r in reports), total=len(reports))
