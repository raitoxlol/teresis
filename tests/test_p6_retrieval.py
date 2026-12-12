"""Retrieval: Python-side stems match the FTS5 index, IDF is scope-local and positive, document
lengths are counted in words, and entity expansion takes a fixed number of queries."""

from __future__ import annotations

import math
import sqlite3
import tempfile
import unittest
from pathlib import Path

from teresis import evidence as E
from teresis import ranking
from teresis import text as T
from teresis.store import MemoryStore, _idf

T0 = 1_750_000_000.0


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = MemoryStore(str(Path(tmp.name) / "m.db"), embedder=None, reranker=None, clock=lambda: T0)
        self.addCleanup(self.s.close)

    def add(self, content: str, scope: str = "a", **kw) -> str:
        return self.s.remember(content, scope=scope, **kw).id

    def bm25(self, query: str, scope: str = "a") -> dict[str, float]:
        """Scores of every row of ``scope`` that FTS matches."""
        fq = T.fts_query(query)
        with self.s._snapshot():
            rows = self.s._q("SELECT m.id, m.content, m.tags, m.key FROM memories_fts f"
                             " JOIN memories m ON m.rowid=f.rowid WHERE memories_fts MATCH ? AND m.scope=?",
                             [fq, scope])
            return self.s._visible_bm25(fq, rows, "m.scope=?", [scope])


