"""Past-session indexing: sync, search/show/recent/forget, grants, incremental reads (invented data)."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from teresis import clients as C
from teresis import sessions
from teresis.cli import main as cli_main
from teresis.mcp import Server
from teresis.store import MemoryStore

CWD = "/work/ferry-guide"
SECRET = "sk-ant-aBcDeFgHiJkLmNoPqRsTuVwX"  # invented; must never be stored or searchable


def claude_line(**kw):
    base = {"sessionId": "claude-ferry-001", "cwd": CWD, "timestamp": "2026-01-10T09:00:00Z"}
    base.update(kw)
    return json.dumps(base)


def codex_line(payload, ts="2026-01-11T08:00:00Z"):
    return json.dumps({"type": "response_item", "timestamp": ts, "payload": payload})


def codex_msg(role, text, ts="2026-01-11T08:01:00Z"):
    kind = "input_text" if role == "user" else "output_text"
    return codex_line({"type": "message", "role": role, "content": [{"type": kind, "text": text}]}, ts)


def claude_file(with_tail=False):
    lines = [
        claude_line(type="user", message={"content": "Plan the ferry field guide chapter about tide tables"}),
        claude_line(type="assistant", timestamp="2026-01-10T09:01:00Z",
                    message={"content": [{"type": "text", "text": "I will draft the tide table section."},
                                         {"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}),
        claude_line(type="user", timestamp="2026-01-10T09:02:00Z",
                    message={"content": [{"type": "tool_result", "content": "invisible otter tool output"}]}),
        claude_line(type="user", isSidechain=True, timestamp="2026-01-10T09:03:00Z",
                    message={"content": "sidechain whisper about kelp forests"}),
        claude_line(type="user", isMeta=True, timestamp="2026-01-10T09:04:00Z",
                    message={"content": "meta note about barnacle counts"}),
        claude_line(type="user", timestamp="2026-01-10T09:05:00Z",
                    message={"content": "<system-reminder>injected seaweed reminder</system-reminder>"
                                        "We decided the tide table uses lunar columns"}),
        claude_line(type="user", timestamp="2026-01-10T09:06:00Z",
                    message={"content": "<command-name>/clear</command-name>"}),
        claude_line(type="user", timestamp="2026-01-10T09:07:00Z",
                    message={"content": f"The ferry guide draft used key {SECRET}"}),
        "this is not json at all",
    ]
    tail = claude_line(type="assistant", timestamp="2026-01-10T09:08:00Z",
                       message={"content": [{"type": "text", "text": "The lanternfish index is done."}]})
    lines.append(tail if with_tail else tail[:40])  # truncated last line until with_tail
    return "\n".join(lines) + ("\n" if with_tail else "")


def codex_file():
    return "\n".join([
        json.dumps({"type": "session_meta", "timestamp": "2026-01-11T08:00:00Z",
                    "payload": {"id": "codex-ferry-001", "cwd": CWD}}),
        codex_msg("developer", "developer note about cormorant routing"),
        codex_msg("user", "<environment_context>injected heron context</environment_context>"),
        codex_line({"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking about gulls"}]}),
        codex_msg("user", "What markup should the ferry field guide index use?"),
        codex_msg("assistant", "We decided the ferry index uses tide glyphs", "2026-01-11T08:02:00Z"),
        codex_line({"type": "function_call", "name": "shell", "arguments": "{}"}),
    ]) + "\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        (self.home / ".claude/projects/-work-ferry-guide").mkdir(parents=True)
        (self.home / ".codex/sessions/2026/01/11").mkdir(parents=True)
        self.claude_path = self.home / ".claude/projects/-work-ferry-guide/claude-ferry-001.jsonl"
        self.codex_path = self.home / ".codex/sessions/2026/01/11/rollout-2026-01-11T00-00-00-codex-ferry-001.jsonl"
        self.claude_path.write_text(claude_file())
        self.codex_path.write_text(codex_file())
        self.db = Path(self.tmp.name) / "mem.db"
        self.s = MemoryStore(self.db, embedder=None, reranker=None)
        self.addCleanup(self.s.close)

    def sync(self, **kw):
        return sessions.sync(self.s, home=self.home, **kw)

    def mcp(self, client=None):
        srv = Server(self.s, default_scope=["global"], client=client)
        srv.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"clientInfo": {"name": "agent-x"}, "protocolVersion": "2025-06-18"}})
        return srv


class SyncTests(Base):
    def test_indexes_both_harnesses_and_drops_noise(self):
        res = self.sync()
        self.assertEqual(res["harnesses"]["claude-code"]["messages_added"], 4)
        self.assertEqual(res["harnesses"]["codex"]["messages_added"], 2)
        self.assertEqual(res["messages"], 6)
        for needle in ("invisible otter", "kelp forests", "barnacle", "injected seaweed",
                       "command-name", "cormorant", "environment_context", "gulls"):
            self.assertEqual(sessions.search(self.s, needle), [])
        hit = sessions.search(self.s, "tide")
        self.assertEqual({h["harness"] for h in hit}, {"claude-code", "codex"})

    def test_search_hit_shape_and_show_window(self):
        self.sync()
        codex_hit = next(h for h in sessions.search(self.s, "tide glyphs") if h["harness"] == "codex")
        self.assertTrue(codex_hit["ref"].startswith("session://codex/codex-ferry-001#"))
        self.assertEqual(codex_hit["role"], "assistant")
        self.assertEqual(codex_hit["project"], CWD)
        self.assertRegex(codex_hit["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
        self.assertIn("tide glyphs", codex_hit["snippet"])
        data = sessions.show(self.s, codex_hit["ref"], before=3, after=3)
        seqs = [m["seq"] for m in data["messages"]]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(data["session"]["session_id"], "codex-ferry-001")
        self.assertEqual(data["session"]["project"], CWD)
        self.assertFalse(data["more_before"])  # window already reaches the first kept message
        self.assertFalse(data["more_after"])
        mid = sessions.show(self.s, "session://claude-code/claude-ferry-001#2", before=0, after=0)
        self.assertTrue(mid["more_before"])
        self.assertTrue(mid["more_after"])
        first = sessions.show(self.s, "session://claude-code/claude-ferry-001#0", before=0, after=0)
        self.assertFalse(first["more_before"])
        self.assertTrue(first["more_after"])

    def test_incremental_and_incomplete_tail(self):
        self.sync()
        again = self.sync()
        self.assertEqual(again["messages"], 0)
        self.claude_path.write_text(claude_file(with_tail=True))
        res = self.sync()
        self.assertEqual(res["harnesses"]["claude-code"]["messages_added"], 1)
        row = self.s._q("SELECT messages FROM past_sessions WHERE session_id='claude-ferry-001'")[0]
        self.assertEqual(row["messages"], 5)  # seqs 0-3 from before + the completed tail
        hit = sessions.search(self.s, "lanternfish")
        self.assertEqual(len(hit), 1)
        self.assertTrue(hit[0]["ref"].endswith("#4"))

    def test_sources_byte_identical_and_nothing_written_home(self):
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in self.home.rglob("*") if p.is_file()}
        self.sync()
        after = {p: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.home.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_secret_is_redacted_not_searchable(self):
        self.sync()
        rows = self.s._q("SELECT text FROM past_messages")
        blob = json.dumps([r["text"] for r in rows])
        self.assertNotIn(SECRET, blob)
        self.assertIn("[REDACTED:", blob)
        self.assertEqual(sessions.search(self.s, SECRET), [])

    def test_no_match_and_unsynced_reads(self):
        self.sync()
        self.assertEqual(sessions.search(self.s, "zyxwv plugh"), [])
        fresh = MemoryStore(Path(self.tmp.name) / "fresh.db", embedder=None, reranker=None)
        try:
            self.assertEqual(sessions.search(fresh, "tide"), [])
            self.assertEqual(sessions.recent(fresh), [])
            self.assertFalse(fresh._q("SELECT 1 FROM sqlite_master WHERE name='past_sessions'"))
        finally:
            fresh.close()
        ro = MemoryStore(self.db, read_only=True, embedder=None, reranker=None)
        try:
            before = ro._conn.total_changes
            self.assertEqual(sessions.search(ro, "tide")[0]["harness"], "claude-code")
            self.assertEqual(ro._conn.total_changes, before)
            with self.assertRaises(Exception):
                sessions.sync(ro, home=self.home)
        finally:
            ro.close()

    def test_forget_and_resync(self):
        self.sync()
        self.assertEqual(sessions.forget(self.s, session_id="codex-ferry-001"), 1)
        self.assertEqual(sessions.search(self.s, "glyphs"), [])  # codex-only term
        self.assertTrue(sessions.search(self.s, "tide"))          # claude's stay searchable
        self.assertFalse(self.s._q("SELECT 1 FROM past_sessions WHERE session_id='codex-ferry-001'"))
        self.assertEqual(self.s._q("SELECT count(*) c FROM past_messages")[0]["c"], 4)  # claude's stay
        self.assertEqual(self.s._q("SELECT count(*) c FROM past_messages_fts")[0]["c"], 4)
        res = self.sync()
        self.assertGreaterEqual(res["harnesses"]["codex"]["messages_added"], 2)
        self.assertTrue(sessions.search(self.s, "glyphs"))

    def test_shrunken_file_reindexed_without_duplicates(self):
        self.sync()
        self.codex_path.write_text("\n".join(codex_file().splitlines()[:5]) + "\n")
        self.sync()
        rows = self.s._q("SELECT seq FROM past_messages m JOIN past_sessions s ON s.id=m.session"
                         " WHERE s.session_id='codex-ferry-001' ORDER BY seq")
        self.assertEqual([r["seq"] for r in rows], list(range(len(rows))))

    def test_recall_ask_context_never_return_sessions(self):
        self.sync()
        self.assertFalse(self.s.recall("tide glyphs ferry", k=5))
        from teresis import answers
        data = self.s.ask("tide glyphs", scope="global")
        self.assertNotIn("tide glyph", answers.render(data))
        block = self.s.context("global", query="tide glyphs")
        self.assertNotIn("tide glyph", block or "")

    def test_tools_list_includes_sessions(self):
        srv = self.mcp()
        tools = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        entry = next(t for t in tools if t["name"] == "memory_sessions")
        self.assertTrue(entry["annotations"]["readOnlyHint"])
        self.assertFalse(entry["annotations"]["destructiveHint"])


class GrantTests(Base):
    def test_named_client_grants(self):
        self.sync()
        srv = self.mcp("agent-x")  # unregistered clients are refused outright
        with self.assertRaises(PermissionError):
            srv.call_tool("memory_sessions", {"op": "search", "query": "tide"})

        C.grant(self.s, "agent-x", "project/unrelated")  # registered but no covering grant
        text, data = srv.call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual(data["sessions"], [])
        self.assertIn("no read grant", text)

        C.grant(self.s, "agent-x", "sessions")
        text, data = srv.call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual({h["harness"] for h in data["sessions"]}, {"claude-code", "codex"})

        C.grant(self.s, "agent-y", "sessions/codex")
        srv_y = self.mcp("agent-y")
        _, data_y = srv_y.call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual({h["harness"] for h in data_y["sessions"]}, {"codex"})
        with self.assertRaises(PermissionError):
            srv_y.call_tool("memory_sessions", {"op": "show",
                                                "ref": "session://claude-code/claude-ferry-001"})
        _, data_y2 = srv_y.call_tool("memory_sessions", {"op": "show",
                                                         "ref": "session://codex/codex-ferry-001"})
        self.assertTrue(data_y2["messages"])

        C.revoke(self.s, "agent-x")
        _, data2 = srv.call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual(data2["sessions"], [])

    def test_named_client_cannot_sync_or_forget_via_cli(self):
        self.sync()
        C.grant(self.s, "agent-x", "sessions", write=True)
        import io
        from contextlib import redirect_stderr
        for argv in (["--client", "agent-x", "--db", str(self.db), "sessions", "sync"],
                     ["--client", "agent-x", "--db", str(self.db), "sessions", "forget", "--all"]):
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertNotEqual(cli_main(argv), 0)
            self.assertIn("owner-only", err.getvalue())

    def test_owner_reads_everything(self):
        self.sync()
        srv = self.mcp()  # unnamed launch
        _, data = srv.call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual({h["harness"] for h in data["sessions"]}, {"claude-code", "codex"})
        _, listed = srv.call_tool("memory_sessions", {"op": "recent"})
        self.assertEqual(len(listed["sessions"]), 2)


class CliTests(Base):
    def run_cli(self, *argv):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli_main(["--db", str(self.db), *argv])
        return code, out.getvalue()

    def test_smoke(self):
        code, out = self.run_cli("sessions", "sync", "--home", str(self.home))
        self.assertEqual(code, 0)
        self.assertIn("6 messages indexed", out)
        code, out = self.run_cli("sessions", "search", "tide")
        self.assertIn("session://codex/codex-ferry-001", out)
        code, out = self.run_cli("sessions", "show", "session://codex/codex-ferry-001#0")
        self.assertIn("ferry field guide index", out)
        code, out = self.run_cli("sessions", "list")
        self.assertIn("codex-ferry-001", out)
        code, out = self.run_cli("sessions", "forget", "--harness", "codex")
        self.assertIn("forgot 1 session", out)
        self.assertNotIn("codex", self.run_cli("sessions", "list")[1])


if __name__ == "__main__":
    unittest.main()
