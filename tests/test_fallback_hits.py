"""Repeated SQL fallback searches must be equivalent to rescoring the same snapshot."""

import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, classical


class FallbackHits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.db"
        self.now = 1000
        self.s = MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        cap = patch.object(classical, "_INDEX_MAX_ROWS", 25)
        cap.start()
        self.addCleanup(cap.stop)
        rng = random.Random(723)
        words = "project projected release atlas ready alpha beta gamma café 東京".split()
        self.s.import_({"id": str(i), "scope": "p" if i < 150 else "hidden",
                        "content": " ".join(rng.choices(words, k=5)),
                        "kind": "fact" if i % 3 else "episode", "created_at": i + 1}
                       for i in range(220))

    def search(self, query="project", **kw):
        return self.s.recall(query, scope="p", inherit=False, explain=True, **kw)

    def test_broad_match_and_term_counts_start_from_fts_in_dense_scope(self):
        s = self.s
        query = "project release café 東京"
        with patch.object(s, "_dense_fts_scope", return_value=False):
            expected = self.search(query, k=50, touch=False)
        self.assertEqual(len(expected), 50)
        s._stats_cache.clear()
        with patch.object(s, "_q", wraps=s._q) as read, \
             patch.object(s, "_dense_fts_scope", wraps=s._dense_fts_scope) as density:
            actual = self.search(query, k=50, touch=False)
        density.assert_called_once_with(150)
        statements = [call.args[0] for call in read.call_args_list
                      if "FROM memories_fts f " in call.args[0]]
        self.assertTrue(any("SELECT m.id" in sql for sql in statements))
        self.assertTrue(any("SELECT count(*)" in sql for sql in statements))
        for sql in statements:
            self.assertIn("CROSS JOIN memories m", sql)
        self.assertEqual(actual, expected)
        self.assertTrue(all(int(m.id) < 150 for m in actual))

    def test_dense_scope_guard_excludes_small_and_outnumbered_profiles(self):
        s = self.s
        self.assertTrue(s._dense_fts_scope(150))
        self.assertFalse(s._dense_fts_scope(70))
        s.import_({"id": f"extra{i}", "scope": "hidden", "content": "project",
                   "created_at": 1} for i in range(100))
        self.assertFalse(s._dense_fts_scope(150))
        with patch.object(classical, "_INDEX_MAX_ROWS", 320):
            self.assertFalse(s._dense_fts_scope(320))

    def test_rowid_gap_preserves_sparse_probe_for_candidates_and_counts(self):
        s = self.s
        with s._write() as c:
            c.execute("INSERT INTO memories(rowid,id,scope,content,content_hash,created_at,updated_at) "
                      "VALUES (10000,'gap','hidden','project violet','gap',1,1)")
        self.assertFalse(s._dense_fts_scope(150))
        with patch.object(s, "_fts_join", wraps=s._fts_join) as join:
            self.search("project violet", touch=False)
        self.assertGreaterEqual(join.call_count, 3)
        for call in join.call_args_list:
            self.assertEqual(call.args[1:], (150, False))
        self.assertEqual(s._fts_join('"project"', 150), "JOIN")
        self.assertEqual(s._fts_join('"violet"', 150), "CROSS JOIN")

    def test_sparse_hits_and_frequencies_do_not_scan_large_scope(self):
        s = self.s
        s.import_({"id": f"row{i}", "scope": "hidden" if i < 5 else "p",
                   "content": ("violet saffron" if i < 25 else "violet" if i < 45 else "unrelated"),
                   "created_at": 1, "expires_at": 10 if i == 5 else None}
                  for i in range(2048))
        s.w.trigram = 0
        with patch.object(s, "_fts_join", return_value="JOIN"):
            expected = self.search("violet saffron", touch=False, k=50)
        self.assertEqual(len(expected), 39)
        self.assertFalse({f"row{i}" for i in range(6)} & {m.id for m in expected})

        # Warm only the corpus size and average length. Both the combined
        # query and its individual term counts must fit the work budget.
        s._stats_cache.clear()
        self.search("absent", touch=False)
        steps = []
        s._conn.set_progress_handler(lambda: steps.append(1), 1000)
        try:
            actual = self.search("violet saffron", touch=False, k=50)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertLess(len(steps), 15)
        self.assertEqual([(m.id, m.score, m.why) for m in actual],
                         [(m.id, m.score, m.why) for m in expected])

    def test_many_hidden_matches_leave_join_order_to_sqlite(self):
        s = self.s
        s.import_({"id": f"hidden{i}", "scope": "hidden", "content": "violet",
                   "created_at": 1} for i in range(1025))
        for total in (1, 100_000):
            self.assertEqual(s._fts_join('"violet"', total), "JOIN")

    def test_repeat_skips_both_scans_but_reads_fresh_winners(self):
        first = self.search()
        with patch.object(self.s, "_visible_bm25", side_effect=AssertionError), \
             patch.object(self.s, "_score_trigrams", side_effect=AssertionError):
            second = self.search(touch=False)
        self.s._stats_cache.clear()
        self.assertEqual(second, self.search(touch=False))
        self.assertEqual(second[0].access_count, first[0].access_count + 1)

    def test_randomized_parity_with_fresh_scoring(self):
        rng = random.Random(532)
        s = self.s
        for _ in range(36):
            q = rng.choice(["project", "projecx", "café 東京", "atlas release",
                            "project atlas ready alpha beta gamma release projected project"])
            opts = dict(touch=False, k=rng.choice([5, 25]), kinds=rng.choice([None, ["fact"]]))
            self.search(q, **opts)
            self.now += 70000
            s.w.trigram = rng.choice([0, .25, .8])
            s.w.min_trigram_overlap = rng.choice([.25, .75, 1])
            s.w.fts = rng.choice([.5, 1])
            actual = self.search(q, **opts)
            self.assertTrue(all(int(m.id) < 150 for m in actual))
            s._stats_cache.clear()
            expected = self.search(q, **opts)
            self.assertEqual([(m.id, m.score, m.why) for m in actual],
                             [(m.id, m.score, m.why) for m in expected])
            self.assertEqual(self.search(q, **opts), expected)

    def test_expiry_rewind_mutation_and_rollback(self):
        s = self.s
        target = s.remember("narwhal", scope="p", ttl_days=1 / 86400)
        self.assertEqual(self.search("narwhal")[0].id, target.id)
        self.now = 1001
        self.assertFalse(self.search("narwhal"))
        self.now = 1000
        self.assertTrue(self.search("narwhal"))
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with s.transaction():
                with patch.object(s, "_visible_bm25", wraps=s._visible_bm25) as score:
                    self.assertTrue(self.search("narwhal", touch=False))
                    score.assert_called_once()
                s.forget(target.id)
                self.assertFalse(self.search("narwhal", touch=False))
                raise RuntimeError("rollback")
        self.assertTrue(self.search("narwhal"))
        s.forget(target.id)
        self.assertFalse(self.search("narwhal"))

    def test_peer_write_and_purge_clear_old_ids_across_filters(self):
        with MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None) as peer:
            self.search()
            target = peer.remember("project project project", scope="p", key="project")
            self.assertIn(target.id, [m.id for m in self.search()])
            self.search(kinds=["fact"])
            peer.forget(target.id, hard=True)
            peer.remember("project project project", scope="hidden")
            self.assertTrue(all(int(m.id) < 150 for m in self.search()))
            self.assertNotIn(target.id, repr(self.s._stats_cache))

    def test_large_requests_and_misses_are_not_retained(self):
        self.search(k=50)
        self.search("zzzqqq")
        self.s.import_([{"id": "x" * 129, "scope": "p", "content": "narwhal", "created_at": 1}])
        self.assertTrue(self.search("narwhal"))
        self.assertFalse(any(entry.hits for entry in self.s._stats_cache.values()))

    def test_only_rescore_the_channel_whose_inputs_changed(self):
        s = self.s
        self.search(touch=False)
        with patch.object(s, "_fallback_bm25", wraps=s._fallback_bm25) as bm, \
             patch.object(s, "_score_trigrams", wraps=s._score_trigrams) as tri:
            s.w.trigram = 0
            self.search(touch=False)
            s.w.trigram = .7
            s.w.fts = .4
            self.search(touch=False)
            self.assertEqual((bm.call_count, tri.call_count), (0, 0))
            s.w.min_trigram_overlap = .9
            self.search(touch=False)
            self.assertEqual((bm.call_count, tri.call_count), (0, 1))
            s.w.candidates += 1
            self.search(touch=False)
            self.assertEqual((bm.call_count, tri.call_count), (1, 2))
            # Same FTS expression, different raw frequency input.
            self.search("project project", touch=False)
            self.assertEqual((bm.call_count, tri.call_count), (2, 2))

    def test_cached_scorers_cannot_read_implicit_weights(self):
        # A new tuning knob must be passed through the cache key, including in helpers.
        s = self.s
        with s._snapshot(), patch.object(s, "w", object()):
            self.assertTrue(s._fallback_bm25("m.scope=?", ["p"], 10, '"project"', "project"))
            self.assertTrue(s._score_trigrams("m.scope=?", ["p"], 10, '"pro" OR "roj"', None, .5))

    def test_channel_cache_is_bounded_and_contains_no_query_or_content(self):
        s = self.s
        for query in ("project", "atlas", "release"):
            self.search(query, touch=False)
        entries = [entry.hits for entry in s._stats_cache.values() if entry.hits]
        self.assertEqual(len(entries), 1)
        self.assertEqual(set(entries[0]), {"fts", "trigram"})
        for key, scores in entries[0].values():
            self.assertTrue(all(isinstance(x, (int, float, bytes)) or x is None for x in key))
            self.assertLessEqual(len(scores), s.w.candidates)
            self.assertTrue(all(mid.isdigit() and isinstance(score, float) for mid, score in scores.items()))

    def test_tied_candidates_keep_row_order_and_respect_limit(self):
        self.s.import_({"id": f"tie{99-i}", "scope": "p", "content": "tiequery", "created_at": 1}
                       for i in range(90))
        for k in (8, 25, 8):
            expected = [f"tie{99-i}" for i in range(k)]
            for _ in range(2):
                self.assertEqual([m.id for m in self.search("tiequery", k=k, touch=False)], expected)
