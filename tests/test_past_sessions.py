"""Past-session indexing: sync, search/show/recent/forget, grants, incremental reads (invented data)."""

import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import clients as C
from teresis import session_recall, sessions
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
        # Match sync's resolved paths even when macOS puts TMPDIR under /var.
        self.home = Path(self.tmp.name).resolve() / "home"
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
    def test_first_sync_after_upgrade_recognizes_a_later_replacement(self):
        self.sync()
        old = sessions.search(self.s, "tide", harness="claude-code")[0]["ref"]
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET stamp=NULL WHERE harness='claude-code'")
        self.sync()
        self.claude_path.write_text(claude_line(type="user", message={"content": "Use lavender instead."}) + "\n")
        self.sync()
        self.assertFalse(sessions.search(self.s, "tide", harness="claude-code"))
        (new,) = sessions.search(self.s, "lavender")
        self.assertNotEqual(new["ref"], old)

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

    def test_project_resume_skips_old_history_until_a_complete_append(self):
        since = "2026-01-12T08:00:00Z"
        with self.codex_path.open("a") as out:
            out.write((codex_msg("assistant", "Old progress") + "\n") * 2000)
        self.sync()
        # Count SQLite work instead of timing a warm database.
        steps = []
        with self.s._snapshot() as conn:
            conn.set_progress_handler(lambda: steps.append(1), 1000)
            try:
                _, data = session_recall.recall(self.s, project=CWD, since=since)
            finally:
                conn.set_progress_handler(None, 0)
        self.assertFalse(data["sessions"])
        self.assertLess(len(steps), 5)

        with self.codex_path.open("a") as out:
            out.write(codex_msg("user", "Resume ferry work", since))
        self.sync()
        self.assertFalse(session_recall.recall(self.s, project=CWD, since=since)[1]["sessions"])
        with self.codex_path.open("a") as out:
            out.write("\n" + codex_msg("assistant", "Delayed older response") + "\n")
        self.sync()
        body, _ = session_recall.recall(self.s, project=CWD, since=since)
        self.assertIn("Resume ferry work", body)
        self.assertNotIn("Delayed older response", body)
        self.assertNotIn("Old progress", body)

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
        row = self.s._q("SELECT messages, title FROM past_sessions"
                        " WHERE session_id='codex-ferry-001'")[0]  # a bookmark row stays
        self.assertEqual((row["messages"], row["title"]), (0, None))
        self.assertFalse(self.s._q("SELECT 1 FROM past_messages WHERE session=?", [sid]))
        self.assertEqual(self.s._q("SELECT count(*) c FROM past_messages_fts")[0]["c"], 4)
        # FTS index is actually clean, not just unreachable: integrity-check passes.
        with self.assertRaises(_Rollback), self.s.transaction() as conn:
            conn.execute("INSERT INTO past_messages_fts(past_messages_fts) VALUES('integrity-check')")
            raise _Rollback()
        res = self.sync()  # a forgotten session stays gone; only later text is indexed
        self.assertEqual(res["harnesses"]["codex"]["messages_added"], 0)
        self.assertFalse(sessions.search(self.s, "glyphs"))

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

    def test_append_hashes_verified_prefix_once_and_only_consumed_lines(self):
        self.sync(only=["codex"])
        original = self.codex_path.read_bytes()
        more = b"bad interior line\n" + (codex_msg("user", "fresh tide") + "\n").encode()
        for tail in (b"incomplete", b"bad final line\n"):
            with self.subTest(tail=tail):
                self.codex_path.write_bytes(original + more + tail)
                with patch.object(sessions, "_file_digest", wraps=sessions._file_digest) as read:
                    self.sync(only=["codex"])
                read.assert_called_once_with(self.codex_path, len(original))
                original += more
                row = self.s._q("SELECT offset, stamp FROM past_sessions WHERE harness='codex'")[0]
                self.assertEqual(row["offset"], len(original))
                self.assertEqual(row["stamp"], hashlib.sha256(original).digest())

    def test_one_bad_file_does_not_abort_sync(self):
        self.sync()
        other = self.home / ".claude/projects/-work-ferry-guide/other.jsonl"
        other.write_text(claude_line(type="user", sessionId="claude-other-002",
                                     message={"content": "a note about harbour seals"}) + "\n")
        with self.codex_path.open("a") as f:  # grow it so the file is parsed again
            f.write(codex_msg("user", "more about the ferry tide", "2026-01-11T08:05:00Z") + "\n")
        real_reader = sessions._parse_file

        def flaky(path, harness, offset, digest=None):
            if path == self.codex_path:
                raise OSError("simulated unreadable transcript")
            return real_reader(path, harness, offset, digest)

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

        def broken(path, harness, offset, digest=None):
            if path == self.codex_path:
                raise sqlite3.OperationalError("disk I/O error")
            return real_reader(path, harness, offset, digest)

        with patch.object(sessions, "_parse_file", side_effect=broken), \
                self.assertRaises(sqlite3.OperationalError):
            self.sync()  # committed files stay committed; nothing reports the codex file as skipped
        self.assertTrue(sessions.search(self.s, "glyphs"))

    def test_recent_merges_visible_sessions_before_limiting(self):
        for name, harness, path, at, project in (
            ("private", "hermes", "a", 30, CWD),
            ("other", "codex", "b", 25, "/other"),
            ("second", "codex", "z", 20, CWD),
            ("first", "codex", "a", 20, CWD),
            ("tie", "claude-code", "z", 20, CWD),
            ("undated", "codex", "c", None, CWD),
        ):
            sessions.record(self.s, harness=harness, session_id=name, path=path, project=project,
                            mtime=21, messages=[{"role": "user", "text": name, "at": at}])
        allowed = lambda scope: scope != "sessions/hermes"
        rows = sessions.recent(self.s, project="ferry", limit=3, can_read=allowed)
        self.assertEqual([r["session_id"] for r in rows], ["undated", "tie", "first"])
        self.assertEqual(sessions.recent(self.s, harness="hermes", can_read=allowed), [])

    def test_recent_stops_after_first_page_on_large_history(self):
        with self.s.transaction() as conn:
            sessions._install(conn)
            conn.executemany(
                "INSERT INTO past_sessions(harness,session_id,path,scope,mtime,size,messages)"
                " VALUES(?,?,?,'sessions/test',?,1,1)",
                ((sessions.HARNESSES[i % 3], str(i), str(i), i) for i in range(3000)))
        self.s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            rows = sessions.recent(self.s, limit=3)
        finally:
            self.s._conn.set_progress_handler(None, 0)
        self.assertEqual([r["session_id"] for r in rows], ["2999", "2998", "2997"])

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

    def test_active_codex_rollout_wins_over_archived_copy(self):
        import shutil
        arch = self.home / ".codex/archived_sessions/2026/01/11"
        arch.mkdir(parents=True)
        shutil.copy(self.codex_path, arch / self.codex_path.name)
        self.sync()
        self.assertEqual(len(sessions.search(self.s, "glyphs")), 1)  # indexed once
        with open(self.codex_path, "a") as f:
            f.write(codex_msg("assistant", "New note on guillemot crossings",
                              "2026-01-11T09:00:00Z") + "\n")
        self.sync()
        self.assertEqual(len(sessions.search(self.s, "guillemot")), 1)

    def test_codex_agents_instructions_block_is_skipped(self):
        lines = codex_file().splitlines()
        inject = codex_msg("user", "# AGENTS.md instructions for /work/ferry-guide\n"
                           "<instructions>cormorant handling rules</instructions>",
                           "2026-01-11T08:00:30Z")
        self.codex_path.write_text("\n".join([lines[0], inject, *lines[1:]]) + "\n")
        self.sync()
        self.assertEqual(sessions.search(self.s, "cormorant"), [])
        row = sessions.recent(self.s, harness="codex")[0]
        self.assertIn("markup", row["title"])  # the next real user message names the session

    def test_ask_pointer_counts_every_matching_message(self):
        big = "\n".join(
            claude_line(sessionId="claude-many", type="user", timestamp=f"2026-01-10T10:{i:02d}:00Z",
                        message={"content": f"note {i} about the petrel mooring"})
            for i in range(8))
        (self.home / ".claude/projects/-work-ferry-guide/many.jsonl").write_text(big + "\n")
        self.sync()
        hint = sessions.ask_pointer(self.s, "petrel mooring")
        self.assertEqual(hint["matches"], 8)
        self.assertEqual(hint["harnesses"], ["claude-code"])

    def test_non_string_session_metadata_is_ignored(self):
        odd = [
            json.dumps({"type": "user", "sessionId": ["not", "a", "string"], "cwd": 42,
                        "message": {"content": "petrel note one"}}),
            claude_line(type="user", sessionId="claude-meta",
                        message={"content": "petrel note two"}),
        ]
        (self.home / ".claude/projects/-work-ferry-guide/meta.jsonl").write_text("\n".join(odd) + "\n")
        codd = "\n".join([
            json.dumps({"type": "session_meta", "timestamp": "2026-01-11T08:00:00Z",
                        "payload": {"id": ["x"], "cwd": 7}}),
            codex_msg("user", "a puffin note after bad meta", "2026-01-11T08:03:00Z"),
        ]) + "\n"
        (self.home / ".codex/sessions/2026/01/11/rollout-meta.jsonl").write_text(codd)
        res = self.sync()
        self.assertEqual(res["harnesses"]["claude-code"]["unreadable"], 0)
        self.assertEqual(res["harnesses"]["codex"]["unreadable"], 0)
        self.assertEqual(len(sessions.search(self.s, "petrel note")), 2)
        self.assertEqual(len(sessions.search(self.s, "puffin note")), 1)

    def test_odd_json_lines_are_skipped_not_fatal(self):
        odd = [
            claude_line(type="user", sessionId="claude-odd",
                        message={"content": "first petrel note"}),
            json.dumps({"type": "user", "sessionId": "claude-odd", "message": "a string, not an object"}),
            json.dumps({"type": "user", "sessionId": "claude-odd",
                        "message": {"content": [{"type": "text", "text": 42}]}}),
            json.dumps({"type": "user", "sessionId": "claude-odd", "message": {"content": [1, 2]}}),
            claude_line(type="assistant", sessionId="claude-odd", timestamp="2026-01-10T09:01:00Z",
                        message={"content": [{"type": "text", "text": "second petrel reply"}]}),
        ]
        (self.home / ".claude/projects/-work-ferry-guide/odd.jsonl").write_text("\n".join(odd) + "\n")
        codd = "\n".join([
            json.dumps({"type": "session_meta", "timestamp": "2026-01-11T08:00:00Z",
                        "payload": {"id": "codex-odd", "cwd": CWD}}),
            json.dumps({"type": "response_item", "timestamp": "2026-01-11T08:01:00Z",
                        "payload": ["not", "a", "dict"]}),
            json.dumps({"type": "response_item", "timestamp": "2026-01-11T08:02:00Z",
                        "payload": {"type": "message", "role": "user", "content": "plain string"}}),
            codex_msg("user", "a real puffin note", "2026-01-11T08:03:00Z"),
        ]) + "\n"
        (self.home / ".codex/sessions/2026/01/11/rollout-odd.jsonl").write_text(codd)
        res = self.sync()
        self.assertEqual(res["harnesses"]["claude-code"]["unreadable"], 0)
        self.assertEqual(res["harnesses"]["codex"]["unreadable"], 0)
        self.assertEqual(len(sessions.search(self.s, "petrel note")), 1)
        self.assertEqual(len(sessions.search(self.s, "puffin note")), 1)

    def test_show_keeps_the_focused_message_within_budget(self):
        big = "gannetry " * 450  # ~4,050 chars, right after the hit
        lines = [
            claude_line(type="assistant", sessionId="claude-wide",
                        message={"content": [{"type": "text", "text": "an early razorbill word"}]}),
            claude_line(type="assistant", sessionId="claude-wide", timestamp="2026-01-10T09:01:00Z",
                        message={"content": [{"type": "text", "text": "the focused razorbill hit"}]}),
            claude_line(type="assistant", sessionId="claude-wide", timestamp="2026-01-10T09:02:00Z",
                        message={"content": [{"type": "text", "text": big}]}),
            claude_line(type="assistant", sessionId="claude-wide", timestamp="2026-01-10T09:03:00Z",
                        message={"content": [{"type": "text", "text": "a later razorbill word"}]}),
        ]
        (self.home / ".claude/projects/-work-ferry-guide/wide.jsonl").write_text("\n".join(lines) + "\n")
        self.sync()
        text, data = self.mcp().call_tool("memory_sessions", {
            "op": "show", "ref": "session://claude-code/claude-wide#1", "before": 3, "after": 3})
        self.assertIn("razorbill", text)
        self.assertEqual([m["seq"] for m in data["messages"]], [1, 2])
        self.assertTrue(data["more_before"])   # seq 0 was dropped to keep the focus
        self.assertTrue(data["more_after"])    # seq 3 was dropped the same way
        self.assertTrue(data["next_ref"].endswith("#3"))
        self.assertLessEqual(len(text), 4400)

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
    def test_empty_readable_harness_skips_full_text_work_until_first_message(self):
        self.sync()
        sessions.record(self.s, harness="hermes", session_id="new", path="", messages=[])
        C.grant(self.s, "agent-y", "sessions/hermes")
        srv = self.mcp("agent-y")
        query = "tide glyphs"
        empty = ("No past session messages match.", {"sessions": []})
        with patch.object(sessions, "_ranked_rows", side_effect=AssertionError), \
                patch.object(sessions, "_match_counts", side_effect=AssertionError):
            self.assertEqual(srv.call_tool("memory_sessions", dict(op="search", query=query)), empty)
            self.assertEqual(self.mcp().call_tool("memory_sessions", dict(
                op="search", query=query, harness="hermes")), empty)
            self.assertEqual(srv.call_tool("memory_sessions", dict(op="recall", query=query))[1]["sessions"], [])
            self.assertIsNone(sessions.ask_pointer(self.s, query, can_read=srv._scope_ok))
            with self.assertRaises(ValueError):
                srv.call_tool("memory_sessions", dict(op="search", query=query, since="bad-date"))

        sessions.record(self.s, harness="hermes", session_id="new", path="",
                        messages=[dict(role="user", text="tide only")])
        _, data = srv.call_tool("memory_sessions", dict(op="search", query=query))
        self.assertEqual([hit["ref"] for hit in data["sessions"]], ["session://hermes/new#0"])
        self.assertEqual(sessions.ask_pointer(self.s, query, can_read=srv._scope_ok),
                         {"matches": 1, "harnesses": ["hermes"]})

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
        try:  # an unreadable harness answers exactly like an unknown ref
            srv_y.call_tool("memory_sessions", {"op": "show",
                                                "ref": "session://claude-code/claude-ferry-001"})
            existing = None
        except ValueError as e:
            existing = str(e)
        try:
            srv_y.call_tool("memory_sessions", {"op": "show",
                                                "ref": "session://claude-code/claude-nope-404"})
            missing = None
        except ValueError as e:
            missing = str(e)
        self.assertIsNotNone(existing)
        self.assertIsNotNone(missing)
        self.assertEqual(existing.split(":")[0], missing.split(":")[0])
        self.assertTrue(existing.startswith("no such session") and missing.startswith("no such session"))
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


