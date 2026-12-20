"""Word-order permutations must not be dropped as near-duplicates.

``store._near_duplicate`` compares bag-of-words term sets; a reordered
statement is a different fact and must be stored.
"""
from __future__ import annotations

import os
import sys
import unittest

if "teresis" not in sys.modules:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from teresis.store import MemoryStore  # noqa: E402
from teresis.text import same_order, term_seq, term_set, tokens  # noqa: E402


def _store():
    return MemoryStore(":memory:", embedder=None, reranker=None)


PERMUTED = [
    ("Alice owes Bob 5 dollars", "Bob owes Alice 5 dollars"),
    ("the dog bit the man", "the man bit the dog"),
    ("deploy to staging before production", "deploy to production before staging"),
    ("worker 0 row 1", "worker 1 row 0"),
]


class TermSeqTest(unittest.TestCase):
    def test_term_seq_keeps_order_and_repeats(self):
        seq = term_seq("bit dogs and more dogs")
        self.assertEqual(seq, term_seq("bit dogs and more dogs"))
        self.assertLess(seq.index("dog"), seq.index("dog", 2))
        self.assertEqual(set(seq), term_set("bit dogs and more dogs"))
        self.assertEqual(len(seq), len(tokens("bit dogs and more dogs")))


class SameOrderTest(unittest.TestCase):
    def test_identical_sequences(self):
        self.assertTrue(same_order(["a", "b", "c"], ["a", "b", "c"]))

    def test_permuted_is_false(self):
        self.assertFalse(same_order(["a", "b"], ["b", "a"]))

    def test_repeats_must_match(self):
        self.assertFalse(same_order(["a", "a", "b"], ["a", "b", "a"]))
        self.assertTrue(same_order(["a", "a", "b"], ["a", "a", "b"]))

    def test_terms_only_in_one_side_are_ignored(self):
        # "x b c" vs "b c y": common terms b,c appear in the same order.
        self.assertTrue(same_order(["x", "b", "c"], ["b", "c", "y"]))
        self.assertFalse(same_order(["x", "c", "b"], ["b", "c", "y"]))

    def test_disjoint_is_true(self):
        self.assertTrue(same_order(["a"], ["b"]))

    def test_empty_is_true(self):
        self.assertTrue(same_order([], ["a"]))
        self.assertTrue(same_order([], []))


class WordOrderDedupeTest(unittest.TestCase):
    def test_permutations_are_kept(self):
        for a, b in PERMUTED:
            with self.subTest(pair=(a, b)):
                s = _store()
                try:
                    first = s.remember(a)
                    second = s.remember(b)
                    self.assertEqual(second.status, "created")
                    self.assertEqual(s.stats()["total"], 2)
                    contents = {m.content for m in s.recall(a + " " + b, k=10)}
                    self.assertIn(a, contents)
                    self.assertIn(b, contents)
                finally:
                    s.close()

    def test_many_indexed_rows_not_collapsed(self):
        s = _store()
        try:
            for w in range(8):
                for i in range(100):
                    s.remember(f"worker {w} row {i}")
            self.assertEqual(s.stats()["total"], 800)
        finally:
            s.close()

    def test_same_words_same_order_still_dedupes(self):
        s = _store()
        try:
            s.remember("The deploy target is Fly.io")
            res = s.remember("deploy target is fly.io!")
            self.assertEqual(res.status, "duplicate")
            self.assertEqual(s.stats()["total"], 1)
        finally:
            s.close()

    def test_order_preserving_refinement_still_refines(self):
        s = _store()
        try:
            first = s.remember("deploy target is Fly.io")
            second = s.remember("deploy target is Fly.io in region fra")
            self.assertIn(second.status, ("superseded", "refined"))
            self.assertEqual(second.replaced, [first.id])
            st = s.stats()
            self.assertEqual((st["active"], st["superseded"]), (1, 1))
        finally:
            s.close()

    def test_refine_shaped_permutation_is_not_superseded(self):
        s = _store()
        try:
            s.remember("Alice manages Bob")
            res = s.remember("Bob manages Alice in the Berlin office")
            self.assertEqual(res.status, "created")
            self.assertFalse(res.replaced)
            self.assertEqual(s.stats()["total"], 2)
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
