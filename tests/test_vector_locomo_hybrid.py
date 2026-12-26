import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bench import locomo_hybrid as H

try:
    import numpy as np
except ImportError:
    np = None


class FixtureCacheTests(unittest.TestCase):
    def test_different_fixture_content_uses_a_different_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first.json"
            second = root / "second.json"
            original = '{"qa":[{"question":"Which spice?","evidence":["D1:1"]}]}'
            first.write_text(original)
            second.write_text(original)
            initial = H.fixture_cache(root, first)
            self.assertEqual(initial, H.fixture_cache(root, second))
            second.write_text(original.replace("spice", "vegetable"))
            self.assertNotEqual(initial, H.fixture_cache(root, second))


@unittest.skipIf(np is None, "optional NumPy accelerator not installed")
class LoCoMoHybridTests(unittest.TestCase):
    def test_cached_question_reaches_all_three_consolidation_modes(self):
        from bench import locomo_consolidation as experiment

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = root / "conversation.json"
            # No shared words. Only the cached vector can find the evidence.
            fixture.write_text(json.dumps([{
                "conversation": {"session_1": [{"speaker": "Mira", "text": "A winter route crosses the river."}]},
                "qa": [{"question": "Alternative itineraries?", "category": 4, "evidence": ["D1:1"]}],
            }]))
            vec = np.array([[1, 0]], dtype=np.float32)
            np.savez(root / "small-0.npz", sid=["D1:1"], context=vec, queries=vec)
            with patch.object(experiment.H, "DATA", fixture):
                experiment.prepare(root, root)
                experiment.evaluate(root, root)
            row, = json.loads((root / "eval.json").read_text())["rows"]
            self.assertEqual([row[arm] for arm in ("hybrid", "bridges", "tuned")], [1, 1, 1])

    def test_tune_reads_dev_lexical_capture_without_all_conversations(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(H, "ARTIFACTS", Path(tmp)):
            docs = np.eye(2, dtype=np.float32)
            np.savez(Path(tmp) / "small-0.npz", sid=["D1:1", "D1:2"], turn=docs, context=docs, queries=docs[:1])
            (Path(tmp) / "lex-dev.json").write_text(json.dumps({
                "active_ids": {"0": ["D1:1", "D1:2"]},
                "rows": [{"conv": 0, "qi": 0, "cat": "single-hop", "gold": ["D1:1"], "lex": [["D1:1", 1]]}],
            }))
            questions = [(0, "Which spice?", "single-hop", {"D1:1"})]
            with patch.object(H, "data", return_value=[(0, [], 0, questions)]):
                result, = H.tune("small", "dev", selected=["context", "score", .4, .15, False]).values()
        self.assertEqual(result["rows"][0][:5], (0, 0, "single-hop", 1, 1))

    def test_superseded_turn_never_enters_the_dense_candidate_pool(self):
        units = [("D1:1", "Elena chose cardamom.", 1_700_000_000),
                 ("D1:2", "Elena chose cinnamon.", 1_700_001_000)]
        questions = [(0, "Who chose cardamom?", "single-hop", {"D1:1"})]
        docs = np.eye(2, dtype=np.float32)
        add_all = H.L.C.Teresis.add_all

        def add_superseded(adapter, units):
            add_all(adapter, units)
            ids = {sid: mid for mid, sid in adapter.sid.items()}
            with adapter.s._write() as conn:
                conn.execute("UPDATE memories SET superseded_by=? WHERE id=?", [ids["D1:2"], ids["D1:1"]])

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            np.savez(cache / "small-0.npz", sid=["D1:1", "D1:2"], context=docs, ingest_ms=0)
            with patch.object(H, "ARTIFACTS", cache), patch.object(H, "init_model") as model, \
                    patch.object(H, "data", return_value=[(0, units, 1_700_002_000, questions)]), \
                    patch.object(H.L.C.Teresis, "add_all", add_superseded):
                model.return_value.query_embed.return_value = iter([docs[0]])
                result = H.serve("small", ["context", "score", 1, 0, False], "dev", 1000)
        row, = result["rows"]
        self.assertIsNone(row["fallback"])
        self.assertEqual((row["base"], row["hit"]), (0, 0))
        self.assertEqual(result["matrix_bytes"], [docs[0].nbytes])

    def test_same_session_expansion_can_admit_only_nearby_relevant_turns(self):
        scores = np.array([0, 0, 1, 0, 0, 0], dtype=np.float32)
        dense = np.array([.5, 0, 1, .6, .9, .9], dtype=np.float32)
        groups = np.array(["D1", "D1", "D1", "D1", "D2", "D2"])
        positions = np.arange(len(groups))
        ranked = H.expand(dense, scores, groups, positions, .2)
        np.testing.assert_allclose(ranked, [.05, 0, 1, .12, 0, 0])
        np.testing.assert_array_equal(H.expand(dense, scores, groups, positions, 0), scores)

    def test_expansion_preserves_distance_across_inactive_turns(self):
        groups, positions = H.turn_layout(["D1:1", "D1:3", "D1:4"])
        scores = np.array([1, 0, 0], dtype=np.float32)
        np.testing.assert_allclose(H.expand(np.ones_like(scores), scores, groups, positions, .2), [1, .1, 0])

    def test_missing_model_index_and_expired_deadline_preserve_lexical_order(self):
        units = [("D1:1", "Elena prefers cardamom in coffee.", 1_700_000_000),
                 ("D2:1", "David ordered lemon seltzer.", 1_700_001_000)]
        questions = [(0, "Who prefers cardamom in coffee?", "single-hop", {"D1:1"})]
        docs = np.eye(2, dtype=np.float32)

        class Model:
            def query_embed(self, query):
                yield docs[0]

        for inject, expected in (("model", "no-model"), ("index", "no-index"), ("deadline", "deadline")):
            with self.subTest(inject=inject), tempfile.TemporaryDirectory() as tmp:
                cache = Path(tmp)
                np.savez(cache / "small-0.npz", sid=["D1:1", "D2:1"], context=docs, ingest_ms=0)
                with patch.object(H, "ARTIFACTS", cache), patch.object(H, "init_model", return_value=Model()), \
                        patch.object(H, "data", return_value=[(0, units, 1_700_001_000, questions)]):
                    result = H.serve("small", ["context", "score", .4, .15, False], "dev", 0, inject)
                row, = result["rows"]
                self.assertEqual(row["fallback"], expected)
                self.assertEqual((row["base"], row["hit"]), (1, 1))
