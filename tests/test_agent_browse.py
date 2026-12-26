"""Native owner views and conditional edits on an agent journal."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Barrier
import unittest

try:
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


class AgentBrowseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "project.agent"
        self.store = self.open()

    def open(self, branch="main", **options):
        store = AgentStore(self.path, branch=branch, **options)
        self.addCleanup(store.close)
        return store

    def test_pages_span_bitmap_words_and_compacted_ids(self):
        db = self.store
        self.assertEqual(db.browse(), ([], 0))
        db.write("seed", [Entry(str(i), f"row {i}") for i in range(2100)])
        db.write("remove", [Entry(str(i), erase=True) for i in range(0, 2100, 3)])
        expected = [i + 1 for i in reversed(range(2100)) if i % 3]
        for compact in (False, True):
            if compact:
                db.compact(keep_revisions=1)
                self.assertTrue(db.index())
                db = self.open()
            for offset in (0, 1, 64, 127, 1300, 1398, 1400, 9000):
                rows, total = db.browse(offset=offset)
                self.assertEqual(total, len(expected))
                self.assertEqual([r.id for r in rows], expected[offset:offset + 50])
            self.assertEqual(db.browse(limit=0), ([], len(expected)))
            self.assertIsNone(db.by_id(1))
            self.assertEqual(db.by_id(expected[0]).key, "2099")

    def test_history_respects_fork_snapshot_and_merge(self):
        main = self.store
        main.write("a", [Entry("k", "before fork snapshot")])
        main.write("b", [Entry("k", "shared"), Entry("p", "before")])
        main.fork("fork", "child")
        child = self.open("child")
        main.write("c", [Entry("p", "main only")])
        child.write("d", [Entry("k", "child only")])
        self.assertTrue(child.index())
        child = self.open("child")
        child.write("e", [Entry("k", "merged")])
        self.assertEqual([r.text for r in child.history("p")], ["before"])
        self.assertEqual([r.text for r in child.history("k")], ["merged", "child only", "shared"])
        self.assertEqual([r.text for r in child.history("k", limit=1)], ["merged"])
        self.assertEqual(child.history("k", limit=0), [])
        self.assertEqual([r.text for r in child.browse()[0]], ["merged", "before"])
        self.assertEqual([r.text for r in main.browse()[0]], ["main only", "shared"])
        self.assertIsNone(main.by_id(child.get("k").id))
        self.assertIsNone(child.by_id(main.get("p").id))
        main.merge("merge", "child")
        self.assertEqual(main.by_id(child.get("k").id).text, "merged")
        self.assertEqual([r.text for r in main.history("k")], ["merged", "shared", "before fork snapshot"])
        self.assertEqual(main.history("missing"), [])

    def test_compaction_hides_versions_pinned_for_another_branch(self):
        main = self.store
        main.write("seed", [Entry("k", "pinned")])
        main.fork("fork", "child")
        main.write("next", [Entry("k", "current")])
        main.write("other", [Entry("other", "unrelated")])
        main.compact(keep_revisions=1)
        self.assertTrue(main.index())
        self.assertEqual([r.text for r in self.open().history("k")], ["current"])
        self.assertEqual([r.text for r in self.open("child").history("k")], ["pinned"])

    def test_replace_invalidates_dependents_and_detects_stale_edits(self):
        db = self.store
        a = db.replace("day", "Saturday", expected_id=0)
        db.write("derived", [Entry("plan", "Visit on Saturday", [a])])
        other = self.open()
        b = other.replace("day", "Sunday", expected_id=a)
        for stale in (a, 0):
            with self.assertRaisesRegex(ValueError, "changed"):
                db.replace("day", "Friday", expected_id=stale)
        self.assertEqual([r.id for r in db.browse()[0]], [b])
        self.assertIsNone(db.by_id(a))
        self.assertIsNone(db.by_id(db.history("plan")[0].id))
        self.assertEqual(db.replace("day", None, expected_id=b), 0)
        self.assertIsNone(db.by_id(b))
        self.assertEqual(db.browse(), ([], 0))
        self.assertEqual([r.id for r in db.history("day")], [b, a])
        self.assertEqual(db.history("plan")[0].inputs, [a])
        with self.assertRaisesRegex(ValueError, "changed"):
            other.replace("day", None, expected_id=b)
        new = db.replace("day", "Monday", expected_id=0)
        self.assertEqual(self.open().get("day").id, new)

    def test_racing_replacements_accept_exactly_one_writer(self):
        for shared in (True, False):
            key = str(shared)
            stores = [self.store] * 6 if shared else [self.open() for _ in range(6)]
            gate = Barrier(len(stores), timeout=10)

            def attempt(i):
                gate.wait()
                try:
                    return stores[i].replace(key, str(i), expected_id=0)
                except ValueError as exc:
                    self.assertIn("changed", str(exc))
                    return None

            with ThreadPoolExecutor(len(stores)) as pool:
                results = list(pool.map(attempt, range(len(stores))))
            winner, = [value for value in results if value is not None]
            self.assertEqual([r.id for r in self.open().history(key)], [winner])

    def test_replace_checks_after_embedding_and_does_not_embed_an_erase(self):
        other = self.store

        class Encoder:
            name = "test"

            def embed(self, texts):
                if texts == ["racing"]:
                    other.write("competitor", [Entry("key", "elsewhere")])
                elif texts != ["first"]:
                    raise AssertionError(texts)
                return [[1.0, 0.0]]

        db = self.open(embedder=Encoder())
        first = db.replace("key", "first", expected_id=0)
        with self.assertRaisesRegex(ValueError, "changed"):
            db.replace("key", "racing", expected_id=first)
        latest = db.get("key")
        self.assertEqual(latest.text, "elsewhere")
        self.assertEqual(db.replace("key", None, expected_id=latest.id), 0)

    def test_reject_invalid_limits_and_ids(self):
        for bad in (-1, True, 1.2, 2**64):
            with self.assertRaises(ValueError):
                self.store.browse(offset=bad)
            with self.assertRaises(ValueError):
                self.store.browse(limit=bad)
            with self.assertRaises(ValueError):
                self.store.history("k", limit=bad)
            with self.assertRaises(ValueError):
                self.store.replace("k", "v", expected_id=bad)
