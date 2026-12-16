import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bench import fair_eval
import fair_eval_offline as offline


class OfflineFairEvalTests(unittest.TestCase):
    def test_sanity_rejects_a_query_blind_adapter(self):
        class QueryBlind:
            def add_all(self, units):
                self.ids = [unit[0] for unit in units]

            def search(self, query, now, *, k):
                return self.ids[:k]

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as root, patch.object(offline, "make_adapter", return_value=QueryBlind()):
            root = Path(root)
            fixture = root / "fixture.json"
            fixture.write_text("[]")
            with self.assertRaisesRegex(ValueError, "positive recall sanity gate failed on fact 2"):
                offline.measure("chroma", fixture, root, None, None, fair_eval.SANITY_FACTS)

    def test_missing_optional_assets_keep_completed_results(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            fixture = root / "fixture.json"
            fixture.write_text("[]")
            output = root / "report.json"
            missing = root / "missing"
            responses = [
                {"system": "teresis", "status": "ok", "input_turns": 1, "query_ids_sha256": "example"},
                {"system": "teresis-offline-hybrid", "status": "not-run", "reason": "missing model"},
            ]
            workers = [subprocess.CompletedProcess([], 0, stdout=json.dumps(row)) for row in responses]
            with patch.object(offline, "isolated_network", return_value={}), \
                    patch.object(offline, "revision") as revision, \
                    patch.object(offline, "SYSTEMS", ("teresis", "teresis-offline-hybrid")), \
                    patch.object(offline.platform, "platform", return_value="test"), \
                    patch.object(offline.subprocess, "run", side_effect=workers):
                revision.return_value = "source"
                self.assertEqual(offline.run(fixture, missing, missing, missing, output), 1)
                revision.assert_called_once_with(offline.ROOT)
            report = json.loads(output.read_text())
        self.assertEqual(report["systems"][:2], responses)
        for field in ("hermes_revision", "holographic_revision", "encoder_files_sha256"):
            self.assertIsNone(report[field])

    def test_same_queries_and_turns_for_sqlite_adapters(self):
        data = [{
            "conversation": {"session_1": [
                {"dia_id": "D1:1", "speaker": "A", "text": "Zebras migrate in winter."},
                {"dia_id": "D1:2", "speaker": "B", "text": "Eagles nest near rivers."},
            ]},
            "qa": [
                {"question": "When do zebras migrate?", "evidence": ["D1:1"], "category": 4},
                {"question": "Where do eagles nest?", "evidence": ["D1:2;D1:3"], "category": 1},
                {"question": "An adversarial query", "evidence": ["D1:1"], "category": 5},
                {"question": "No annotated evidence", "evidence": [], "category": 4},
            ],
        }]
        with tempfile.TemporaryDirectory() as root:
            fixture = Path(root) / "fixture.json"
            fixture.write_text(json.dumps(data))
            teresis, fts = (
                offline.measure(system, fixture, None, None, None, fair_eval.SANITY_FACTS)
                for system in ("teresis", "fts5")
            )
        self.assertEqual(teresis["query_ids_sha256"], fts["query_ids_sha256"])
        for result in (teresis, fts):
            self.assertEqual(result["input_turns"], 2)
            self.assertEqual(result["unavailable_gold_ids"], 1)
            self.assertEqual(result["query_ms"]["n"], 2)
            self.assertEqual(result["write_batch_ms"]["n"], 1)
            self.assertEqual(result["recall"]["overall"]["any_at_5"], 1.0)
            self.assertEqual(result["recall"]["overall"]["all_at_5"], 0.5)
            self.assertAlmostEqual(result["recall"]["overall"]["micro_evidence_at_5"], 2 / 3)

    def test_isolation_rejects_even_up_loopback(self):
        with patch.object(offline.subprocess, "check_output") as links:
            links.return_value = '[{"ifname":"lo","flags":["LOOPBACK","UP"]}]'
            with self.assertRaisesRegex(ValueError, "unshare"):
                offline.isolated_network()
            links.return_value = '[{"ifname":"lo","flags":["LOOPBACK"]}]'
            self.assertFalse(offline.isolated_network()["loopback_up"])

    def test_p95_is_nearest_rank(self):
        self.assertEqual(offline.percentiles(list(range(20, 0, -1))), {"n": 20, "p50": 10.5, "p95": 19})