def hermes_state_db(path, summary_col=True):
    """An invented Hermes ``state.db`` (sessions + messages, rollback journal)."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, title TEXT, cwd TEXT, started_at REAL)")
        comp = ", _compressed_summary INTEGER" if summary_col else ""
        conn.execute(f"CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,"
                     f" role TEXT, content TEXT, timestamp REAL{comp})")
        conn.execute("INSERT INTO sessions VALUES('hermes-ferry-001', 'Tide table session', ?, ?)",
                     (CWD, 1768000000.0))
        conn.execute("INSERT INTO sessions VALUES('hermes-ferry-002', NULL, ?, ?)", (CWD, 1768000100.0))

        def msg(sid, role, content, ts, cs=None):
            if summary_col:
                conn.execute("INSERT INTO messages(session_id, role, content, timestamp,"
                             " _compressed_summary) VALUES(?,?,?,?,?)", (sid, role, content, ts, cs))
            else:
                conn.execute("INSERT INTO messages(session_id, role, content, timestamp)"
                             " VALUES(?,?,?,?)", (sid, role, content, ts))

        msg("hermes-ferry-001", "user", "Plan the tide glyphs appendix for the ferry guide", 1768000001.0)
        msg("hermes-ferry-001", "assistant", "Drafting the tide glyphs appendix now", 1768000002.0)
        msg("hermes-ferry-001", "tool", "invisible otter tool output", 1768000003.0)
        msg("hermes-ferry-001", "assistant", None, 1768000004.0)
        msg("hermes-ferry-001", "user", "<system-prompt>injected gannet prompt</system-prompt>", 1768000005.0)
        msg("hermes-ferry-001", "assistant", "summary of earlier sandpiper notes", 1768000006.0, cs=1)
        msg("hermes-ferry-001", "assistant", f"Rotated the deploy key {SECRET}", 1768000007.0)
        msg("hermes-ferry-002", "user", "Check the puffin crossing schedule", 1768000101.0)
        msg("hermes-ferry-002", "assistant", "The puffin crossing runs at low tide", 1768000102.0)
        conn.commit()
    finally:
        conn.close()


class HermesTests(Base):
    def setUp(self):
        super().setUp()
        (self.home / ".hermes").mkdir()
        self.state = self.home / ".hermes/state.db"
        hermes_state_db(self.state)

    def stored_texts(self):
        with self.s._snapshot() as conn:
            return [r[0] for r in conn.execute("SELECT text FROM past_messages")]

    def test_hermes_sync_filters_redacts_and_is_incremental(self):
        res = self.sync()
        h = res["harnesses"]["hermes"]
        self.assertEqual((h["files"], h["sessions"], h["messages_added"], h["unreadable"]), (1, 2, 5, 0))

        hits = sessions.search(self.s, "tide glyphs appendix")
        self.assertTrue(any(x["ref"].startswith("session://hermes/hermes-ferry-001#")
                            for x in hits))
        texts = self.stored_texts()
        self.assertFalse(any(SECRET in t for t in texts))
        self.assertFalse(any("otter" in t or "gannet" in t or "sandpiper" in t for t in texts))
        self.assertEqual(sessions.search(self.s, SECRET), [])

        self.assertEqual(self.sync()["harnesses"]["hermes"]["messages_added"], 0)
        conn = sqlite3.connect(self.state)
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp)"
                     " VALUES('hermes-ferry-001', 'user', 'late note on razorbill fares', 1768000008.0)")
        conn.commit()
        conn.close()
        self.assertEqual(self.sync()["harnesses"]["hermes"]["messages_added"], 1)
        data = sessions.show(self.s, "session://hermes/hermes-ferry-001#3")
        self.assertEqual(data["messages"][-1]["text"], "late note on razorbill fares")
        self.assertEqual(data["messages"][-1]["seq"], 3)

    def test_hermes_rewound_and_copied_rows(self):
        conn = sqlite3.connect(self.state)
        conn.execute("ALTER TABLE messages ADD COLUMN active INTEGER")
        conn.execute("ALTER TABLE messages ADD COLUMN compacted INTEGER")
        conn.execute("ALTER TABLE messages ADD COLUMN message_uid TEXT")
        conn.execute("UPDATE messages SET active=1, compacted=0, message_uid='u' || id")
        # a rewound turn: active=0, compacted=0 -> skipped
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp, active, compacted,"
                     " message_uid) VALUES('hermes-ferry-001','user','rewound turn about kelp',"
                     " 1768000008.0, 0, 0, 'rewound-1')")
        # a compacted original is real history: kept
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp, active, compacted,"
                     " message_uid) VALUES('hermes-ferry-001','assistant','compacted fulmar answer',"
                     " 1768000009.0, 0, 1, 'u-fulmar')")
        # a copy of session 1's first user row carried forward into session 2 with a new id
        conn.execute("INSERT INTO sessions VALUES('hermes-ferry-003', NULL, ?, ?)", (CWD, 1768000200.0))
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp, active, compacted,"
                     " message_uid) VALUES('hermes-ferry-003','user','Plan the tide glyphs appendix"
                     " for the ferry guide', 1768000201.0, 1, 0, 'u1')")
        conn.commit(); conn.close()
        res = self.sync()
        self.assertEqual(res["harnesses"]["hermes"]["messages_added"], 6)
        texts = self.stored_texts()
        self.assertFalse(any("kelp" in x for x in texts))
        self.assertTrue(any("fulmar" in x for x in texts))
        self.assertEqual(sum(1 for x in texts
                             if x == "Plan the tide glyphs appendix for the ferry guide"), 1)
        # the same uid arriving later in a second incremental sync is still indexed once
        conn = sqlite3.connect(self.state)
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp, active, compacted,"
                     " message_uid) VALUES('hermes-ferry-003','assistant','copied fulmar answer',"
                     " 1768000202.0, 1, 0, 'u-fulmar')")
        conn.commit(); conn.close()
        self.assertEqual(self.sync()["harnesses"]["hermes"]["messages_added"], 0)

    def test_hermes_uid_absent_from_map_is_kept(self):
        conn = sqlite3.connect(self.state)
        conn.execute("ALTER TABLE messages ADD COLUMN message_uid TEXT")
        conn.execute("UPDATE messages SET message_uid='u' || id")
        conn.execute("INSERT INTO sessions VALUES('hermes-ferry-003', NULL, ?, ?)", (CWD, 1768000200.0))
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp, message_uid)"
                     " VALUES('hermes-ferry-003','assistant','copied sandpiper note',"
                     " 1768000201.0,'u1')")
        conn.commit(); conn.close()

        real_connect = sqlite3.connect

        class _Wrap:  # a source whose uid map silently misses every uid
            def __init__(self, c):
                object.__setattr__(self, "_c", c)
            def __getattr__(self, name):
                return getattr(self._c, name)
            def __setattr__(self, name, value):
                setattr(self._c, name, value)
            def execute(self, sql, *args):
                if "GROUP BY message_uid" in sql:
                    return iter([])
                return self._c.execute(sql, *args)

        with patch.object(sessions.sqlite3, "connect",
                          side_effect=lambda *a, **k: _Wrap(real_connect(*a, **k))):
            res = self.sync()
        self.assertEqual(res["harnesses"]["hermes"]["messages_added"], 6)  # copy kept, no KeyError

    def test_hermes_home_with_space_and_hash_in_path(self):
        odd = Path(self.tmp.name) / "my home #1"
        (odd / ".hermes").mkdir(parents=True)
        hermes_state_db(odd / ".hermes/state.db")
        res = sessions.sync(self.s, home=odd)
        self.assertEqual(res["harnesses"]["hermes"]["messages_added"], 5)
        self.assertTrue(sessions.search(self.s, "puffin crossing"))

    def test_hermes_source_bytes_unchanged(self):
        before = self.state.read_bytes()
        self.sync()
        self.assertEqual(self.state.read_bytes(), before)

    def test_hermes_unreadable_db_counts_once(self):
        self.state.write_bytes(b"not a sqlite database at all")
        res = self.sync()
        self.assertEqual(res["harnesses"]["hermes"]["unreadable"], 1)
        self.assertEqual(res["harnesses"]["claude-code"]["sessions"], 1)

    def test_hermes_without_summary_column(self):
        self.state.unlink()
        hermes_state_db(self.state, summary_col=False)
        res = self.sync()
        self.assertEqual(res["harnesses"]["hermes"]["messages_added"], 6)

    def test_hermes_grant_scope(self):
        self.sync()
        C.grant(self.s, "agent-x", "sessions/hermes")
        _, data = self.mcp("agent-x").call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual({x["harness"] for x in data["sessions"]}, {"hermes"})
        C.grant(self.s, "agent-y", "sessions")
        _, data = self.mcp("agent-y").call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual({x["harness"] for x in data["sessions"]}, {"claude-code", "codex", "hermes"})
        C.grant(self.s, "agent-z", "project/unrelated")
        _, data = self.mcp("agent-z").call_tool("memory_sessions", {"op": "search", "query": "tide"})
        self.assertEqual(data["sessions"], [])


class RetentionTests(Base):
    def setUp(self):
        super().setUp()
        self.state = self.home / ".hermes/state.db"
        self.state.parent.mkdir()
        hermes_state_db(self.state)

    def edit_hermes(self, sql):
        db = sqlite3.connect(self.state)
        try:
            db.executescript(sql)
        finally:
            db.close()

    def assert_retired(self, term, ref):
        from teresis import session_recall

        self.assertEqual(sessions.search(self.s, term), [])
        self.assertIsNone(sessions.ask_pointer(self.s, term))
        self.assertEqual(session_recall.recall(self.s, term)[1]["sessions"], [])
        with self.assertRaisesRegex(ValueError, "no such session"):
            sessions.show(self.s, ref)
        self.assertFalse(self.s._q("SELECT rowid FROM past_messages_fts"
                                   " WHERE past_messages_fts MATCH ?", [term]))
        with self.s.transaction() as conn:
            conn.execute("INSERT INTO past_messages_fts(past_messages_fts, rank)"
                         " VALUES('integrity-check', 1)")

    def test_removed_transcripts_retire_only_after_sync_or_refresh(self):
        self.sync()
        self.claude_path.unlink()
        self.codex_path.unlink()
        self.assertTrue(sessions.search(self.s, "lunar"))
        self.sync(only=["claude-code"])
        self.assert_retired("lunar", "session://claude-code/claude-ferry-001#2")
        self.assertTrue(sessions.search(self.s, "markup"))
        sessions.refresh(self.s, max_age=0)
        self.assert_retired("markup", "session://codex/codex-ferry-001#0")
        self.assertEqual({s["harness"] for s in sessions.recent(self.s)}, {"hermes"})

    def test_hermes_deleted_session_and_deleted_middle_message(self):
        self.sync(only=["hermes"])
        self.edit_hermes("""
            DELETE FROM sessions WHERE id='hermes-ferry-002';
            DELETE FROM messages WHERE id=2;
        """)
        sessions.refresh(self.s, max_age=0)
        self.assert_retired("puffin", "session://hermes/hermes-ferry-002#0")
        self.assert_retired("drafting", "session://hermes/hermes-ferry-001#1")
        remaining = sessions.show(self.s, "session://hermes/hermes-ferry-001#2")
        self.assertEqual([m["seq"] for m in remaining["messages"]], [0, 2])
        self.assertEqual(remaining["session"]["messages"], 2)
        self.assertIn("Rotated", remaining["messages"][-1]["text"])

    def test_live_pagination_skips_retired_numbers_even_with_a_cut_excerpt(self):
        self.edit_hermes("UPDATE messages SET content=printf('%05000d', 3) WHERE id=1;")
        self.sync()
        self.edit_hermes("DELETE FROM messages WHERE id=2;")
        self.sync()
        srv = self.mcp()
        root = "session://hermes/hermes-ferry-001"
        for after in (0, 3):
            _, page = srv.call_tool("memory_sessions", dict(op="show", ref=root+"#0", before=0, after=after))
            self.assertEqual(page["next_ref"], root+"#2")
            _, following = srv.call_tool("memory_sessions", dict(op="show", ref=page["next_ref"], before=0))
            self.assertIn("Rotated", following["messages"][0]["text"])
            self.assertNotIn("next_ref", following)

    def test_carried_turn_remains_once_after_compaction_and_parent_deletion(self):
        self.edit_hermes("""
            ALTER TABLE messages ADD COLUMN active INTEGER DEFAULT 1;
            ALTER TABLE messages ADD COLUMN compacted INTEGER DEFAULT 0;
            ALTER TABLE messages ADD COLUMN message_uid TEXT;
            UPDATE messages SET message_uid='u'||id;
            INSERT INTO messages(session_id, role, content, timestamp, message_uid)
            SELECT 'hermes-ferry-002',role,content,timestamp,message_uid FROM messages WHERE id=7;
        """)
        self.sync()
        self.assertEqual(len(sessions.search(self.s, "rotated")), 1)
        self.edit_hermes("""
            UPDATE messages SET active=0, compacted=0 WHERE id=2;
            INSERT INTO messages(session_id, role, content, timestamp, message_uid)
            SELECT session_id,role,content,timestamp,message_uid FROM messages WHERE id=2;
        """)
        self.sync()
        self.assertEqual(len(sessions.search(self.s, "drafting", harness="hermes")), 1)
        self.edit_hermes("DELETE FROM sessions WHERE id='hermes-ferry-001';")
        self.sync()
        self.assertEqual([h["session_id"] for h in sessions.search(self.s, "rotated")], ["hermes-ferry-002"])

    def test_forget_survives_hermes_rewriting_the_same_turns_under_new_ids(self):
        self.sync()
        sessions.forget(self.s, session_id="hermes-ferry-002")
        self.sync()
        self.edit_hermes("""
            CREATE TEMP TABLE copy AS SELECT * FROM messages WHERE session_id='hermes-ferry-002';
            DELETE FROM messages WHERE session_id='hermes-ferry-002';
            INSERT INTO messages(session_id,role,content,timestamp)
            SELECT session_id,role,content,timestamp FROM copy;
        """)
        self.sync()
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','new oriole',1768000201.0);""")
        self.sync()
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertEqual(len(sessions.search(self.s, "oriole")), 1)

    def test_forget_blocks_carried_hermes_copies_even_when_the_source_goes_offline(self):
        self.edit_hermes("""
            ALTER TABLE messages ADD COLUMN message_uid TEXT;
            UPDATE messages SET message_uid='private-handle-'||id;
            INSERT INTO messages(session_id, role, content, timestamp, message_uid)
            SELECT 'hermes-ferry-002',role,content,timestamp,message_uid FROM messages WHERE id=7;
        """)
        self.sync(only=["hermes"])
        offline = self.state.rename(self.state.with_suffix(".offline"))
        sessions.forget(self.s, session_id="hermes-ferry-001")
        offline.rename(self.state)
        self.edit_hermes("DELETE FROM sessions WHERE id='hermes-ferry-001';")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "rotated"))
        self.assertTrue(sessions.search(self.s, "puffin"))
        sessions.forget(self.s, harness="hermes")
        self.sync(only=["hermes"])
        self.assertEqual(len(sessions.search(self.s, "rotated")), 1)

    def test_legacy_hermes_bookmark_survives_second_reconciliation(self):
        self.sync(only=["hermes"])
        sessions.forget(self.s, session_id="hermes-ferry-002")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-001','user','interleaved entry',1768000200.0),
                                  ('hermes-ferry-002','user','retained oriole',1768000201.0),
                                  ('hermes-ferry-002','user','temporary snipe',1768000202.0);""")
        self.sync(only=["hermes"])
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET stamp=NULL, forgotten=NULL, forget_stamp=NULL")
            conn.execute("UPDATE past_messages SET source_id=NULL")
        self.sync(only=["hermes"])
        self.edit_hermes("DELETE FROM messages WHERE content='temporary snipe';")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertTrue(sessions.search(self.s, "oriole"))

    def _upgrade_with_hidden_prefix(self, *, branch=False):
        self.edit_hermes("ALTER TABLE messages ADD COLUMN active INTEGER DEFAULT 1;")
        if branch:
            self.edit_hermes("""
                ALTER TABLE messages ADD COLUMN message_uid TEXT;
                UPDATE messages SET message_uid='turn-'||id;
            """)
        self.sync(only=["hermes"])
        sessions.forget(self.s, session_id="hermes-ferry-002")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','retained oriole',1768000201.0);""")
        self.sync(only=["hermes"])
        self._legacy_hermes_index()
        self.edit_hermes("UPDATE messages SET active=0 WHERE content LIKE '%puffin%';")
        if branch:
            self.edit_hermes("""
                INSERT INTO messages(session_id,role,content,timestamp,message_uid)
                SELECT 'hermes-ferry-001',role,content,timestamp,message_uid
                FROM messages WHERE content LIKE '%puffin%';
            """)
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertTrue(sessions.search(self.s, "oriole"))

    def test_upgrade_remembers_an_inactive_forgotten_prefix_without_uids(self):
        self._upgrade_with_hidden_prefix()
        self.edit_hermes("UPDATE messages SET active=1;")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertTrue(sessions.search(self.s, "oriole"))

    def test_upgrade_blocks_a_live_copy_of_an_inactive_forgotten_turn_immediately(self):
        self._upgrade_with_hidden_prefix(branch=True)
        self.edit_hermes("DELETE FROM messages WHERE active=0;")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertTrue(sessions.search(self.s, "rotated"))

    def test_upgrade_does_not_forget_an_inactive_but_previously_indexed_turn(self):
        self.edit_hermes("ALTER TABLE messages ADD COLUMN active INTEGER DEFAULT 1;")
        self.sync(only=["hermes"])
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET stamp=NULL")
            conn.execute("UPDATE past_messages SET source_id=NULL")
        self.edit_hermes("UPDATE messages SET active=0 WHERE id=1;")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "plan", harness="hermes"))
        self.edit_hermes("UPDATE messages SET active=1;")
        self.sync(only=["hermes"])
        self.assertTrue(sessions.search(self.s, "plan", harness="hermes"))

    def _legacy_hermes_index(self):
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET stamp=NULL, forgotten=NULL, forget_stamp=NULL")
            conn.execute("UPDATE past_messages SET source_id=NULL, uid_key=NULL")
            conn.execute("DELETE FROM past_forgotten_uids")

    def test_legacy_non_dialogue_prefix_does_not_hide_turns_after_a_rewrite(self):
        # A tool result, an empty reply, injected user text and a summary.
        self.edit_hermes("DELETE FROM messages WHERE id IN (1,2);")
        self.sync(only=["hermes"])
        self._legacy_hermes_index()
        self.sync(only=["hermes"])
        self.assertTrue(sessions.search(self.s, "rotated"))
        self.edit_hermes("UPDATE messages SET id=id+100;")
        self.sync(only=["hermes"])
        self.assertTrue(sessions.search(self.s, "rotated"))

    def test_legacy_rewrite_before_upgrade_preserves_only_retained_turns(self):
        self.sync(only=["hermes"])
        sessions.forget(self.s, session_id="hermes-ferry-002")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','retained oriole',1768000201.0);""")
        self.sync(only=["hermes"])
        self._legacy_hermes_index()
        self.edit_hermes("UPDATE messages SET id=id+100;")
        self.sync(only=["hermes"])
        self.assertTrue(sessions.search(self.s, "rotated"))
        self.assertTrue(sessions.search(self.s, "oriole"))
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.edit_hermes("DELETE FROM messages WHERE id=102;")
        self.sync(only=["hermes"])
        self.assertTrue(sessions.search(self.s, "rotated"))
        self.assertFalse(sessions.search(self.s, "puffin"))

    def test_forget_covers_a_carried_turn_written_since_the_last_sync(self):
        self.edit_hermes("ALTER TABLE messages ADD COLUMN message_uid TEXT;")
        self.sync(only=["hermes"])
        self.edit_hermes("""
            INSERT INTO messages(session_id,role,content,timestamp,message_uid) VALUES
            ('hermes-ferry-001','user','unseen osprey',1768000201.0,'copy-me'),
            ('hermes-ferry-002','user','unseen osprey',1768000201.0,'copy-me');
        """)
        sessions.forget(self.s, session_id="hermes-ferry-001")
        self.edit_hermes("DELETE FROM sessions WHERE id='hermes-ferry-001';")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "osprey"))

    def test_backfill_hides_unsynced_copies_after_offline_forget(self):
        self.edit_hermes("""
            ALTER TABLE messages ADD COLUMN message_uid TEXT;
            UPDATE messages SET message_uid='msg-'||id;
        """)
        self.sync(only=["hermes"])
        self.edit_hermes("""
            INSERT INTO messages(session_id,role,content,timestamp,message_uid) VALUES
            ('hermes-ferry-001','user','new fulmar',1768000201.0,'copied'),
            ('hermes-ferry-002','user','new fulmar',1768000201.0,'copied'),
            ('hermes-ferry-002','user','Rotated',1768000202.0,'msg-7');
        """)
        offline = self.state.rename(self.state.with_suffix(".offline"))
        sessions.forget(self.s, session_id="hermes-ferry-001")
        offline.rename(self.state)
        self.sync(only=["hermes"])
        self.edit_hermes("DELETE FROM messages WHERE session_id='hermes-ferry-001';")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "fulmar"))

    def test_upgrade_backfills_uids_for_already_forgotten_sessions(self):
        self.edit_hermes("""
            ALTER TABLE messages ADD COLUMN message_uid TEXT;
            UPDATE messages SET message_uid='msg-'||id;
            INSERT INTO messages(session_id,role,content,timestamp,message_uid)
            SELECT 'hermes-ferry-002',role,content,timestamp,message_uid FROM messages WHERE id=7;
        """)
        self.sync(only=["hermes"])
        sessions.forget(self.s, session_id="hermes-ferry-001")
        self.sync(only=["hermes"])
        with self.s.transaction() as conn:
            conn.execute("DROP TABLE past_forgotten_uids")
            conn.execute("ALTER TABLE past_messages DROP COLUMN uid_key")
        self.sync(only=["hermes"])
        self.edit_hermes("DELETE FROM messages WHERE session_id='hermes-ferry-001';")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "rotated"))

    def test_legacy_symlink_home_can_append_and_prune(self):
        self.sync()
        claude = self.home / ".claude"
        target = claude.rename(self.home.with_name("external-claude"))
        claude.symlink_to(target, target_is_directory=True)
        linked = self.home.with_name("linked")
        linked.symlink_to(self.home, target_is_directory=True)
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET path=replace(path, ?, ?)", (str(self.home), str(linked)))
        with self.codex_path.open("a") as file:
            file.write(codex_msg("user", "avocet") + "\n")
        self.claude_path.unlink()
        self.sync()
        self.assertTrue(sessions.search(self.s, "avocet"))
        self.assertFalse(sessions.search(self.s, "lunar"))

    def test_header_only_rollout_does_not_prevent_pruning(self):
        self.sync()
        self.codex_path.with_name("rollout-legacy.jsonl").write_text('{"id":"old"}\n')
        self.codex_path.unlink()
        self.sync()
        self.assertFalse(sessions.search(self.s, "markup"))

    def test_pruning_before_a_legacy_upgrade_preserves_unseen_prefix(self):
        self.sync()
        sessions.forget(self.s, session_id="codex-ferry-001")
        with self.codex_path.open("a") as file:
            file.write(codex_msg("user", "new curlew") + "\n")
        self.sync()
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET forgotten=NULL, stamp=NULL, forget_stamp=NULL WHERE harness='codex'")
        body = self.codex_path.read_bytes()
        self.codex_path.unlink()
        self.sync()
        self.codex_path.write_bytes(body)
        self.sync()
        self.assertFalse(sessions.search(self.s, "markup"))

    def test_hermes_cleared_body_retires_the_old_citation(self):
        self.sync(only=["hermes"])
        self.edit_hermes("UPDATE messages SET content='' WHERE id=2;")
        self.sync(only=["hermes"])
        self.assert_retired("drafting", "session://hermes/hermes-ferry-001#1")
        self.edit_hermes("UPDATE messages SET content='A replacement ibis entry' WHERE id=2;")
        self.sync(only=["hermes"])
        self.assert_retired("drafting", "session://hermes/hermes-ferry-001#1")
        self.assertEqual(len(sessions.search(self.s, "ibis")), 1)

    def test_rewound_request_does_not_link_a_confirmation_to_an_older_exchange(self):
        self.edit_hermes("""
            ALTER TABLE messages ADD COLUMN active INTEGER DEFAULT 1;
            ALTER TABLE messages ADD COLUMN compacted INTEGER DEFAULT 0;
            INSERT INTO messages(session_id, role, content, timestamp) VALUES
                ('hermes-ferry-002', 'user', 'Switch to SQLite.', 1768000200),
                ('hermes-ferry-002', 'assistant', 'Applied OPS-842.', 1768000201);
        """)
        self.sync(only=["hermes"])
        sessions.record(self.s, harness="codex", session_id="draft", path="", project=CWD,
                        messages=[{"role": "user", "at": 10, "text": "Billing migration OPS-842."}])
        server = self.mcp()
        args = dict(op="recall", query="billing", project=CWD)
        _, data = server.call_tool("memory_sessions", args)
        ref = next(hit["ref"] for hit in data["sessions"] if hit["snippet"] == "Switch to SQLite.")
        self.edit_hermes("UPDATE messages SET active=0 WHERE content='Switch to SQLite.'")
        self.sync(only=["hermes"])
        with self.assertRaisesRegex(ValueError, "no such session"):
            sessions.show(self.s, ref)
        body, _ = server.call_tool("memory_sessions", args)
        self.assertIn("Applied OPS-842.", body)
        self.assertNotIn("SQLite", body)
        self.assertNotIn("puffin", body)

    def test_hermes_rewind_without_id_change_then_append(self):
        self.edit_hermes("""
            ALTER TABLE messages ADD COLUMN active INTEGER DEFAULT 1;
            ALTER TABLE messages ADD COLUMN compacted INTEGER DEFAULT 0;
        """)
        self.sync()
        self.edit_hermes("""
            UPDATE messages SET active=0 WHERE id IN (7,8);
            UPDATE messages SET active=0, compacted=1 WHERE id=9;
        """)
        self.sync()
        self.assert_retired("rotated", "session://hermes/hermes-ferry-001#2")
        self.assert_retired("schedule", "session://hermes/hermes-ferry-002#0")
        kept = sessions.show(self.s, "session://hermes/hermes-ferry-002")
        self.assertEqual([m["seq"] for m in kept["messages"]], [1])
        self.assertIsNone(kept["session"]["title"])
        self.assertEqual(kept["session"]["started_at"], 1768000102.0)
        self.edit_hermes("""
            INSERT INTO messages(session_id,role,content,timestamp)
            VALUES('hermes-ferry-001','user','replacement sandbar',1768000200.0);
        """)
        self.assertEqual(self.sync()["messages"], 1)
        self.assert_retired("rotated", "session://hermes/hermes-ferry-001#2")
        self.assertTrue(sessions.search(self.s, "sandbar"))
        self.assertEqual(self.sync()["messages"], 0)

    def test_scope_excludes_missing_directories_other_homes_and_recorded_rows(self):
        self.sync()
        other = self.home.with_name("home-extra")
        path = other / ".claude/projects/other/session.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(claude_line(sessionId="other", type="user", message={"content": "oystercatcher"}) + "\n")
        sessions.sync(self.s, home=other, only=["claude-code"])
        path.unlink()
        sessions.record(self.s, harness="claude-code", session_id="recorded",
                        path=str(self.claude_path.with_name("recorded.jsonl")),
                        messages=[{"role": "user", "text": "curlew"}])
        self.claude_path.parent.rename(self.home / "offline")
        self.codex_path.unlink()
        self.sync(only=[])
        self.sync(only=["claude-code"])
        for term in ("oystercatcher", "curlew", "lunar", "markup"):
            self.assertTrue(sessions.search(self.s, term))
        sessions.sync(self.s, home=other, only=["claude-code"])
        self.assert_retired("oystercatcher", "session://claude-code/other#0")
        self.assertTrue(sessions.search(self.s, "curlew"))

    def test_missing_home_and_unreadable_sources_preserve_previous_snapshot(self):
        self.sync()
        offline = self.home.rename(self.home.with_name("offline"))
        self.sync()
        sessions.refresh(self.s, max_age=0)
        offline.rename(self.home)
        self.codex_path.write_bytes(b'{incomplete')
        self.state.write_bytes(b"not sqlite")
        with patch.object(sessions, "_files", side_effect=PermissionError):
            self.sync(only=["claude-code"])
        result = self.sync(only=["codex", "hermes"])
        for h in ("codex", "hermes"):
            self.assertEqual(result["harnesses"][h]["unreadable"], 1)
        for term in ("lunar", "markup", "puffin"):
            self.assertTrue(sessions.search(self.s, term))

    def test_archive_move_can_retract_a_tail_and_preserves_the_survivor(self):
        self.state.unlink()
        self.sync()
        archive = self.home / ".codex/archived_sessions/rollout-archived.jsonl"
        archive.parent.mkdir()
        self.codex_path.rename(archive)
        archive.write_text("\n".join(codex_file().splitlines()[:5]) + "\n")
        self.sync()
        self.assert_retired("glyphs", "session://codex/codex-ferry-001#1")
        self.assertEqual(sessions.search(self.s, "markup")[0]["ref"], "session://codex/codex-ferry-001#0")
        with archive.open("a") as f:
            f.write(codex_msg("assistant", "new estuary note") + "\n")
        self.assertEqual(self.sync()["messages"], 1)
        self.assert_retired("glyphs", "session://codex/codex-ferry-001#1")
        archive.unlink()
        sessions.refresh(self.s, max_age=0)
        self.assert_retired("estuary", "session://codex/codex-ferry-001#2")

    def test_growth_after_an_early_edit_retires_the_original_quote(self):
        original = codex_file() + codex_msg("assistant", "unchanged " * 600) + "\n"
        self.codex_path.write_text(original)
        self.sync()
        old = sessions.search(self.s, "markup")[0]["ref"]
        self.codex_path.write_text(original.replace("markup", "syntax") + codex_msg("user", "appendix") + "\n")
        self.assertEqual(self.sync()["harnesses"]["codex"]["unreadable"], 0)
        self.assert_retired("markup", old)
        self.assertTrue(sessions.search(self.s, "syntax"))
        self.assertTrue(sessions.search(self.s, "appendix"))

    def test_replaced_and_restored_transcript_does_not_retarget_old_refs(self):
        self.sync()
        old = "session://codex/codex-ferry-001#0"
        self.codex_path.write_text(codex_file().replace("markup", "syntax") + codex_msg("user", "hello") + "\n")
        self.sync()
        self.assert_retired("markup", old)
        ref = sessions.search(self.s, "syntax")[0]["ref"]
        self.codex_path.unlink()
        self.sync()
        self.codex_path.write_text(codex_file())
        self.sync()
        self.assert_retired("syntax", ref)
        self.assertTrue(sessions.search(self.s, "markup"))

    def test_forget_survives_growth_removal_and_shorter_archived_copy(self):
        self.sync()
        sessions.forget(self.s, session_id="codex-ferry-001")
        with self.codex_path.open("a") as f:
            f.write(codex_msg("user", "grebe") + "\n")
        self.sync()
        self.assertTrue(sessions.search(self.s, "grebe"))
        self.codex_path.unlink()
        self.sync()
        self.assertFalse(sessions.search(self.s, "grebe"))
        copy = self.home / ".codex/archived_sessions/rollout-restored.jsonl"
        copy.parent.mkdir()
        copy.write_text("\n".join(codex_file().splitlines()[:5]) + "\n")
        self.sync()
        self.assertFalse(sessions.search(self.s, "markup"))
        copy.write_text(codex_file() + codex_msg("user", "avocet") + "\n")
        self.sync()
        self.assertTrue(sessions.search(self.s, "avocet"))
        self.assert_retired("markup", "session://codex/codex-ferry-001#0")

    def test_forget_while_offline_skips_the_unsynced_prefix(self):
        self.sync()
        with self.codex_path.open("a") as f:
            f.write(codex_msg("user", "lapwing") + "\n")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','plover',1768000200.0);""")
        offline = self.home.rename(self.home.with_name("offline"))
        for sid in ("codex-ferry-001", "hermes-ferry-002"):
            sessions.forget(self.s, session_id=sid)
        offline.rename(self.home)
        self.sync()
        self.assertFalse(sessions.search(self.s, "lapwing"))
        self.assertFalse(sessions.search(self.s, "plover"))
        with self.codex_path.open("a") as f:
            f.write(codex_msg("user", "redshank") + "\n")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','willet',1768000201.0);""")
        self.assertEqual(self.sync()["messages"], 2)
        self.assertTrue(sessions.search(self.s, "redshank"))
        self.assertTrue(sessions.search(self.s, "willet"))

    def test_hermes_forget_survives_post_forget_rewind_and_restoration(self):
        self.sync()
        sessions.forget(self.s, session_id="hermes-ferry-002")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','sanderling',1768000200.0);""")
        self.sync()
        self.assertTrue(sessions.search(self.s, "sanderling"))
        self.edit_hermes("DELETE FROM messages WHERE session_id='hermes-ferry-002';")
        self.sync()
        self.assertFalse(sessions.search(self.s, "sanderling"))
        self.state.unlink()
        hermes_state_db(self.state)
        self.sync()
        self.assert_retired("puffin", "session://hermes/hermes-ferry-002#0")

    def test_hermes_rewind_and_append_in_one_snapshot_read_only_changed_bodies(self):
        self.sync()
        self.edit_hermes("""
            DELETE FROM messages WHERE id=7;
            INSERT INTO messages(session_id,role,content,timestamp)
            VALUES('hermes-ferry-001','user','replacement tern',1768000200.0);
        """)
        with patch.object(sessions, "_clean", wraps=sessions._clean) as clean:
            self.assertEqual(self.sync()["messages"], 1)
            self.assertFalse(any("puffin" in call.args[0] for call in clean.call_args_list))
            clean.reset_mock()
            self.assertEqual(self.sync()["messages"], 0)
            clean.assert_not_called()
        self.assert_retired("rotated", "session://hermes/hermes-ferry-001#2")
        self.assertTrue(sessions.search(self.s, "tern"))

    def test_hermes_profile_isolated_from_main_db(self):
        profile = self.state.parent / "profiles/other/state.db"
        profile.parent.mkdir(parents=True)
        hermes_state_db(profile)
        self.edit_hermes("DELETE FROM sessions WHERE id='hermes-ferry-002';")
        self.sync()
        self.edit_hermes("DELETE FROM messages;")
        self.sync()
        self.assertTrue(sessions.search(self.s, "puffin"))
        # This second source really does still contain the first conversation.
        self.assertEqual(len(sessions.search(self.s, "rotated")), 1)
        self.assertTrue(all(r["path"] == str(profile) for r in
                            self.s._q("SELECT path FROM past_sessions WHERE harness='hermes'")))

    def test_hermes_identical_turns_retain_source_identity(self):
        self.edit_hermes("""
            INSERT INTO messages(session_id,role,content,timestamp)
            SELECT session_id,role,content,timestamp FROM messages WHERE id=7;
        """)
        self.sync()
        self.edit_hermes("DELETE FROM messages WHERE id=7;")
        self.sync()
        hits = sessions.search(self.s, "rotated")
        self.assertEqual([h["ref"] for h in hits], ["session://hermes/hermes-ferry-001#3"])
        with self.assertRaises(ValueError):
            sessions.show(self.s, "session://hermes/hermes-ferry-001#2")

    def test_forget_does_not_replay_bytes_shifted_by_a_rewrite(self):
        self.sync()
        sessions.forget(self.s, session_id="codex-ferry-001")
        self.codex_path.write_text('{"padding":"' + 'p' * 2000 + '"}\n' + codex_file())
        self.sync()
        self.assert_retired("markup", "session://codex/codex-ferry-001#0")
        with self.codex_path.open("a") as f:
            f.write(codex_msg("user", "avocet") + "\n")
        self.sync()
        self.assertTrue(sessions.search(self.s, "avocet"))

    def test_hermes_rechecks_shared_alias_after_retarget(self):
        self.sync(only=["hermes"])
        alias = self.home / "legacy.db"
        alias.symlink_to(self.home / "offline.db")
        with self.s.transaction() as conn:
            conn.execute("UPDATE past_sessions SET path=? WHERE harness='hermes'", (str(alias),))
        self.edit_hermes("DELETE FROM sessions;")
        with patch.object(sessions, "_source_path", wraps=sessions._source_path) as resolve:
            self.sync(only=["hermes"])
            self.assertEqual([args[0] for args, _ in resolve.call_args_list].count(alias), 1)
        self.assertTrue(sessions.search(self.s, "puffin"))
        self.assertTrue(sessions.search(self.s, "rotated"))

        alias.unlink()
        alias.symlink_to(self.state)
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertFalse(sessions.search(self.s, "rotated"))

    def test_hermes_forget_survives_profile_move(self):
        self.sync(only=["hermes"])
        sessions.forget(self.s, session_id="hermes-ferry-002")
        moved = self.state.parent / "profiles/other/state.db"
        moved.parent.mkdir(parents=True)
        self.state = self.state.rename(moved)
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','new oriole',1768000201.0);""")
        self.sync(only=["hermes"])
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertTrue(sessions.search(self.s, "oriole"))

    def test_hermes_unchanged_profile_move_then_delete(self):
        self.sync()
        moved = self.state.parent / "profiles/other/state.db"
        moved.parent.mkdir(parents=True)
        self.state = self.state.rename(moved)
        self.sync()
        self.edit_hermes("DELETE FROM messages WHERE session_id='hermes-ferry-002';")
        self.sync()
        self.assert_retired("puffin", "session://hermes/hermes-ferry-002#0")

    def test_upgrade_with_a_legacy_bookmark_and_post_forget_appends(self):
        self.sync()
        for sid in ("claude-ferry-001", "codex-ferry-001", "hermes-ferry-002"):
            sessions.forget(self.s, session_id=sid)
        with self.codex_path.open("a") as f:
            f.write(codex_msg("user", "postforget avocet") + "\n")
        self.edit_hermes("""INSERT INTO messages(session_id,role,content,timestamp)
                            VALUES('hermes-ferry-002','user','postforget willet',1768000201.0);""")
        self.sync()
        # The old schema kept just the current offset, even after a later append.
        with self.s.transaction() as conn:
            conn.execute("DROP TABLE past_retired")
            conn.execute("ALTER TABLE past_messages DROP COLUMN source_id")
            for col in ("forgotten", "forget_stamp", "stamp"):
                conn.execute(f"ALTER TABLE past_sessions DROP COLUMN {col}")
        archive = self.home / ".codex/archived_sessions/rollout-moved.jsonl"
        archive.parent.mkdir()
        self.codex_path.rename(archive)
        self.claude_path.write_text(claude_file().splitlines()[0] + "\n")
        self.edit_hermes("DELETE FROM messages WHERE id=7;")
        sessions.refresh(self.s, max_age=0)
        self.assert_retired("rotated", "session://hermes/hermes-ferry-001#2")
        self.assertFalse(sessions.search(self.s, "puffin"))
        self.assertFalse(sessions.search(self.s, "markup"))
        self.assertFalse(sessions.search(self.s, "chapter"))
        self.assertEqual(len(sessions.search(self.s, "postforget")), 2)
        self.assertEqual(self.sync()["messages"], 0)

    def test_refresh_cannot_restore_opt_in_after_owner_forgets_harness(self):
        self.sync(only=["codex"])
        original = sessions._files

        def forget_during_discovery(home, harness):
            sessions.forget(self.s, harness=harness)
            return original(home, harness)

        with patch.object(sessions, "_files", side_effect=forget_during_discovery):
            sessions.refresh(self.s, max_age=0)
        self.assertIsNone(sessions.refresh(self.s, max_age=0))
        self.assertFalse(sessions.recent(self.s))
        self.assertFalse(self.s._q("SELECT * FROM past_retired"))

    def test_empty_transcript_can_grow_again_without_reusing_a_ref(self):
        self.sync()
        self.claude_path.write_bytes(b"")
        self.sync()
        self.assert_retired("lunar", "session://claude-code/claude-ferry-001#2")
        self.claude_path.write_text(claude_line(type="user", message={"content": "kingfisher"}) + "\n")
        self.sync()
        self.assertTrue(sessions.search(self.s, "kingfisher"))
        with self.assertRaises(ValueError):
            sessions.show(self.s, "session://claude-code/claude-ferry-001#0")

    def test_reusing_a_path_preserves_the_original_forget_boundary(self):
        self.sync()
        sessions.forget(self.s, session_id="codex-ferry-001")
        self.codex_path.write_text(codex_file().replace("codex-ferry-001", "codex-other-002")
                                   .replace("markup", "whistler"))
        self.sync()
        self.assertTrue(sessions.search(self.s, "whistler"))
        self.codex_path.write_text(codex_file() + codex_msg("user", "turnstone") + "\n")
        self.sync()
        self.assertTrue(sessions.search(self.s, "turnstone"))
        self.assertFalse(sessions.search(self.s, "whistler"))
        self.assertFalse(sessions.search(self.s, "markup"))


