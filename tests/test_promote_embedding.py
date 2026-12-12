"""Approving a learned candidate without an embedder queues its vector for the owning profile."""
import json
import sqlite3
import threading
from contextlib import closing
import tempfile
import unittest
from unittest.mock import patch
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
        with closing(sqlite3.connect(self.db)) as c, c:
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

    def test_failed_enqueue_rolls_back_promotion(self):
        mid = self.candidate(embedding_owner="owner-a")
        with patch.object(MemoryStore, "queue_embedding", side_effect=sqlite3.OperationalError("boom")):
            with self.assertRaises(sqlite3.OperationalError):
                review.promote(self.store, mid, by="review")
        self.assertEqual(self.store.get(mid).kind, "candidate")
        review.promote(self.store, mid, by="review")  # the retry still finds it
        self.assertEqual(self.pending(), [(mid, "owner-a")])

    def test_candidate_with_a_job_is_not_embedded_until_approved(self):
        mid = self.candidate(embedding_owner="owner-a")
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("INSERT INTO pending_embeddings VALUES (?, 'owner-a')", [mid])
        self.assertEqual(self.store.pending_embeddings("owner-a"), [])
        self.store.complete_embeddings("owner-a", "fake", [(mid, self.store.get(mid).content, b"\0" * 4)])
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute("SELECT count(*) FROM vectors").fetchone()[0], 0)
        self.assertEqual(self.pending(), [(mid, "owner-a")])

    def test_backfill_skips_candidates(self):
        class Fake:
            name = "fake"
            def embed(self, texts):
                return [[1.0, 0.0] for _ in texts]
        mid = self.candidate()
        store = MemoryStore(self.db, embedder=Fake())
        self.addCleanup(store.close)
        store.embed_missing()
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute("SELECT count(*) FROM vectors WHERE memory_id=?", [mid]).fetchone()[0], 0)

    def test_owner_stamped_while_approval_waits_is_queued(self):
        mid = self.candidate()  # older candidate, no owner yet
        writer = sqlite3.connect(self.db, isolation_level=None, check_same_thread=False)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")  # the owning profile holds the write lock
        meta = json.loads(writer.execute("SELECT meta FROM memories WHERE id=?", [mid]).fetchone()[0])
        writer.execute("UPDATE memories SET meta=? WHERE id=?", [json.dumps({**meta, "embedding_owner": "owner-a"}), mid])
        timer = threading.Timer(0.3, writer.execute, ["COMMIT"])
        timer.start()
        self.addCleanup(timer.join)
        review.promote(self.store, mid, by="review")  # waits for the lock, then sees the owner
        self.assertEqual(self.pending(), [(mid, "owner-a")])

    def test_owner_start_claims_only_its_own_approved_rows(self):
        mine = self.candidate(profile="owner")
        theirs = self.store.remember("I prefer tea in the copper vault.", scope="user", kind="candidate",
                                     tags=["candidate"], quarantine_only=True,
                                     meta={"candidate_kind": "preference", "profile": "sibling"}).id
        waiting = self.store.remember("We chose the harbor ledgers.", scope="hermes/owner", kind="candidate",
                                      tags=["candidate"], quarantine_only=True, meta={"profile": "owner"}).id
        review.promote(self.store, mine)
        review.promote(self.store, theirs)
        self.assertEqual(self.store.queue_own_approved("owner-a", "owner"), 1)
        self.assertEqual(self.store.queue_own_approved("owner-a", "owner"), 0)
        self.assertEqual(self.pending(), [(mine, "owner-a")])
        self.assertNotIn(waiting, [m for m, _ in self.pending()])

    def test_backfill_counts_only_rows_written(self):
        mid = self.candidate()
        review.promote(self.store, mid)
        db = self.db

        class Requarantine:
            name = "fake"
            def embed(self, texts):  # a peer sends the row back to quarantine mid-run
                with closing(sqlite3.connect(db)) as c, c:
                    c.execute("UPDATE memories SET kind='candidate' WHERE id=?", [mid])
                return [[1.0, 0.0] for _ in texts]
        store = MemoryStore(self.db, embedder=Requarantine())
        self.addCleanup(store.close)
        self.assertEqual(store.embed_missing(), 0)
        with closing(sqlite3.connect(self.db)) as c, c:
            self.assertEqual(c.execute("SELECT count(*) FROM vectors").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
