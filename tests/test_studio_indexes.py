"""Studio's page order and visibility must survive adding indexes on reopen."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from teresis import MemoryStore, ui


class StudioIndexTests(unittest.TestCase):
    def test_single_scope_and_missing_scope(self):
        with tempfile.TemporaryDirectory() as directory, closing(
            MemoryStore(Path(directory) / "studio.db", embedder=None)
        ) as store:
            mid = store.remember("One scope", scope="global").id
            for endpoint in ("memories", "timeline"):
                for scope, expected in [("global", [mid]), ("a", []), ("z", [])]:
                    params = {"page": "1", "scope": scope, "limit": "20"}
                    if endpoint == "memories":
                        params["active"] = "1"
                    page = ui._list_items(store, "/api/" + endpoint, params)
                    self.assertEqual(page["total"], len(expected))
                    self.assertEqual([row["id"] for row in page["items"]], expected)

    def test_upgrade_preserves_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "studio.db"
            names = {"ix_mem_studio_browse", "ix_mem_studio_timeline", "ix_mem_studio_active"}
            with closing(MemoryStore(path, embedder=None)) as store:
                conn = store._conn
                for name in names:
                    conn.execute(f"DROP INDEX {name}")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                conn.executemany("""
                    INSERT INTO memories(id, scope, pinned, created_at, updated_at,
                                         deleted_at, superseded_by, expires_at, content, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'example', 'hash')
                """, [
                    ("a", "one", 1, 1, 1, None, None, None),
                    ("c", "two", 0, 4, 5, None, None, None),
                    ("b", "one", 0, 4, 5, None, None, None),
                    ("d", "one", 0, 2, 6, None, "b", None),
                    ("e", "one", 0, 3, 3, None, None, 1),
                    ("f", "one", 1, 7, 7, 8, None, None),
                ])
                conn.commit()
                self.check_pages(store)

            with closing(MemoryStore(path, embedder=None)) as store:
                conn = store._conn
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], version)
                self.assertTrue(names <= {r[1] for r in conn.execute("PRAGMA index_list(memories)")})
                self.check_pages(store)

    def check_pages(self, store):
        for endpoint, filters, expected in [
            ("memories", {}, "adcbe"),
            ("memories", {"active": "1"}, "acb"),
            ("timeline", {}, "cbeda"),
            ("timeline", {"scope": "one", "kind": "fact", "q": "EXAMPLE"}, "beda"),
            ("memories", {"scope": "one", "active": "1"}, "ab"),
        ]:
            with self.subTest(endpoint=endpoint, filters=filters):
                ids = []
                for offset in range(0, len(expected), 2):
                    params = dict(filters, page="1", limit="2", offset=str(offset))
                    page = ui._list_items(store, "/api/" + endpoint, params)
                    self.assertEqual(page["total"], len(expected))
                    ids.extend(row["id"] for row in page["items"])
                self.assertEqual(ids, list(expected))