class RefreshTests(Base):
    def setUp(self):
        super().setUp()
        sessions._REFRESHED.clear()

    def add_claude_file(self, session_id, text):
        path = self.home / ".claude/projects/-work-ferry-guide" / f"{session_id}.jsonl"
        path.write_text(claude_line(sessionId=session_id, type="user", message={"content": text}) + "\n")
        return path

    def test_refresh_indexes_new_files_then_throttles(self):
        self.sync()
        self.add_claude_file("claude-ferry-002", "late talk about cormorant ferry fares")
        res = sessions.refresh(self.s, max_age=0)
        self.assertIsNotNone(res)
        self.assertEqual(res["messages"], 1)
        self.assertTrue(sessions.search(self.s, "cormorant ferry fares"))
        self.assertIsNone(sessions.refresh(self.s, max_age=60))

    def test_refresh_without_sources_is_a_noop(self):
        self.assertIsNone(sessions.refresh(self.s, max_age=0))
        with self.s._snapshot() as conn:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        self.assertNotIn("past_sessions", names)
        self.assertNotIn("past_sources", names)

    def test_refresh_ignores_record_only_and_read_only_stores(self):
        sessions.record(self.s, harness="claude-code", session_id="r1", path="demo/r1",
                        messages=[{"role": "user", "at": 1.0, "text": "recorded oystercatcher line"}])
        self.assertIsNone(sessions.refresh(self.s, max_age=0))
        ro = MemoryStore(self.db, read_only=True)
        self.addCleanup(ro.close)
        self.assertIsNone(sessions.refresh(ro, max_age=0))

    def test_refresh_after_forget_all_is_a_noop(self):
        self.sync()
        sessions.forget(self.s, all=True)
        self.assertIsNone(sessions.refresh(self.s, max_age=0))

    def test_mcp_search_refreshes_for_owner_but_not_for_denied_client(self):
        self.sync()
        self.add_claude_file("claude-ferry-002", "late talk about cormorant ferry fares")
        _, data = self.mcp().call_tool("memory_sessions", {"op": "search", "query": "cormorant"})
        self.assertTrue(data["sessions"])

        self.add_claude_file("claude-ferry-003", "even later talk about guillemot fares")
        C.grant(self.s, "agent-z", "project/unrelated")
        _, data = self.mcp("agent-z").call_tool("memory_sessions", {"op": "search", "query": "guillemot"})
        self.assertEqual(data["sessions"], [])
        self.assertEqual(sessions.search(self.s, "guillemot"), [])

    def test_refresh_only_when_the_caller_reads_the_target_harness(self):
        self.sync()
        self.add_claude_file("claude-ferry-002", "late talk about cormorant ferry fares")
        sessions._REFRESHED.clear()
        C.grant(self.s, "agent-y", "sessions/codex")
        srv = self.mcp("agent-y")
        with self.assertRaises(ValueError):  # a claude ref from a codex-only client: no sync, no leak
            srv.call_tool("memory_sessions",
                          {"op": "show", "ref": "session://claude-code/claude-ferry-001"})
        with self.assertRaises(ValueError):  # a conflicting harness arg cannot widen the call
            srv.call_tool("memory_sessions",
                          {"op": "show", "ref": "session://claude-code/claude-ferry-001",
                           "harness": "codex"})
        self.assertEqual(sessions.search(self.s, "cormorant"), [])
        srv.call_tool("memory_sessions", {"op": "search", "query": "tide", "harness": "codex"})
        self.assertTrue(sessions.search(self.s, "cormorant"))

    def test_refresh_reservation_is_atomic_across_threads(self):
        self.sync()
        sessions._REFRESHED.clear()
        real, calls = sessions.sync, []
        barrier = threading.Barrier(3)

        def go():
            barrier.wait()
            sessions.refresh(self.s, max_age=60)

        with patch.object(sessions, "sync",
                          side_effect=lambda *a, **k: (calls.append(1), real(*a, **k))[1]):
            threads = [threading.Thread(target=go) for _ in range(2)]
            for th in threads:
                th.start()
            barrier.wait()
            for th in threads:
                th.join()
        self.assertEqual(len(calls), 1)

    def test_refresh_returns_none_when_the_store_is_busy(self):
        self.sync()
        with patch.object(sessions, "sync", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertIsNone(sessions.refresh(self.s, max_age=0))
        self.assertTrue(sessions.search(self.s, "tide"))

    def test_forget_harness_stops_refresh_and_forget_session_keeps_a_bookmark(self):
        self.sync()
        sessions.forget(self.s, harness="claude-code")
        self.add_claude_file("claude-ferry-002", "late talk about cormorant ferry fares")
        sessions.refresh(self.s, max_age=0)
        self.assertFalse(any(h["harness"] == "claude-code"
                             for h in sessions.search(self.s, "cormorant")))
        self.assertFalse(any(r["harness"] == "claude-code" for r in sessions.recent(self.s)))

        removed = sessions.forget(self.s, session_id="codex-ferry-001")
        self.assertEqual(removed, 1)
        sessions.refresh(self.s, max_age=0)
        sessions.sync(self.s, home=self.home)
        self.assertEqual(sessions.search(self.s, "glyphs"), [])
        with self.s._snapshot() as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM past_sessions WHERE session_id='codex-ferry-001'"
                " AND messages=0 AND title IS NULL").fetchone()[0], 1)
        with self.assertRaises(_Rollback), self.s.transaction() as conn:
            conn.execute("INSERT INTO past_messages_fts(past_messages_fts)"
                         " VALUES('integrity-check')")
            raise _Rollback()
        with self.assertRaises(ValueError):
            sessions.show(self.s, "session://codex/codex-ferry-001")
        # only text appended after the forget is indexed on later syncs
        with open(self.codex_path, "a") as f:
            f.write(codex_msg("assistant", "Later note on whimbrel flights", "2026-01-11T09:00:00Z") + "\n")
        sessions.sync(self.s, home=self.home)
        hits = sessions.search(self.s, "whimbrel")
        self.assertEqual(len(hits), 1)
        self.assertEqual(sessions.search(self.s, "glyphs"), [])

    def test_forget_session_skips_unsynced_tail_and_keeps_bookmark(self):
        self.sync()
        with open(self.codex_path, "a") as f:  # partial line: text written, not yet parseable
            f.write('{"type": "response_item", "timestamp": "2026-01-11T09:00:00Z", '
                    '"payload": {"type": "message", "role": "assistant", '
                    '"content": [{"type": "output_text", "text": "pre-forget whimbrel draft')
        sessions.forget(self.s, session_id="codex-ferry-001")
        sessions.sync(self.s, home=self.home)
        self.assertEqual(sessions.search(self.s, "whimbrel"), [])
        with open(self.codex_path, "a") as f:
            f.write('"}]}}\n'  # completing the pre-forget line must not resurrect it
                    + codex_msg("assistant", "post-forget whimbrel final", "2026-01-11T10:00:00Z") + "\n")
        sessions.sync(self.s, home=self.home)
        hits = sessions.search(self.s, "whimbrel")
        self.assertEqual(len(hits), 1)
        self.assertIn("final", hits[0]["snippet"])

    def test_forget_session_id_covers_every_harness(self):
        self.codex_path.write_text(codex_file().replace("codex-ferry-001", "claude-ferry-001"))
        self.sync()
        self.assertEqual(sessions.forget(self.s, session_id="claude-ferry-001"), 2)
        self.assertFalse(self.s._q("SELECT 1 FROM past_messages"))
        self.assertEqual([r["messages"] for r in
                          self.s._q("SELECT messages FROM past_sessions")], [0, 0])

    def test_forget_hermes_session_keeps_offset(self):
        (self.home / ".hermes").mkdir()
        hermes_state_db(self.home / ".hermes/state.db")
        self.sync()
        conn = sqlite3.connect(self.home / ".hermes/state.db")  # written before the forget
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp)"
                     " VALUES('hermes-ferry-001', 'user', 'pre-forget turnstone draft', 1768000299.0)")
        conn.commit(); conn.close()
        self.assertEqual(sessions.forget(self.s, session_id="hermes-ferry-001"), 1)
        sessions.sync(self.s, home=self.home)
        self.assertEqual(sessions.search(self.s, "appendix"), [])
        self.assertEqual(sessions.search(self.s, "turnstone"), [])
        conn = sqlite3.connect(self.home / ".hermes/state.db")
        conn.execute("INSERT INTO messages(session_id, role, content, timestamp)"
                     " VALUES('hermes-ferry-001', 'user', 'post-forget turnstone nests', 1768000300.0)")
        conn.commit(); conn.close()
        sessions.sync(self.s, home=self.home)
        hits = sessions.search(self.s, "turnstone")
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0]["ref"].startswith("session://hermes/hermes-ferry-001"))
        self.assertIn("post-forget", hits[0]["snippet"])
        self.assertEqual(sessions.search(self.s, "appendix"), [])

    def test_resync_fast_path_skips_unchanged_files(self):
        self.sync()
        second = self.sync()
        self.assertEqual(second["messages"], 0)
        with patch.object(sessions, "_index_file", side_effect=AssertionError("reopened")):
            self.assertEqual(self.sync(), second)


if __name__ == "__main__":
    unittest.main()
