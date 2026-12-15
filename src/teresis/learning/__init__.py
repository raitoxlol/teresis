"""Review, replay and serve scoped learning without a model on the live path."""
from __future__ import annotations

import json

from .. import goals, lessons, rendering
from ..text import estimate_tokens
from . import evidence, policy, worker


OPERATIONS = {"choice", "attempt", "review", "learn", "approve", "reject", "revoke", "exclude",
              "freeze", "compare", "publish", "revert", "evaluate", "context", "preview", "dismiss", "settings"}
CLIENT_READS = {"evaluate", "context"}


def _goal(project, gid):
    goal = goals.load(project, gid)
    if not goal["learning"] or goal["status"] != "active":
        raise ValueError("learning is disabled for this goal")
    return goal


def process(project, goal):
    if project.client:
        raise PermissionError("only the owner can process proposals")
    with project._access(write=True):
        original = _goal(project, goal["id"])
        if not evidence.installed(project.store._conn):
            return {"created": []}
        lease = worker.claim(project, original)
    if not lease:
        return {"created": []}
    try:
        with project._access():
            generation, drafts = evidence.draft(project, original)
        with project._access(write=True):
            current = _goal(project, goal["id"])
            if (current["version"] != original["version"] or generation != lease[0]
                    or not worker.settings(project)["compute"]):
                worker.finish(project, original, lease, "stale")
                return {"created": [], "stale": True}
            if not worker.finish(project, current, lease, "done"):
                return {"created": [], "stale": True}
            return {"created": evidence.publish_drafts(project, current, generation, drafts)}
    except Exception:
        with project._access(write=True):
            worker.finish(project, original, lease, "retry")
        raise


def pending(project):
    if project.client:
        raise PermissionError("local owner required")
    with project._access():
        c = project.store._conn
        if not evidence.installed(c) or not worker.settings(project)["compute"]:
            return []
        return [dict(row) for row in c.execute(
            "SELECT g.* FROM learn_dirty d JOIN goals g ON d.goal=g.id "
            "WHERE g.scope=? AND g.status='active' AND g.learning=1 ORDER BY g.updated LIMIT 16",
            (project.scope,))]


def _review(project, goal):
    c = project.store._conn
    report = {"proposals": [], "samples": [], "policies": [], "questions": [],
              "worker": worker.work(project, goal), "settings": worker.settings(project)}
    if not evidence.installed(c):
        return report
    key = (goal["id"], goal["revision"])
    for row in c.execute("SELECT * FROM learn_versions WHERE goal=? AND revision=? ORDER BY rowid DESC LIMIT 50", key):
        sources = evidence.sources(project, row["id"])
        if sources:
            report["proposals"].append(dict(dict(row), payload=json.loads(row["payload"]), sources=sources))
    for row in c.execute("SELECT id,kind,family,facet,task,source,source_revision,payload,goal,revision FROM learn_samples "
                         "WHERE goal=? AND revision=? ORDER BY rowid DESC LIMIT 100", key):
        if evidence._live(project, row):
            report["samples"].append(dict(dict(row), payload=json.loads(row["payload"])))
    from .taste import questions
    report["questions"] = questions(project, goal, report["samples"])
    if policy.installed(c):
        report["policies"] = [dict(dict(r), result=json.loads(r["result"])) for r in c.execute(
            "SELECT * FROM learn_policies WHERE goal=? AND revision=? ORDER BY rowid DESC LIMIT 50", key)]
    return report


def _proposal(project, goal, pid):
    c = project.store._conn
    row = evidence.installed(c) and c.execute(
        "SELECT * FROM learn_versions WHERE id=? AND goal=? AND revision=?",
        (goals.identifier(pid, "proposal"), goal["id"], goal["revision"])).fetchone()
    if not row:
        raise ValueError("no current proposal")
    return row


def _change(project, goal, op, data):
    c = project.store._conn
    row = _proposal(project, goal, data.get("proposal"))
    status = {"approve": "active", "reject": "rejected", "revoke": "revoked"}[op]
    if row["status"] == status:
        return dict(id=row["id"], status=status)
    if row["status"] != ("active" if op == "revoke" else "tested"):
        raise ValueError("proposal is no longer available for that decision")
    if op == "approve":
        if not evidence.sources(project, row["id"]):
            raise ValueError("the source evidence changed")
        c.execute("UPDATE learn_versions SET status='superseded' WHERE goal=? AND revision=? AND kind=? "
                  "AND family=? AND facet=? AND status IN ('active','tested')",
                  (goal["id"], goal["revision"], row["kind"], row["family"], row["facet"]))
    c.execute("UPDATE learn_versions SET status=? WHERE id=?", (status, row["id"]))
    return dict(id=row["id"], status=status)


def _line(row, variant):
    body = json.loads(row["payload"])
    if row["kind"] == "attempt":
        rule = body["lesson"]
        text = f"Check {rule['check'][0]} when {rule['when']}."
        if rule.get("exception"):
            text += " Exception: " + rule["exception"]
        text += " Evaluate before applying."
    else:
        label = f"{row['family']} · {row['facet']}"
        text = f"{label}: {body['selected']}." if variant == "compact" else f"For {label}, owner chose {body['selected']}."
        if body.get("exception"):
            text += " Except: " + body["exception"]
        if variant == "contrast":
            text += " Alternative declined: " + body["alternative"]
        if variant in ("example", "contrast") and body.get("example"):
            text += " Example: " + body["example"]
    return f"- {rendering.prompt_text(text)} (approval {row['id']})"


