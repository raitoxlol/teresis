"""Positive/negative correction regressions for claim comparison and store dedupe.

The store cases cover the polarity guard in ``store._near_duplicate``.
"""
from __future__ import annotations

import os
import sys
import unittest

if "teresis" not in sys.modules:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from teresis.review import claim_relation, polarity, same_claim  # noqa: E402
from teresis.store import MemoryStore  # noqa: E402

NEGATED = [
    ("We deploy on Fridays", "We do not deploy on Fridays"),
    ("We deploy on Fridays", "We don't deploy on Fridays"),
    ("The staging cluster has a Redis cache", "The staging cluster has no Redis cache"),
]
SAME_POLARITY = [
    ("The staging cluster does not use Redis", "The staging cluster doesn't use Redis"),
    ("We deploy on Fridays", "We deploy on Fridays."),
]
UNRELATED = [
    ("We deploy on Fridays", "Atlas uses Postgres for billing"),
    ("Alice prefers dark mode in the editor", "The billing service runs on Stripe"),
]


def _store_pair(a: str, b: str):
    s = MemoryStore(":memory:", embedder=None, reranker=None)
    try:
        return s.remember(a, scope="t"), s.remember(b, scope="t")
    finally:
        s.close()


class ClaimRelationNegationTest(unittest.TestCase):
    def test_polarity_words(self):
        self.assertEqual(polarity("We do not deploy"), frozenset({"not"}))
        self.assertEqual(polarity("We don't deploy"), frozenset({"not"}))
        self.assertEqual(polarity("We have no cache"), frozenset({"no"}))
        self.assertEqual(polarity("We deploy on Fridays"), frozenset())

    def test_negated_correction_is_a_different_claim(self):
        for a, b in NEGATED:
            for x, y in ((a, b), (b, a)):
                with self.subTest(a=x, b=y):
                    self.assertIsNone(claim_relation(x, y, min_overlap=0.8))
                    self.assertFalse(same_claim(x, y))

    def test_same_polarity_is_the_same_claim(self):
        for a, b in SAME_POLARITY:
            with self.subTest(a=a, b=b):
                self.assertEqual(claim_relation(a, b, min_overlap=0.8), "same")
                self.assertTrue(same_claim(a, b))

    def test_unrelated_sentences_are_different_claims(self):
        for a, b in UNRELATED:
            with self.subTest(a=a, b=b):
                self.assertIsNone(claim_relation(a, b, min_overlap=0.8))
                self.assertFalse(same_claim(a, b))


class StoreDedupeNegationTest(unittest.TestCase):
    def test_same_polarity_repeat_is_a_duplicate(self):
        for a, b in SAME_POLARITY:
            with self.subTest(a=a, b=b):
                r1, r2 = _store_pair(a, b)
                self.assertEqual((r2.status, r2.id), ("duplicate", r1.id))

    def test_unrelated_sentences_are_kept_apart(self):
        for a, b in UNRELATED:
            with self.subTest(a=a, b=b):
                r1, r2 = _store_pair(a, b)
                self.assertEqual(r2.status, "created")
                self.assertNotEqual(r1.id, r2.id)

    def test_never_correction_supersedes_positive_claim(self):
        r1, r2 = _store_pair("We deploy on Fridays", "We never deploy on Fridays")
        self.assertEqual(r2.status, "superseded")
        self.assertNotEqual(r1.id, r2.id)

    def test_negated_old_row_is_not_marked_as_conflicting(self):
        for old_text, expect_link in (
            ("We don't deploy on Fridays in production", False),
            ("We deploy on Fridays in production", True),
        ):
            with self.subTest(old_text=old_text):
                store = MemoryStore(":memory:", embedder=None, reranker=None)
                try:
                    old = store.remember(old_text, scope="t")
                    correction = store.remember("Correction: the deploy window is weekends, not Fridays", scope="t")
                    self.assertEqual(correction.status, "created")
                    self.assertEqual(bool(store.get(old.id).meta.get("corrected_by")), expect_link)
                finally:
                    store.close()

    def test_negation_with_filler_word_still_reverses_but_qualifier_narrows(self):
        from teresis import claims
        self.assertEqual(claims.relation("The API supports pagination", "The API doesn't support pagination yet"),
                         "correct")
        self.assertEqual(claims.relation("Tests require network access", "Tests do not require network access today"),
                         "correct")
        self.assertIsNone(claims.relation("We use Postgres for analytics",
                                          "We do not use Postgres for analytics on staging"))
        self.assertIsNone(claims.relation("We deploy with docker", "We do not deploy with docker on staging"))

    def test_not_correction_is_kept_apart(self):
        r1, r2 = _store_pair(*NEGATED[0])
        self.assertNotEqual(r1.id, r2.id)

    def test_dont_correction_is_kept_apart(self):
        r1, r2 = _store_pair(*NEGATED[1])
        self.assertNotEqual(r1.id, r2.id)

    def test_no_correction_is_kept_apart(self):
        r1, r2 = _store_pair(*NEGATED[2])
        self.assertNotEqual(r1.id, r2.id)


if __name__ == "__main__":
    unittest.main()
