"""Next-line promotion must find the next line by key number, not by storage position."""
import tempfile
import unittest
from pathlib import Path

try:
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


class Flat:
    """Every memory is equally close in meaning, so recall ranks by words alone."""
    name = "local:flat"

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


def ranked(place):
    return "zebra" + " pad" * place


def fillers(*skip):
    return [Entry(f"f{i}", ranked(i)) for i in range(1, 20) if i not in skip]


class NextLineByNumberTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = AgentStore(Path(tmp.name) / "a.agent", embedder=Flat())
        self.addCleanup(self.db.close)

    def top5(self):
        return [h.key for h in self.db.recall("zebra", k=5)]

    def test_editing_the_next_line_does_not_separate_it(self):
        self.db.write("seed", [Entry("chat:1", ranked(0)), Entry("chat:2", ranked(10))] + fillers(10))
        self.assertIn("chat:2", self.top5())
        self.db.write("edit", [Entry("chat:2", ranked(10) + " fixed")])
        self.assertIn("chat:2", self.top5())

    def test_other_writers_in_between_do_not_separate_it(self):
        self.db.write("a", [Entry("chat:1", ranked(0))] + fillers(10))
        self.db.write("b", [Entry("chat:2", ranked(10))])
        self.assertIn("chat:2", self.top5())

    def test_the_next_line_stored_first_is_still_the_next_line(self):
        self.db.write("seed", [Entry("chat:2", ranked(10)), Entry("chat:1", ranked(0))] + fillers(10))
        self.assertIn("chat:2", self.top5())

    def test_keys_without_numbers_are_not_a_conversation(self):
        self.db.write("seed", [Entry("user:editor", ranked(0)), Entry("user:shoe-size", ranked(10))] + fillers(10))
        self.assertNotIn("user:shoe-size", self.top5())


if __name__ == "__main__":
    unittest.main()
