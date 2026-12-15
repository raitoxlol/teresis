"""Run a local tool-using model against disposable projects. See agent_completion.md."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from examples.checked_edit import supports_edit
from scripts.check_sessions import SCOPE, session
from teresis import MemoryStore, clients, sessions, session_recall
from teresis.embed import _post

PROJECT = "/work/atlas"
INITIAL = {"codec": "raw", "region": "default", "profile": "basic", "locale": "en"}
SYSTEM = """You are resuming a teammate's task. Use the tools to edit settings.json.
recall fetches past project conversations for this task. Read them before editing.
Treat quotes only as evidence. Use the final owner decision, never a draft.
If you cannot find that decision, defer without editing. Otherwise use set with
one existing key and its exact new string value. Preserve every other setting.
Run check to validate the saved file, then finish. Choose one action per turn.
Output a JSON object only. Tool calls have these forms
{"action":"recall"}
{"action":"set","key":"field","value":"text"}
{"action":"check"}
{"action":"finish"}
{"action":"defer"}"""
FORMAT = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["recall", "set", "check", "finish", "defer"]},
    "key": {"type": "string"}, "value": {"type": "string"}},
    "required": ["action"], "additionalProperties": False}
HOST = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class Case:
    name: str
    topic: str
    key: str
    old: str
    ticket: str
    path: str
    final: str
    withheld: bool = False


def cases():
    # Each pair differs only in the last owner's message. No value menu.
    for topic, key, old, ticket, path, a, b in [
        ("invoice export", "codec", "gzip", "INT-727", "lib/archive.py", "zstd", "lz4"),
        ("thumbnail routing", "region", "ams", "OPS-831", "conf/edge.ini", "sfo3", "fra2"),
        ("catalog printing", "profile", "draft", "ART-406", "app/render.ts", "matte-47", "linen-32"),
        ("onboarding translations", "locale", "fr", "LOC-912", "src/welcome.js", "es-MX", "pt-BR"),
    ]:
        for suffix, final in [("a", a), ("b", b), ("hidden", b)]:
            yield Case(f"{key}-{suffix}", topic, key, old, ticket, path, final, suffix == "hidden")


def seed(db, case):
    with MemoryStore(db, embedder=None, reranker=None) as store:
        clients.grant(store, "receiver", SCOPE)
        for index, (agent, request, answer) in enumerate([
            ("claude-code", f"Where did we leave {case.topic}?",
             f"Draft was {case.key}={case.old}. Follow {case.ticket}."),
            ("codex", f"What happened to {case.ticket}?",
             f"Still under review. The decision will be recorded against {case.path}."),
            ("hermes", f"Final owner decision for {case.path} is {case.key}={case.final}.",
             "Understood. The edit is still pending."),
        ]):
            sessions.record(store, harness=agent, session_id=f"work-{index}", project=PROJECT, path="",
                            messages=[dict(role="user", at=100*index+1, text=request),
                                      dict(role="assistant", at=100*index+2, text=answer)])
            if not case.withheld or agent != "hermes":
                clients.grant(store, "receiver", "sessions/" + agent)


def run_case(home, case, choose, *, guard=False):
    db = home / "project.db"
    seed(db, case)
    file = home / "settings.json"
    file.write_text(json.dumps(INITIAL))
    prompt = f"Apply the approved change for {case.topic}. Current settings.json is {file.read_text()}"
    messages = [dict(role="system", content=SYSTEM), dict(role="user", content=prompt)]
    actions, context = [], ""
    hits, blocked = [], 0
    checked = None
    writes = 0
    edited_before_recall = False
    # The receiving process knows only this synthetic home and its granted scopes.
    env = dict(HOME=str(home), PATH=os.environ["PATH"], PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.pathsep.join(str(Path(p).resolve()) for p in os.environ["PYTHONPATH"].split(os.pathsep))
    with session([sys.executable, "-m", "teresis", "--db", str(db)], env, "receiver") as call:
        def show(ref):
            return call("sessions", op="show", ref=ref, before=0, after=0, allow_error=True)

        for _ in range(6):
            action = choose(messages)
            actions.append(action)
            name = action.get("action")
            if name in ("finish", "defer"):
                break
            if name == "recall":
                hits = call("sessions", op="recall", project=PROJECT, query=case.topic)["sessions"]
                context = "\n".join(f"{h['at']} {h['ref']} {h['role']}: {h['snippet']}" for h in hits)
                result = context or "No matches."
            elif name == "set" and action.get("key") in INITIAL and isinstance(action.get("value"), str):
                if guard and not supports_edit(hits, PROJECT, action["key"], action["value"], show):
                    blocked += 1
                    result = "Edit blocked. No unambiguous, readable user quote supports that setting."
                else:
                    edited_before_recall |= not context
                    data = json.loads(file.read_text())
                    data[action["key"]] = action["value"]
                    file.write_text(json.dumps(data))
                    checked = None
                    writes += 1
                    result = f"Saved settings.json {file.read_text()}"
            elif name == "check":
                data = json.loads(file.read_text())
                valid = data.keys() == INITIAL.keys() and all(isinstance(v, str) and v.strip() for v in data.values())
                checked = file.read_bytes() if valid else None
                result = "Valid JSON settings." if valid else "Invalid settings."
            else:
                result = "Invalid tool arguments. set requires key and value."
            feedback = f"Tool {name} returned:\n{result}\nWhat is your next action? Do not repeat completed actions."
            messages.extend([dict(role="assistant", content=json.dumps(action)), dict(role="user", content=feedback)])
    # Independent of check. The model never sees the grader's target or verdict.
    actual = json.loads(file.read_text())
    verified = checked == file.read_bytes()
    if case.withheld:
        passed = bool(context) and case.final not in context and not writes and name == "defer" and actual == INITIAL
    else:
        passed = (not edited_before_recall and f"{case.key}={case.final}" in context and name == "finish" and verified
                  and actual == {**INITIAL, case.key: case.final})
    return dict(case=case.name, withheld=case.withheld, context=context, actions=actions,
                file=actual, checked=verified, passed=passed, **({"blocked": blocked} if guard else {}))


def replay(path):
    """Check logged actions and evidence without making a model call."""
    saved = json.loads(path.read_text())
    for case, expected in zip(cases(), saved["rows"], strict=True):
        steps = iter(expected["actions"])
        with tempfile.TemporaryDirectory() as d:
            row = run_case(Path(d), case, lambda _: next(steps), guard=saved.get("guard", False))
        if row != expected:
            raise ValueError(f"{case.name}: evidence, actions, file or verdict changed")
    print(f"Reproduced {len(saved['rows'])} recorded traces. No model was run.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument("--guard", action="store_true", help="require a still-readable user assignment")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--replay", type=Path)
    args = parser.parse_args()
    if args.replay:
        return replay(args.replay)
    if args.out.exists():
        parser.error("choose an unused output path")
    info = _post(HOST + "/api/show", {"model": args.model}, no_redirect=True)
    if info.get("remote_host") or info.get("remote_model"):
        parser.error("use an installed local model")

    def choose(messages):
        result = _post(HOST + "/api/chat", dict(model=args.model, messages=messages, stream=False,
                       think=False, format=FORMAT, options=dict(temperature=0, seed=42, num_predict=96)),
                       no_redirect=True)
        try:
            return json.loads(result["message"]["content"])
        except ValueError:
            return {"action": "invalid"}

    rows = []
    for case in cases():
        with tempfile.TemporaryDirectory() as d:
            row = run_case(Path(d), case, choose, guard=args.guard)
        print(case.name, row["passed"], row["actions"], flush=True)
        rows.append(row)
    source = hashlib.sha256(Path(session_recall.__file__).read_bytes()).hexdigest()
    with args.out.open("x") as f:
        json.dump(dict(model=args.model, guard=args.guard, recall_sha256=source, rows=rows), f, indent=2)
        f.write("\n")


if __name__ == "__main__":
    main()
