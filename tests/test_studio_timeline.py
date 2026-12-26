"""Studio Timeline must include history and break timestamp ties by descending ID."""

import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, ui


class StudioTimelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = MemoryStore(Path(directory.name) / "timeline.db", embedder=None)
        self.addCleanup(self.store.close)
        self.conn = self.store._conn
        self.conn.executemany("""
            INSERT INTO memories(id, scope, created_at, updated_at, expires_at, deleted_at, content, content_hash)
            VALUES (?, 'one', ?, 1, ?, ?, 'example', 'hash')
        """, [("a", 1, None, None), ("c", 4, None, None), ("b", 4, None, None),
              ("d", 3, 1, None), ("e", 5, None, 6)])

    def check_pages(self, expected, **filters):
        for offset in range(len(expected) + 1):
            params = dict(filters, page="1", limit="1", offset=str(offset))
            page = ui._list_items(self.store, "/api/timeline", params)
            self.assertEqual([row["id"] for row in page["items"]], list(expected[offset:offset + 1]))
            self.assertEqual(page["total"], len(expected))
            self.assertEqual(page["more"], offset + 1 < len(expected))

    def test_scope_and_history_changes_between_requests(self):
        self.check_pages("cbda")
        self.check_pages("cbda", scope="one")
        self.check_pages("", scope="missing")
        self.conn.execute("UPDATE memories SET scope='two' WHERE id='b'")
        self.check_pages("cbda")
        self.check_pages("cda", scope="one")
        self.conn.execute("UPDATE memories SET superseded_by='a' WHERE id='c'")
        self.check_pages("cbda")
        self.check_pages("cda", scope="one")
        self.check_pages("a", scope="one", active="1")
        self.check_pages("cda", scope="one", kind="fact", q="EXAMPLE")

    def test_page_is_readable_without_optional_indexes(self):
        for name in ("ix_mem_superseded", "ix_mem_timeline"):
            self.conn.execute(f"DROP INDEX {name}")
        self.check_pages("cbda", scope="one")

    def test_all_scopes_skips_history_probe(self):
        self.conn.execute("UPDATE memories SET scope='two' WHERE id='b'")
        queries = []
        self.conn.set_trace_callback(queries.append)
        try:
            self.check_pages("cbda")
            self.check_pages("cbda", scope="")
        finally:
            self.conn.set_trace_callback(None)
        self.assertFalse(any("superseded_by IS NOT NULL" in sql for sql in queries))

    def test_small_window_skips_the_rest_of_the_scope(self):
        self.conn.executemany("""
            INSERT INTO memories(id, scope, created_at, updated_at, content, content_hash)
            VALUES (?, 'one', ?, 1, 'example', 'hash')
        """, [(str(i), i) for i in range(10, 3010)])
        # The unpaged API has no exact total. A full scan exceeds this budget.
        self.conn.set_progress_handler(lambda: 1, 10_000)
        try:
            data = ui._list_items(self.store, "/api/timeline", {"scope": "one", "limit": "2"})
            self.assertEqual([row["id"] for row in data["events"]], ["3009", "3008"])
        finally:
            self.conn.set_progress_handler(None, 0)
