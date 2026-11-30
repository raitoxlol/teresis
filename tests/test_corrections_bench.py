import unittest

from bench.corrections import CASES, run_case


class CorrectionsBenchTests(unittest.TestCase):
    def test_case_list_shape(self):
        required = {"id", "writes", "query", "must_contain", "must_not_contain", "group"}
        self.assertEqual(len(CASES), 30)
        self.assertEqual(len({case["id"] for case in CASES}), 30)
        counts = {}
        for case in CASES:
            self.assertTrue(required <= set(case), case["id"])
            self.assertIsInstance(case["writes"], list)
            self.assertGreaterEqual(len(case["writes"]), 2)
            counts[case["group"]] = counts.get(case["group"], 0) + 1
        self.assertEqual(counts, {"value": 6, "negation": 8, "interjection": 4, "keyed": 4, "lookalike": 8})
        for case in CASES:
            if case["group"] == "lookalike":
                self.assertIn("second_query", case)
            if case["group"] in {"negation", "interjection"}:
                self.assertTrue(case.get("top1_is_last"), case["id"])
            if case["group"] == "keyed":
                self.assertIn("key", case)

    def test_runner_executes_one_case_end_to_end(self):
        result = run_case(CASES[0])
        self.assertEqual(result["id"], CASES[0]["id"])
        self.assertIn("passed", result)
        self.assertIn("top1", result)
        self.assertIsInstance(result["top5"], list)
        self.assertLessEqual(len(result["top5"]), 5)


if __name__ == "__main__":
    unittest.main()
