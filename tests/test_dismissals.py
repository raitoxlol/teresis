"""Only the local decision changes when an owner reopens a conflict."""
import math
import tempfile
import unittest
from itertools import combinations
from pathlib import Path
from unittest.mock import Mock, patch

from teresis import Memory, MemoryStore
from teresis.dismissals import Pair, page, reopen


class DismissalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.now = 1_700_000_000.0
        self.store = self.open_store()
        self.addCleanup(self.store.close)

    def open_store(self, **options):
        return MemoryStore(self.path, embedder=None, reranker=None, clock=lambda: self.now, **options)

    def keep(self):
        s = self.store
        a = s.remember("Atlas deployment uses PostgreSQL in production").id
        self.now += 1
        b = s.remember("Atlas deployment uses SQLite in production", meta={"conflicts_with": [a]}).id
        s.resolve_conflict(b, a, action="dismiss")
        return a, b, page(s)[0][0]

    def test_no_table_in_a_fresh_store_even_after_inspection(self):
        with self.open_store(read_only=True) as reader:
            self.assertEqual(page(reader), ([], 0))
        self.assertFalse(reopen(self.store, "a", "b", "0" * 64))
        self.assertFalse(self.store._q("SELECT 1 FROM sqlite_master WHERE name='conflict_dismissals'"))

    def test_only_the_selected_warning_returns_in_conflicts_and_ask(self):
        s = self.store
        a, b, pair = self.keep()
        c = s.remember("Office opens Mondays").id
        s.dismiss_conflict(a, c)
        rows = s._q("SELECT * FROM memories ORDER BY id")
        s.embedder, s.reranker = Mock(), Mock()
        with self.open_store(read_only=True) as reader:
            self.assertEqual(page(reader, matches=lambda m: m.id == b), ([pair], 1))
        self.assertEqual((pair.newer.id, pair.older.id), (b, a))
        self.assertEqual(s.conflicts(), [])
        self.assertEqual(s.ask("Atlas")["status"], "found")
        self.assertFalse(reopen(s, a, c, pair.token))
        self.assertFalse(reopen(s, a, b, pair.token, scope="other"))
        self.assertTrue(reopen(s, a, b, pair.token, scope="global"))
        self.assertFalse(reopen(s, b, a, pair.token))
        self.assertTrue(s.conflict_dismissed(a, c))
        self.assertEqual(len(s.conflicts()), 1)
        ask = s.ask("Atlas")
        self.assertEqual(ask["status"], "needs_review")
        self.assertEqual(set(ask["conflicts"][0]["ids"]), {a, b})
        self.assertEqual(s._q("SELECT * FROM memories ORDER BY id"), rows)
        self.assertFalse(s.embedder.mock_calls + s.reranker.mock_calls)

    def test_bounded_pages_stable_ties_and_matches_before_paging(self):
        s = self.store
        ids = "abcdefghijkl"
        s.import_({"id": i, "scope": "project", "content": f"Note {i}", "created_at": 1} for i in ids)
        keys = list(combinations(ids, 2))
        with s.transaction():
            for a, b in reversed(keys):
                s.dismiss_conflict(b, a)
        self.now += 1
        a, b, newest = self.keep()
        self.assertEqual((newest.newer.id, newest.older.id, newest.dismissed_at), (b, a, self.now))
        self.assertEqual(page(s, "", limit=1), ([newest], 67))
        with patch.object(Memory, "from_row", wraps=Memory.from_row) as read:
            self.assertEqual(page(s, limit=0), ([], 67))
            self.assertEqual(page(s, offset=67), ([], 67))
            pairs, total = page(s, "project", offset=65, limit=1)
            self.assertEqual(read.call_count, 2)
        self.assertEqual(total, 66)
        self.assertEqual([(p.newer.id, p.older.id) for p in pairs], keys[-1:])
        pairs, total = page(s, "project", matches=lambda m: m.id == "k", offset=8, limit=3)
        self.assertEqual(total, 11)
        self.assertEqual([(p.newer.id, p.older.id) for p in pairs], [k for k in keys if "k" in k][8:])

    def test_out_of_scope_episodes_and_dangling_pairs_never_reach_a_filter(self):
        s = self.store
        a, b, pair = self.keep()
        c = s.remember("Private note", scope="global/child").id
        d = s.remember("Another note", scope="global/child").id
        episode = s.remember("Dialogue", kind="episode").id
        s.dismiss_conflict(c, d)
        for mid in (c, episode, "missing"):
            s.dismiss_conflict(a, mid)
        seen = set()
        self.assertEqual(page(s, "global", matches=lambda m: seen.add(m.id)), ([], 0))
        self.assertEqual(seen, {a, b})
        self.assertEqual(page(s, "global"), ([pair], 1))
        self.assertEqual(page(s)[1], 2)
        for mid in (c, episode):
            token = Pair(s.get(a), s.get(mid), self.now).token
            self.assertFalse(reopen(s, a, mid, token))

    def test_expiry_uses_one_clock_for_both_sides_and_count(self):
        s = self.store
        a = s.remember("Morning", ttl_days=1).id
        b = s.remember("Evening", ttl_days=1).id
        s.dismiss_conflict(a, b)
        boundary = self.now + 86400
        s.clock = Mock(side_effect=[boundary - 1, boundary, boundary])
        pairs, total = page(s)
        self.assertEqual(total, 1)
        self.assertFalse(reopen(s, a, b, pairs[0].token))
        self.assertEqual(page(s), ([], 0))
        self.assertTrue(s.conflict_dismissed(a, b))

    def test_retired_memories_are_never_reopened(self):
        s = self.store
        a, b, pair = self.keep()
        for change in (lambda: s.forget(a), lambda: s.forget(b, hard=True), lambda: s.update(a, "New text")):
            with self.assertRaisesRegex(RuntimeError, "rollback"), s.transaction():
                change()
                self.assertEqual(page(s), ([], 0))
                self.assertFalse(reopen(s, a, b, pair.token))
                raise RuntimeError("rollback")
            self.assertEqual(page(s), ([pair], 1))

    def test_token_covers_both_revisions_and_the_exact_dismissal_time(self):
        s = self.store
        a, b, pair = self.keep()
        self.assertRegex(pair.token, r"^[0-9a-f]{64}$")
        self.assertEqual(pair.token, Pair(pair.older, pair.newer, pair.dismissed_at, pair.decision_id).token)
        s._touch([a, b])
        self.assertEqual(page(s)[0][0].token, pair.token)
        with self.open_store() as writer:
            for mid, change in ((a, {"pinned": True}), (b, {"pinned": True}), (a, {"source": "correction"}),
                                (b, {"meta": {"conflicts_with": []}})):
                writer.update(mid, **change)
                self.assertFalse(reopen(s, a, b, pair.token))
                pair = page(s)[0][0]
            self.assertTrue(reopen(writer, b, a, pair.token))
            self.now = math.nextafter(self.now, math.inf)
            writer.dismiss_conflict(a, b)
        self.assertFalse(reopen(s, a, b, pair.token))
        fresh = page(s)[0][0]
        with self.assertRaisesRegex(RuntimeError, "rollback"), s.transaction():
            self.assertTrue(reopen(s, a, b, fresh.token))
            self.assertEqual(page(s), ([], 0))
            raise RuntimeError("rollback")
        self.assertEqual(page(s), ([fresh], 1))

    def test_ask_and_scoped_conflicts_skip_unrelated_dismissals(self):
        s = self.store
        a, b, pair = self.keep()
        ids = [f"other-{i:03d}" for i in range(200)]
        s.import_({"id": i, "scope": "other", "content": "Elsewhere " + i, "created_at": 1} for i in ids)
        with s.transaction() as conn:
            conn.executemany("INSERT INTO conflict_dismissals(a,b,dismissed_at) VALUES(?,?,1)", combinations(ids, 2))

        def cost(fn):
            samples = []
            conn.set_progress_handler(lambda: samples.append(1), 1000)
            try:
                result = fn()
            finally:
                conn.set_progress_handler(None, 0)
            self.assertLess(len(samples), 40)
            return result

        for status, count in (("found", 0), ("needs_review", 1)):
            self.assertEqual(cost(lambda: s.ask("Atlas", scope="global"))["status"], status)
            self.assertEqual(cost(lambda: s.conflict_page("global"))[1], count)
            if not count:
                self.assertTrue(reopen(s, a, b, pair.token))

    def test_legacy_pairs_upgrade_only_on_dismiss_and_repeated_clock_never_revives_a_token(self):
        s = self.store
        a = s.remember("Meet Friday").id
        b = s.remember("Meet Saturday").id
        with s.transaction() as conn:
            conn.execute("CREATE TABLE conflict_dismissals(a TEXT NOT NULL, b TEXT NOT NULL, "
                         "dismissed_at REAL NOT NULL, PRIMARY KEY (a,b))")
            conn.execute("INSERT INTO conflict_dismissals VALUES (?, ?, ?)", (*sorted((a, b)), self.now))
        with self.open_store(read_only=True) as reader:
            old = page(reader)[0][0]
            self.assertEqual(len(reader._q("PRAGMA table_info(conflict_dismissals)")), 3)
        self.assertTrue(reopen(s, a, b, old.token))
        for _ in range(2):
            self.assertTrue(s.dismiss_conflict(b, a))
            self.assertFalse(reopen(s, a, b, old.token))
            fresh = page(s)[0][0]
            self.assertEqual(fresh.dismissed_at, old.dismissed_at)
            self.assertTrue(reopen(s, a, b, fresh.token))
            old = fresh

    def test_bad_arguments_do_not_broaden_selection(self):
        s = self.store
        a, b, pair = self.keep()
        for args in (dict(limit=True), dict(offset=-1), dict(limit=1.5), dict(scope=[]), dict(matches=1)):
            with self.assertRaises(ValueError):
                page(s, **args)
        for args in ((a, a, pair.token), (" ", b, pair.token), (None, b, pair.token), (a, b, "bad"), (a, b, None)):
            with self.assertRaises(ValueError):
                reopen(s, *args)
        with self.assertRaises(ValueError):
            reopen(s, a, b, pair.token, scope=False)
        self.assertEqual(page(s), ([pair], 1))