class PorterStems(_Case):
    def test_forms_the_index_matches_get_a_real_score(self):
        for i, (asked, stored) in enumerate((("promote", "promotions"), ("promotions", "promote"),
                                             ("drop", "dropped"), ("symbol", "symbolizes"),
                                             ("studies", "studied"), ("cafe", "cafés"),
                                             ("résumé", "resume"))):
            with self.subTest(asked=asked, stored=stored):
                scope = f"p{i}"
                mid = self.add(f"Notes mention {stored} here", scope=scope)
                for n in range(4):
                    self.add(f"Unrelated filler number {n}", scope=scope)
                scores = self.bm25(asked, scope)
                self.assertEqual(list(scores), [mid])
                self.assertGreater(scores[mid], 0.1)

    def test_a_term_of_several_words_gets_a_real_score(self):
        mid = self.add("The cluster runs in us-east-2 today")
        for n in range(4):
            self.add(f"Unrelated filler number {n}")
        self.assertGreater(self.bm25("us-east-2")[mid], 0.1)

    def test_inflected_query_terms_do_not_multiply_scores(self):
        self.add("Billing bill billed invoices")
        self.add("Service owner Priya")
        self.assertEqual(self.bm25("billing service owner"),
                         self.bm25("billing billed bill service owner"))

    def test_distinct_index_terms_with_the_same_python_stem(self):
        rare = "\u01e1tlas"
        shared = self.add(f"Survey labels include atlas and {rare}")
        plain_only = self.add("An atlas for the road")
        rare_only = self.add(f"Reading about {rare}")
        for unequal_frequencies in (False, True):
            with self.subTest(unequal_frequencies=unequal_frequencies):
                if unequal_frequencies:
                    self.add("An atlas of mountain ranges")
                a, b = self.bm25("atlas"), self.bm25(rare)
                self.assertNotEqual(a.keys(), b.keys())
                for query in (f"atlas {rare}", f"{rare} atlas"):
                    scores = self.bm25(query)
                    self.assertAlmostEqual(scores[plain_only], a[plain_only])
                    self.assertAlmostEqual(scores[rare_only], b[rare_only])
                    self.assertAlmostEqual(scores[shared], a[shared] + b[shared])

    def test_equal_length_rows_count_only_the_requested_spelling(self):
        rare = "\u01e1tlas"
        rows = [self.add(text) for text in ("atlas plain", f"atlas {rare}", "atlas atlas")]
        scores = self.bm25("atlas")
        self.assertAlmostEqual(scores[rows[0]], scores[rows[1]])
        self.assertLess(scores[rows[1]], scores[rows[2]])

    def test_distinct_spellings_in_tags_and_keys_stay_scope_local(self):
        rare = "\u01e1tlas"
        tagged = self.add("Mountain trail notes", tags=["atlas"])
        keyed = self.add("Printed survey maps", key=rare)
        query = f"atlas {rare}"
        expected = {tagged: self.bm25("atlas")[tagged], keyed: self.bm25(rare)[keyed]}
        self.assertEqual(self.bm25(query), expected)
        self.add(f"Unrelated {rare} waypoint", scope="other", tags=["atlas"])
        self.assertEqual(self.bm25(query), expected)

    def test_multiword_terms_remain_distinct_from_single_stems(self):
        self.add("The cluster runs in us-east-2 today")
        scores = self.bm25("us-east-2")
        combined = self.bm25("us-east-2 east")
        self.assertGreater(next(iter(combined.values())), next(iter(scores.values())))

    def test_stemmer_agrees_with_fts5(self):
        words = """a is as ties flies sses caresses ponies caress cats feed agreed eed plastered bled motoring
            sing conflated troubled sized hopping tanned falling hissing fizzed failing filing happy sky
            relational conditional rational valenci hesitanci digitizer conformabli radicalli differentli
            vileli analogousli vietnamization predication operator feudalism decisiveness hopefulness
            callousness formaliti sensitiviti sensibiliti geologi triplicate formative formalize electriciti
            electrical hopeful goodness revival allowance inference airliner gyroscopic adjustable defensible
            irritant replacement adjustment dependent adoption homologou communism activate angulariti
            homologous effective bowdlerize probate rate cease controll roll promote promotions drop dropped
            symbol symbolizes studies studied yying ayyed 2023 abc123 naïve café""".split()
        words += ["x" * 70 + "ing", "né"]
        c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='porter unicode61 remove_diacritics 2')")
        c.executemany("INSERT INTO t(rowid, x) VALUES (?,?)", enumerate(words, 1))
        c.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, instance)")
        indexed = {doc: term for term, doc in c.execute("SELECT term, doc FROM v")}
        for i, word in enumerate(words, 1):
            self.assertEqual(T.porter_stem(T.fold_diacritics(word)), indexed[i], word)

    def test_ascii_word_boundaries_and_case_match_the_index(self):
        phrases = [f"Workers{chr(c)}Running{chr(c)}123" for c in range(128)]
        with ranking._index_tokenizer() as tokenize:
            self.assertEqual([ranking._ascii_fts_terms(p) for p in phrases], tokenize(phrases))

    def test_ascii_identifiers_match_sqlite_without_filling_the_word_cache(self):
        phrases = [f"Build #{100000 + n} server{n} finished at 12:00 on 2026-12-10" for n in range(500)]
        with ranking._index_tokenizer() as tokenize:
            expected = tokenize(phrases)
        T.porter_stem.cache_clear()
        actual = [ranking._ascii_fts_terms(p) for p in phrases]
        self.assertEqual(actual, expected)
        self.assertIs(actual[0][-3], actual[1][-3])  # repeated year
        self.assertLessEqual(T.porter_stem.cache_info().currsize, 10)

    def test_hard_forget_drops_cached_words(self):
        mid = self.add("The zorblatting schedule changed")
        self.assertTrue(self.bm25("zorblatting"))
        self.assertTrue(self.s._term_cache._rows)
        T.porter_stem("zorblatting")
        self.assertGreater(T.porter_stem.cache_info().currsize, 0)
        self.s.forget(mid, hard=True)
        self.assertFalse(self.s._term_cache._rows)
        self.assertEqual(T.porter_stem.cache_info().currsize, 0)


