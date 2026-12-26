"""Permission filtering must fill batches without reading the whole queue."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from teresis.store import MemoryStore


class PendingEmbeddingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "queue.db"
        self.store = MemoryStore(self.path, clock=Mock(return_value=10))
        self.addCleanup(self.store.close)
        with self.store._write() as c:
            c.executemany(
                "INSERT INTO memories(id,scope,content,content_hash,created_at,updated_at) "
                "VALUES (?, ?, ?, ?, 1, 1)",
                ((str(i), "deny" if i < 5 else "allow", f"text {i}", str(i))
                 for i in reversed(range(10))))
            c.execute("INSERT INTO pending_embeddings SELECT id, 'p' FROM memories")

    def test_completion_only_checks_the_queued_memory(self):
        s = self.store
        with s._write() as c:
            c.executemany(
                "INSERT INTO memories(id,scope,content,content_hash,created_at,updated_at) "
                "VALUES (?, 'other', 'text 5', 'same', 1, 1)",
                ((f"other{i}",) for i in range(3000)))
        # One scan of the unrelated rows exceeds this SQLite instruction budget.
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            s.complete_embeddings("p", "fake", [("5", "text 5", bytes(4))])
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertEqual(s.pending_embeddings("p", ids=["5"]), [])
        self.assertEqual(s._conn.execute("SELECT memory_id FROM vectors").fetchone()[0], "5")

    def test_completion_preserves_denied_stale_quarantined_and_other_owner_jobs(self):
        s = self.store
        with s._write() as c:
            c.execute("UPDATE memories SET content='edited' WHERE id='6'")
            c.execute("UPDATE memories SET kind='candidate' WHERE id='7'")
            c.execute("UPDATE pending_embeddings SET owner='other' WHERE memory_id='8'")
            # A match on another id cannot authorize removal of the stale job.
            c.execute("UPDATE memories SET content='text 6' WHERE id='9'")
        s.complete_embeddings("p", "fake", [(str(i), f"text {i}", bytes(4)) for i in range(4, 9)],
                              allowed=lambda scope: scope == "allow")
        self.assertEqual([r[0] for r in s._conn.execute("SELECT memory_id FROM vectors")], ["5"])
        jobs = dict(s._conn.execute("SELECT memory_id, owner FROM pending_embeddings"))
        self.assertEqual(jobs, {str(i): "other" if i == 8 else "p" for i in range(10) if i != 5})

    def read_two(self, allowed):
        fetched = []
        query = self.store._q

        def record(*args):
            rows = query(*args)
            fetched.append(len(rows))
            return rows

        with patch.object(self.store, "_q", record):
            rows = self.store.pending_embeddings("p", 2, allowed=allowed)
        return rows, fetched

    def test_stops_reading_and_checking_when_full(self):
        allowed = Mock(return_value=True)
        rows, fetched = self.read_two(allowed)
        self.assertEqual(rows, [("0", "text 0"), ("1", "text 1")])
        self.assertEqual(fetched, [2])
        self.assertEqual(allowed.call_count, 2)

    def test_one_denial_does_not_restart_or_scan_the_queue(self):
        checked = []

        def allowed(scope):
            checked.append(scope)
            return scope == "allow"

        with self.store._write() as c:
            c.execute("UPDATE memories SET scope='allow' WHERE id!='0'")
        rows, fetched = self.read_two(allowed)
        self.assertEqual(rows, [("1", "text 1"), ("2", "text 2")])
        self.assertEqual(checked, ["deny", "allow", "allow"])
        self.assertLess(sum(fetched), 10)

    def test_all_denied_checks_each_job_once(self):
        allowed = Mock(return_value=False)
        self.assertEqual(self.store.pending_embeddings("p", 1, allowed=allowed), [])
        self.assertEqual(allowed.call_count, 10)

    def test_recall_bookkeeping_does_not_repeat_permission_checks(self):
        def check(scope):
            self.store._touch(["0", "1", "missing"])
            return scope == "allow"

        allowed = Mock(side_effect=check)
        rows, fetched = self.read_two(allowed)
        self.assertEqual(rows, [("5", "text 5"), ("6", "text 6")])
        self.assertEqual(allowed.call_count, 7)
        self.assertLessEqual(sum(fetched), 10)
        self.assertEqual(self.store.get("0").access_count, 7)

    def test_triggered_scope_change_during_touch_still_invalidates_batch(self):
        with self.store._write() as c:
            c.execute("UPDATE memories SET scope='allow' WHERE id='0'")
            c.execute("CREATE TRIGGER withdraw AFTER UPDATE OF access_count ON memories "
                      "BEGIN UPDATE memories SET scope='deny' WHERE id='0'; END")

        def check(scope):
            self.store._touch(["1"])
            return scope == "allow"

        rows = self.store.pending_embeddings("p", 2, allowed=check)
        self.assertEqual(rows, [("5", "text 5"), ("6", "text 6")])

    def test_continuous_writes_trigger_at_most_one_restart(self):
        calls = 0

        def deny(scope):
            nonlocal calls
            calls += 1
            # Two initial checks plus at most one pass over the ten jobs.
            self.assertLessEqual(calls, 12)
            with self.store._write() as c:
                c.execute("UPDATE memories SET access_count=access_count+1 WHERE id='0'")
            return False

        self.assertEqual(self.store.pending_embeddings("p", 2, allowed=deny), [])
        self.assertGreaterEqual(calls, 10)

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

    def check_concurrent_write(self, writer):
        with self.store._write() as c:
            c.execute("UPDATE memories SET scope='allow' WHERE id='1'")

        def replace():
            with writer._write() as c:
                c.execute("UPDATE memories SET scope='deny' WHERE id='1'")
                c.execute("UPDATE memories SET content='new' WHERE id='5'")

        changed = False

        def allowed(scope):
            nonlocal changed
            if not changed:
                changed = True
                # A permission callback can wait for another store user.
                # Holding the store lock here would block that writer.
                pool.submit(replace).result(timeout=5)
            return scope == "allow"

        with ThreadPoolExecutor(max_workers=1) as pool:
            rows = self.store.pending_embeddings("p", 2, after="0", allowed=allowed)
        self.assertEqual(rows, [("5", "new"), ("6", "text 6")])

    def test_callback_can_wait_for_same_store_writer(self):
        self.check_concurrent_write(self.store)

    def test_external_commit_does_not_mix_pages(self):
        other = MemoryStore(self.path)
        self.addCleanup(other.close)
        self.check_concurrent_write(other)

    def test_permission_exception_leaves_store_usable(self):
        with self.assertRaisesRegex(RuntimeError, "permission failure"):
            self.store.pending_embeddings("p", 1, allowed=Mock(side_effect=RuntimeError("permission failure")))
        self.assertEqual(self.store.pending_embeddings("p", 1), [("0", "text 0")])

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
