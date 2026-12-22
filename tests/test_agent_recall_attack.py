"""Threads and scores must not depend on storage order, edits or other branches."""
import tempfile
import unittest
from pathlib import Path

try:
    from teresis.agent_store import AgentStore, Entry
    from tests.test_agent_models import Words
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


class RecallAttackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def open(self, name="x", **options):
        options.setdefault("embedder", Words())
        store = AgentStore(self.root / f"{name}.agent", **options)
        self.addCleanup(store.close)
        return store

    def seed(self, store):
        store.write("seed", [Entry(f"old/{i}", "lunch") for i in range(20)])
        store.write("first", [Entry("chat/1", "which gateway port")])

    def thread(self, store):
        return {h.key: round(h.score, 4) for h in store.recall("gateway port", k=100)
                if h.key.startswith("chat/")}

    def fillers(self, store, request="fill"):
        store.write(request, [Entry(f"fill/{i}", "lunch") for i in range(20)])

    def test_compaction_does_not_change_thread_support(self):
        store = self.open()
        self.seed(store)
        self.fillers(store)
        store.write("gone", [Entry(f"fill/{i}", erase=True) for i in range(20)])
        store.write("second", [Entry("chat/2", "deploy port")])
        before = self.thread(store)
        store.compact(keep_revisions=1)
        self.assertEqual(self.thread(store), before)

    def test_a_sibling_fork_does_not_change_what_a_child_recalls(self):
        scores = []
        for name, noisy in (("quiet", False), ("noisy", True)):
            main = self.open(name)
            self.seed(main)
            main.fork("f", "child")
            main.fork("g", "sibling")
            if noisy:
                self.fillers(self.open(name, branch="sibling"))
            child = self.open(name, branch="child")
            child.write("second", [Entry("chat/2", "deploy port")])
            scores.append(self.thread(child))
        self.assertEqual(scores[1], scores[0])

    def test_rewriting_a_line_keeps_it_in_its_thread(self):
        store = self.open()
        self.seed(store)
        store.write("second", [Entry("chat/2", "deploy port")])
        self.fillers(store)  # Puts chat/2 far from a rewritten chat/1, and counts toward every score.
        before = self.thread(store)
        store.write("again", [Entry("chat/1", "which gateway port")])  # Same key, same text.
        self.assertEqual(self.thread(store), before)

    def test_gaps_padding_and_names(self):
        store = self.open()
        self.fillers(store)
        store.write("a", [Entry("a:009", "which gateway port"), Entry("a:010", "deploy port"),
                          Entry("b:1", "which gateway port"), Entry("b:9", "deploy port"),
                          Entry("c:1", "which gateway port"), Entry("c:10", "deploy port"),
                          Entry("d:x", "which gateway port"), Entry("d:y", "deploy port")])
        scores = {h.key: h.score for h in store.recall("gateway port", k=100)}
        self.assertGreater(scores["a:010"], scores["b:9"] - 1e-9)
        self.assertGreater(scores["b:9"], scores["c:10"])
        self.assertEqual(scores["c:10"], scores["d:y"])

    # Subtracting the background leaves nothing when every vector is equally close.

    def test_a_meaning_match_is_found_when_all_vectors_are_equal(self):
        for count in (1, 3):
            with self.subTest(records=count):
                store = self.open(f"m{count}")
                # "transport" shares no word with "port", but the embedder places them together.
                store.write("a", [Entry(f"k{i}", "transport") for i in range(count)])
                self.assertEqual({h.key for h in store.recall("port", k=5)}, {f"k{i}" for i in range(count)})

    # Bad input raises ValueError.

    def test_negative_numbers_raise_value_error(self):
        for name, embedder in (("words", None), ("meaning", Words())):
            store = self.open(name, embedder=embedder)
            store.write("a", [Entry("k", "port")])
            for options in (dict(k=-1), dict(at=-1)):
                with self.subTest(mode=name, **options), self.assertRaises(ValueError):
                    store.recall("port", **options)

    def test_an_embedder_returning_no_vector_raises_value_error(self):
        for answer in (None, [None]):
            class Broken(Words):
                def embed_query(self, texts):
                    return answer

            with self.subTest(answer=answer), self.assertRaises(ValueError):
                self.open(embedder=Broken()).recall("port")


if __name__ == "__main__":
    unittest.main()