class ScopeLocalIdf(_Case):
    def test_other_scopes_do_not_change_scores(self):
        for text in ("Redis holds sessions", "Cache eviction is LRU", "The redis cache is 2 GB",
                     "Alerts page the engineer"):
            self.add(text)
        before = self.bm25("redis cache eviction")
        for n in range(50):
            self.add(f"redis cache eviction note {n} with many many extra words in it", scope="b")
        self.assertEqual(self.bm25("redis cache eviction"), before)

    def test_all_matching_scope_ranks_more_matched_terms_first(self):
        both = self.add("The billing service uses Postgres")
        one = self.add("The billing team meets on Friday")
        self.add("Billing invoices go out monthly")
        scores = self.bm25("billing service")
        self.assertEqual(len(scores), 3)
        self.assertTrue(all(v > 0 for v in scores.values()), scores)
        self.assertEqual(max(scores, key=scores.get), both)
        self.assertLess(scores[one], scores[both])
        x = self.add("Atlas deploy", scope="x")
        y = self.add("Atlas deploy notes", scope="x")
        tiny = self.bm25("atlas deploy", "x")
        self.assertTrue(0 < tiny[y] < tiny[x], tiny)

    def test_a_rare_word_outweighs_ubiquitous_ones(self):
        rare = self.add("The kayak is stored behind the garage")
        common = self.add("2023 Caroline 2023 Caroline 2023 Caroline")
        for n in range(150):
            self.add(f"2023 Caroline talked about topic {n}")
        scores = self.bm25("Caroline 2023 kayak")
        self.assertGreater(scores[rare], 50 * scores[common], scores)

    def test_shared_words_keep_weight_in_a_small_scope(self):
        shared = self.add("Priya owns the billing service")
        named = self.add("The billing service owner is Sam")
        self.add("Billing service region is us-east-2")
        scores = self.bm25("billing service owner")
        self.assertGreater(scores[shared], 0.4 * scores[named], scores)

    def test_idf_is_positive_and_discounts_common_words_only_in_large_scopes(self):
        for total in (1, 2, 99, 100, 101, 5000):
            weights = [_idf(total, df) for df in range(total + 1)]
            self.assertGreaterEqual(min(weights), 0.01, total)
            self.assertEqual(weights, sorted(weights, reverse=True), total)  # rarer never weighs less
        self.assertEqual(_idf(1000, 1000), 0.01)
        self.assertEqual(_idf(1000, 500), 0.01)
        self.assertAlmostEqual(_idf(1000, 3), math.log(997.5 / 3.5))
        self.assertGreater(_idf(5, 5), 0.5)

    def test_length_is_counted_in_words(self):
        # the same number of words, very different numbers of characters
        short = self.add("kayak a b c d")
        long = self.add("kayak extraordinarily incomprehensible internationalization counterrevolutionaries")
        for n in range(6):
            self.add(f"Unrelated filler number {n}")
        scores = self.bm25("kayak")
        self.assertAlmostEqual(scores[short], scores[long])


class EntityExpansionQueries(_Case):
    def expand(self, heads: list[str], where: str, params: list[str], k: int) -> tuple[list[str], list[str]]:
        head = [self.s.get(i) for i in heads]
        for m in head:
            m.score = 1.0
        seen: list[str] = []
        self.s._conn.set_trace_callback(seen.append)
        try:
            out = self.s._expand_entities(head, where, params, k, T0, True)
        finally:
            self.s._conn.set_trace_callback(None)
        return [m.id for m in out], seen

    def test_query_count_does_not_grow_with_the_head(self):
        ids = [self.add(f"[[project:Zorgblatt]] entry {n} for [[person:Crew{n % 7}]]") for n in range(120)]
        few_out, few = self.expand(ids[:2], "m.scope=?", ["a"], 1)
        many_out, many = self.expand(ids[:100], "m.scope=?", ["a"], 50)
        self.assertEqual(len(many), len(few))
        self.assertLessEqual(len(many), 3)
        self.assertGreater(len(few_out), 2)
        self.assertGreater(len(many_out), 100)

    def test_a_head_over_one_chunk_is_read_in_chunks(self):
        ids = [self.add(f"[[project:Zorgblatt]] entry {n}") for n in range(520)]
        out, queries = self.expand(ids[:510], "m.scope=?", ["a"], 300)
        self.assertEqual(sum("me.memory_id IN" in q for q in queries), 2)
        self.assertEqual(len(out), 520)

    def test_mentions_and_explicit_links_stay_scope_local(self):
        mentioned = self.add("Priya owns billing", scope="b")
        self.add("Priya reviews the invoices", scope="b")
        lone = self.add("Priya wrote the ledger", scope="a")
        # inferred, one readable mention: nothing to traverse, however often other scopes mention it
        out, _ = self.expand([mentioned], "m.scope=?", ["a"], 5)
        self.assertEqual(out, [mentioned])
        # an explicit link in an unreadable scope does not count either
        self.s.link(mentioned, "Priya", kind="person")
        out, _ = self.expand([mentioned], "m.scope=?", ["a"], 5)
        self.assertEqual(out, [mentioned])
        # a readable explicit link makes one readable mention enough
        self.s.link(lone, "Priya", kind="person")
        out, _ = self.expand([mentioned], "m.scope=?", ["a"], 5)
        self.assertEqual(out, [mentioned, lone])