def context(project, goal, *, family, model="", host="", budget=300, task=None, _preview=None):
    """The host supplies model and host identity independently of the query."""
    family = goals.clean(family, "family", 80).casefold()
    budget = goals.number(budget, "budget", 0, 4000)
    result = dict(text="", variant="standard", references=[], omitted=0, tokens=0)
    with project._access():
        c = project.store._conn
        current = goals.load(project, goal["id"])
        if current["status"] != "active" or not current["learning"] or not evidence.installed(c):
            return result
        if not worker.settings(project)["delivery"] and not _preview:
            return result
        if task is not None and not goals.supported_task(project, current, task, family):
            return result
        eligible = []
        for row in c.execute("SELECT * FROM learn_versions WHERE goal=? AND revision=? AND family=? "
                             "AND status='active' ORDER BY created DESC,id LIMIT 32",
                             (current["id"], current["revision"], family)):
            refs = evidence.sources(project, row["id"])
            if refs:
                eligible.append((row, refs))
        choice = policy.select(c, current, family, model, host, budget, [r["id"] for r, _ in eligible])
        if _preview and not project.client:
            result["variant"] = _preview
        elif choice:
            result.update(variant=choice["variant"], policy=choice["id"])
        parts = [rendering.INJECT_LEAD]
        for row, refs in eligible:
            line = _line(row, result["variant"])
            if estimate_tokens("\n".join([*parts, line])) > budget:
                result["omitted"] += 1
                continue
            parts.append(line)
            result["references"].append(dict(proposal=row["id"], sources=[
                {"id": s["id"], "revision": s["revision"]} for s in refs]))
        if len(parts) > 1:
            result["text"] = "\n".join(parts)
            result["tokens"] = estimate_tokens(result["text"])
        return result


def run(project, goal, operation, data):
    if project.client and operation not in CLIENT_READS:
        raise PermissionError("use local owner review for learning changes")
    if operation == "settings":
        with project._access(write=bool(data)):
            return worker.settings(project, data)
    if operation == "context":
        if data.keys() - {"id", "family", "budget", "task"}:
            raise ValueError("model identity belongs to the host")
        return context(project, goal, family=data.get("family"), budget=data.get("budget", 300), task=data.get("task"))
    if operation == "learn":
        return process(project, goal)
    if operation == "compare":
        with project._access():
            _goal(project, goal["id"])
        scores = policy.score(data)
    with project._access(write=operation not in ("review", "evaluate", "preview")):
        current = goals.load(project, goal["id"])
        if operation == "review":
            return _review(project, current)
        if operation == "exclude":
            c = project.store._conn
            n = evidence.installed(c) and c.execute("DELETE FROM learn_samples WHERE goal=? AND id=?",
                                                  (current["id"], goals.identifier(data.get("sample")))).rowcount
            return {"removed": int(n)}
        if operation not in ("revoke", "revert"):
            current = _goal(project, goal["id"])
        if operation == "dismiss":
            question = goals.identifier(data.get("question"))
            if not any(q["id"] == question for q in _review(project, current)["questions"]):
                raise ValueError("this comparison is no longer open")
            goals.event(project, current, "dismiss", {"question": question})
            return {"dismissed": question}
        if operation == "preview":
            variants = {name: context(project, current, family=data.get("family"), task=data.get("task"),
                                      budget=data.get("budget", 300), _preview=name)
                        for name in ("standard", "compact", "example", "contrast")}
            return dict(variants=variants, proposals=sorted(r["proposal"] for r in variants["standard"]["references"]))
        if operation in ("choice", "attempt"):
            if not worker.settings(project)["capture"] or data.get("capture", True) is not True:
                raise ValueError("learning capture is disabled")
            return evidence.capture(project, current, operation, data)
        if operation in ("approve", "reject", "revoke"):
            return _change(project, current, operation, data)
        if operation == "evaluate":
            if not worker.settings(project)["delivery"]:
                return {"status": "not_applicable"}
            row = _proposal(project, current, data.get("proposal"))
            if "task" in data and not goals.supported_task(project, current, data["task"], row["family"]):
                return {"status": "not_applicable"}
            if row["status"] != "active" or row["kind"] != "attempt" or not evidence.sources(project, row["id"]):
                return {"status": "not_applicable"}
            observed = goals.clean(data.get("observed"), "observed")
            exception = data.get("exception_present")
            if exception is not None and type(exception) is not bool:
                raise ValueError("exception_present must be boolean")
            return lessons.decision(json.loads(row["payload"])["lesson"], observed, exception)
        if operation == "freeze":
            return policy.freeze(project, current, data)
        if operation == "compare":
            return policy.compare(project, current, data, scores)
        if operation in ("publish", "revert"):
            return policy.change(project, current, operation, data)
        raise ValueError("unknown learning operation")
