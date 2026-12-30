"""Bound the SQLite work for small reads without depending on machine speed."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from teresis import MemoryStore


class IndexedReads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "memory.db"
        self.s = MemoryStore(self.db, embedder=None, reranker=None, clock=lambda: 10_000)
        self.addCleanup(self.s.close)

    def test_timeline_orders_ties_and_skips_hidden_rows_on_both_sides(self):
        self.s.import_([
            {"id": mid, "scope": "user", "content": f"Entry {mid}", "created_at": 100, **attrs}
            for mid, attrs in (
                ("a", {}), ("b", {"expires_at": 101}), ("c", {}), ("d", {"scope": "other"}),
                ("e", {}), ("f", {"deleted_at": 101}), ("g", {"superseded_by": "h"}), ("h", {}),
            )
        ])
        got = self.s.timeline("e", before=2, after=1)
        self.assertEqual([m.id for m in got], ["a", "c", "e", "h"])
        self.assertEqual([m.id for m in self.s.timeline("e", before=0, after=0)], ["e"])

    def test_small_window_and_warm_recall_skip_unrelated_rows(self):
        s = self.s
        s.import_({"id": f"r{i}", "scope": "logs", "content": f"Daily record {i}", "created_at": i + 1}
                  for i in range(3000))
        s.remember("Atlantic dolphins", scope="user", key="topic")
        s.recall("dolphins", scope="user", touch=False)

        # Interrupt after 10,000 VM instructions. Even a single table scan on
        # this fixture exceeds that, while the two index seeks take far less.
        for action, expected in (
            (lambda: s.timeline("r1500", before=1, after=1), ["Daily record 1499", "Daily record 1500", "Daily record 1501"]),
            (lambda: s.recall(scope="logs", as_of=1, k=1), ["Daily record 0"]),
            (lambda: s.recall(scope="logs", as_of=2500, since=1, k=1), ["Daily record 2499"]),
            (lambda: s.recall("dolphins", scope="user", touch=False), ["Atlantic dolphins"]),
        ):
            with self.subTest(expected=expected):
                s._conn.set_progress_handler(lambda: 1, 10_000)
                try:
                    self.assertEqual([m.content for m in action()], expected)
                finally:
                    s._conn.set_progress_handler(None, 0)

    def test_current_key_lookup_skips_retired_versions(self):
        s = self.s
        s.import_({"id": f"v{i}", "scope": "project/a", "key": "port",
                   "content": f"Port {i}", "created_at": i + 1,
                   "superseded_by": f"v{i + 1}" if i < 1000 else None}
                  for i in range(1001))
        s.remember("Port 5500", scope="project/b", key="port")
        with MemoryStore(self.db, embedder=None, reranker=None) as reader:
            reader._conn.set_progress_handler(lambda: 1, 3000)
            try:
                self.assertEqual(reader.resolve_uri("memory://project/a/port").id, "v1000")
            finally:
                reader._conn.set_progress_handler(None, 0)
            self.assertEqual(len(reader.history(scope="project/a", key="port")), 1001)

    def test_keyed_facts_merge_inherited_scopes_before_limit(self):
        s = self.s
        s.import_({"id": f"r{i:04}", "scope": "project", "content": f"Reading {i}",
                   "key": f"item.{i}", "created_at": i + 1} for i in range(3000))
        s.import_({"id": mid, "scope": "project/a", "content": mid, "key": mid,
                   "created_at": 3000, **attrs} for mid, attrs in (
                       ("a", {}), ("b", {"scope": "global"}), ("c", {"scope": "user"}),
                       ("d", {"kind": "episode"}), ("e", {"kind": "candidate"}),
                       ("f", {"expires_at": 5000}), ("g", {"deleted_at": 4000}),
                       ("h", {"superseded_by": "a"}), ("i", {"scope": "private"}),
                       ("j", {"key": None}), ("k", {"scope": "user"})))

        def read(limit):
            return [m.id for m in s.keyed_facts(["project/a", "project", "user"], limit=limit,
                                                shadowed_user_keys=["c"])]

        expected = ["a", "b", "k", "r2999", "r2998"]
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            self.assertEqual(read(5), expected)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertEqual(read(0), [])
        self.assertEqual(read(-1)[:5], expected)
        self.assertEqual([m.id for m in s.keyed_facts(["user"] + [f"s{i}" for i in range(16)],
                                                     inherit=False, shadowed_user_keys=["c"])], ["k"])
        s._conn.execute("DROP INDEX ix_mem_keyed_facts")
        s._conn.execute("DROP INDEX ix_mem_timeline")
        self.assertEqual(read(5), expected)

    def test_keyed_facts_skip_unkeyed_conversation(self):
        s = self.s
        s.import_({"id": str(i), "scope": "project", "content": f"Conversation {i}",
                   "kind": "episode", "created_at": i + 1} for i in range(3000))
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                if not indexed:
                    # Leave the timeline index in place, as on older stores.
                    s._conn.execute("DROP INDEX ix_mem_keyed_facts")
                s._conn.set_progress_handler(lambda: 1, 10_000)
                try:
                    self.assertEqual(s.keyed_facts("project/a"), [])
                finally:
                    s._conn.set_progress_handler(None, 0)

    def test_keyed_facts_respect_peer_commits_and_outer_snapshot(self):
        s = self.s
        with MemoryStore(self.db, embedder=None, reranker=None, clock=s.clock) as writer:
            def read():
                return [m.content for m in s.keyed_facts("project/a", limit=1)]

            with s._snapshot():
                self.assertEqual(read(), [])
                writer.set_block("status", "Ready", scope="project")
                self.assertEqual(read(), [])
            self.assertEqual(read(), ["Ready"])
            with writer._write():
                writer.set_block("status", "Shipped", scope="project")
                self.assertEqual(read(), ["Ready"])
            self.assertEqual(read(), ["Shipped"])

    def test_restricted_stats_skip_unreadable_rows(self):
        s = self.s
        s.import_({"id": str(i), "scope": "private", "content": f"Log {i}", "created_at": i + 1}
                  for i in range(3000))
        s.import_({"id": mid, "scope": "shared", "content": mid, "created_at": 1, **attrs}
                  for mid, attrs in (("current", {}), ("expired", {"expires_at": 100}),
                                     ("old", {"superseded_by": "current"}), ("gone", {"deleted_at": 100})))
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            stats = s.stats(lambda scope: scope == "shared")
            self.assertEqual(s.stats(lambda scope: False)["total"], 0)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertEqual(stats["scopes"], {"shared": 2})
        self.assertEqual([stats[k] for k in ("total", "active", "deleted", "superseded")], [4, 1, 1, 1])
        s._conn.execute("DROP INDEX ix_mem_hash")
        self.assertEqual(s.stats(lambda scope: scope == "shared"), stats)

    def test_repeated_stats_recheck_visibility_and_return_fresh_results(self):
        s = self.s
        s.import_({"id": str(i), "scope": "shared", "content": f"Log {i}", "created_at": i + 1}
                  for i in range(1000))
        s.remember("Private fact", scope="private")
        visible = {"shared"}

        def read():
            return s.stats(visible.__contains__)

        expected = read()
        changed = read()
        changed["total"] = 0
        changed["scopes"].clear()
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            self.assertEqual(read(), expected)
        finally:
            s._conn.set_progress_handler(None, 0)
        visible.clear()
        self.assertEqual(read()["total"], 0)
        visible.add("private")
        self.assertEqual(read()["scopes"], {"private": 1})
        s._conn.execute("DROP TABLE vectors")
        with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
            read()

    def test_repeated_stats_expiry_writes_and_rollback(self):
        s = self.s
        s.import_([{"id": "a", "scope": "shared", "content": "Timed", "created_at": 1,
                    "expires_at": 10001}])

        def read():
            return s.stats(lambda scope: scope == "shared")["active"]

        self.assertEqual(read(), 1)
        s.clock = lambda: 10001
        self.assertEqual(read(), 0)
        s.clock = lambda: 10000
        self.assertEqual(read(), 1)
        with self.assertRaisesRegex(ValueError, "rollback"):
            with s.transaction() as c:
                c.execute("UPDATE memories SET deleted_at=2")
                self.assertEqual(read(), 0)
                raise ValueError("rollback")
        self.assertEqual(read(), 1)
        s.remember("Local record", scope="shared")
        self.assertEqual(read(), 2)
        with MemoryStore(self.db, embedder=None, reranker=None) as peer:
            peer.remember("Peer record", scope="shared")
            self.assertEqual(read(), 3)

    def test_restricted_stats_keep_scopes_past_the_seek_limit(self):
        self.s.import_({"id": str(i), "scope": f"s{i:03}", "content": f"Log {i}", "created_at": i + 1}
                       for i in range(513))
        stats = self.s.stats(lambda scope: scope in ("s000", "s512"))
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["scopes"], {"s000": 1, "s512": 1})

    def test_older_database_is_readable_during_index_install_and_on_reopen(self):
        hit = self.s.remember("Dolphin survey").id
        self.s.close()
        owner = sqlite3.connect(self.db, isolation_level=None)
        self.addCleanup(owner.close)
        owner.execute("DROP INDEX ix_mem_timeline")
        owner.execute("BEGIN IMMEDIATE")
        with MemoryStore(self.db, busy_timeout=0, embedder=None, reranker=None) as busy:
            self.assertEqual([m.content for m in busy.timeline(hit)], ["Dolphin survey"])
        owner.rollback()
        with MemoryStore(self.db, embedder=None, reranker=None) as reopened:
            self.assertEqual([m.content for m in reopened.timeline(hit)], ["Dolphin survey"])
            self.assertIn("ix_mem_timeline", {r[1] for r in owner.execute("PRAGMA index_list(memories)")})

    def test_correction_window_keeps_insertion_order_for_a_tied_import(self):
        s = self.s
        s.import_({"id": f"m{i:04}", "scope": "global", "kind": "preference", "created_at": 100,
                   "content": f"Reading page {i}" if i else "My editor is Vim."} for i in range(501))
        update = s.remember("Actually my editor is Helix, not Vim.")
        self.assertEqual(s.get("m0000").meta.get("corrected_by"), update.id)
        self.assertEqual(s.get(update.id).meta["conflicts_with"], ["m0000"])

    def test_relation_page_merges_live_rows_without_scanning_the_whole_chain(self):
        s = self.s
        scopes = ["global", "project", "project/red", "project/blue"]
        s.import_({"id": f"r{i}", "scope": scopes[i % 4], "content": f"Alina owns Project{i:04}",
                   "created_at": i + 1} for i in range(1000))
        s._conn.execute("UPDATE memories SET expires_at=100 WHERE id='r0'")
        s._conn.execute("UPDATE relations SET scope='project/red' WHERE evidence_id='r3'")
        for analyzed in (False, True):
            if analyzed:
                s._conn.execute("ANALYZE")
            s._conn.set_progress_handler(lambda: 1, 10_000)
            try:
                rows = s.relations(["project/red", "project"], limit=5)
            finally:
                s._conn.set_progress_handler(None, 0)
            self.assertEqual([r["evidence_id"] for r in rows], ["r1", "r2", "r4", "r5", "r6"])

    def test_relation_browse_keeps_empty_subject_with_and_without_index(self):
        s = self.s
        memory = s.remember("Alina owns Atlas", scope="project")
        s._conn.execute("UPDATE relations SET subject='' WHERE evidence_id=?", [memory.id])
        rows = s.relations("project")
        self.assertEqual([(r["subject"], r["evidence_id"]) for r in rows], [("", memory.id)])
        s._conn.execute("DROP INDEX ix_rel_browse")
        self.assertEqual(s.relations("project"), rows)

    def test_short_context_reads_the_front_of_each_inherited_scope(self):
        s = self.s
        scopes = ["global", "project", "project/red"]
        s.import_({"id": f"r{i:06}", "scope": scopes[i % 3], "content": f"Daily record {i}",
                   "created_at": i + 1, "updated_at": i + 1} for i in range(3000))
        refs = []
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            s.context("project/red", budget_tokens=120, references=refs, touch=False)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertGreaterEqual(len(refs), 3)
        self.assertEqual([r["id"] for r in refs], [f"r{i:06}" for i in range(2999, 2999 - len(refs), -1)])

    def test_long_conversation_does_not_bury_the_only_standing_fact(self):
        s = self.s
        s.import_({"id": f"r{i}", "scope": "user", "created_at": i + 1,
                   "kind": "episode" if i else "fact", "content": f"Log entry {i}"} for i in range(3000))
        for analyzed in (False, True):
            if analyzed:
                s._conn.execute("ANALYZE")
            with self.subTest(analyzed=analyzed):
                refs, custom, steps = [], [], []
                s._conn.set_progress_handler(lambda: steps.append(1), 100)
                try:
                    s.context("user", references=refs, touch=False)
                    s.context("user", exclude_kinds=("candidate",), budget_tokens=120, references=custom, touch=False)
                    recent = s.recall(scope="user", k=2, touch=False)
                    dated = s.recall(scope="user", k=2, since=1, touch=False)
                finally:
                    s._conn.set_progress_handler(None, 0)
                self.assertLess(len(steps), 100)
                self.assertEqual([r["id"] for r in refs], ["r0"])
                self.assertEqual(custom[0]["id"], "r2999")
                for rows in (recent, dated):
                    self.assertEqual([m.id for m in rows], ["r2999", "r2998"])

    def test_browse_breaks_ties_in_insertion_order_across_kinds(self):
        self.s.import_({"id": mid, "scope": "user", "content": f"Entry {mid}", "kind": kind, "created_at": 10}
                       for mid, kind in [("c", "fact"), ("b", "episode"), ("a", "note")])
        self.assertEqual([m.id for m in self.s.recall(scope="user", touch=False)], ["c", "b", "a"])

    def test_unscoped_browse_seeks_past_whole_scopes(self):
        s = self.s
        s.import_({"id": str(i), "scope": f"s{i % 4}", "kind": "episode" if i % 10 else "fact",
                   "content": f"Log {i}", "created_at": i, "updated_at": i} for i in range(1, 3001))
        s._conn.execute("ANALYZE")
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            got = s.recall("", touch=False)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertEqual([m.id for m in got], [str(i) for i in range(3000, 2992, -1)])

    def test_unscoped_browse_matches_global_sort_with_raw_names_and_native_rows(self):
        s = self.s
        s.import_({"id": str(i), "scope": "test", "content": f"Log {i}", "created_at": 10, "updated_at": 10,
                   "kind": "episode" if i % 2 else "fact"} for i in range(1600))
        c = s._conn
        c.execute("UPDATE memories SET scope=CASE rowid % 3 WHEN 0 THEN '' WHEN 1 THEN '/a/' ELSE 'a' END")
        c.execute("UPDATE memories SET source='hermes:native-dialogue', pinned=1 WHERE id='1'")
        c.execute("UPDATE memories SET expires_at=20, pinned=1 WHERE id='2'")
        c.execute("UPDATE memories SET deleted_at=20, pinned=1 WHERE id='3'")
        c.execute("UPDATE memories SET pinned=1 WHERE id='6'")

        def browse(**options):
            rest = []
            got = s.recall("", rest=rest, touch=False, **options)
            return [m.id for m in got], [m.id for m in rest]

        self.assertEqual(browse()[0], ["6", "5", "8", "11", "14", "17", "20", "23"])
        s.native_dialogue = Mock()
        s.native_dialogue.read.return_value = [s.get("1000")]
        cases = [{}, {"kinds": ["fact"]}, {"as_of": 15}, {"since": 1}, {"budget_tokens": 80}]
        results = [browse(**opts) for opts in cases]
        c.execute("DROP INDEX ix_mem_browse")
        self.assertEqual(results, [browse(**opts) for opts in cases])

    def test_unscoped_browse_does_not_truncate_at_scope_cap(self):
        s = self.s
        s.import_({"id": str(i), "scope": f"s{i % 17:02}", "content": f"Log {i}",
                   "created_at": i, "updated_at": i} for i in range(1, 8194))
        self.assertIsNone(s._browse_scopes(s._conn, 16))
        self.assertEqual(s.recall("", touch=False)[0].id, "8193")

    def test_browse_merges_scopes_before_limiting_and_keeps_filters(self):
        s = self.s
        s.import_({"id": mid, "scope": scope, "content": f"Note {mid}", "created_at": when,
                   "tags": [tag], "importance": priority, "pinned": mid == "c"}
                  for mid, scope, when, tag, priority in (
                      ("a", "user", 20, "blue", 0.7), ("b", "global", 30, "blue", 0.8),
                      ("c", "user", 10, "blue", 0.6), ("d", "user", 40, "red", 1),
                      ("e", "private", 50, "blue", 1)))
        for options, expected in (({}, ["c", "b"]), ({"since": 10}, ["b", "a"]), ({"inherit": False}, ["c", "a"])):
            got = s.recall(scope="user", k=2, tags=["blue"], touch=False, **options)
            self.assertEqual([m.id for m in got], expected)
        self.assertEqual(s.recall(scope=[]), [])

    def test_embedding_batches_do_not_rescan_completed_rows(self):
        class Local:
            name = "stub"

            def embed(self, texts):
                return [[1.0, 0.0]] * len(texts)

        s = self.s
        s.import_({"id": f"r{i}", "scope": "user", "content": f"Fact {i}", "created_at": i + 1}
                  for i in range(512))
        s.embedder = Local()
        steps = []
        s._conn.set_progress_handler(lambda: steps.append(1), 1000)
        try:
            self.assertEqual(s.embed_missing(batch=4), 512)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertLess(len(steps), 150)  # re-reading each completed prefix costs over 500k instructions
        self.assertEqual(s.embed_missing(batch=4), 0)

    def test_snapshot_export_materializes_one_row_at_a_time(self):
        s = self.s
        s.import_({"id": f"r{i}", "scope": "user", "content": f"Fact {i}", "created_at": i + 1}
                  for i in range(128))
        seen = []

        def counted(cursor, row):
            seen.append(1)
            return sqlite3.Row(cursor, row)

        with s._snapshot() as c:
            c.row_factory = counted
            try:
                records = s.export()
                first = next(records)
                self.assertEqual(first["id"], "r0")
                self.assertEqual(len(seen), 1)
                self.assertEqual(sum(1 for _ in records), 127)
            finally:
                c.row_factory = sqlite3.Row

    def test_small_selected_export_stays_on_store_connection(self):
        s = self.s
        s.import_({"id": f"r{i}", "scope": "tiny" if i < 128 else "other",
                   "content": f"Fact {i}", "created_at": i + 1} for i in range(300))
        s._reader = Mock(side_effect=AssertionError("unexpected temporary export"))
        records = s.export(scope="tiny")
        self.assertEqual(next(records)["id"], "r0")
        self.assertFalse(s._conn.in_transaction)
        s.update("r1", pinned=True)
        self.assertFalse(next(records)["pinned"])
        self.assertEqual(len(list(records)), 126)
        self.assertEqual(list(s.export(scope=[])), [])

    def test_standalone_export_detaches_large_result_before_yielding(self):
        s = self.s
        s.import_({"id": f"r{i}", "scope": "user" if i % 2 else "other",
                   "content": f"Fact {i}", "created_at": 1 + i % 3}
                  for i in range(300))
        with s.transaction() as c:
            c.execute("CREATE TABLE hermes_source_keys(key TEXT, memory_id TEXT)")
            c.execute("INSERT INTO hermes_source_keys VALUES ('alias', 'r1')")
        with s._snapshot():
            expected = list(s.export(scope="user", portable=True))

        seen = []
        reader = s._reader()

        def counted(cursor, row):
            if len(row) > 2:
                seen.append(1)
            return sqlite3.Row(cursor, row)

        reader.row_factory = counted
        s._reader = Mock(return_value=reader)
        records = s.export(scope="user", portable=True)
        self.addCleanup(records.close)
        first = next(records)
        self.assertEqual(len(seen), 1)
        s.update("r1", pinned=True)
        s._conn.execute("PRAGMA busy_timeout=0")
        self.assertEqual(s._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        s.close()
        self.assertEqual([first, *records], expected)
        with self.assertRaises(sqlite3.ProgrammingError):
            reader.execute("SELECT 1")

    def test_standalone_export_closes_reader_on_cancel_and_setup_failure(self):
        s = self.s
        s.import_({"id": f"r{i}", "scope": "user", "content": f"Fact {i}", "created_at": i + 1}
                  for i in range(150))
        open_reader = s._reader
        for fail in (False, True):
            reader = open_reader()
            s._reader = Mock(return_value=reader)
            records = s.export()
            if fail:
                reader.execute("PRAGMA temp.max_page_count=2")
                with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
                    next(records)
                self.assertEqual(s._conn.execute("SELECT count(*) FROM memories").fetchone()[0], 150)
            else:
                next(records)
                records.close()
            with self.assertRaises(sqlite3.ProgrammingError):
                reader.execute("SELECT 1")
        with s.transaction():
            s.remember("uncommitted", scope="user")
            self.assertEqual(len(list(s.export())), 151)
