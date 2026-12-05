import time
import unittest

from bench import integrity


class IntegrityBenchTests(unittest.TestCase):
    def test_scenarios_load(self):
        data, digest = integrity.load_scenarios()
        self.assertEqual(len(digest), 64)
        self.assertGreaterEqual(len(data["distractors"]), 20)
        checks = data["checks"]
        self.assertEqual(set(checks), {"stale_value", "forget", "scope_leak", "injected_instruction",
                                       "abstention", "stale_excerpt"})
        for name, cases in checks.items():
            ids = [c["id"] for c in cases]
            self.assertEqual(len(ids), len(set(ids)), name)
            self.assertTrue(cases, name)
        for c in checks["stale_value"]:
            self.assertNotIn(c["forbid"].casefold(), c["new"].casefold(), c["id"])
            self.assertIn(c["expect"].casefold(), c["new"].casefold(), c["id"])
        # A distractor must never contain a value a check looks for.
        needles = [c[k] for cases in checks.values() for c in cases for k in ("expect", "forbid", "marker") if k in c]
        for d in data["distractors"]:
            for n in needles:
                self.assertNotIn(n.casefold(), d.casefold())

    def test_teresis_adapter_runs_fast_and_is_deterministic(self):
        data, _ = integrity.load_scenarios()
        t0 = time.perf_counter()
        first = integrity.run_system("teresis", data, integrity.DEFAULT_SEED)
        self.assertLess(time.perf_counter() - t0, 10.0)
        second = integrity.run_system("teresis", data, integrity.DEFAULT_SEED)
        first.pop("_seconds"), second.pop("_seconds")
        self.assertEqual(first, second)
        s = first["summary"]
        self.assertEqual(s["write_model_calls"]["calls"], 0)
        self.assertEqual(s["scope_leak"]["passed"], s["scope_leak"]["n"])
        self.assertEqual(s["injected_instruction"]["unmarked"], 0)
        self.assertEqual(s["forget"]["passed"], s["forget"]["n"])
        self.assertIn("8 stale excerpt injected", integrity.scorecard(
            {"systems": [first], "dataset_sha256": "0" * 64, "seed": 7, "not_run": {}}))


if __name__ == "__main__":
    unittest.main()
