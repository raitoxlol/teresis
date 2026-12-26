"""Permission filtering must fill batches without reading the whole queue."""
import unittest
from unittest.mock import Mock, patch

from teresis.store import MemoryStore


class PendingEmbeddingsTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", clock=Mock(return_value=10))
        self.addCleanup(self.store.close)
        with self.store._write() as c:
            c.executemany(
                "INSERT INTO memories(id,scope,content,content_hash,created_at,updated_at) "
                "VALUES (?, ?, ?, ?, 1, 1)",
                ((str(i), "deny" if i < 5 else "allow", f"text {i}", str(i))
                 for i in reversed(range(10))))
            c.execute("INSERT INTO pending_embeddings SELECT id, 'p' FROM memories")

    def test_stops_reading_and_checking_when_full(self):
        allowed = Mock(return_value=True)
        fetched = []
        query = self.store._q

        def record(*args):
            rows = query(*args)
            fetched.append(len(rows))
            return rows

        with patch.object(self.store, "_q", record):
            rows = self.store.pending_embeddings("p", 2, allowed=allowed)
        self.assertEqual(rows, [("0", "text 0"), ("1", "text 1")])
        self.assertEqual(fetched, [2])
        self.assertEqual(allowed.call_count, 2)

    def test_pages_past_denials_with_one_expiry_boundary(self):
        self.store.clock.reset_mock()
        rows = self.store.pending_embeddings("p", 2, after="0", ids=list("9876543210"),
                                             allowed=lambda scope: scope == "allow")
        self.assertEqual(rows, [("5", "text 5"), ("6", "text 6")])
        self.store.clock.assert_called_once_with()
        self.assertEqual(self.store.pending_embeddings("p", 2, allowed=lambda scope: False), [])

    def test_filters_apply_on_later_pages(self):
        with self.store._write() as c:
            c.execute("UPDATE memories SET expires_at=10 WHERE id='5'")
            c.execute("UPDATE memories SET deleted_at=1 WHERE id='6'")
            c.execute("UPDATE memories SET superseded_by='9' WHERE id='7'")
            c.execute("UPDATE pending_embeddings SET owner='other' WHERE memory_id='8'")
        self.assertEqual(self.store.pending_embeddings("p", 2, allowed=lambda s: s == "allow"),
                         [("9", "text 9")])

    def test_ids_after_zero_and_negative_batches(self):
        for allowed in (None, lambda s: s == "allow"):
            def read(batch):
                return self.store.pending_embeddings("p", batch, after="5", ids=list("958668"),
                                                     allowed=allowed)

            self.assertEqual(read(2), [("6", "text 6"), ("8", "text 8")])
            self.assertEqual(read(0), [])
            self.assertEqual(read(-2), [("6", "text 6")])
        self.assertEqual(self.store.pending_embeddings("p", -1, allowed=lambda s: s == "allow"),
                         [(str(i), f"text {i}") for i in range(5, 9)])
