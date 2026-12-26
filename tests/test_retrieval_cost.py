"""Compatibility and work bounds for hot retrieval paths."""

import math
import unittest
from unittest.mock import patch

from teresis import MemoryStore, rendering, text
from teresis.memory import Memory


class RetrievalCost(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000)
        self.addCleanup(self.store.close)

    def test_fallback_miss_does_not_probe_fts_per_visible_row(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"note {i}",
                   "created_at": 1} for i in range(1000))
        # A write transaction uses the same SQL fallback as oversized scopes.
        with s.transaction() as db:
            db.set_progress_handler(lambda: 1, 5000)
            try:
                self.assertEqual(s.recall("qx", scope="p", inherit=False, touch=False), [])
            finally:
                db.set_progress_handler(None, 0)

    def test_fallback_hidden_hits_do_not_change_visible_ties(self):
        s = self.store
        s.import_([{"id": mid, "scope": "p", "content": "qx " + word, "created_at": 1}
                   for mid, word in (("z", "one"), ("a", "two"))])

        def hits():
            rows = s.recall("qx", scope="p", inherit=False, touch=False, explain=True)
            return [(m.id, m.score, m.why) for m in rows]

        expected = hits()
        self.assertEqual([r[0] for r in expected], ["z", "a"])
        self.assertEqual(expected[0][1], expected[1][1])
        # Cross the probe boundary with hidden matches, including an expired row.
        s.import_({"id": str(i), "scope": "q" if i else "p", "content": f"qx {i}",
                   "created_at": 1, "expires_at": 10 if not i else None} for i in range(14))
        self.assertEqual(hits(), expected)
        s.remember("qx extra", scope="q")
        self.assertEqual(hits(), expected)
        s._conn.execute("ANALYZE")
        self.assertEqual(hits(), expected)

    def test_context_seeks_shared_defaults_in_large_profile(self):
        s = self.store
        profile = "hermes/rose/user"
        s.import_({"id": str(i), "scope": profile, "content": f"note {i}",
                   "key": f"note.{i}", "created_at": i} for i in range(1000))
        shared = s.remember("Shared preference", scope="user", key="style", pinned=True)
        local = s.remember("Personal preference", scope=profile, key="style", pinned=True)
        s.remember("Private preference", scope="hermes/other/user", key="style", pinned=True)
        options = dict(inherit=False, include_background=False, touch=False, profile_user_scope=profile)
        for analyzed in (False, True):
            if analyzed:
                s._conn.execute("ANALYZE")
            with self.subTest(analyzed=analyzed):
                refs = []
                s._conn.set_progress_handler(lambda: 1, 5000)
                try:
                    prompt = s.context(["user", profile], references=refs, **options)
                finally:
                    s._conn.set_progress_handler(None, 0)
                self.assertEqual([r["id"] for r in refs], [local.id])
                self.assertIn(local.id, prompt)
                self.assertNotIn(shared.id, prompt)
                self.assertNotIn("Private preference", prompt)
                self.assertIn(shared.id, s.context(["user"], **options))

    def test_large_shared_scope_does_not_truncate_overrides(self):
        s = self.store
        s.import_({"id": str(i), "scope": "user", "content": f"default {i}",
                   "key": f"default.{i}", "created_at": i} for i in range(300))
        profile = "hermes/rose/user"
        local = s.remember("Personal default", scope=profile, key="default.299")
        self.assertEqual(s.shared_user_overrides(profile), ("default.299",))
        s.forget(local.id)
        self.assertEqual(s.shared_user_overrides(profile), ())

    def test_standing_reads_only_pins_and_keyed_user_rows(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"note {i}",
                   "created_at": i} for i in range(1000))
        pin = s.remember("project preference", key="style", scope="p", pinned=True)
        shared = s.remember("shared preference", key="editor", scope="user", pinned=True)
        user = s.remember("personal preference", key="name", scope="user")
        s.remember("past question", scope="p", kind="episode", pinned=True)
        for analyzed in (False, True):
            if analyzed:
                s._conn.execute("ANALYZE")
            with self.subTest(analyzed=analyzed):
                s._conn.set_progress_handler(lambda: 1, 5000)
                try:
                    rows = s.standing(["p", "user"], inherit=False)
                finally:
                    s._conn.set_progress_handler(None, 0)
                self.assertEqual([m.id for m in rows], [*sorted([pin.id, shared.id]), user.id])

    def test_question_replies_do_not_scan_the_scope(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "kind": "episode", "created_at": i,
                   "content": f"Question {i}?" if i in (997, 999, 1001) else f"Reply {i}"}
                  for i in range(1003))
        head = [s.get(mid) for mid in ("999", "1001", "997")]
        for hit in head:
            hit.score = 1.0
        active, params = s._active_sql()
        for analyzed in (False, True):
            if analyzed:
                s._conn.execute("ANALYZE")
            with self.subTest(analyzed=analyzed):
                s._conn.set_progress_handler(lambda: 1, 5000)
                try:
                    rows = s._expand_neighbors(head[:], active + " AND m.scope=?", [*params, "p"], 10, True)
                finally:
                    s._conn.set_progress_handler(None, 0)
                self.assertEqual([(m.id, m.why["neighbor_of"]) for m in rows[3:]],
                                 [("1000", "999"), ("1002", "1001"), ("998", "997")])

    def test_full_row_and_named_projection_decode_identically(self):
        s = self.store
        s.import_([{"id": "x", "scope": "p", "content": "café", "kind": "fact", "key": "place",
                    "tags": ["morning", "hours"], "meta": {"helped_agents": ["a"]}, "source": "test",
                    "importance": 0.3, "pinned": True, "created_at": 1, "updated_at": 2, "accessed_at": 3,
                    "access_count": 4, "expires_at": 5, "superseded_by": "y", "superseded_at": 6, "deleted_at": 7}])
        full = s._conn.execute("SELECT * FROM memories").fetchone()
        projected = s._conn.execute("SELECT rowid, * FROM memories").fetchone()
        self.assertEqual(Memory.from_row(full), Memory.from_row(projected))

    def test_sparse_entity_work_skips_unrelated_rows_and_hidden_fanout(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p" if i < 1000 else "q",
                   "content": f"Station {i} report", "created_at": 10} for i in range(1001))
        s.link("0", "Hesperides")
        s.link("999", "Hesperides")
        s.link("1000", "Hesperides")
        s.link("998", "Hesperides")
        s.update("998", source="hermes:native-dialogue")
        anchor = s.get("0")
        anchor.score = 1
        active, params = s._active_sql()
        where = active + " AND m.scope=? AND m.source IS NOT ?"
        for dense in (False, True):
            if dense:
                with s.transaction() as db:
                    db.execute("INSERT INTO memory_entities(memory_id, entity_key)"
                               " SELECT id, 'hesperides' FROM memories WHERE scope='p' AND id NOT IN ('0','998','999')")
                # Only one readable row in q, with a thousand hidden links.
                anchor = s.get("1000")
                anchor.score = 1
            for analyzed in (False, True):
                if analyzed:
                    s._conn.execute("ANALYZE")
                with self.subTest(dense=dense, analyzed=analyzed):
                    s._conn.set_progress_handler(lambda: 1, 5000)
                    try:
                        rows = s._expand_entities([anchor], where,
                                                  [*params, "q" if dense else "p", "hermes:native-dialogue"],
                                                  8, 1000, True)
                    finally:
                        s._conn.set_progress_handler(None, 0)
                    self.assertEqual([r.id for r in rows], ["1000"] if dense else ["0", "999"])

    def test_sparse_ties_keep_memory_order_and_first_entity(self):
        s = self.store
        s.import_({"id": mid, "scope": "p", "content": f"note {mid}", "created_at": 10}
                  for mid in ("anchor", "z", "a"))
        for mid in ("a", "z", "anchor"):
            for key in ("Zephyr", "Atlas"):
                s.link(mid, key)
        anchor = s.get("anchor")
        anchor.score = 1
        rows = s._expand_entities([anchor], "m.rowid > ?", [0], 8, 1000, True)
        self.assertEqual([(r.id, r.why) for r in rows[1:]],
                         [("z", {"entity_hop": "atlas"}), ("a", {"entity_hop": "atlas"})])

    def test_entity_cutoff_keeps_ties_and_explicit_links_in_order(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p" if i < 18 else "q",
                   "content": f"Atlas observation {i}", "created_at": 10,
                   "expires_at": 100 if i == 17 else None} for i in range(100))
        # Even the strongest possible inferred edge can only tie at 16.
        with s.transaction() as db:
            db.execute("UPDATE memory_entities SET weight=1 WHERE entity_key='atlas'")
        s.link("18", "Atlas")  # hidden, cannot promote the inferred key
        anchor = s.get("0")
        anchor.score = 1.0
        active, params = s._active_sql()
        for count in (16, 17):
            for explicit in (False, True):
                if explicit:
                    s.link("6", "Atlas")
                    s.link("9", "Atlas")
                for hop in (0.2, 0.41):
                    with self.subTest(count=count, explicit=explicit, hop=hop):
                        s.w.entity_hop = hop
                        rows = s._expand_entities([anchor], active + " AND m.scope='p' AND m.rowid<=?",
                                                  [*params, count if count == 16 else 100], 20, 1000, True)
                        actual = [(m.id, m.score, m.why) for m in rows[1:]]
                        reference = []
                        for i in range(1, count):
                            score = hop if explicit and i in (6, 9) else hop / math.log2(count)
                            if score >= 0.05:
                                reference.append((str(i), round(score, 6), {"entity_hop": "atlas"}))
                        reference.sort(key=lambda hit: -hit[1])
                        self.assertEqual(actual, reference)
                with s.transaction() as db:
                    db.execute("UPDATE memory_entities SET explicit=0 WHERE memory_id IN ('6', '9')")

    def test_common_key_does_not_materialize_all_links_or_hide_rare_peers(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"Atlas note {i}",
                   "created_at": 100} for i in range(1000))
        s.link("0", "Charlie")
        s.link("999", "Charlie")
        s.link("998", "Atlas")
        anchor = s.get("0")
        anchor.score = 1.0
        active, params = s._active_sql()
        factory = s._conn.row_factory
        seen = []

        def counted(cursor, row):
            seen.append(1)
            return factory(cursor, row)

        s._conn.row_factory = counted
        try:
            rows = s._expand_entities([anchor], active + " AND m.scope='p'", params, 8, 1000, True)
        finally:
            s._conn.row_factory = factory
        self.assertEqual([(r.id, r.why) for r in rows[1:]],
                         [("998", {"entity_hop": "atlas"}), ("999", {"entity_hop": "charlie"})])
        self.assertLess(len(seen), 100)

    def test_dense_inferred_expansion_checks_late_explicit_links_on_each_read(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"Atlas note {i}",
                   "created_at": 100} for i in range(2000))
        anchor = s.get("0")
        anchor.score = 1.0
        active, params = s._active_sql()

        def peers():
            rows = s._expand_entities([anchor], active + " AND m.scope=?", [*params, "p"], 8, 1000, True)
            return [(r.id, r.why) for r in rows[1:]]

        for analyzed in (False, True):
            if analyzed:
                s._conn.execute("ANALYZE")
            s._conn.set_progress_handler(lambda: 1, 15000)
            try:
                self.assertEqual(peers(), [])
            finally:
                s._conn.set_progress_handler(None, 0)
        # A link can disagree with the database-wide entity flag. Check the
        # link itself, even inside a write transaction and after rollback.
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with s.transaction() as db:
                db.execute("UPDATE memory_entities SET explicit=1 WHERE memory_id='1999'")
                self.assertEqual(peers(), [("1999", {"entity_hop": "atlas"})])
                raise RuntimeError("rollback")
        self.assertEqual(peers(), [])
        s._conn.execute("DROP INDEX ix_me_explicit")
        s.link("1998", "Atlas")
        self.assertEqual(peers(), [("1998", {"entity_hop": "atlas"})])

    def test_late_short_record_fits_after_unrenderable_background_rows(self):
        s = self.store
        s.import_([{"id": "x", "scope": "p", "content": "A" + " " * 500 + "B", "created_at": 1},
                   *({"id": str(i), "scope": "p", "content": "a" * 400, "created_at": i}
                     for i in range(2, 180))])
        refs = []
        with patch.object(rendering, "recorded_line", wraps=rendering.recorded_line) as rendered:
            block = s.context("p", references=refs, budget_tokens=40)
        self.assertIn("A B", block)
        self.assertEqual([ref["id"] for ref in refs], ["x"])
        self.assertEqual([row["id"] for row in s.export() if row["access_count"]], ["x"])
        self.assertLess(rendered.call_count, 10)

    def test_unindexed_miss_skips_visible_scan_and_hidden_postings(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p" if i < 2000 else "q",
                   "content": f"sample wagon {i}" if i < 2000 else f"PostgreSQL {i}",
                   "created_at": i} for i in range(4000))
        with patch("teresis.classical._INDEX_MAX_ROWS", 100):
            self.assertEqual(s.recall("PostgreSQL", scope="p", touch=False), [])
            active, params = s._active_sql()
            where = active + " AND m.scope='p'"
            with s._snapshot():
                idx = s._get_scope_index(where, params)
                self.assertIsNone(idx)
                s._conn.set_progress_handler(lambda: 1, 5000)
                try:
                    self.assertEqual(s._trigram_scores(text.trigram_query("PostgreSQL"), idx,
                                                       where, params, 10), {})
                finally:
                    s._conn.set_progress_handler(None, 0)
            hit = s.remember("PostgreSQL", scope="p")
            self.assertEqual([m.id for m in s.recall("PostgreSQL", scope="p", touch=False)], [hit.id])

    def test_trigram_batches_keep_single_hidden_gap_and_distant_runs_out(self):
        s = self.store
        hidden = {1025, *range(1040, 1340)}
        s.import_({"id": str(i), "scope": "q" if i in hidden else "p",
                   "content": f"station {i}", "created_at": i} for i in range(1360))
        rows = s._conn.execute("SELECT rowid, id FROM memories WHERE scope='p' ORDER BY rowid")
        grams = text.trigram_query("station").split(" OR ")
        hits = list(s._native_trigram_hits(grams, rows, len(grams)))
        self.assertEqual([mid for _, _, mid in hits], [str(i) for i in range(1360) if i not in hidden])

    def test_distant_multiword_hits_only_recount_possible_visible_winners(self):
        s = self.store
        s.import_({"id": str(i), "scope": "hidden" if i == 2500 else "p",
                   "content": ("bike repair" if i in (0, 2500, 5000) else
                               "bike rep" if i == 4000 else "bike"),
                   "created_at": 1} for i in range(5001))
        # Two common grams (bik, ike) plus one rare vote suffice at 50%.
        # A transaction forces SQL scoring even on this smaller fixture.
        with s.transaction():
            def search():
                hits = s.recall("bike repair", scope="p", inherit=False, touch=False, explain=True)
                return [(m.id, m.score, m.why) for m in hits]

            with patch.object(s, "_sparse_trigram_rowids", return_value=None):
                expected = search()
            original = s._native_trigram_hits
            visited = []

            def track(grams, rows, need):
                visited.extend(rows)
                return original(grams, visited, need)

            with patch.object(s, "_native_trigram_hits", side_effect=track):
                self.assertEqual(search(), expected)
            self.assertEqual([mid for _, mid in visited], ["0", "4000", "5000"])
            s.w.min_trigram_overlap = 0.25
            with patch.object(s, "_sparse_trigram_rowids", return_value=None):
                expected = search()
            self.assertEqual(search(), expected)

    def test_sparse_trigrams_recount_dense_votes_and_filter_before_limit(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"abc {i}", "created_at": i}
                  for i in range(40))
        for mid, scope, content in (("hidden", "q", "abcdef"), ("partial", "p", "abcd"),
                                    ("first", "p", "abcde"), ("second", "p", "abcde"),
                                    ("short", "p", "def")):
            s.remember(content, scope=scope, key=mid)
        active, params = s._active_sql()
        where = active + " AND m.scope='p'"
        tq = text.trigram_query("abcdef")
        for threshold in (0, 0.5, 0.75, 1):
            s.w.min_trigram_overlap = threshold
            actual = s._trigram_scores(tq, None, where, params, 3)
            self.assertEqual([(s.get(mid).key, score) for mid, score in actual.items()],
                             [] if threshold == 1 else [("first", 0.75), ("second", 0.75)] +
                             ([("partial", 0.5)] if threshold <= 0.5 else []))

    def test_warm_trigram_votes_match_native_after_changes(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"greenhouse tray {i} " +
                   ("greenhouse tray" if i % 2 else "café"), "created_at": 1} for i in range(100))
        active, params = s._active_sql()
        for change in (None, lambda: s.update("0", "greenhouse tray"), lambda: s.forget("1", hard=True)):
            if change:
                change()
            with s._snapshot():
                idx = s._get_scope_index(active, params)
                for threshold in (0.0, 0.5, 1.0):
                    s.w.min_trigram_overlap = threshold
                    for query in ("greenhouse tray", "trayy greenhouse", "café", "greenhouse tray"):
                        tq = text.trigram_query(query)
                        reference = list(s._trigram_scores(tq, None, active, params, 24).items())
                        actual = list(s._trigram_scores(tq, idx, active, params, 24).items())
                        self.assertEqual(actual, reference)

    def test_warm_lexical_scores_follow_changes_and_still_recheck_metadata(self):
        from teresis import classical
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"record for cinnamon {i}",
                   "created_at": i+1} for i in range(600))
        q = "cinnamon"
        options = dict(scope="p", k=5, inherit=False, touch=False)
        before = s.recall(q, **options)
        with patch.object(classical, "rm3_scores", side_effect=AssertionError("repeated lexical work")):
            self.assertEqual([m.id for m in before], [m.id for m in s.recall(q, **options)])
        s.forget(before[0].id, hard=True)
        after = s.recall(q, **options)
        self.assertNotIn(before[0].id, {m.id for m in after})
        self.assertFalse(s.recall(q, **dict(options, scope="elsewhere")))
        self.assertEqual(len(after), len(before))
        self.assertTrue(s.recall("cinnamon\udc89", **options))

    def test_source_change_evicts_private_records_from_warm_search(self):
        s = self.store
        s.import_({"id": str(i), "scope": "p", "content": f"note {i}", "created_at": i} for i in range(512))
        mid = s.recall("note", scope="p", touch=False)[0].id
        s.update(mid, source="hermes:native-dialogue")
        self.assertNotIn(mid, {r.id for r in s.recall("note", scope="p", touch=False)})
