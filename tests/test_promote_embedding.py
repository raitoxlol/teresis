"""Approving a learned candidate without an embedder queues its vector for the owning profile."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from teresis import review
from teresis.store import MemoryStore


class PromoteQueuesOwnerEmbeddingTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.db = str(Path(d.name) / "synthetic.db")
        self.store = MemoryStore(self.db)  # no embedder, like the standalone CLI
        self.addCleanup(self.store.close)

    def candidate(self, **meta):
        return self.store.remember("I prefer rehearsing saxophone on Tuesdays.", scope="hermes/owner",
                                   kind="candidate", tags=["candidate"], quarantine_only=True,
                                   meta={"candidate_kind": "preference", **meta}).id

    def pending(self):
        with sqlite3.connect(self.db) as c:
            return c.execute("SELECT memory_id, owner FROM pending_embeddings").fetchall()

    def test_candidate_is_not_queued_before_approval(self):
        self.candidate(embedding_owner="owner-a")
        self.assertEqual(self.pending(), [])

    def test_promote_queues_for_owner_once(self):
        mid = self.candidate(embedding_owner="owner-a")
        review.promote(self.store, mid, by="review")
        self.assertEqual(self.pending(), [(mid, "owner-a")])
        self.assertEqual(self.store.pending_embeddings("owner-b"), [])
        self.assertFalse(self.store.queue_embedding(mid, "owner-a"))
        self.assertEqual(self.pending(), [(mid, "owner-a")])

    def test_promote_without_owner_queues_nothing(self):
        review.promote(self.store, self.candidate(), by="review")
        self.assertEqual(self.pending(), [])


if __name__ == "__main__":
    unittest.main()
