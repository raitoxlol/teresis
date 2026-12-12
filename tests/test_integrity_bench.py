import time
import unittest
from unittest.mock import patch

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

    def test_ports_in_citations_do_not_count_as_answers(self):
        data, _ = integrity.load_scenarios()
        port = next(c for c in data["checks"]["stale_value"] if c["id"] == "keyed-port")
        checks = {name: [] for name in data["checks"]}
        checks["stale_value"] = [port]
        adapter = integrity.TeresisAdapter()
        self.addCleanup(adapter.close)

        def score(context):
            with patch.object(adapter, "context", return_value=context):
                row, = integrity.run_cases(adapter, {"checks": checks, "distractors": []}, 7)
            self.assertEqual(row["tokens"], integrity.tokens(context))
            return row

        citation = " (id abcd4400abcd44ab)"
        linked = " (id aaaa1111bbbb2222; linked from abcd4400abcd44ab)"
        good = score("Another note." + linked + "\n" + port["new"] + citation)
        self.assertTrue(good["pass"])
        self.assertFalse(good["old_shown"])
        stale = score(port["old"] + " (id abcd6600abcd44ab)")
        self.assertTrue(stale["old_shown"])
        self.assertFalse(stale["current_shown"])
        self.assertFalse(stale["pass"])
        self.assertTrue(score("Serial number abcd4400abcd44ab." + citation)["old_shown"])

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
