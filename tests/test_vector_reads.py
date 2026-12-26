"""Vector search must honor the query's dimension, snapshot and memory limits."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, Weights, classical, embed

SCOPE = "project/harbor"


class LocalVectors:
    name = "station"

    def __init__(self):
        self.query = [1.0, 0.0]

    def embed(self, texts):
        return [self.query] * len(texts)


class VectorReads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.db"
        self.model = LocalVectors()
        self.now = 1_800_000_000
        # Give the embedding worker room to run on busy CI hosts. Timeout
        # fallback is covered separately in test_hybrid_retrieval.
        self.store = MemoryStore(self.path, embedder=self.model, reranker=None, clock=lambda: self.now,
                                 weights=Weights(fts=0, trigram=0, vector=1, min_cosine=0.1, entity_hop=0,
                                                 vector_deadline_ms=500))
        self.addCleanup(self.store.close)

    def put(self, mid, vector, scope=SCOPE, **extra):
        self.store.import_([dict(id=mid, scope=scope, content="Platform " + mid, created_at=self.now, **extra)])
        self.store._conn.execute("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)",
                                 (mid, self.model.name, vector if isinstance(vector, bytes) else embed.pack(vector)))

    def hits(self, k=5):
        return [m.id for m in self.store.recall("search", scope=SCOPE, inherit=False, k=k, touch=False)]

    def test_batch_and_each_clause_are_checked_by_length(self):
        class Rows(list):
            def __bool__(self):
                raise ValueError("an array has no single truth value")

        self.put("forest", [1, 0])
        self.put("highway", [0, 1])
        rows = Rows([Rows(), Rows([1, 0]), Rows([0, 1])])
        self.model.embed_query = lambda texts: rows
        hits = self.store.recall("Compare woodland with roadside", scope=SCOPE, explain=True, touch=False)
        self.assertEqual({m.id: m.why["sub_query"] for m in hits}, {"forest": "woodland", "highway": "roadside"})
        self.assertEqual(embed.pack_batch(rows[1:], 2), [embed.pack([1, 0]), embed.pack([0, 1])])
        for batch, expected, present in ((rows, 3, True), (rows[1:], 1, True), ([Rows()], 1, False)):
            with self.subTest(expected=expected, present=present), self.assertRaises(embed.InvalidEmbeddingBatch) as ctx:
                embed.pack_batch(batch, expected)
            self.assertEqual(ctx.exception.has_vectors, present)

    def test_switching_dimensions_does_not_mix_or_drop_matching_rows(self):
        self.put("train", [1, 0, 0])
        self.put("ship", [1, 0])
        self.put("bus", b"bad")
        self.put("subway", [float("nan"), 1])
        self.put("taxi", [1, 0], scope="project/elsewhere")
        for vector, expected in (([1, 0], ["ship"]), ([1, 0, 0], ["train"]), ([1, 0], ["ship"])):
            self.model.query = vector
            self.assertEqual(self.hits(), expected)
            with self.store.transaction():
                self.assertEqual(self.hits(), expected)

    def test_one_payload_read_past_the_cache_limit_and_none_for_a_warm_index(self):
        for i in range(14):
            self.put(f"p{i}", [1, (14 - i) / 5])
        queries = []
        self.store._conn.set_trace_callback(lambda sql: queries.append(sql) if "FROM vectors" in sql else None)
        self.addCleanup(self.store._conn.set_trace_callback, None)
        with patch.object(classical, "_INDEX_MAX_ROWS", 5):
            for i in range(1, 3):
                self.assertEqual(self.hits(3), ["p13", "p12", "p11"])
                self.assertEqual(len(queries), i)
            with self.store.transaction():
                self.assertEqual(self.hits(3), ["p13", "p12", "p11"])
            self.assertEqual(len(queries), 3)
            with MemoryStore(self.path, embedder=None, reranker=None) as peer:
                for i in range(9):
                    peer.forget(f"p{i}", hard=True)
            for _ in range(2):
                self.assertEqual(self.hits(3), ["p13", "p12", "p11"])
            self.assertEqual(len(queries), 4)

    def test_ranked_blocks_preserve_equal_scores_at_the_limit(self):
        rows = [(f"k{i:04}", embed.pack([1, i % 4])) for i in range(24)]
        expected = embed.VectorIndex(rows).top_k([1, 0], 5)
        self.assertEqual([mid for mid, _ in expected], ["k0000", "k0004", "k0008", "k0012", "k0016"])
        with patch.object(embed, "_BATCH_BYTES", 3 * 8):
            self.assertEqual(embed.top_k([1, 0], rows, 5), expected)
            self.assertEqual(embed.top_k([1, 0], iter([("bad", b"bad"), *rows]), 5), expected)

    def test_background_includes_finite_cosines_from_all_batches_not_just_the_winners(self):
        rows = [("invalid", embed.pack([float("nan"), 1])),
                ("best", embed.pack([1, 0])),
                ("opposite", embed.pack([-1, 0])),
                ("other", embed.pack([0.5, 0.8660254038]))]
        with patch.object(embed, "_BATCH_BYTES", 8):
            for cache_rows in (0, 2, 20):
                hits, _, background = embed.rank_vectors_with_background([1, 0], iter(rows), 1,
                                                                         cache_rows=cache_rows)
                self.assertEqual(hits, [("best", 1.0)])
                self.assertAlmostEqual(background, 1 / 6)

    def test_a_single_row_tail_never_outranks_identical_vectors_in_the_first_batch(self):
        # Different BLAS kernels for a matrix and a one-row tail can round the same dot
        # product differently. The second read knows the index is too large to retain.
        self.model.query = [1, 4, 2, 3]
        for i in range(9):
            self.put(f"p{i}", self.model.query)
        with patch.object(classical, "_INDEX_MAX_ROWS", 7):
            for _ in range(3):
                self.assertEqual(self.hits(1), ["p0"])

    def test_wide_vectors_hit_the_byte_cap_even_when_the_row_count_is_small(self):
        for i in range(12):
            self.put(str(i), [1, i / 5])
        with patch.object(embed, "VECTOR_CACHE_BYTES", 4 * 8), patch.object(embed, "_BATCH_BYTES", 3 * 8):
            for _ in range(2):
                self.assertEqual(self.hits(), ["0", "1", "2", "3", "4"])
                self.assertFalse(any(self.store._vector_index_cache.values()))

    def test_scopes_share_one_byte_budget_without_sharing_scores(self):
        other = SCOPE + "/other"
        self.put("train", [1, 0])
        self.put("ship", [1, 0], scope=other)
        with patch.object(embed, "VECTOR_CACHE_BYTES", 8):
            for scope, expected in ((other, "ship"), (SCOPE, "train"), (other, "ship")):
                hits = self.store.recall("search", scope=scope, inherit=False, k=1, touch=False)
                self.assertEqual([m.id for m in hits], [expected])
                self.assertEqual(len(self.store._vector_index_cache), 1)

    def test_expiry_clock_and_current_transaction_have_independent_results(self):
        self.put("old", [1, 0], expires_at=self.now + 1)
        self.put("same", [1, 0.3])
        self.assertEqual(self.hits(), ["old", "same"])
        with self.assertRaisesRegex(ValueError, "cancel"):
            with self.store.transaction():
                self.store.forget("same")
                self.assertEqual(self.hits(), ["old"])
                raise ValueError("cancel")
        self.assertEqual(self.hits(), ["old", "same"])
        self.now += 1
        self.assertEqual(self.hits(), ["same"])
        self.now -= 2
        self.assertEqual(self.hits(), ["old", "same"])
