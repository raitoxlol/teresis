"""Differential tests for incremental visibility and lossless write candidate pruning."""
import random
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import classical, evidence, ranking, text as T
from teresis.store import MemoryStore


class IncrementalIndexTests(unittest.TestCase):
    def test_batched_fields_match_individual_rows_and_reuse_visible_documents(self):
        rows = [dict(rowid=i, id=str(i), content=f"Running {i} " + ("京都 café" if i % 3 else "plain"),
                     tags="東京" if i % 4 else "", key="Résumé" if i % 5 else None,
                     expires_at=123 if i % 7 else None) for i in range(1, 151)]
        rows[70]["content"] = "界 " * 32768
        rows[90]["content"] = "…"
        rows[91]["content"] = "café\0launch"
        expected, actual = classical.ScopeIndex(), classical.ScopeIndex()
        shared = {}
        with ranking._index_tokenizer() as tokenize:
            for row in rows:
                expected.update((), [row], tokenize, {})
            overlap = classical.ScopeIndex()
            overlap.update((), rows[::7], tokenize, shared)
            # A changed field invalidates a shared document even at the same rowid.
            shared[1] = classical.Document("1", ("old", "", ""), (["old"], (), ()))
            calls = []

            def batch(texts):
                calls.append(len(texts))
                return tokenize(texts)

            actual.update((), iter(rows), batch, shared)
        self.assertLess(len(calls), 10)
        self.assertIs(actual.docs[8], overlap.docs[8])
        self.assertEqual(list(actual.docs), list(expected.docs))
        self.assertEqual(actual.expiries, expected.expiries)
        self.assertEqual(actual.sum_dl, expected.sum_dl)
        self.assertEqual(actual.postings, expected.postings)
        for rid, doc in actual.docs.items():
            self.assertEqual(doc.top, expected.docs[rid].top)
            self.assertEqual(doc.fields, expected.docs[rid].fields)

    def test_sparse_cosine_matches_full_norms_after_changes_and_dense_queries(self):
        def row(rid, content):
            return dict(rowid=rid, id=str(rid), content=content, tags="tag", key="", expires_at=None)

        index = classical.ScopeIndex()
        rows = {i: row(i, f"shared region {i} common") for i in range(1, 101)}
        rows[1] = row(1, "shared amber common")
        rows[2] = row(2, "shared amber amber orchid rare common")
        rows[3] = row(3, "shared violet rare common")
        index.update((), rows.values(), None, {})

        def check():
            full = classical.ScopeIndex()
            full.update((), rows.values(), None, {})
            full.tfidf_cosine({"common": 1.0})
            self.assertEqual(len(full.doc_l2), len(rows))
            for term, expected in (("orchid", {2}), ("violet", {2, 3}), ("rare", {2, 3})):
                query = {term: 1.25}
                self.assertEqual(index.tfidf_cosine(query), full.tfidf_cosine(query))
                self.assertEqual(index.doc_l2, {i: full.doc_l2[i] for i in expected})
            self.assertEqual(index.tfidf_cosine({"common": 1.0}), full.tfidf_cosine({"common": 1.0}))
            self.assertEqual(index.doc_l2, full.doc_l2)

        check()
        rows[101] = row(101, "shared amber common")
        index.update({101}, [rows[101]], None, {})
        check()
        del rows[1]
        index.update({1}, [], None, {})
        check()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "mem.db"
        self.now = 1000
        self.s = self.open()

    def open(self, *, one_shot_recall=False):
        store = MemoryStore(self.path, one_shot_recall=one_shot_recall, embedder=None, reranker=None, clock=lambda: self.now)
        self.addCleanup(store.close)
        return store

    def packet(self, store):
        p = evidence.build_packet(store, "orchid greenhouse tray", ["project/a", "user"],
                                  limit=12, budget=1200, inherit=False)
        return p.ids, p.render()

    def test_cli_skips_miss_build_but_reusable_store_warms_for_next_hit(self):
        from teresis import cli

        for i in range(24):
            self.s.remember(f"Status project {i} ready", scope="a", key=f"slot{i}")
        with patch.object(MemoryStore, "_index_rows", side_effect=AssertionError("CLI built index")):
            with patch("builtins.print"):
                self.assertEqual(cli.main(["--db", str(self.path), "recall", "kubernetes", "--scope", "a"]), 0)
        self.assertEqual(self.s.recall("kubernetes", scope="a", touch=False), [])
        self.assertTrue(self.s._scope_index_cache)
        with patch.object(self.s, "_index_rows", side_effect=AssertionError("hit rebuilt index")):
            self.assertTrue(self.s.recall("status", scope="a", touch=False))

    def test_cold_miss_skips_build_and_rechecks_visibility_and_peer_writes(self):
        self.s = self.open(one_shot_recall=True)
        writer = self.open()
        for i in range(24):
            writer.remember(f"Status project {i} ready", scope="a", key=f"slot{i}")
        hidden = writer.remember("Kubernetes cluster", scope="b")

        def search(scope):
            return [m.id for m in self.s.recall("kubernetes", scope=scope, inherit=False, touch=False)]

        with patch.object(self.s, "_index_rows", side_effect=AssertionError("built index")):
            self.assertEqual(search("a"), [])
            self.assertEqual(search("a"), [])
            self.assertFalse(self.s._stats_cache)
            self.assertEqual(search("b"), [hidden.id])
            self.assertEqual(search("a"), [])
        visible = writer.remember("Kubernetes cluster", scope="a")
        self.assertEqual(search("a"), [visible.id])
        with patch.object(self.s, "_cold_lexical_miss", side_effect=AssertionError("probed warm index")):
            self.assertEqual(search("a"), [visible.id])
        writer.forget(visible.id, hard=True)
        self.assertEqual(search("empty"), [])
        self.assertFalse(any(d.mid == visible.id for d in self.s._shared_docs.values()))

    def test_cold_miss_expires_on_clock_rewind_and_local_write(self):
        self.s = self.open(one_shot_recall=True)
        target = self.s.remember("Kubernetes cluster", scope="a", ttl_days=1)
        self.now += 86400
        self.assertEqual(self.s.recall("kubernetes", scope="a", touch=False), [])
        self.now -= 86400
        self.assertEqual(self.s.recall("kubernetes", scope="a", touch=False)[0].id, target.id)
        self.assertEqual(self.s.recall("orchids", scope="b", touch=False), [])
        tagged = self.s.remember("Garden notes", scope="b", tags=["orchid"])
        self.assertEqual(self.s.recall("orchids", scope="b", touch=False)[0].id, tagged.id)

    def test_cold_probe_preserves_trigrams_and_unicode_porter_matches(self):
        target = self.s.remember("Kubernetes café", scope="a")
        for query in ("kubernetis", "cafe", "café"):
            with self.subTest(query=query):
                hits = self.open(one_shot_recall=True).recall(query, scope="a", touch=False)
                self.assertEqual([m.id for m in hits], [target.id])

    def test_many_hidden_postings_fall_back_without_losing_later_visible_hit(self):
        self.s = self.open(one_shot_recall=True)
        for i in range(34):
            self.s.remember(f"Kubernetes deployment {i}", scope="hidden", key=str(i))
        for i in range(23):
            self.s.remember(f"Garden plans {i}", scope="a", key=str(i))
        self.assertEqual(self.s.recall("kubernetes", scope="a", touch=False), [])
        self.assertTrue(self.s._scope_index_cache)
        target = self.s.remember("Kubernetes cluster", scope="a")
        hits = self.open(one_shot_recall=True).recall("kubernetes", scope="a", touch=False)
        self.assertEqual([m.id for m in hits], [target.id])

    def test_committed_deltas_match_rebuild_through_mutations_and_clock_changes(self):
        writer = self.open()
        for i in range(32):
            writer.remember(f"Orchid greenhouse tray {i} needs water", scope="project/a", key=f"k{i}")
        first = writer.remember("Orchid tray holds basil", key="tray", scope="project/a")
        reader = self.s
        self.packet(reader)
        slots = {key: id(index) for key, index in reader._scope_index_cache.items()}
        self.assertTrue(slots)

        def check():
            with MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None) as fresh:
                self.assertEqual(self.packet(reader), self.packet(fresh))
                for key, cached in reader._scope_index_cache.items():
                    cold = fresh._scope_index_cache[key]
                    self.assertEqual(id(cached), slots[key])
                    self.assertEqual((cached.total, cached.avgdl, cached.postings, cached.doc_l2),
                                     (cold.total, cold.avgdl, cold.postings, cold.doc_l2))

        expiring = writer.remember("Orchid tray holds coriandre épicée", key="tray", scope="project/a",
                                   ttl_days=1)
        self.assertIn(first.id, expiring.replaced)
        check()
        writer.update(expiring.id, tags=["récolte", "orchid-tray"])
        check()
        self.now += 86_400
        check()
        self.now -= 86_400
        check()
        with self.assertRaises(RuntimeError), writer.transaction():
            writer.forget(expiring.id)
            writer.remember("Orchid tray in a rolled back transaction", scope="project/a")
            raise RuntimeError
        check()
        writer.forget(expiring.id)
        check()
        writer.forget(expiring.id, hard=True)
        writer.remember("Orchid tray for the new cuttings", scope="user", key="cuttings")
        check()

    def test_empty_scope_skips_global_postings_until_visible_rows_change(self):
        writer = self.open()
        writer.remember("simple hidden note", scope="project/b")

        def recall():
            return self.s.recall("simple note", scope="project/a", inherit=False, touch=False, explain=True)

        def check_empty():
            statements = []
            self.s._conn.set_trace_callback(statements.append)
            try:
                self.assertEqual(recall(), [])
            finally:
                self.s._conn.set_trace_callback(None)
            self.assertFalse([sql for sql in statements if " MATCH " in sql.upper()])

        check_empty()
        check_empty()
        visible = writer.remember("simple visible note", scope="project/a", ttl_days=1)
        hit, = recall()
        self.assertEqual(hit.id, visible.id)
        self.now += 86_400
        check_empty()
        self.now -= 86_400
        restored, = recall()
        self.assertEqual((restored.id, restored.score, restored.why), (hit.id, hit.score, hit.why))

    def test_empty_scope_does_not_hide_uncommitted_writes(self):
        def ids():
            return [m.id for m in self.s.recall("simple", scope="project/a", inherit=False, touch=False)]

        self.assertEqual(ids(), [])
        with self.assertRaises(RuntimeError), self.s.transaction():
            note = self.s.remember("simple temporary note", scope="project/a")
            self.assertEqual(ids(), [note.id])
            raise RuntimeError("roll back")
        self.assertEqual(ids(), [])
        note = self.s.remember("simple permanent note", scope="project/a")
        self.assertEqual(ids(), [note.id])

    def test_reader_rechecks_replaced_rowid_and_rebuilds_after_missing_window(self):
        writer = self.open()
        for i in range(24):
            writer.remember(f"Orchid greenhouse tray number {i}", key=f"slot{i}", scope="project/a")
        self.packet(self.s)
        original = next(iter(self.s._scope_index_cache.values()))
        with writer.transaction() as c:
            c.execute("INSERT OR REPLACE INTO memories(id,scope,content,content_hash,created_at,updated_at) "
                      "SELECT id,'elsewhere',content,content_hash,created_at,updated_at FROM memories WHERE key='slot1'")
        with MemoryStore(self.path, clock=lambda: self.now) as fresh:
            self.assertEqual(self.packet(self.s), self.packet(fresh))
        self.assertIs(original, next(iter(self.s._scope_index_cache.values())))
        self.assertEqual(original.total, 23)
        with writer.transaction() as c:
            c.executemany("UPDATE memories SET tags=? WHERE key='slot0'", [(str(i),) for i in range(2050)])
        with MemoryStore(self.path, clock=lambda: self.now) as fresh:
            self.assertEqual(self.packet(self.s), self.packet(fresh))
        self.assertIsNot(original, next(iter(self.s._scope_index_cache.values())))

    def test_refinement_with_eight_unseen_terms(self):
        old = self.s.remember("Aurora telemetry indexes lunar signals", scope="mission")
        result = self.s.remember("Aurora telemetry indexes lunar signals red green violet amber jade snow dusk mauve",
                                 scope="mission")
        self.assertEqual((result.status, result.replaced), ("refined", [old.id]))

    def test_near_probe_agrees_with_full_bm25_on_seeded_scope(self):
        rng = random.Random(82)
        texts = []
        for i in range(224):
            terms = [f"stem{rng.randrange(64)}" for _ in range(rng.randint(4, 18))]
            fact = " ".join(terms)
            self.s.remember(fact, key=f"k{i}", scope="s")
            texts.append(fact)
        active, params = self.s._active_sql()
        decisions = set()
        for n in range(200):
            text = rng.choice(texts)
            if n % 3 == 1:
                text += " " + " ".join(f"unseen{rng.randrange(50000)}" for _ in range(8))
            elif n % 3 == 2:
                text = " ".join(rng.choices(text.split() + ["distant"], k=7))
            with self.s.transaction() as c:
                def decision():
                    hit = self.s._near_duplicate(c, text, "s", "fact", active, params)
                    return (hit[0]["id"], hit[1]) if hit else None
                optimized = decision()
                with patch.object(self.s, "_rank_write_candidates", self.baseline_candidates):
                    self.assertEqual(optimized, decision(), text)
                decisions.add(optimized[1] if optimized else None)
        self.assertEqual(decisions, {None, "dup", "refine"})

    @staticmethod
    def baseline_candidates(c, query, scope, kind, active, params, *, terms=None):
        return c.execute(
            f"SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
            f"WHERE memories_fts MATCH ? AND m.scope=? AND m.kind=? AND {active} "
            f"ORDER BY bm25(memories_fts) LIMIT 5", [query, scope, kind, *params]).fetchall()

    def test_sparse_probe_only_skips_masks_for_complete_results(self):
        text = "Café orbital telemetry"
        active, params = self.s._active_sql()
        for hidden in (31, 32, 33):
            with self.subTest(hidden=hidden), self.s.transaction() as c:
                c.execute("DELETE FROM memories")
                for i in range(hidden):
                    self.s.remember(f"{text} {i}", scope="other", key=str(i))
                target = self.s.remember(text, scope="s", key="target")
                with patch.object(self.s, "_possible_duplicate", wraps=self.s._possible_duplicate) as masks:
                    hit = self.s._near_duplicate(c, text + " dashboard", "s", "fact", active, params)
                    self.assertEqual((hit[0]["id"], hit[1]), (target.id, "refine"))
                    self.assertEqual(masks.called, hidden >= 32)
                args = c, T.fts_query("cafe"), "s", "fact", active, params
                self.assertEqual([r["id"] for r in self.s._rank_write_candidates(*args, recent=True)],
                                 [target.id])

    def test_native_rank_merges_noncontiguous_scoped_runs(self):
        active, params = self.s._active_sql()
        with self.s.transaction() as c:
            for i in range(40):
                text = ["Café noir telemetry", "CAFÉ warning", "Porter's fern", "a-b-c"][(i // 2) % 4]
                c.execute("INSERT INTO memories(rowid,id,scope,content,tags,content_hash,created_at,updated_at)"
                          " VALUES(?,?,?,?,?,?,0,0)", (i * 300 + 1, str(i), ["a", "b"][i % 2], text,
                                                       "tagged tag", T.content_hash(text)))
            for query in ("café tag", "a-b-c tagged", "Porter's fern noir", "green"):
                args = c, T.fts_query(query), "a", "fact", active, params
                self.assertEqual([r["id"] for r in self.s._rank_write_candidates(*args)],
                                 [r["id"] for r in self.baseline_candidates(*args)])

    def test_ambiguous_bm25_ties_follow_analyzed_database_plan(self):
        # When a scope is selective ANALYZE can make the legacy probe visit
        # episode-time index order. Timestamp order here reverses rowid order.
        with closing(sqlite3.connect(":memory:")) as c:
            c.row_factory = sqlite3.Row
            c.executescript("""
                CREATE TABLE memories(id TEXT PRIMARY KEY, scope TEXT, kind TEXT, content TEXT,
                                      created_at REAL, deleted_at REAL, superseded_by TEXT, expires_at REAL);
                CREATE INDEX active_scope ON memories(scope) WHERE superseded_by IS NULL AND deleted_at IS NULL;
                CREATE INDEX episode_time ON memories(scope, created_at) WHERE kind='episode';
                CREATE VIRTUAL TABLE memories_fts USING fts5(content);
            """)
            c.executemany("INSERT INTO memories(id,scope,kind,content,created_at) VALUES(?,?,?,'alpha beta gamma',?)",
                          ((str(i), str(i // 10), "episode" if i % 3 == 0 else "fact", -i) for i in range(9000)))
            c.execute("INSERT INTO memories_fts(rowid,content) SELECT rowid,content FROM memories")
            c.execute("ANALYZE")
            active, params = self.s._active_sql()
            args = c, T.fts_query("alpha beta gamma novel"), "0", "episode", active, params
            self.assertEqual([r["id"] for r in self.s._rank_write_candidates(*args)],
                             [r["id"] for r in self.baseline_candidates(*args)])
            # The same tied scope with only ten global matches.
            c.execute("DELETE FROM memories_fts WHERE rowid > 10")
            self.assertEqual([r["id"] for r in self.s._rank_write_candidates(*args)],
                             [r["id"] for r in self.baseline_candidates(*args)])

    def test_claim_cutoff_and_fallback_match_fts_including_timestamp_ties(self):
        texts = ["tag-only row", "port 8010", "Porter's café", "unit 8000", "alpha-beta"]
        for i in range(40):
            self.s.remember(f"{texts[i % 5]} item {i}", key=f"key.{i}", tags=["signal"] if i % 3 else [],
                            scope="a")
        active, params = self.s._active_sql()
        with self.s.transaction() as c:
            for text in ("signals", "alpha-beta", "porter cafe", "novelword", "the", "!!!"):
                q = T.fts_query(text)
                expected = [] if q is None else c.execute(
                    f"SELECT m.content FROM memories_fts f JOIN memories m ON m.rowid=f.rowid WHERE "
                    f"memories_fts MATCH ? AND m.scope='a' AND m.kind='fact' AND {active} "
                    "ORDER BY m.created_at DESC LIMIT 10", [q, *params]).fetchall()
                if not expected:
                    expected = c.execute(f"SELECT m.content FROM memories m WHERE scope='a' AND kind='fact' AND "
                                         f"{active} ORDER BY created_at DESC LIMIT 10", params).fetchall()
                with patch("teresis.claims.relation", return_value=None) as relation:
                    self.s._claim_correction(c, text, "a", "fact", active, params)
                    self.assertEqual([call.args[0] for call in relation.call_args_list], [r[0] for r in expected])

    def test_trigram_ascii_scores_match_sql_and_unicode_fallback(self):
        for i in range(48):
            self.s.remember(f"ABC trays with greenhouse mist {i} and pot{i}log", scope="project/a", key=f"k{i}")
        self.s.remember("Québec Kelvin CAFÉ Straße ábć tray", scope="project/a", key="unicode")
        active, params = self.s._active_sql()
        where, params = active + " AND m.scope=?", [*params, "project/a"]
        with self.s._snapshot():
            idx = self.s._get_scope_index(where, params)
            for text in ("gReenHOuse misst", "abctray trays", "pot3log", "greenhôuse", "québec café ķelvin"):
                tq = T.trigram_query(text, max_grams=24)
                grams = tq.split(" OR ")
                union = " UNION ALL ".join("SELECT rowid FROM memories_tri WHERE memories_tri MATCH ?" for _ in grams)
                rows = self.s._conn.execute(
                    f"SELECT m.id, count(*) AS n FROM ({union}) AS g JOIN memories m ON m.rowid=g.rowid "
                    f"WHERE {where} GROUP BY m.rowid ORDER BY n DESC, m.rowid", [*grams, *params])
                scores = [(mid, n / len(grams)) for mid, n in rows]
                for threshold in (0.0, 1 / 3, 0.5, 0.75, 1.0):
                    expected = [(mid, score) for mid, score in scores if score >= threshold]
                    with patch.object(self.s.w, "min_trigram_overlap", threshold):
                        actual = self.s._trigram_scores(tq, idx, where, params, 30)
                        unindexed = self.s._trigram_scores(tq, None, where, params, 30)
                    self.assertEqual(list(actual.items()), expected[:30], (text, threshold))
                    self.assertEqual(list(unindexed.items()), expected[:30], (text, threshold))

    def test_unindexed_trigram_endpoints_follow_snapshot_and_visibility(self):
        reader, writer = self.s, self.open()
        tq = T.trigram_query("abcdef")

        def scores(store):
            where, params = store._active_sql()
            with store._snapshot():
                return store._trigram_scores(tq, None, where + " AND m.scope='p'", params, 5)

        writer.remember("abcdef", scope="hidden")
        self.assertEqual(scores(reader), {})
        writer.import_([{"id": "edge", "scope": "p", "content": "abcd",
                         "created_at": 900, "expires_at": 1010}])
        self.assertEqual(scores(reader), {"edge": 0.5})
        self.now = 1010
        self.assertEqual(scores(reader), {})
        self.now = 1000
        with self.assertRaises(RuntimeError), writer.transaction():
            hit = writer.remember("cdef", scope="p")
            self.assertEqual(scores(writer), {"edge": 0.5, hit.id: 0.5})
            self.assertEqual(scores(reader), {"edge": 0.5})
            raise RuntimeError("rollback")
        self.assertEqual(scores(writer), {"edge": 0.5})
        writer.forget("edge", hard=True)
        self.assertEqual(scores(reader), {})

    def test_sparse_trigram_lookup_seeks_a_range_and_filters_its_hits(self):
        self.s.import_([{"id": str(i), "scope": "project/a" if i % 2 else "project/b",
                         "content": "Hesperides" if i in (40, 41) else f"Sample wagon {i}", "created_at": i}
                        for i in range(1024)])
        grams = T.trigram_query("hesperides").split(" OR ")
        c = self.s._conn
        rows = c.execute("SELECT rowid, id FROM memories WHERE scope='project/a' ORDER BY rowid").fetchall()
        # A seek per gram is cheap. A separate FTS5 lookup for every row and
        # gram would exceed this many SQLite instructions even on a small store.
        c.set_progress_handler(lambda: 1, 100_000)
        try:
            hits = list(self.s._native_trigram_hits(grams, rows, len(grams)))
        finally:
            c.set_progress_handler(None, 0)
        self.assertEqual([(count, mid) for count, _, mid in hits], [(-len(grams), "41")])

    def test_trigram_stops_when_overlap_is_impossible(self):
        probes = []

        class Counted(str):
            def __contains__(self, gram):
                probes.append(gram)
                return super().__contains__(gram)

        for i in range(20):
            self.s.remember(f"orchid supply {i}", key=f"k{i}")
        active, params = self.s._active_sql()
        with self.s._snapshot():
            idx = self.s._get_scope_index(active, params)
            for doc in idx.docs.values():
                doc.ascii_lower = Counted(doc.ascii_lower)
            tq = T.trigram_query("abcdefghij")
            with patch.object(self.s.w, "min_trigram_overlap", 0.75):
                self.assertEqual(self.s._trigram_scores(tq, idx, active, params, 1), {})
            self.assertLessEqual(len(probes), 3 * idx.total)  # Six of eight grams needed.

    def test_bounded_lexical_channels_keep_the_same_ties_and_phrase_pool(self):
        topics = ("cypress", "basil terracotta", "thyme", "parsley")
        self.s.import_({"content": f"greenhouse tray {topics[i % 4]} seedling {i}",
                        "id": f"r{i}", "scope": "user", "created_at": 100} for i in range(1024))
        active, params = self.s._active_sql()
        with self.s._snapshot():
            idx = self.s._get_scope_index(active, params)
            query = "greenhouse tray basil"

            def rank(limit):
                return self.s._rank_lexical_indexed(T.fts_query(query), query, idx, limit)

            full = rank(1024)
            self.assertTrue(all(full))
            for limit in (1, 8, 48, 60):
                for channel, (small, large) in enumerate(zip(rank(limit), full)):
                    expected = list(large.items())
                    self.assertEqual(list(small.items()), expected if channel == 2 else expected[:limit])

    def test_score_selection_respects_rowid_and_feedback_insertion_order(self):
        scores = {i: float(i % 3) for i in reversed(range(1024))}
        self.assertEqual(classical.top_rows(scores, 4), [2, 5, 8, 11])
        self.assertEqual(classical.top_rows(scores, 4, tie_by_rowid=False), [1022, 1019, 1016, 1013])

    def test_in_place_backup_restore_invalidates_recall_masks_and_pre_journal_snapshots(self):
        from contextlib import closing
        import sqlite3

        def copy_db(src, dst):
            with closing(sqlite3.connect(src)) as s_conn, closing(sqlite3.connect(dst)) as d_conn:
                s_conn.backup(d_conn)

        target = self.path.parent / "restore_target.db"
        backup = self.path.parent / "restore_backup.db"
        with MemoryStore(target, clock=lambda: 1000, embedder=None, reranker=None) as w:
            for i in range(23):
                w.remember(f"bamboo inventory counter batch{i}", key=f"filler{i}", scope="project/a")
        copy_db(target, backup)
        # 1. Divergent same-seq and forward-seq restores into same inode.
        with MemoryStore(target, clock=lambda: 1000, embedder=None, reranker=None) as reader, \
                MemoryStore(backup, clock=lambda: 1000, embedder=None, reranker=None) as branch:
            reader.remember("zirconium monorail survey", key="last", scope="project/a")
            branch.remember("kookaburra mangrove study", key="last", scope="project/a")
            self.assertTrue(reader.recall("zirconium", scope="project/a", inherit=False, touch=False))
            copy_db(backup, target)
            self.assertEqual([m.content for m in reader.recall("kookaburra", scope="project/a", inherit=False, touch=False)],
                             ["kookaburra mangrove study"])
            self.assertEqual(reader.recall("zirconium", scope="project/a", inherit=False, touch=False), [])
            # Divergent forward-seq restore (branch adds another row after diverging at seq 24).
            branch.remember("wildflowers canyon survey", key="flowers", scope="project/a")
            reader.remember("obsolete local row", key="extra", scope="project/a")
            copy_db(backup, target)
            self.assertEqual([m.content for m in reader.recall("wildflowers", scope="project/a", inherit=False, touch=False)],
                             ["wildflowers canyon survey"])
            # Pre-journal backup restore (no index_changes table) recovers cleanly.
            with closing(sqlite3.connect(backup)) as bc, bc:
                bc.execute("DROP TRIGGER IF EXISTS index_mem_insert")
                bc.execute("DROP TRIGGER IF EXISTS index_mem_update")
                bc.execute("DROP TRIGGER IF EXISTS index_mem_delete")
                bc.execute("DROP TRIGGER IF EXISTS index_mem_replace")
                bc.execute("DROP TRIGGER IF EXISTS index_mem_rekey")
                bc.execute("DROP TRIGGER IF EXISTS index_changes_trim")
                bc.execute("DROP TABLE IF EXISTS index_changes")
            copy_db(backup, target)
            self.assertEqual([m.content for m in reader.recall("kookaburra", scope="project/a", inherit=False, touch=False)],
                             ["kookaburra mangrove study"])
        # 2. Divergent write masks.
        m_target, m_backup = self.path.parent / "mask_t.db", self.path.parent / "mask_b.db"
        with MemoryStore(m_target, clock=lambda: 1000, embedder=None, reranker=None) as w:
            w.remember("walrus dolphins badgers turtles", scope="a", kind="episode")
        with MemoryStore(m_backup, clock=lambda: 1000, embedder=None, reranker=None) as w:
            old = w.remember("aurora telemetry indexes lunar signals", scope="a", kind="episode")
        with MemoryStore(m_target, clock=lambda: 1000, embedder=None, reranker=None) as warm:
            warm.remember("walrus dolphins badgers turtles and", scope="a", kind="episode")
            copy_db(m_backup, m_target)
            res = warm.remember("aurora telemetry indexes lunar signals red green violet amber jade snow dusk mauve",
                                scope="a", kind="episode")
            self.assertEqual((res.status, res.replaced), ("refined", [old.id]))

    def test_peer_hard_forget_evicts_forgotten_text_from_all_warm_scope_caches(self):
        db = self.path.parent / "peer_purge.db"
        with MemoryStore(db, clock=lambda: 1000, embedder=None, reranker=None) as w:
            for i in range(23):
                w.remember(f"bamboo propagation cultivar{i}", scope="project/a", key=f"filler{i}")
            target_id = w.remember("camellia hardforgetcanary", scope="project/a", key="camellia").id
        ts = 1000
        for ro in (False, True):
            with MemoryStore(db, clock=lambda: ts, read_only=ro, embedder=None, reranker=None) as reader:
                self.assertTrue(reader.recall("hardforgetcanary", scope="project/a", inherit=False, touch=False))
                self.assertTrue(reader.recall("hardforgetcanary", scope="project/a/child", inherit=True, touch=False))
                self.assertTrue(reader.recall("hardforgetcanary", scope="project/a", inherit=False, as_of=ts, touch=False))
                self.assertEqual(len(reader._scope_index_cache), 3)
                with MemoryStore(db, clock=lambda: ts + 1, embedder=None, reranker=None) as peer:
                    peer.forget(target_id, hard=True)
                    # Insert an unrelated memory in another scope so SQLite reuses the highest rowid.
                    peer.remember("unrelated replacement reusing rowid", scope="project/other", key=f"other.{ro}")
                self.assertEqual(reader.recall("hardforgetcanary", scope="project/a", inherit=False, touch=False), [])
                retained = [k for k, idx in reader._scope_index_cache.items()
                            if any(d.mid == target_id for d in idx.docs.values())]
                self.assertEqual(retained, [])
                self.assertFalse(any(d.mid == target_id for d in reader._shared_docs.values()))
            if not ro:
                ts = 1002
                with MemoryStore(db, clock=lambda: ts, embedder=None, reranker=None) as w:
                    target_id = w.remember("camellia hardforgetcanary", scope="project/a", key="camellia").id
