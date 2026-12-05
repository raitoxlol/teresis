import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore


class ConflictResolveTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = Path(self.d.name) / "c.db"
        self.store = MemoryStore(self.path, embedder=None)
        self.older = self.store.remember("Atlas deployment uses PostgreSQL in production", scope="project/c")
        self.newer = self.store.remember("Atlas deployment uses SQLite in production", scope="project/c")

    def tearDown(self):
        self.store.close()
        self.d.cleanup()

    def test_dismissal_hides_pair_survives_restart_and_keeps_recall(self):
        self.assertEqual(len(self.store.conflicts("project/c")), 1)
        version = self.store._q("PRAGMA user_version")[0][0]
        self.assertTrue(self.store.dismiss_conflict(self.older.id, self.newer.id))
        self.assertFalse(self.store.dismiss_conflict(self.newer.id, self.older.id))  # order does not matter
        self.assertEqual(self.store.conflicts("project/c"), [])
        self.assertEqual(self.store._q("PRAGMA user_version")[0][0], version)
        self.store.close()
        self.store = MemoryStore(self.path, embedder=None)
        self.assertEqual(self.store.conflicts("project/c"), [])
        ids = {h.id for h in self.store.recall("Atlas deployment production", scope="project/c")}
        self.assertEqual(ids, {self.older.id, self.newer.id})
        with self.assertRaises(ValueError):
            self.store.dismiss_conflict(self.older.id, self.older.id)

    def test_dismissal_is_per_pair(self):
        self.store.dismiss_conflict(self.older.id, self.newer.id)
        third = self.store.remember("Atlas deployment uses MySQL in production", scope="project/c")
        pairs = {frozenset((p["newer"]["id"], p["older"]["id"])) for p in self.store.conflicts("project/c")}
        self.assertEqual(pairs, {frozenset((third.id, self.older.id)), frozenset((third.id, self.newer.id))})

    def test_hard_forget_drops_dismissal(self):
        self.store.dismiss_conflict(self.older.id, self.newer.id)
        self.store.forget(self.older.id, hard=True)
        self.assertEqual(self.store._q("SELECT count(*) FROM conflict_dismissals")[0][0], 0)


if __name__ == "__main__":
    unittest.main()
