"""Expected answers for native recall, independent of the SQLite ranking."""

import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path


@unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
class NativeSearchQuality(unittest.TestCase):
    def setUp(self):
        from teresis.mmap_store import MmapStore

        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.store = MmapStore(Path(fixture.name) / "memory.teresis")
        self.addCleanup(self.store.close)

    def assert_best(self, query, expected):
        hits = self.store.recall(query)
        self.assertEqual(hits[0].id, expected, query)
        self.assertEqual(self.store.recall(query, k=1)[0].id, expected, query)
        self.assertEqual([h.score for h in hits], sorted((h.score for h in hits), reverse=True))
        self.assertEqual(len(hits), len({h.id for h in hits}))

    def test_read_the_label_on_each_number(self):
        self.store.add("dispatch to rack 4 aisle 6 Friday")
        target = self.store.add("dispatch to rack 6 aisle 4 Friday")
        self.assert_best("rack 6 aisle 4 Friday", target)
        self.store.add("server uses port 6601")
        target = self.store.add("server mapping port 6600")
        self.assert_best("server uses port 6600", target)
        self.store.add("runner needs v1.2.31")
        self.assertEqual(self.store.recall("v1.2.32"), [])
        self.assertEqual(self.store.recall("v1.2.31", k=0), [])

    def test_explicit_negation_outweighs_phrase_proximity(self):
        self.store.add("deploy Friday")
        target = self.store.add("do not deploy Friday")
        self.assert_best("do not deploy Friday", target)
        self.assert_best("don't deploy Friday", target)

    def test_versions_match_whole_tokens_in_text_and_keys(self):
        keyed = self.store.add("stable release", key="v1.2.31")
        written = self.store.add("stable release V1.2.30")
        self.store.checkpoint()
        for query in ("v1.2.31", "  V1.2.31\n", "stable release v1.2.31"):
            self.assertEqual([h.id for h in self.store.recall(query)], [keyed])
        self.assert_best(" release v1.2.30 ", written)
        for query in ("v1.2.32 ", "\tv1.2.32\n", "stable release v1.2.32", "relase v1.2.32"):
            self.assertEqual(self.store.recall(query), [])

    def test_literal_misses_use_visible_utf8_text_and_keys(self):
        old = self.store.add("データベース更新", key="plan")
        self.store.derive("データベース移行", [old])
        keyed = self.store.add("project status", key="備份流程圖")
        self.store.checkpoint()
        self.assertFalse(self.store.hybrid("データベース"))
        self.assert_best("データベース", old)
        self.assert_best("備份流程", keyed)
        self.assertEqual(self.store.recall("更"), [])
        self.assertEqual(self.store.recall("データベース", k=0), [])
        self.store.add("内容変更", key="plan")
        self.assertEqual(self.store.recall("データベース"), [])
        fresh = self.store.add("次のデータベース操作")
        self.assert_best(" データベース ", fresh)

    def test_partial_word_keeps_earliest_visible_full_scores(self):
        old = self.store.add("deployment", key="plan")
        self.store.derive("deployment detail", [old])
        partial = self.store.add("deploy")
        first = self.store.add("DEPLOYMENT")
        self.store.checkpoint()
        self.store.add("cancelled", key="plan")
        second = self.store.add("redeployment")
        third = self.store.add("deployments")
        self.assertFalse(self.store.hybrid("deploym"))
        for k, expected in ((1, [first]), (2, [first, second]), (5, [first, second, third, partial])):
            hits = self.store.recall("deploym", k=k)
            self.assertEqual([h.id for h in hits], expected)
            for hit in hits:
                self.assertAlmostEqual(hit.score, 0.8 if hit.id == partial else 1.0)

    def test_typos_despite_exact_distractors(self):
        for query, distractor, correct in (
            ("database priamry", "database backup", "primary database"),
            ("workflow embertron", "workflow fix", "workflow emberton"),
            ("backup configration", "backup alert", "backup configuration"),
            ("activity kensxngton", "activity London", "activity Kensington"),
        ):
            with self.subTest(query=query):
                self.store.add(distractor)
                target = self.store.add(correct)
                self.assert_best(query, target)
        self.assertEqual(self.store.recall("database priamry", k=0), [])

    def test_long_typo_outside_lexical_pool_and_after_correction(self):
        for i in range(80):
            self.store.add(f"ticket unrelated{i}")
        unrelated = self.store.add("ABCD12345678")
        old = self.store.add("ticket ABCD12345678 assigned to Jane", key="issue")
        self.store.checkpoint()
        query = "ticket ABCD1x345678"
        before = self.store.hybrid(query, k=16)
        self.assertNotIn(old, [h.id for h in before])
        self.assert_best(query, old)
        self.assertNotIn(unrelated, [h.id for h in self.store.recall(query)])
        self.assertEqual([h.id for h in self.store.hybrid(query, k=16)], [h.id for h in before])
        self.store.add("ticket was closed", key="issue")
        self.assertNotIn(old, [h.id for h in self.store.recall(query)])
