import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from teresis import MemoryStore

if find_spec("teresis._mmap_native"):
    from teresis.mmap_store import AnchorKind, EpisodicStore, Evidence, MmapStore, Relation


@unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
class EpisodicStoreTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "memory.teresis"

    def test_formats_are_separate_without_changing_defaults(self):
        with EpisodicStore(self.path) as store:
            episode = store.add("Mira filed the report on 2025-02-03.", key="report", session="shift-7",
                                entities=["Mira Patel"], temporal=["Quarter 1"])
        original = self.path.read_bytes()
        self.assertTrue(original.startswith(b"TREPI02!"))
        with self.assertRaises(RuntimeError):
            MmapStore(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        with EpisodicStore(self.path) as store:
            self.assertEqual(len(store), 1)
            self.assertEqual(store.get(episode).key, "report")
            self.assertEqual(store.get(episode).content, "Mira filed the report on 2025-02-03.")
            self.assertEqual(set(store.anchors(episode)), {
                (AnchorKind.ENTITY, "mira"), (AnchorKind.ENTITY, "mira patel"),
                (AnchorKind.TEMPORAL, "2025 02 03"), (AnchorKind.TEMPORAL, "quarter 1"),
                (AnchorKind.SESSION, "shift-7"),
            })
            self.assertEqual(store.search("Mira 2025-02-03")[0].id, episode)
        v1_path = self.path.with_name("v1.teresis")
        with MmapStore(v1_path) as store:
            store.add("original native", [[1.0, 0.0]])
        v1_bytes = v1_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "v2 format"):
            EpisodicStore(v1_path)
        self.assertEqual(v1_path.read_bytes(), v1_bytes)
        with MmapStore(v1_path) as store:
            self.assertEqual(store.search([[1.0, 0.0]])[0].id, 1)
        sqlite = self.path.with_suffix(".db")
        with MemoryStore(sqlite) as store:
            store.remember("default SQLite")
        self.assertTrue(sqlite.read_bytes().startswith(b"SQLite format 3\0"))

    def test_token_maxsim_is_case_insensitive_and_combines_distinct_matches(self):
        with EpisodicStore(self.path) as store:
            repeated = store.add("MIRA " * 30 + "2025-11-03 crane")
            target = store.add("Mira inspected the windmill on 2025-11-13.")
            store.add("Tess inspected the windmill on 2025-11-03.")
            hits = store.search("MIRA Windmill 2025-11-13", graph=False)
            self.assertEqual(hits[0].id, target)
            self.assertGreater(hits[0].score, next(hit.score for hit in hits if hit.id == repeated))
            morph = store.add("blueberries")
            self.assertEqual(store.search("blueberry", graph=False)[0].id, morph)

    def test_exact_name_matches_even_if_it_is_a_stop_word(self):
        with EpisodicStore(self.path) as store:
            target = store.add("WHO issued new guidance")
            store.add("An agency issued new guidance")
        with EpisodicStore(self.path) as store:
            for query in ("WHO", "who"):
                with self.subTest(query=query):
                    self.assertEqual([hit.id for hit in store.search(query, graph=False)], [target])

    def test_long_entity_and_date_inputs_do_not_exhaust_native_stack(self):
        script = """
import resource
import sys
from teresis.mmap_store import AnchorKind, EpisodicStore

resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
name = "A" + "b" * 100_000
date = "January" + " " * 100_000 + "12"
with EpisodicStore(sys.argv[1]) as store:
    episode = store.add(name + " " + date + " skip_NotAName")
    assert set(store.anchors(episode)) == {
        (AnchorKind.ENTITY, name.lower()), (AnchorKind.ENTITY, "january"),
        (AnchorKind.TEMPORAL, "january 12"),
    }
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with EpisodicStore(self.path) as store:
            self.assertEqual(len(store), 1)

    def test_activation_uses_typed_anchors_and_two_episode_hops(self):
        with EpisodicStore(self.path) as store:
            seed = store.add("quartz", entities=["Alba"])
            via_entity = store.add("stapler", entities=["Alba"], temporal=["ledger epoch"])
            via_time = store.add("ink", temporal=["ledger epoch"], session="round 2")
            via_evidence = store.add("report", evidence=[Evidence(seed, Relation.SUPPORTS)])
            contradicted = store.add("print", evidence=[Evidence(seed, Relation.CONTRADICTS)])
        with EpisodicStore(self.path) as store:
            self.assertTrue(any(kind == AnchorKind.EVIDENCE for kind, _ in store.anchors(via_evidence)))
            self.assertEqual([hit.id for hit in store.search("quartz", graph=False)], [seed])
            activated = {hit.id for hit in store.search("quartz", k=10)}
            self.assertEqual(activated, {seed, via_entity, via_time, via_evidence})
            self.assertNotIn(contradicted, activated)

    def test_revision_invalidates_derived_chain_after_recovery(self):
        with EpisodicStore(self.path) as store:
            old = store.add("archive on gamma", key="archive")
            child = store.add("archive copy policy", evidence=[Evidence(old, Relation.DERIVES)])
            grandchild = store.add("archive restore drill", evidence=[Evidence(child, Relation.DERIVES)])
            supported = store.add("archive inventory", evidence=[Evidence(old, Relation.SUPPORTS)])
            current = store.add("archive on delta", key="archive")
            later = store.add("archive legacy automation", evidence=[Evidence(child, Relation.DERIVES)])
        with EpisodicStore(self.path) as store:
            self.assertEqual(store.get(old).superseded_by, current)
            self.assertEqual([store.get(id).stale_hops for id in (child, grandchild, supported, later)], [1, 2, 0, 2])
            self.assertEqual({hit.id for hit in store.search("archive")}, {current, supported})
            self.assertIn(store.search("archive", include_stale=True)[0].id, (current, supported))
            self.assertEqual({hit.id for hit in store.search("archive", 10, include_stale=True)},
                             {current, supported, old, child, grandchild, later})
            explicit = store.add("archive on epsilon", replaces=current)
            self.assertEqual(store.get(current).superseded_by, explicit)

    def test_revised_history_does_not_change_active_token_rarity(self):
        def common_score(path, revisions, include_stale):
            with EpisodicStore(path) as store:
                for _ in range(revisions + 1):
                    store.add("maple cedar", key="asset")
                common = store.add("maple")
                hits = store.search("maple cedar", k=10, graph=False, include_stale=include_stale)
                return next(hit.score for hit in hits if hit.id == common)

        expected = common_score(self.path, 0, False)
        for include_stale in (False, True):
            with self.subTest(include_stale=include_stale):
                path = self.path.with_name(f"history-{include_stale}.teresis")
                self.assertEqual(common_score(path, 3, include_stale), expected)

    def test_torn_append_does_not_revise_and_committed_corruption_is_rejected(self):
        with EpisodicStore(self.path) as store:
            original = store.add("design selected cobalt", key="design")
            prefix = self.path.stat().st_size
            store.add("design selected amber", key="design")
        complete = self.path.read_bytes()
        for cut in (prefix + 3, prefix + 13, len(complete) - 2):
            with self.subTest(cut=cut):
                self.path.write_bytes(complete[:cut])
                with EpisodicStore(self.path) as store:
                    self.assertEqual(self.path.stat().st_size, prefix)
                    self.assertEqual(len(store), 1)
                    self.assertEqual(store.get(original).superseded_by, 0)
                    self.assertEqual(store.add("design selected jade", key="design"), 2)
        damaged = bytearray(complete)
        damaged[prefix + 20] ^= 1
        self.path.write_bytes(damaged)
        with self.assertRaisesRegex(RuntimeError, "corrupt committed episode"):
            EpisodicStore(self.path)
        self.assertEqual(self.path.read_bytes(), damaged)
