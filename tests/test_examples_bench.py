"""Independent checks of refusals, quote coordinates and grading."""
import unittest
from types import SimpleNamespace as Obj

from bench.cases.evaluate import grade
from bench.cases.report import met, validate


class Cases(unittest.TestCase):
    def check(self, *, accepted=False, tie=False, refs=("São",), absent=False, stable=4, offset=24):
        vote = dict(value="São", id=2, offset=offset, length=4, tie=tie, anchors=1, terms=2,
                    accepted=accepted, stable=stable)
        record = grade(Obj(quote=lambda query, text: vote), Obj(query="?", absent=absent),
                       [Obj(id=2, text="in São", offset=21, source_bytes=28)], refs)
        validate(dict(absent=absent, methods=dict(pair=dict(examples=record, windows=[[1, 21, 7]]))))
        return record

    def test_control_cannot_turn_a_refusal_into_a_hit(self):
        result = self.check()
        self.assertEqual((result["answer"], result["proposal"]), ("abstain", "exact"))
        self.assertEqual(self.check(stable=5, tie=True)["answer"], "abstain")
        with self.assertRaises(ValueError):
            self.check(accepted=True)
        with self.assertRaises(ValueError):
            self.check(offset=23)

    def test_empty_references_and_unknowns_cannot_win(self):
        self.assertEqual(self.check(accepted=True, stable=5)["answer"], "exact")
        self.assertEqual(self.check(accepted=True, stable=5, refs=[])["answer"], "wrong")
        self.assertEqual(self.check(accepted=True, stable=5, absent=True)["answer"], "wrong")

    def test_error_budget_includes_all_unknowns(self):
        prior = dict(right=3, wrong=1, false=0)
        self.assertTrue(met("lme", prior, dict(right=6, wrong=1, false=0)))
        self.assertFalse(met("lme", prior, dict(right=6, wrong=0, false=1)))
        self.assertFalse(met("quoref", prior, dict(right=4, wrong=2, false=0)))
        self.assertTrue(met("doqa", prior, dict(right=6, wrong=1, false=1)))
