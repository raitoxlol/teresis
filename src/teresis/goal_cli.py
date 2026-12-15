"""Owner commands and short cross-host reports for persistent goals."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import continuation, goal_runner, learning
from .rendering import prompt_text


def parser(p):
    p.add_argument("operation", choices=sorted({
        "create", "show", "list", "edit", "pause", "activate", "close", "delete", "link",
        "progress", "release", "transfer", "steer", "manifest", "receipt", "history", "queue", "schedule", "metrics",
        "tick", "watch", "reconcile", *learning.OPERATIONS}))
    p.add_argument("id", nargs="?", help="goal ID")
    p.add_argument("--input", help="read operation fields from a JSON file or - for stdin")
    p.add_argument("--inbox", help="local JSON check batch for tick or watch")
    p.add_argument("--learning", action=argparse.BooleanOptionalAction, default=None,
                   help="enable local evidence capture and approved guidance for this goal")
    for name in ("outcome", "metric", "timezone", "task", "brief", "event-id", "done", "failed", "waiting", "next-check",
                 "to", "source", "family", "facet", "selected", "alternative", "example", "exception", "reason",
                 "proposal", "followup", "sample", "policy", "cursor", "job", "observed", "question", "vote"):
        p.add_argument("--" + name)
    for name in ("version", "revision", "as-of", "interval", "daily-cap", "due", "max-cost", "cost", "limit", "budget"):
        p.add_argument("--" + name, type=int)
    p.add_argument("--exception-present", action=argparse.BooleanOptionalAction, default=None)
    for name in ("capture", "compute", "delivery"):
        p.add_argument("--" + name, action=argparse.BooleanOptionalAction, default=None)


def evidence_lines(task):
    check = task["evidence"]
    finding = prompt_text(task["finding"])
    if task.get("suggestion"):
        finding += ". " + task["suggestion"]
    yield finding
    source = f"{check['release']} · SHA-256 {check['digest'][:12]}"
    if check["receipt"]:
        source += f" · receipt [{check['receipt']}]"
    if check.get("previous_receipt"):
        source += f" · previously [{check['previous_receipt']}]"
    yield source


def focus_task(report):
    step = report.get("next") or {}
    if step.get("kind") == "handoff":
        return next((t for g in report.get("goals", ()) for t in g["tasks"]
                     if t["id"] == step["id"] and t.get("evidence")), None)


def lines(goal, *, shown=None):
    title = prompt_text(goal["outcome"])
    yield f"Goal [{goal['id']}] · {title} · {goal.get('display_status', goal['status'])} · v{goal['version']}"
    yield f"  Measure · {prompt_text(goal['metric'])}"
    if coverage := goal.get("coverage"):
        yield f"  {goal['release']} · {coverage['pass']} passed · {coverage['fail']} failed · {coverage['pending']} pending"
        if coverage.get("withdrawn"):
            yield f"  Coverage changed · {coverage['withdrawn']} withdrawn"
    covered = {(t["id"], e["subject"], continuation.criterion(e["check"], e["width"]))
               for t in goal.get("tasks", ()) if (e := t.get("evidence")) and e["result"] == "fail"}
    for pending in goal.get("followups", ()):
        if (pending["task"], pending["subject"], pending["criterion"]) in covered:
            continue
        yield f"  Review [{pending['id']}] · {pending['subject']} · {pending['criterion']}"
    for task in goal.get("tasks", ()):
        if task["needs_recheck"]:
            yield f"  [{task['id']}] needs review"
            continue
        yield (f"  [{task['id']}] {task.get('title', task['status'])} · "
               f"{task['owner'] or 'unassigned'} · v{task['version']}")
        if task.get("evidence") and task is not shown:
            yield from ("    " + line for line in evidence_lines(task))
        progress = task.get("reported", {})
        for field, label in (("done", "Reported"), ("failed", "Tried"), ("waiting", "Waiting for"),
                             ("next_check", "Next check")):
            if field in progress and not (field == "next_check" and "waiting" in progress):
                yield f"    {label} · {prompt_text(progress[field])}"


def run(project, args):
    op = args.operation
    if op in ("tick", "watch"):
        if args.id or args.input:
            raise ValueError("the runner operates on one whole scope, use --inbox for a batch")
        if op == "watch":
            try:
                goal_runner.watch(project, source=args.inbox)
            except KeyboardInterrupt:
                pass
            return 0
        result = goal_runner.tick(project, source=args.inbox)
    else:
        if args.inbox:
            raise ValueError("--inbox applies only to tick and watch")
        data = {}
        if args.input:
            raw = sys.stdin.read(4_000_001) if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
            if len(raw) > 4_000_000:
                raise ValueError("input too large")
            data = json.loads(raw)
            if not isinstance(data, dict) or "operation" in data:
                raise ValueError("expected an object of operation fields")
        exclude = {"db", "json", "cmd", "acting_client", "scope", "project_client", "operation", "input", "inbox"}
        for key, value in vars(args).items():
            if key not in exclude and value is not None:
                if key in data:
                    raise ValueError(f"duplicate {key}")
                data[key] = value
        result = project.goal(op, **data)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif op in ("create", "show", "edit", "pause", "activate", "close"):
        print("\n".join(lines(result)))
    elif op == "list":
        print("\n".join(line for row in result["goals"] for line in lines(row)) or "No ongoing goals.")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(op == "tick" and bool(result.get("failed")))
