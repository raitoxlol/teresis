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


class _Rollback(Exception):
    pass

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
        claude_line(type="user", isCompactSummary=True, timestamp="2026-01-10T09:04:30Z",
                    message={"content": "compaction summary about whelk fossils"}),
        claude_line(type="user", timestamp="2026-01-10T09:05:00Z",
                    message={"content": "<system-reminder>injected seaweed reminder</system-reminder>"
                                        "We decided the tide table uses lunar columns"}),
        claude_line(type="user", timestamp="2026-01-10T09:06:00Z",
                    message={"content": "<command-name>/clear</command-name>"}),
        claude_line(type="user", timestamp="2026-01-10T09:06:30Z",
                    message={"content": "<task-notification>plover task done</task-notification>"}),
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
                       "command-name", "cormorant", "environment_context", "gulls", "whelk fossils",
                       "task-notification", "plover"):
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
        sid = self.s._q("SELECT id FROM past_sessions WHERE session_id='codex-ferry-001'")[0]["id"]
        self.assertEqual(sessions.forget(self.s, session_id="codex-ferry-001"), 1)
        self.assertEqual(sessions.search(self.s, "glyphs"), [])  # codex-only term
        self.assertTrue(sessions.search(self.s, "tide"))          # claude's stay searchable
        self.assertFalse(self.s._q("SELECT 1 FROM past_sessions WHERE session_id='codex-ferry-001'"))
        self.assertFalse(self.s._q("SELECT 1 FROM past_messages WHERE session=?", [sid]))
        self.assertEqual(self.s._q("SELECT count(*) c FROM past_messages_fts")[0]["c"], 4)
        # FTS index is actually clean, not just unreachable: integrity-check passes.
        with self.assertRaises(_Rollback), self.s.transaction() as conn:
            conn.execute("INSERT INTO past_messages_fts(past_messages_fts) VALUES('integrity-check')")
            raise _Rollback()
        res = self.sync()
        self.assertGreaterEqual(res["harnesses"]["codex"]["messages_added"], 2)
        self.assertTrue(sessions.search(self.s, "glyphs"))

    def test_shrunken_file_reindexed_without_duplicates(self):
        self.sync()
        self.codex_path.write_text("\n".join(codex_file().splitlines()[:5]) + "\n")
        self.sync()
        rows = self.s._q("SELECT seq FROM past_messages m JOIN past_sessions s ON s.id=m.session"
                         " WHERE s.session_id='codex-ferry-001' ORDER BY seq")
        self.assertEqual([r["seq"] for r in rows], [0])
        self.assertTrue(sessions.search(self.s, "index"))  # the kept user message

    def test_moved_session_file_is_adopted(self):
        self.sync()
        ref_hit = sessions.search(self.s, "glyphs")[0]
        moved = self.home / ".codex/archived_sessions/rollout-codex-ferry-001.jsonl"
        moved.parent.mkdir(parents=True, exist_ok=True)
        moved.write_bytes(self.codex_path.read_bytes())
        self.codex_path.unlink()
        res = self.sync()
        self.assertEqual(res["harnesses"]["codex"]["messages_added"], 0)
        rows = self.s._q("SELECT 1 FROM past_messages m JOIN past_sessions s ON s.id=m.session"
                         " WHERE s.session_id='codex-ferry-001'")
        self.assertEqual(len(rows), 2)  # adopted, not duplicated
        self.assertEqual(sessions.search(self.s, "glyphs")[0]["ref"], ref_hit["ref"])
        # growth at the new path continues the same session
        with moved.open("a") as f:
            f.write(codex_msg("assistant", "And the ferry index got a puffin glyph", "2026-01-11T08:03:00Z") + "\n")
        self.sync()
        rows = self.s._q("SELECT count(*) c FROM past_messages m JOIN past_sessions s ON s.id=m.session"
                         " WHERE s.session_id='codex-ferry-001'")
        self.assertEqual(rows[0]["c"], 3)

    def test_copied_session_file_is_indexed_once(self):
        copy = self.home / ".codex/archived_sessions/rollout-copy.jsonl"
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(self.codex_path.read_bytes())
        res = self.sync()
        self.assertEqual(res["harnesses"]["codex"]["messages_added"], 2)
        self.assertEqual(res["harnesses"]["codex"]["duplicates"], 1)
        rows = self.s._q("SELECT * FROM past_sessions WHERE harness='codex'")
        self.assertEqual(len(rows), 1)

    def test_one_bad_file_does_not_abort_sync(self):
        self.sync()
        other = self.home / ".claude/projects/-work-ferry-guide/other.jsonl"
        other.write_text(claude_line(type="user", sessionId="claude-other-002",
                                     message={"content": "a note about harbour seals"}) + "\n")
        with self.codex_path.open("a") as f:  # grow it so the file is parsed again
            f.write(codex_msg("user", "more about the ferry tide", "2026-01-11T08:05:00Z") + "\n")
        real_reader = sessions._parse_file

        def flaky(path, harness, offset):
            if path == self.codex_path:
                raise OSError("simulated unreadable transcript")
            return real_reader(path, harness, offset)

        from unittest.mock import patch
        with patch.object(sessions, "_parse_file", side_effect=flaky):
            res = self.sync()
        self.assertEqual(res["harnesses"]["codex"]["unreadable"], 1)
        self.assertTrue(sessions.search(self.s, "harbour seals"))  # other sessions still indexed
        self.assertTrue(sessions.search(self.s, "glyphs"))          # previous data intact
        res = self.sync()  # and the fixed file picks up its appended line on a later run
        self.assertEqual(res["harnesses"]["codex"]["messages_added"], 1)

    def test_database_errors_abort_the_sync_loudly(self):
        self.sync()
        with self.codex_path.open("a") as f:
            f.write(codex_msg("user", "more about the ferry tide", "2026-01-11T08:05:00Z") + "\n")
        import sqlite3
        from unittest.mock import patch
        real_reader = sessions._parse_file

        def broken(path, harness, offset):
            if path == self.codex_path:
                raise sqlite3.OperationalError("disk I/O error")
            return real_reader(path, harness, offset)

        with patch.object(sessions, "_parse_file", side_effect=broken), \
                self.assertRaises(sqlite3.OperationalError):
            self.sync()  # committed files stay committed; nothing reports the codex file as skipped
        self.assertTrue(sessions.search(self.s, "glyphs"))

    def test_recent_hides_sessions_with_no_kept_messages(self):
        self.sync()
        noise = self.home / ".claude/projects/-work-ferry-guide/subagent.jsonl"
        noise.write_text(claude_line(type="user", sessionId="claude-sub-006", isSidechain=True,
                                     message={"content": "subagent chatter"}) + "\n")
        self.sync()
        self.assertNotIn("claude-sub-006", {r["session_id"] for r in sessions.recent(self.s)})

    def test_title_redacts_secrets(self):
        secret_path = self.home / ".claude/projects/-work-ferry-guide/titled.jsonl"
        secret_path.write_text(
            claude_line(type="user", sessionId="claude-titled-003",
                        message={"content": f"log in with {SECRET} then read the tide chart"}) + "\n")
        self.sync()
        titled = next(r for r in sessions.recent(self.s) if r["session_id"] == "claude-titled-003")
        self.assertNotIn(SECRET, titled["title"] or "")
        self.assertIn("[REDACTED:", titled["title"])

    def test_search_drops_stopwords_and_ands_content_words(self):
        self.sync()
        hits = sessions.search(self.s, "what did we decide about the tide")
        self.assertTrue(hits)
        self.assertTrue(all("tide" in h["snippet"].lower() or "decide" in h["snippet"].lower()
                            or "decided" in h["snippet"].lower() for h in hits))
        # a query whose content words appear nowhere, even though its stop words are everywhere
        self.assertEqual(sessions.search(self.s, "what about the xyzzy"), [])

    def test_grant_filtered_harness_does_not_starve_results(self):
        noisy = self.home / ".claude/projects/-work-ferry-guide/noisy.jsonl"
        noisy.write_text("\n".join(
            claude_line(type="user", sessionId="claude-noisy-004",
                        timestamp=f"2026-01-10T10:{i:02d}:00Z",
                        message={"content": f"ferry chatter number {i} about ferry ferry ferry"})
            for i in range(10)) + "\n")
        self.sync()
        codex_only = lambda scope: scope == "sessions/codex"
        hits = sessions.search(self.s, "ferry", limit=3, can_read=codex_only)
        self.assertTrue(hits)
        self.assertTrue(all(h["harness"] == "codex" for h in hits))
        # recent likewise
        rows = sessions.recent(self.s, limit=5, can_read=codex_only)
        self.assertEqual({r["harness"] for r in rows}, {"codex"})

    def test_show_caps_long_messages_with_working_next_ref(self):
        big = "eiderdown " * 1000  # ~10,000 chars
        p = self.home / ".claude/projects/-work-ferry-guide/long.jsonl"
        p.write_text("\n".join([
            claude_line(type="user", sessionId="claude-long-005", message={"content": "start"}),
            claude_line(type="assistant", sessionId="claude-long-005", timestamp="2026-01-10T09:10:00Z",
                        message={"content": [{"type": "text", "text": big}]}),
            claude_line(type="assistant", sessionId="claude-long-005", timestamp="2026-01-10T09:11:00Z",
                        message={"content": [{"type": "text", "text": "the auk afterword"}]}),
        ]) + "\n")
        self.sync()
        srv = self.mcp()
        text, data = srv.call_tool("memory_sessions", {
            "op": "show", "ref": "session://claude-code/claude-long-005", "before": 0, "after": 10})
        self.assertLessEqual(sum(len(m["text"]) for m in data["messages"]), 4000)
        self.assertLessEqual(len(text), 4300)
        self.assertIn("[cut;", text)
        self.assertIn("eiderdown", data["messages"][1]["text"])  # first message shown is in data too
        self.assertTrue(data["next_ref"].endswith("#2"))
        text2, data2 = srv.call_tool("memory_sessions", {
            "op": "show", "ref": data["next_ref"], "before": 0, "after": 10})
        self.assertEqual([m["seq"] for m in data2["messages"]], [2])
        self.assertIn("auk afterword", text2)
        self.assertNotIn("next_ref", data2)

    def test_ask_points_at_past_sessions_only_when_memory_is_empty(self):
        self.sync()
        srv = self.mcp()
        text, data = srv.call_tool("memory_ask", {"query": "tide glyphs"})
        self.assertIn("memory_sessions", text)
        self.assertEqual(data["past_sessions"]["matches"], 1)
        self.assertNotIn("session://", text)          # no refs, titles or session text in ask
        self.assertNotIn("eiderdown", json.dumps(data))
        # a real memory match: no pointer
        self.s.remember("The ferry index uses tide glyphs", scope="global")
        _, data = srv.call_tool("memory_ask", {"query": "tide glyphs"})
        self.assertNotIn("past_sessions", data)
        # named client with no sessions grant: no pointer even on no_match
        C.grant(self.s, "agent-x", "global")
        srv_x = self.mcp("agent-x")
        text, data = srv_x.call_tool("memory_ask", {"query": "zyxwv"})
        self.assertNotIn("past_sessions", data)
        self.assertNotIn("memory_sessions", text)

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

    def test_ask_cli_points_at_sessions(self):
        self.run_cli("sessions", "sync", "--home", str(self.home))
        code, out = self.run_cli("ask", "glyphs")
        self.assertIn("past Codex sessions", out)
        self.assertIn('teresis sessions search "glyphs"', out)
        self.assertNotIn("session://", out)


if __name__ == "__main__":
    unittest.main()
