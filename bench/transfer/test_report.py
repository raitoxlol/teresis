"""No external inputs. Verify the acceptance policy against independent counts."""
import unittest
from types import SimpleNamespace as Obj

from .evaluate import grade
from .learn import Reader
from .report import validate


class Checks(unittest.TestCase):
    def test_close_answers_and_missing_calibration(self):
        result = dict(id=4, value="Oslo", length=4, offset=26, points=1048576, runner_up=524288, tie=False)
        model = Reader(Obj(quote=lambda q, excerpts: result.copy()))
        sources = [Obj(id=4, offset=23, text="in Oslo", source_bytes=30)]
        data = dict(windows=[[3, 23, 7]])
        for correct, expected in ((0, "abstain"), (5, "abstain"), (6, "exact")):
            model.counts[4, 4] = 10
            model.hits[4, 4] = correct
            data["ranked"] = grade(model, Obj(query="where", absent=False), sources, ["Oslo"])
            self.assertEqual(data["ranked"]["answer"], expected)
            validate(data, False, {(4, 4): (correct, 10)})
        with self.assertRaises(ValueError):
            validate(data, True, {(4, 4): (6, 10)})
        with self.assertRaises(ValueError):
            validate(data, False, {})
        data["windows"][0][2] -= 1
        with self.assertRaises(ValueError):
            validate(data, False, {(4, 4): (6, 10)})

    def test_equal_scores_and_empty_search(self):
        for value in ("a", ""):
            item = dict(id=int(bool(value)), value=value, offset=0, length=len(value), points=len(value),
                        runner_up=len(value), tie=bool(value))
            ranker = Reader(Obj(quote=lambda q, excerpts: item))
            ranker.counts[0, 7] = ranker.hits[0, 7] = 10
            hits = [Obj(id=1, text="a", offset=0, source_bytes=1)] if value else []
            out = grade(ranker, Obj(query="q", absent=False), hits, ["a"])
            self.assertEqual(out["answer"], "abstain")
            validate(dict(windows=[[0, 0, 1]] if value else [], ranked=out), False, {(0, 7): (10, 10)})

    def test_eligibility_uses_the_same_whole_answer_grader(self):
        from .eligibility import possible
        from bench.reasoning.answers import mark

        values = ["", "only part", "5 weeks", "-3", "€4", "June 3, 2022", "10%", "X-Ray", "東"]
        for refs in (["part"], ["five weeks"], ["5"], ["2022-06-03"], ["4"], ["10"], ["X-ray"], ["東"], []):
            for items in [values, *([v] for v in values)]:
                targets = {"exact", "equivalent"}
                expected = any(mark(value, refs, False) in targets for value in items)
                self.assertEqual(possible(items, refs), expected)

    def test_reachability_cannot_award_ineligible_or_unseen_words(self):
        from .eligibility import inspect

        q = Obj(query="How many bags did Mia pack?", absent=False)
        hit = Obj(id=6, text="Intro. Mia packed 71 bags for the trip.", offset=74, source_bytes=113)
        saved = dict(evidence=[[5, 92, 2]], answer="abstain", proposal="exact")
        self.assertEqual(inspect(q, [hit], ["71"], saved), "declined")
        self.assertEqual(inspect(q, [hit], ["71"], dict(saved, answer="exact")), "answered")
        saved["proposal"] = "wrong"
        self.assertEqual(inspect(q, [hit], ["a crane"], saved), "unavailable")
        self.assertEqual(inspect(q, [hit], ["71 bags"], saved), "missed")
        with self.assertRaises(ValueError):
            inspect(q, [hit], ["71"], saved)
        with self.assertRaises(ValueError):
            inspect(q, [hit], ["71"], dict(saved, evidence=[[5, 1, 2]]))

    def test_wording_requires_all_tokens_in_one_message_and_separates_headers(self):
        from .eligibility import wording

        prefix = "Éva: "
        q = Obj(body={0: len(prefix.encode())})
        hits = [Obj(id=1, text=prefix+"Here are 17 bags.", offset=0), Obj(id=2, text="of flour", offset=0)]
        for ref in ("7 bags", "bags of flour", "seventeen bags", ""):
            self.assertEqual(wording(q, hits, [ref]), "absent")
        for ref in ("Éva", "of flour"):
            self.assertEqual(wording(q, hits, [ref]), "elsewhere")
        self.assertEqual(wording(q, hits, ["of flour", "17 BAGS"]), "labeled_body")
        clipped = Obj(id=1, text="17 bags.", offset=15)
        self.assertEqual(wording(q, [clipped], ["17 bags"]), "labeled_body")
