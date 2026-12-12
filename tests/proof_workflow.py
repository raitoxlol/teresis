"""Installed-wheel proof through real stdio MCP, CLI and the Hermes MemoryManager.

Pass the Hermes source directory and its dependency-equipped Python. The launcher
builds a wheel and installs it in a disposable virtual environment with uv.
"""
import hashlib
import json
import os
import select
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path



SCOPE = "project/workshop"
# This worker is a deterministic test fixture. Core only knows UTF-8 and SHA-256.
TASK = "Reconcile these batches as a compact JSON array of sums: [[8,8],[3,-3],[-9,2]]"
HERMES = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agent.memory_manager import MemoryManager
from plugins.memory import find_provider_dir, load_memory_provider
from hermes_constants import get_hermes_home
home = Path(sys.argv[2])
assert get_hermes_home().resolve() == home
assert find_provider_dir("teresis").resolve() == home / "plugins/teresis"
provider = load_memory_provider("teresis", register_skills=False)
mgr = MemoryManager()
mgr.add_provider(provider)
mgr.initialize_all("wheel-proof", hermes_home=str(home), platform="cli", agent_identity="worker")
assert mgr.has_tool("memory_handoff") and mgr.has_tool("memory_decision")
try:
    for line in sys.stdin:
        name, args = json.loads(line)
        print(mgr.handle_tool_call(name, args), flush=True)
finally:
    mgr.shutdown_all()
