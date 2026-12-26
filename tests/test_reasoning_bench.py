"""Grader and conversation reference checks without the optional wheel."""
import unittest
from types import SimpleNamespace

from bench.reasoning.answers import grade, mark, windows
from bench.reasoning.audit import compare as compare_runs, validate_evidence, validate_questions
from bench.reasoning.controls import restore
from bench.reasoning.retrieval import compare, speaker


class ReasoningBenchTests(unittest.TestCase):
    def test_replay_excludes_only_timings_and_checks_the_whole_question_set(self):
        old = [{"id": "q", "methods": {"pair": {"us": 8, "windows": [[14, 1, 9]]}}}]
        new = [{"id": "q", "methods": {"pair": {"us": 9, "windows": [[14, 1, 9]]}}}]
        compare_runs("chat", old, new)
        new[0]["methods"]["pair"]["windows"][0][1] += 1
        with self.assertRaises(ValueError):
            compare_runs("chat", old, new)
        with self.assertRaises(ValueError):
            compare_runs("chat", old, [])
        methods = {m: {"windows": [[14, 1, 9]]} for m in ("original", "speaker", "pair", "both", "complete")}
        rows = [dict(id=i, k=8, budget=4096, methods=methods) for i in range(36)]
        name = "retrieval/swe-chat-pt"
        validate_questions(name, rows)
        for invalid in (rows[:-1], rows + rows[:1], [*rows[1:], rows[1]]):
            with self.assertRaises(ValueError):
                validate_questions(name, invalid)
        methods["both"]["windows"] *= 2
        with self.assertRaises(ValueError):
            validate_questions(name, rows)

    def test_audit_links_each_answer_to_its_own_excerpts(self):
        question = dict(id="q", absent=False, k=10, budget=4096)
        source = dict(**question, support=[7], methods={"pair": {"windows": [[7, 5, 12]]}})
        grade = dict(answer="exact", copy="wrong", operation="date", reason="", cited=[7], overlap=True)
        result = dict(**grade, size=12, spans=grade.copy())
        row = dict(**question, methods={"pair": result})
        validate_evidence("lme", [row], [source])
        for change in (dict(cited=[8]), dict(overlap=False), dict(size=14), dict(answer="abstain"),
                       dict(spans={**grade, "cited": [9]}), dict(spans=None)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_evidence("lme", [{**row, "methods": {"pair": {**result, **change}}}], [source])
        with self.assertRaises(ValueError):
            validate_evidence("lme", [row], [{**source, "id": "other"}])
        with self.assertRaises(ValueError):
            validate_evidence("lme", [{**row, "absent": True}], [{**source, "absent": True}])

    def test_replay_uses_the_returned_bytes_without_widening(self):
        docs = ["earlier".encode(), "a café at noon".encode()]
        hits = restore([[1, 2, 5]], docs, 1, 5)
        self.assertEqual([(h.id, h.text, h.offset, h.source_bytes) for h in hits], [(2, "café", 2, 15)])
        for invalid in ([[1, 2, 4]], [[1, 14, 2]], [[0, 1, 6]], [[1, 2, 0]], [[-1, 0, 1]]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                restore(invalid, docs, 1, 5)

    def test_matching_is_whole_answer_and_preserves_units_and_precision(self):
        self.assertEqual(mark("  On Call.", ["on call"], False), "exact")
        self.assertEqual(mark("2024-02-29", ["February 29th, 2024"], False), "equivalent")
        self.assertEqual(mark("2024-02", ["Feb 2024"], False), "equivalent")
        self.assertEqual(mark("4", ["four"], False), "equivalent")
        self.assertEqual(mark("1 day", ["one day"], False), "equivalent")
        for wrong, target in (("4 days", "4"), ("4", "4 weeks"), ("2024-02", "2024-02-01"),
                              ("9", "-9"), ("9", "−9"), ("17", "17°"), ("50", "50‰"),
                              ("4", "4₹"), ("2×3", "2 3"), ("5", "$5"), ("1.2", "1 2"), ("C", "C++"),
                              ("one", "one and two"), ("2023-02-29", "29 February 2023")):
            self.assertEqual(mark(wrong, [target], False), "wrong")
        self.assertEqual(mark(None, ["x"], False), "abstain")
        self.assertEqual(mark("x", ["x"], True), "wrong")

    def test_sources_and_copy_control(self):
        p = SimpleNamespace(id=1, text="I moved yesterday.", offset=0, source_bytes=18)
        answer = SimpleNamespace(value="2024-01-01", operation="date", reason="", operands=["yesterday"],
                                 passages=[p], citations=[1], evidence=[p])
        q = SimpleNamespace(absent=False, support={0})
        out = grade(answer, q, ["2024-01-01"])
        self.assertEqual((out["answer"], out["copy"], out["overlap"]), ("exact", "wrong", True))
        answer.operands[0] = "not present"
        with self.assertRaises(ValueError):
            grade(answer, q, ["2024-01-01"])
        answer.citations = [2]
        with self.assertRaises(ValueError):
            grade(answer, q, ["2024-01-01"])
        self.assertEqual(windows([p], [p.text.encode()], 1, 18), [[0, 0, 18]])
        for hits, k, budget in (([p, p], 2, 36), ([p], 1, 17), ([p], 0, 18)):
            with self.assertRaises(ValueError):
                windows(hits, [p.text.encode()], k, budget)

    def test_direction_and_adjacency_are_local_to_the_exchange(self):
        self.assertEqual(speaker("What did you suggest to me?"), "assistant")
        self.assertEqual(speaker("What did I tell you?"), "user")
        self.assertEqual(speaker("Which issue is open?"), "")
        rows = dict(compare([(1, 3.), (3, 2.), (4, 1.)],
                            ["user", "assistant", "user", "assistant", "tool"],
                            [0, 0, 1, 2, 2], "What did I say?"))
        self.assertEqual(rows["original"], [1, 3, 4])
        self.assertEqual(rows["pair"], [1, 3, 0, 4])
        self.assertEqual(rows["both"], [0, 1, 3, 4])
