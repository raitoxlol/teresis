"""Derive a repeatable check from measured outcomes. Never infer a repair from correlation."""
from __future__ import annotations

import hashlib
import json

from .. import goals, lessons
from . import evidence


def bind(project, goal, release, key, definition):
    subject, _, check, width = key
    if not goal["learning"] or check != "captions" or not width or not isinstance(definition, dict):
        raise ValueError("learning requires an enabled goal and a registered captions viewport")
    if definition.keys() - {"source", "family", "when", "exception"}:
        raise ValueError("unknown check learning field")
    source = evidence._source(project, goals.identifier(definition.get("source")))
    family = goals.clean(definition.get("family"), "family", 80).casefold()
    when = goals.clean(definition.get("when"), "when")
    exception = goals.clean(definition["exception"], "exception") if definition.get("exception") else None
    project.store._conn.execute(
        "INSERT INTO goal_check_rules VALUES(?,?,?,?,?,?,?,?,?,?)",
        (goal["id"], release, subject, check, width, source.id, source.revision, family, when, exception))


def observe(project, goal, detail, eid):
    """Only a bound, measured, changed artifact can teach an offline procedure."""
    c = project.store._conn
    if (not goal["learning"] or detail["check"] != "captions" or "measured" not in detail
            or detail["status"] != "current"):
        return
    key = goal["id"], detail["release"], detail["subject"], detail["check"], detail["width"]
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='goal_check_rules'").fetchone():
        return
    rule = c.execute("SELECT * FROM goal_check_rules WHERE goal=? AND release=? AND subject=? "
                     "AND check_id=? AND width=?", key).fetchone()
    if not rule:
        return
    try:
        source = evidence._source(project, rule["source"])
    except ValueError:
        return
    if source.revision != rule["source_revision"]:
        return
    earlier = c.execute(
        "SELECT e.id,e.detail FROM goal_events e JOIN goal_check_rules r ON r.goal=e.goal "
        "AND r.release=json_extract(e.detail,'$.release') AND r.subject=json_extract(e.detail,'$.subject') "
        "AND r.check_id=json_extract(e.detail,'$.check') AND r.width=json_extract(e.detail,'$.width') "
        "WHERE e.goal=? AND e.revision=? AND e.kind='receipt' AND json_extract(e.detail,'$.status')='current' "
        "AND r.subject=? AND r.check_id=? AND r.width=? AND r.family=? AND r.source=? AND r.source_revision=? "
        "AND r.condition=? AND r.exception IS ? AND json_extract(e.detail,'$.observed_at')<? "
        "ORDER BY json_extract(e.detail,'$.observed_at') DESC,e.seq DESC LIMIT 1",
        (goal["id"], goal["revision"], *key[2:], rule["family"], source.id, source.revision,
         rule["condition"], rule["exception"], detail["observed_at"])).fetchone()
    if not earlier:
        return
    prior = json.loads(earlier["detail"])
    if (not prior.get("capture") or "measured" not in prior or prior["result"] != "fail"
            or prior["digest"] == detail["digest"]):
        return
    root = hashlib.sha256(json.dumps(key[2:]).encode()).hexdigest()
    evidence.capture(project, goal, "attempt", dict(
        task=root, source=source.id, event_id="preview-" + eid, family=rule["family"],
        when=rule["condition"], exception=rule["exception"], failed=earlier["id"], passed=eid,
        how=[f"Measure each caption in the {detail['width']}px preview.",
             "Compare the widest caption with the available width before release."]))


def replay(body):
    rule = body["lesson"]
    tests = [(rule["when"], False, "apply"), ("", False, "not_applicable"),
             (rule["when"], True, "not_applicable")]
    if "exception" in rule:
        tests.append((rule["when"], None, "not_applicable"))
    if any(lessons.decision(rule, text, exception)["status"] != expected for text, exception, expected in tests):
        return False
    widths = body.get("measurements")
    if widths and not (widths[0] > body["width"] >= widths[1]):
        return False
    body["replay"] = dict(applicability=len(tests), widths=widths or [])
    return True
