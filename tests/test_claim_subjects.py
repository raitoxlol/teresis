"""Claim correction must not supersede or link a fact about a different subject."""
from __future__ import annotations

import os
import sys
import unittest

if "teresis" not in sys.modules:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from teresis import claims  # noqa: E402
from teresis.store import MemoryStore  # noqa: E402


def _store():
    return MemoryStore(":memory:", embedder=None, reranker=None)


class DifferentSubjectTest(unittest.TestCase):
    def _pair(self, a: str, b: str):
        s = _store()
        try:
            first = s.remember(a)
            second = s.remember(b)
            return s, first, second
        except Exception:
            s.close()
            raise

    def test_billing_postgres_vs_analytics_redis(self):
        a, b = "The billing service uses Postgres", "Actually the analytics service uses Redis"
        s, first, second = self._pair(a, b)
        try:
            self.assertIsNone(claims.relation(a, b))
            self.assertEqual(second.status, "created")
            self.assertIsNone(s.get(first.id).superseded_by)
            self.assertEqual(s.stats()["active"], 2)
        finally:
            s.close()

    def test_billing_vs_analytics_port_no_cue(self):
        s, first, second = self._pair(
            "The billing service listens on port 80",
            "The analytics service listens on port 443")
        try:
            self.assertEqual(second.status, "created")
            self.assertIsNone(s.get(first.id).superseded_by)
        finally:
            s.close()

    def test_billing_vs_analytics_port_with_cue(self):
        s, first, second = self._pair(
            "The billing service listens on port 80",
            "Actually the analytics service listens on port 443")
        try:
            self.assertEqual(second.status, "created")
            self.assertIsNone(s.get(first.id).superseded_by)
        finally:
            s.close()

    def test_compound_port_swap_is_not_a_correction(self):
        a = "server A listens on port 80, server B listens on port 443"
        b = "server A listens on port 443, server B listens on port 80"
        s, first, second = self._pair(a, b)
        try:
            self.assertIsNone(claims.relation(a, b))
            self.assertEqual(second.status, "created")
            self.assertIsNone(s.get(first.id).superseded_by)
        finally:
            s.close()


class StillCorrectionsTest(unittest.TestCase):
    PAIRS = [
        ("The API server listens on port 80", "Actually the API now runs on port 443"),
        ("The billing service uses Postgres", "Actually the billing service uses Redis"),
        ("My editor is Vim", "Actually my editor is now Helix"),
        ("The API listens on port 80", "The API listens on port 443"),
    ]

    def test_same_subject_still_supersedes(self):
        for a, b in self.PAIRS:
            with self.subTest(pair=(a, b)):
                s = _store()
                try:
                    first = s.remember(a)
                    second = s.remember(b)
                    self.assertEqual(second.status, "superseded")
                    self.assertEqual(s.get(first.id).superseded_by, second.id)
                finally:
                    s.close()


class LinkCorrectionTest(unittest.TestCase):
    def _meta(self, a: str, b: str):
        s = _store()
        try:
            first = s.remember(a)
            second = s.remember(b)
            return s.get(first.id).meta, s.get(second.id).meta
        finally:
            s.close()

    def test_different_subject_is_not_linked(self):
        old, new = self._meta("Alice uses Vim for editing", "Actually Bob uses Helix, not Vim")
        self.assertNotIn("corrected_by", old)
        self.assertNotIn("conflicts_with", old)
        self.assertNotIn("conflicts_with", new)

    def test_same_subject_still_linked(self):
        for a, b in [
            ("My editor is Vim", "Actually my editor is Helix, not Vim"),
            ("I use Vim for editing", "Actually I use Helix, not Vim"),
        ]:
            with self.subTest(pair=(a, b)):
                old, new = self._meta(a, b)
                self.assertIn("corrected_by", old)
                self.assertIn("conflicts_with", new)

    def test_move_still_linked(self):
        old, new = self._meta(
            "The billing service runs on Fly",
            "We moved the billing service from Fly to Hetzner")
        self.assertIn("corrected_by", old)
        self.assertIn("conflicts_with", new)


if __name__ == "__main__":
    unittest.main()
