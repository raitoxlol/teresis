"""Differential tests for incremental visibility and lossless write candidate pruning."""
import random
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import evidence, text as T
from teresis.store import MemoryStore


class IncrementalIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "mem.db"
        self.now = 1000
        self.s = self.open()

    def open(self):
        store = MemoryStore(self.path, embedder=None, reranker=None, clock=lambda: self.now)
        self.addCleanup(store.close)
        return store

    def packet(self, store):
        p = evidence.build_packet(store, "orchid greenhouse tray", ["project/a", "user"],
                                  limit=12, budget=1200, inherit=False)
        return p.ids, p.render()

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
                with patch.object(self.s, "_possible_duplicate", return_value=True), patch.object(
                        self.s, "_rank_write_candidates", self.baseline_candidates):
                    self.assertEqual(optimized, decision(), text)
                decisions.add(optimized[1] if optimized else None)
        self.assertEqual(decisions, {None, "dup", "refine"})

    @staticmethod
    def baseline_candidates(c, query, scope, kind, active, params):
        return c.execute(
            f"SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid=f.rowid "
            f"WHERE memories_fts MATCH ? AND m.scope=? AND m.kind=? AND {active} "
            f"ORDER BY bm25(memories_fts) LIMIT 5", [query, scope, kind, *params]).fetchall()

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
                expected = [(mid, n / len(grams)) for mid, n in rows if n / len(grams) >= self.s.w.min_trigram_overlap]
                self.assertEqual(list(self.s._trigram_scores(tq, idx, where, params, 30).items()), expected[:30])
