"""Run two named MCP launchers and an unnamed HTTP client on a temporary database.

Run with the installed package’s Python or pass a path to teresis.pyz.
"""

import hashlib
import json
import os
import queue
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path

SCOPE = "project/atlas"
PROJECT_TOOLS = {"memory_resume", "memory_ask", "memory_check_citations"}
NAMED_TOOLS = {"memory_checkpoint", "memory_restore", "memory_decision", "memory_handoff"}


@contextmanager
def launch(cmd, env):
    """Wait for one line at a time, with a deadline even if a launcher fails to flush."""
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=env["HOME"],
                          text=True, encoding="utf-8") as proc:
        lines = queue.Queue()

        def read_lines():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        def read():
            line = lines.get(timeout=20)
            assert line, f"Unexpected end of output from {cmd}"
            return line

        thread = threading.Thread(target=read_lines, daemon=True)
        thread.start()
        try:
            yield proc, read
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            thread.join(timeout=2)
        assert proc.returncode == 0, (cmd, proc.returncode)


@contextmanager
def session(cmd, env, client):
    with launch([*cmd, "serve", "-s", SCOPE, "--client", client], env) as (proc, read):
        seq = 0

        def rpc(method, **params):
            nonlocal seq
            seq += 1
            msg = {"jsonrpc": "2.0", "id": seq, "method": method, "params": params}
            print(json.dumps(msg), file=proc.stdin, flush=True)
            reply = json.loads(read())
            assert reply["id"] == seq and "result" in reply, reply
            return reply["result"]

        def call(tool, *, denied=False, allow_error=False, **fields):
            result = rpc("tools/call", name="memory_" + tool, arguments=fields)
            if allow_error and result["isError"]:
                return {}
            assert result["isError"] == denied, (tool, result)
            if tool == "sessions" and fields.get("op") == "recall" and not denied:
                cursor = result["structuredContent"].get("next_cursor")
                if cursor:
                    assert result["content"][0]["text"].endswith(f"[next_cursor={cursor}]")
            return result["content"][0]["text"] if denied else result["structuredContent"]

        rpc("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "same-app", "version": "1"})
        print('{"jsonrpc":"2.0","method":"notifications/initialized"}', file=proc.stdin, flush=True)
        assert PROJECT_TOOLS | NAMED_TOOLS <= {t["name"] for t in rpc("tools/list")["tools"]}
        yield call


def check_http(cmd, env, references):
    token = secrets.token_hex(16)
    with launch([*cmd, "http", "-s", SCOPE, "--port", "0"], dict(env, TERESIS_HTTP_TOKEN=token)) as (proc, read):
        try:
            port = int(read().strip().rsplit(":", 1)[1])
            assert port > 0

            def request(path, body=None):
                conn = HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    conn.request("GET" if body is None else "POST", "/tools" + path,
                                 json.dumps(body) if body is not None else None,
                                 {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                    response = conn.getresponse()
                    assert response.status == 200 and response.getheader("Cache-Control") == "no-store"
                    return json.loads(response.read())
                finally:
                    conn.close()

            tools = {t["name"] for t in request("")["tools"]}
            assert PROJECT_TOOLS <= tools and tools.isdisjoint(NAMED_TOOLS)
            assert "handoffs" not in request("/memory_resume", {})
            assert request("/memory_ask", {"query": "North Pier"})["status"] == "found"
            assert request("/memory_check_citations", {"references": references})["counts"]["replaced"] == 1
            block = request("/memory_blocks", {"action": "get", "name": "printing"})["block"]
            assert block["content"] == "Use A5 paper.\nPrint on both sides."
            result = request("/memory_blocks", {"action": "append", "name": "printing", "content": "Use green ink.",
                                                "expected_revision": block["revision"]})["block"]
            assert result["max_chars"] == 80 and result["content"].endswith("\nUse green ink.")
        finally:
            proc.send_signal(signal.SIGINT)


def check_transcripts(home, cmd, env, owner, writer):
    """A receiving agent sees a change made in a different tool, with no saved fact."""
    claude = home / ".claude/projects/atlas/source.jsonl"
    codex = home / ".codex/sessions/rollout-2026-01-02-later.jsonl"
    for path in (claude, codex):
        path.parent.mkdir(parents=True, exist_ok=True)
    first, second = [], [{"type": "session_meta", "payload": {"id": "later", "cwd": "/work/atlas"}}]
    for i, (role, original, change) in enumerate((
            ("user", "Which database should handle invoices?", "OPS-842 changed again."),
            ("assistant", "Postgres. See OPS-842.", "Use SQLite for offline support."))):
        first.append({"type": role, "sessionId": "source", "cwd": "/work/atlas",
                      "timestamp": f"2026-01-01T12:00:0{i}Z", "message": {"content": original}})
        second.append({"type": "response_item", "timestamp": f"2026-01-02T12:00:0{i}Z",
                       "payload": {"type": "message", "role": role, "content": [
                           {"type": "input_text" if not i else "output_text", "text": change}]}})
    for path, lines in ((claude, first), (codex, second)):
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))

    def sync():
        subprocess.run([*cmd, "sessions", "sync", "--home", str(home)], env=env, cwd=home, check=True,
                       timeout=20, stdout=subprocess.DEVNULL)

    sync()
    owner("grant", "writer", "sessions/claude-code")
    args = dict(op="recall", project="/work/atlas", query="Which database should handle invoices?")
    assert "SQLite" not in str(writer("sessions", **args))
    owner("grant", "writer", "sessions/codex")
    hits = writer("sessions", **args)["sessions"]
    assert [h["ref"] for h in hits] == ["session://claude-code/source#0", "session://claude-code/source#1",
                                        "session://codex/later#0", "session://codex/later#1"], hits
    assert "SQLite" in hits[-1]["snippet"]
    # Split the exchange exactly at the ticket. The next page must reach the
    # later decision, even though that session never mentions invoices.
    page = writer("sessions", limit=2, **args)
    assert page["sessions"] == hits[:2]
    continuation = dict(args, limit=2, cursor=page["next_cursor"])
    assert writer("sessions", **continuation)["sessions"] == hits[2:]
    assert "SQLite" in str(writer("sessions", op="recall", project="/work/atlas"))
    owner("revoke", "writer", "sessions/codex")
    assert writer("sessions", **continuation)["sessions"] == []
    assert "SQLite" not in str(writer("sessions", **args))
    owner("grant", "writer", "sessions/codex")

    # The live reader must pick up a changed brief across two links, then
    # lose the old quote even when a caller has kept its exact reference.
    third = claude.with_name("decision.jsonl")
    third.write_text(json.dumps(dict(first[0], sessionId="decision", timestamp="2026-01-03T12:00:00Z",
                                     message={"content": "Switch conf/local.ini to DuckDB."})) + "\n")
    second[-1]["payload"]["content"][0]["text"] = "SQLite. Recheck conf/local.ini."
    codex.write_text("".join(json.dumps(line) + "\n" for line in second))
    sync()
    hits = writer("sessions", **args)["sessions"]
    decision = next(h for h in hits if "DuckDB" in h["snippet"])
    assert decision["via"] == "session://codex/later#2"
    assert "no such session" in writer("sessions", op="show", ref="session://codex/later#1", denied=True)
    third.unlink()
    sync()
    assert "DuckDB" not in str(writer("sessions", **args))
    assert "no such session" in writer("sessions", op="show", ref=decision["ref"], denied=True)
    assert not writer("sessions", op="search", query="DuckDB")["sessions"]
    assert "SQLite" in str(writer("sessions", **args))


def exercise(home):
    entry = [str(Path(sys.argv[1]).resolve())] if len(sys.argv) > 1 else ["-m", "teresis"]
    cmd = [sys.executable, *entry, "--db", str(home / "project.db")]
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if "PYTHONPATH" in os.environ:
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]

    def owner(*args):
        subprocess.run([*cmd, "clients", *args], env=env, cwd=home, check=True, timeout=20, stdout=subprocess.DEVNULL)

    for name in ("editor", "writer"):
        owner("grant", name, SCOPE, "--write")
    with session(cmd, env, "editor") as editor, session(cmd, env, "writer") as writer:
        first = writer("remember", key="meeting", content="We meet at North Pier on Friday.")["id"]
        writer("checkpoint", operation="save", name="trip")
        assert editor("checkpoint", operation="list")["checkpoints"] == []
        second = editor("remember", key="meeting", content="We meet at North Pier on Saturday.")["id"]
        assert writer("resume", since="trip")["changes"]["items"][0]["id"] == second
        refs = writer("ask", query="Where do we meet?")["items"]
        assert writer("check_citations", references=refs)["all_current"]
        old = writer("restore", operation="preview", id=first)
        sunday = editor("remember", key="meeting", content="We meet at North Pier on Sunday.")["id"]
        writer("restore", operation="apply", id=first, token=old["token"], denied=True)
        new = writer("restore", operation="preview", id=first)
        restored = writer("restore", operation="apply", id=first, token=new["token"])
        assert writer("check_citations", references=refs)["items"][0]["current_id"] == restored["id"]
        parents = writer("history", id=restored["id"], parents=True)
        assert parents["total"] == 1 and parents["versions"][0]["id"] == sunday

        seats = editor("remember", content="90", key="seats")["id"]
        task = editor("remember", content="Print 80 invitations.")["id"]
        editor("handoff", operation="offer_review", id=task)
        basis = [[{"source_id": seats, "rule": "at_least", "minimum": 80}]]
        editor("decision", operation="record", id=task, basis=basis)
        assert writer("decision", operation="impact", id=seats)["counts"]["would_block"] == 1
        writer("handoff", operation="accept", id=task)
        editor("remember", content="65", key="seats")
        assert writer("resume")["blocked"]["items"][0]["reasons"] == ["below_minimum"]
        writer("handoff", operation="submit", id=task, content="Premature", denied=True)
        editor("remember", content="80", key="seats")

        def draft(text):
            writer("handoff", operation="submit", id=task, content=text)
            record = editor("handoff", operation="resume", id=task)
            assert record["content"] == text and record["sha256"] == hashlib.sha256(text.encode()).hexdigest()
            return {k: record[k] for k in ("id", "artifact_id", "sha256")}

        version = draft("Ready for Friday")
        editor("handoff", operation="reject", feedback="Add a place.", **version)
        assert writer("handoff", operation="resume", id=task)["feedback"] == "Add a place."
        next_version = draft("Friday · North Pier")
        editor("handoff", operation="approve", denied=True, **version)
        assert editor("handoff", operation="approve", **next_version)["status"] == "approved"
        assert writer("resume")["handoffs"]["total"] == 0
        first = editor("blocks", action="set", name="printing", content="Use A5 paper.",
                       max_chars=80, expect_new=True)["block"]
        current = writer("blocks", action="get", name="printing")["block"]
        assert current["revision"] == first["revision"]
        writer("blocks", action="append", name="printing", content="Print on both sides.",
               expected_revision=current["revision"])
        editor("blocks", action="delete", name="printing", expected_revision=first["revision"], denied=True)
        check_http(cmd, env, refs)
        current = editor("blocks", action="get", name="printing")["block"]
        assert current["content"].endswith("Use green ink.")
        check_transcripts(home, cmd, env, owner, writer)
        owner("revoke", "writer", "--all")
        writer("blocks", action="delete", name="printing", expected_revision=current["revision"], denied=True)
        assert editor("blocks", action="delete", name="printing", expected_revision=current["revision"])["deleted"] == 3
        assert "North Pier" not in writer("check_citations", references=refs, denied=True)
        writer("resume", since="trip", denied=True)
        writer("remember", content="After revocation", denied=True)
        assert editor("ask", query="North Pier")["items"][0]["id"] == restored["id"]
    print("Two live MCP launchers and HTTP passed with private checkpoints, guarded blocks, session recall, review and revocation.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        exercise(Path(directory))