class DeterministicCutoffs(unittest.TestCase):
    """Score ties at a channel cutoff break by insertion order, not the random id: two stores
    built with the same writes in the same order return the same ranking and the same packet."""

    def stores(self):
        out = []
        for _ in range(2):
            s = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: T0)
            self.addCleanup(s.close)
            for n in range(200):  # more than the 60-candidate channel cutoff, all tied on the query
                s.remember(f"note {n:04d} about the kestrel deployment window", scope="a")
            out.append(s)
        return out

    def test_same_writes_same_ranking_and_packet(self):
        a, b = self.stores()
        query = "kestrel deployment window"
        got = [[m.content for m in s.recall(query, scope="a", inherit=False, k=10, touch=False)]
               for s in (a, b)]
        self.assertEqual(got[0], got[1])
        for s in (a, b):
            self.assertEqual(len(got[0]), 10)
        packets = [E.build_packet(s, query, ["a"], limit=6, budget=700) for s in (a, b)]
        got = [[s.get(it.id).content for it in p.items] for s, p in zip((a, b), packets)]
        self.assertEqual(got[0], got[1])


class StatsCacheSurvivesTouch(_Case):
    """_touch's access_count write cannot change any cached statistic, so a touched recall keeps
    the BM25 statistics cache; a real write still invalidates it."""

    STAT_SQL = "avg(length(m.content)"

    def count_stats_queries(self, fn):
        seen: list[str] = []
        self.s._conn.set_trace_callback(seen.append)
        try:
            out = fn()
        finally:
            self.s._conn.set_trace_callback(None)
        return out, sum(self.STAT_SQL in q for q in seen)

    def test_touch_keeps_the_stats_cache(self):
        for n in range(3):
            self.add(f"Kestrel note number {n}")
        recall = lambda: self.s.recall("kestrel", scope="a", inherit=False, k=10, touch=True)
        first, n1 = self.count_stats_queries(recall)
        self.assertEqual(n1, 1)
        self.assertTrue(self.s._stats_cache)
        second, n2 = self.count_stats_queries(recall)
        self.assertEqual(n2, 0)  # the touch wrote, the cache stood
        self.assertEqual([m.content for m in second], [m.content for m in first])
        self.add("Kestrel note number 3")
        third, n3 = self.count_stats_queries(recall)
        self.assertEqual(n3, 1)  # a real write still invalidates
        self.assertEqual(len(third), 4)


class ClassicalIRScopeLocalityAndPrivacy(_Case):
    """ScopeIndex, TF-IDF cosine, phrase proximity, and RM3 must never leak across scopes or
    retain hard-forgotten text in memory."""

    def test_classical_channels_are_strictly_scope_local(self):
        for i in range(25):
            self.add(f"Aurora telemetry worker shard {i} processes invoice batch", scope="a")
        self.add("Aurora telemetry primary endpoint uses port 7741 with strict TLS", scope="a")
        self.add("Aurora telemetry backup endpoint uses port 7742 with plain TCP", scope="a")
        before = [(m.content, m.score) for m in self.s.recall("Aurora telemetry endpoint port", scope="a", inherit=False, k=5, touch=False)]

        # Flood sibling scope 'b' with strongly co-occurring decoy terms that would hijack RM3/IDF if leaked.
        for i in range(60):
            self.add(f"Aurora telemetry backup plain TCP decoy noise entry {i} port 7742", scope="b")
        after = [(m.content, m.score) for m in self.s.recall("Aurora telemetry endpoint port", scope="a", inherit=False, k=5, touch=False)]
        self.assertEqual(before, after)

    def test_hard_forget_clears_scope_index_cache(self):
        secret_id = ""
        for i in range(25):
            r = self.s.remember(f"Cobalt catalog item {i} stored in warehouse bay", scope="a")
            if i == 0:
                secret_id = r.id
        hits = self.s.recall("Cobalt catalog warehouse", scope="a", inherit=False, k=5, touch=False)
        self.assertTrue(hits)
        self.assertTrue(self.s._scope_index_cache)
        self.s.forget(secret_id, hard=True)
        self.assertFalse(self.s._scope_index_cache)


if __name__ == "__main__":
    unittest.main()
