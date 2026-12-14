"""Offline paired confirmation. A policy can only change presentation of eligible records."""
from __future__ import annotations

import hashlib
import json
import random
import re
import uuid

from .. import goals
from ..schema import _execute_schema
from . import evidence


TEMPLATE = 1
_SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_policies (
 id TEXT PRIMARY KEY, goal TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
 revision INTEGER NOT NULL, family TEXT NOT NULL, model TEXT NOT NULL, host TEXT NOT NULL,
 budget INTEGER NOT NULL, variant TEXT NOT NULL, result TEXT NOT NULL,
 status TEXT NOT NULL, created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS learn_serving ON learn_policies(goal,revision,family,model,host,budget,status);
CREATE TABLE IF NOT EXISTS learn_policy_inputs (
 policy TEXT REFERENCES learn_policies(id) ON DELETE CASCADE,
 proposal TEXT REFERENCES learn_versions(id) ON DELETE CASCADE,
 PRIMARY KEY(policy,proposal)
);
CREATE TRIGGER IF NOT EXISTS learn_policy_drop BEFORE DELETE ON learn_versions BEGIN
 DELETE FROM learn_policies WHERE id IN (SELECT policy FROM learn_policy_inputs WHERE proposal=OLD.id);
END;
CREATE TABLE IF NOT EXISTS learn_retired_cases (
 goal TEXT REFERENCES goals(id) ON DELETE CASCADE, case_hash TEXT NOT NULL, PRIMARY KEY(goal,case_hash)
);
CREATE TABLE IF NOT EXISTS learn_cases (
 goal TEXT REFERENCES goals(id) ON DELETE CASCADE, case_hash TEXT NOT NULL,
 policy TEXT REFERENCES learn_policies(id) ON DELETE CASCADE, score INTEGER NOT NULL,
 PRIMARY KEY(goal,case_hash)
);
"""


def installed(c):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='learn_policies'").fetchone()


def _inputs(c, pid):
    return [r[0] for r in c.execute("SELECT proposal FROM learn_policy_inputs WHERE policy=? ORDER BY proposal", (pid,))]


def _active(c, goal, family):
    return [r[0] for r in c.execute("SELECT id FROM learn_versions WHERE goal=? AND revision=? AND family=?"
                                   " AND status='active' ORDER BY id", (goal["id"], goal["revision"], family))]


def configuration(goal, data):
    family = goals.clean(data.get("family"), "family", 80).casefold()
    model = goals.identifier(data.get("model"), "model revision")
    if "@" not in model or model.rsplit("@", 1)[-1].lower() in ("", "latest", "current", "stable", "auto"):
        raise ValueError("supply a pinned model@revision")
    host = goals.identifier(data.get("host"), "host version")
    if not re.search(r"[0-9]", host):
        raise ValueError("supply a versioned host capability identifier")
    budget = goals.number(data.get("budget"), "budget", 1, 4000)
    return goal["id"], goal["revision"], family, model, host, budget


def score(data):
    """One independent pair per root. Include timeouts as losses in the supplied verdicts."""
    cases = data.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 5000:
        raise ValueError("supply 1–5000 paired trials")
    scores, violations = {}, 0
    for case in cases:
        if not isinstance(case, dict) or any(type(case.get(k)) is not bool for k in ("baseline", "candidate")):
            raise ValueError("trials require two boolean first-action verdicts")
        root = goals.identifier(case.get("task"), "independent task ID")
        if root in scores:
            raise ValueError("retries are not independent tasks")
        violations += goals.number(case.get("violations"), "violations")
        scores[root] = int(case["candidate"]) - int(case["baseline"])
    n = len(scores)
    wins = list(scores.values()).count(1)
    losses = list(scores.values()).count(-1)
    rng = random.Random(917)
    # Sample the empirical paired differences using their three counts.
    draws = sorted(sum(rng.choices((-1, 0, 1), weights=(losses, n-wins-losses, wins), k=n))/n
                   for _ in range(2000))
    report = dict(tasks=n, wins=wins, losses=losses, gain=(wins-losses)/n,
                  lower=draws[49], upper=draws[1950], violations=violations)
    report["qualified"] = n >= 30 and not violations and report["lower"] > 0
    return scores, report


def _case(config, root):
    return hashlib.sha256(json.dumps([config, root]).encode()).hexdigest()


def freeze(project, goal, data):
    """Reserve the confirmation set before verdicts can be submitted."""
    from . import context
    c = project.store._conn
    config = configuration(goal, data)
    variant = data.get("variant")
    if variant not in ("compact", "example", "contrast"):
        raise ValueError("unknown presentation")
    development, tasks = data.get("development"), data.get("tasks")
    for roots in (development, tasks):
        if not isinstance(roots, list) or not 1 <= len(roots) <= 5000:
            raise ValueError("supply independent development and confirmation task IDs")
        if len(set(goals.identifier(root, "task") for root in roots)) != len(roots):
            raise ValueError("duplicate task in trial")
    if set(development) & set(tasks):
        raise ValueError("development tasks are ineligible for confirmation")
    approved = _active(c, goal, config[2])
    if not approved or data.get("proposals") != approved:
        raise ValueError("compare against the exact current approved versions in ID order")
    examples = {}
    for name in ("standard", variant):
        shown = context(project, goal, family=config[2], budget=config[-1], _preview=name)
        if sorted(r["proposal"] for r in shown["references"]) != approved:
            raise ValueError("both formats must fit every approved record at this budget")
        examples[name] = shown["text"]
    if examples["standard"] == examples[variant]:
        raise ValueError("candidate is identical to the standard format")
    _execute_schema(c, _SCHEMA)
    pid = uuid.uuid4().hex
    report = dict(template=TEMPLATE, tasks=len(tasks), development=len(development), qualified=False,
                  render_hash=hashlib.sha256(json.dumps(examples).encode()).hexdigest())
    c.execute("INSERT INTO learn_policies VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              (pid, *config, variant, json.dumps(report), "frozen", project.store._read_time()))
    c.executemany("INSERT INTO learn_policy_inputs VALUES(?,?)", [(pid, v) for v in approved])
    for root in development:
        c.execute("INSERT OR IGNORE INTO learn_retired_cases VALUES(?,?)", (goal["id"], _case(config, root)))
    for root in tasks:
        if c.execute("SELECT 1 FROM learn_samples WHERE goal=? AND task=?", (goal["id"], root)).fetchone():
            raise ValueError("training evidence cannot be a confirmation task")
        key = _case(config, root)
        if not c.execute("INSERT OR IGNORE INTO learn_retired_cases VALUES(?,?)", (goal["id"], key)).rowcount:
            raise ValueError("holdout task was already used")
        c.execute("INSERT INTO learn_cases VALUES(?,?,?,0)", (goal["id"], key, pid))
    return dict(report, id=pid, variants=examples)


def compare(project, goal, data, scored):
    if data.keys() - {"id", "policy", "cases"}:
        raise ValueError("trial configuration was frozen before scoring")
    c = project.store._conn
    pid = goals.identifier(data.get("policy"), "policy")
    row = installed(c) and c.execute("SELECT * FROM learn_policies WHERE id=? AND goal=? AND revision=? "
                                    "AND status='frozen'", (pid, goal["id"], goal["revision"])).fetchone()
    if not row:
        raise ValueError("no pending frozen comparison")
    config = configuration(goal, dict(row))
    inputs = _inputs(c, pid)
    report = json.loads(row["result"])
    if (report["template"] != TEMPLATE or inputs != _active(c, goal, row["family"])
            or not all(evidence.sources(project, p) for p in inputs)):
        raise ValueError("the frozen evidence changed")
    scores, result = scored
    if len(scores) != report["tasks"]:
        raise ValueError("include all frozen tasks, including failures")
    for root, value in scores.items():
        if c.execute("SELECT 1 FROM learn_samples WHERE goal=? AND task=?", (goal["id"], root)).fetchone():
            raise ValueError("training evidence cannot be a confirmation task")
        if not c.execute("UPDATE learn_cases SET score=? WHERE policy=? AND case_hash=?",
                         (value, pid, _case(config, root))).rowcount:
            raise ValueError("submitted tasks differ from the frozen batch")
    report.update(result)
    c.execute("UPDATE learn_policies SET status='tested',result=? WHERE id=?", (json.dumps(report), pid))
    return dict(report, id=pid)


_MATCH = "goal=? AND revision=? AND family=? AND model=? AND host=? AND budget=?"


def change(project, goal, op, data):
    c = project.store._conn
    row = installed(c) and c.execute("SELECT * FROM learn_policies WHERE id=? AND goal=? AND revision=?",
                                    (goals.identifier(data.get("policy")), goal["id"], goal["revision"])).fetchone()
    if not row:
        raise ValueError("no current policy")
    if op == "publish":
        inputs = _inputs(c, row["id"])
        if (json.loads(row["result"]).get("template") != TEMPLATE or row["status"] != "tested" or not json.loads(row["result"])["qualified"]
                or inputs != _active(c, goal, row["family"]) or not all(evidence.sources(project, p) for p in inputs)):
            raise ValueError("this policy has not qualified for current evidence")
        c.execute("UPDATE learn_policies SET status='retired' WHERE status='active' AND " + _MATCH,
                  configuration(goal, dict(row)))
    status = "active" if op == "publish" else "retired"
    c.execute("UPDATE learn_policies SET status=? WHERE id=?", (status, row["id"]))
    return {"id": row["id"], "status": status}


def select(c, goal, family, model, host, budget, versions):
    if not model or not host or not versions or not installed(c):
        return None
    row = c.execute("SELECT id,variant,result FROM learn_policies WHERE status='active' AND " + _MATCH,
                    (goal["id"], goal["revision"], family, model, host, budget)).fetchone()
    if row and json.loads(row["result"]).get("template") == TEMPLATE and sorted(versions) == _inputs(c, row["id"]):
        return {"id": row["id"], "variant": row["variant"]}
    return None