"""


@contextmanager
def transport(command, env, cwd, *, mcp):
    with subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as proc:
        def exchange(request):
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            if not select.select([proc.stdout], [], [], 30)[0]:
                raise TimeoutError("no reply from " + str(command[0]))
            return json.loads(proc.stdout.readline())

        serial = 0

        def rpc(method, params):
            nonlocal serial
            serial += 1
            reply = exchange(dict(jsonrpc="2.0", id=serial, method=method, params=params))
            assert reply["id"] == serial, reply
            return reply["result"]

        def call(name, **args):
            if not mcp:
                return exchange([name, args])
            result = rpc("tools/call", {"name": name, "arguments": args})
            return {"error": result["content"][0]["text"]} if result["isError"] else result["structuredContent"]

        try:
            if mcp:
                rpc("initialize", {"clientInfo": {"name": "untrusted-label", "version": "1"}})
                assert "memory_decision" in {t["name"] for t in rpc("tools/list", {})["tools"]}
            yield call
        finally:
            proc.stdin.close()
            try:
                code = proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
            assert code == 0, code


def exercise(root, hermes_root, hermes_python):
    import teresis

    cli = Path(sys.executable).with_name("teresis")
    assert Path(teresis.__file__).is_relative_to(Path(sys.prefix))
    db = root / "proof.db"
    env = {"HOME": str(root), "PATH": os.defpath, "TERESIS_DB": str(db),
           "HERMES_HOME": str(root / "hermes"), "PYTHONNOUSERSITE": "1"}
    home = Path(env["HERMES_HOME"])
    home.mkdir()

    def local(*args, success=True):
        proc = subprocess.run([cli, "--json", *args], cwd=root, env=env, capture_output=True,
                              text=True, timeout=30)
        assert (proc.returncode == 0) == success, (args, proc.stdout, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout and success else proc.stderr

    def decision(op, *args, client="observer", success=True):
        return local("decision", op, "--scope", SCOPE, "--client", client, *args, success=success)

    def mcp(name):
        return transport([cli, "serve", "--scope", SCOPE, "--client", name], env, root, mcp=True)

    for name in ("owner", "worker", "verifier", "observer"):
        local("clients", "grant", name, SCOPE, *(["--write"] if name != "observer" else []))
    subprocess.run([cli, "hermes", "install", "--home", home], env=env, cwd=root,
                   check=True, stdout=subprocess.DEVNULL, timeout=30)
    (home / "config.yaml").write_text(
        f"memory:\n  provider: teresis\nplugins:\n  teresis:\n    db_path: {db}\n"
        f"    scope: {SCOPE}\n    client: worker\n    capture_turns: false\n    auto_extract: false\n")

    def hermes():
        return transport([hermes_python, "-I", "-c", HERMES, hermes_root, home], env, root, mcp=False)

    with mcp("owner") as owner, mcp("observer") as reader, mcp("verifier") as checker:
        def remember(content, **args):
            return owner("memory_remember", scope=SCOPE, content=content, **args)["id"]

        goal = remember(TASK, key="batch-task")
        expected = hashlib.sha256(b"[16,0,-7]").hexdigest()
        def handoff(call, op, **args):
            return call("memory_handoff", operation=op, scope=SCOPE, **args)
        offer = handoff(owner, "offer", id=goal, expected_sha256=expected)
        assert offer["status"] == "planned" and offer["offered_by"] == "owner"
        assert "error" in handoff(reader, "accept", id=goal)

        with hermes() as worker:
            job = handoff(worker, "resume")
            assert job["id"] == goal
            result = json.dumps([sum(batch) for batch in json.loads(job["task"].split(": ", 1)[1])],
                                separators=(",", ":"))
            assert handoff(worker, "accept", id=goal)["accepted_by"] == "worker"
            wrong = handoff(worker, "submit", id=goal, content="[17,0,-7]")
            assert wrong["status"] == "artifact_verified"
            failed = handoff(checker, "verify", id=goal, artifact_id=wrong["artifact_id"])
            assert failed["status"] == "failed" and failed["checked_by"] == "verifier"
            right = handoff(worker, "submit", id=goal, content=result)
            assert right["status"] == "artifact_verified"
        with hermes() as cold:
            assert handoff(cold, "resume")["artifact_id"] == right["artifact_id"]
            retry = handoff(cold, "submit", id=goal, content=result)
            assert retry["artifact_id"] == right["artifact_id"]
            verified = handoff(checker, "verify", id=goal, artifact_id=right["artifact_id"])
            assert verified["status"] == "task_verified" and verified["checked_by"] == "verifier"
            local("clients", "revoke", "worker", "--all")
            assert "error" in handoff(cold, "resume")
            assert "error" in handoff(cold, "submit", id=goal, content=result)
            local("clients", "grant", "worker", SCOPE, "--write")
        with hermes() as cold:
            assert handoff(cold, "resume")["status"] == "task_verified"
        local("clients", "revoke", "verifier", "--all")
        assert "error" in handoff(checker, "verify", id=goal, artifact_id=right["artifact_id"])
        assert handoff(reader, "resume", id=goal) == verified
        assert handoff(reader, "resume", id=goal, artifact_id=wrong["artifact_id"]) == failed

        seats = remember("86", key="hall")
        annex = remember("85", key="annex")
        light = remember("stage lights installed", key="stage")
        large = remember("Book the plenary hall", kind="decision", key="plenary")
        small = remember("Reserve a small tutorial", kind="decision", key="tutorial")
        independent = remember("Keep a large session", kind="decision", key="session")
        fixture = remember("Use stage lighting", kind="decision", key="lighting")

        def threshold(source, minimum):
            return {"source_id": source, "rule": "at_least", "minimum": minimum}
        for item, groups in [(large, [[threshold(seats, 80)]]), (small, [[threshold(seats, 40)]]),
                             (independent, [[threshold(seats, 80)], [threshold(annex, 80)]]),
                             (fixture, [[{"source_id": light}]])]:
            decision("record", item, "--basis", json.dumps(groups), client="owner")
        assert "write grant" in decision("record", large, "--basis", "[]", success=False)
        owner("memory_decision", operation="record", scope=SCOPE, id=goal, basis=[[{"source_id": light}]])
        with hermes() as cold:
            assert cold("memory_decision", operation="inspect", id=goal)["supported"]
        corrected = owner("memory_update", id=seats, content="60")["id"]
        first = decision("recheck", "--changed-id", corrected)
        assert [(e["id"], e["previous_id"], e["replacement_id"]) for e in first["rechecks"]] == [
            (large, seats, corrected)]
        again = remember("58", key="hall")
        assert not decision("recheck", "--changed-id", again)["rechecks"]
        owner("memory_forget", id=annex)
        delta = reader("memory_decision", operation="recheck", scope=SCOPE, after=first["cursor"])
        assert [(e["id"], e["previous_id"], e["replacement_id"]) for e in delta["rechecks"]] == [
            (independent, annex, None)]
        owner("memory_forget", id=light)
        withdrawn = decision("recheck", "--changed-id", light)
        assert {e["id"] for e in withdrawn["rechecks"]} == {goal, fixture}
        assert handoff(reader, "resume", id=goal)["needs_recheck"]
        local("clients", "revoke", "observer", "--all")
        assert "error" in reader("memory_decision", operation="recheck", scope=SCOPE)
        assert decision("inspect", large, success=False)

    with sqlite3.connect(db) as con:
        assert con.execute("SELECT count(*) FROM handoffs WHERE accepted_by='worker'").fetchone() == (1,)
        assert con.execute("SELECT count(*) FROM handoff_artifacts").fetchone() == (2,)
        assert con.execute("SELECT count(*) FROM decision_impacts").fetchone() == (4,)
    con.close()
    print(json.dumps({"failed": failed["artifact_id"], "verified": verified["artifact_id"],
                      "acceptances": 1, "artifacts": 2, "duplicate_artifacts": 0,
                      "transitions": first["rechecks"] + delta["rechecks"] + withdrawn["rechecks"]}, indent=2))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if sys.argv[1:2] == ["--installed"]:
            exercise(root, *sys.argv[2:])
        else:
            if len(sys.argv) != 3:
                sys.exit("usage: python tests/proof_workflow.py HERMES_SOURCE HERMES_PYTHON")
            script = Path(__file__).resolve()
            subprocess.run(["uv", "build", "--wheel", "-o", root], cwd=script.parents[1], check=True)
            wheel, = root.glob("*.whl")
            python = root / "venv/bin/python"
            subprocess.run(["uv", "venv", "--offline", python.parents[1]], check=True)
            subprocess.run(["uv", "pip", "install", "--offline", "--python", python, wheel], check=True)
            print("Wheel SHA-256", hashlib.sha256(wheel.read_bytes()).hexdigest(), flush=True)
            subprocess.run([python, "-I", script, "--installed", *sys.argv[1:]], cwd=root, check=True)
