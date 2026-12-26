"""The grader must reject broken citations and copies, even if the answer would match."""
from types import SimpleNamespace
import unittest

from bench.relations.evaluate import checked_grade


class GradingTests(unittest.TestCase):
    def setUp(self):
        self.source = SimpleNamespace(id=2, text="in São Paulo", offset=9)
        self.result = dict(value="São Paulo", proposal="São Paulo", reason="", kind="place", operation="quote",
                           evidence=[(2, 12, 10, "São Paulo")])

    def grade(self, **patch):
        return checked_grade(self.result | patch, [self.source], SimpleNamespace(absent=False), ["São Paulo"])

    def test_multibyte_locations_are_relative_to_the_original_record(self):
        result = self.grade()
        self.assertEqual((result["answer"], result["evidence"]), ("exact", [[1, 12, 10]]))
        for pos, size in ((11, 10), (12, 9), (12, 11), (2, 10)):
            with self.assertRaises(ValueError):
                self.grade(evidence=[(2, pos, size, "São Paulo")])
        with self.assertRaises(ValueError):
            self.grade(evidence=[])
        with self.assertRaises(ValueError):
            self.grade(evidence=[(2, 9, 2, "in")])

    def test_proposal_is_never_credited_to_a_refusal(self):
        row = self.grade(value=None, reason="insufficient support")
        self.assertEqual((row["answer"], row["proposal"]), ("abstain", "exact"))
        with self.assertRaises(ValueError):
            self.grade(value="São")
