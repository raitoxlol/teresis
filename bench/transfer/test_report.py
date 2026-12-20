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
