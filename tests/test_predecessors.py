"""Direct inputs to a replacement, including versions off the history path."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from teresis import Memory, MemoryStore
from teresis.predecessors import counts, page


SCOPE = "project/cove"


def version(mid, successor=None, *, created=1, replaced=None, scope=SCOPE, **fields):
    return {"id": mid, "scope": scope, "content": f"Version {mid}", "created_at": created,
            "superseded_by": successor, "superseded_at": replaced, **fields}


class Predecessors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.db"
        self.store = self.open_store()
        self.addCleanup(self.store.close)

    def open_store(self, **options):
        return MemoryStore(self.path, embedder=None, reranker=None, clock=lambda: 100, **options)

    def test_merge_retains_expired_inputs_and_pages_by_event_then_creation_then_id(self):
        s = self.store
        s.import_([version("root", "a"), version("b", "merge", created=4, replaced=6),
                   version("a", "merge", created=4, replaced=6, expires_at=5),
                   version("older", "merge", created=2, replaced=6),
                   version("latest", "merge", replaced=7),
                   version("undated", "merge", created=15),
                   version("merge", "head", expires_at=80), version("head")])
        expected = ["latest", "a", "b", "older", "undated"]
        for offset in (0, 2, 4, 5, 2**63 - 1):
            with self.subTest(offset=offset):
                items, total = page(s, "merge", limit=2, offset=offset)
                self.assertEqual(items, [s.get(mid) for mid in expected[offset:offset + 2]])
                self.assertEqual(total, len(expected))
        self.assertEqual(page(s, "head", limit=100), ([s.get("merge")], 1))
        self.assertEqual(page(s, "root"), ([], 0))
        self.assertEqual(counts(s, ["root", "a", "merge", "head", "head"]), {"a": 1, "merge": 5, "head": 1})

    def test_scope_deletions_and_dangling_links_filter_both_rows_and_totals(self):
        s = self.store
        s.import_([version("target"), version("kept", "target"),
                   version("child", "target", scope=SCOPE + "/private"),
                   version("ancestor", "target", scope="project"),
                   version("deleted", "target", deleted_at=0),
                   version("lost", "deleted"), version("orphan", "absent")])
        allowed = Mock(return_value=True)
        self.assertEqual(page(s, "target", scope=SCOPE, allowed=allowed), ([s.get("kept")], 1))
        allowed.assert_called_once_with(SCOPE)
        self.assertEqual(counts(s, ["target", "deleted", "absent"]), {"target": 1})
        for mid, options in (("absent", {}), ("deleted", {}), ("target", {"scope": "project"}),
                             ("target", {"scope": SCOPE + "/"}), ("target", {"allowed": lambda _: False})):
            with self.subTest(mid=mid, options=options), self.assertRaises(KeyError) as err:
                page(s, mid, **options)
            self.assertEqual(err.exception.args, ("no such memory",))

    def test_cycles_stop_after_one_link_and_never_include_the_target(self):
        s = self.store
        s.import_([version("a", "b"), version("b", "c"), version("c", "a"),
                   version("loop", "loop"), version("other", "loop")])
        self.assertEqual(page(s, "a"), ([s.get("c")], 1))
        self.assertEqual(page(s, "loop"), ([s.get("other")], 1))
        self.assertEqual(counts(s, ["a", "loop"]), {"a": 1, "loop": 1})
        self.assertEqual(counts(s, []), {})

    def test_invalid_ids_and_page_bounds(self):
        for mid in (None, "", " \t", 0, True, ["id"]):
            with self.subTest(mid=mid), self.assertRaises(ValueError):
                page(self.store, mid)
        for name, values in (("limit", [True, None, 0, -1, 101, "1", 1.0]),
                             ("offset", [False, None, -1, 2**63, "0", 0.0])):
            for value in values:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    page(self.store, "id", **{name: value})

    def test_authorization_count_and_page_share_one_read_only_snapshot_without_index(self):
        s = self.store
        s.import_([version("target"), version("before", "target")])
        s._conn.execute("DROP INDEX ix_mem_superseded")

        def granted(scope):
            s.import_([version("after", "target")])
            return scope == SCOPE

        with self.open_store(read_only=True) as reader:
            self.assertEqual(page(reader, "target", allowed=granted), ([s.get("before")], 1))
            self.assertEqual(counts(reader, ["target"]), {"target": 2})
            self.assertEqual(reader._conn.total_changes, 0)

    def test_small_page_and_bulk_counts_skip_unrelated_versions(self):
        s = self.store
        s.import_(version(f"r{i}", f"r{i + 1}") for i in range(3000))
        s.import_(version(f"p{i:02}", "r2") for i in range(30))
        s.embedder = Mock()
        writes = s._conn.total_changes
        self.assertEqual(len(page(s, "r2")[0]), 20)
        statements = []
        s._conn.set_progress_handler(lambda: 1, 10_000)
        try:
            with patch.object(Memory, "from_row", wraps=Memory.from_row) as load:
                items, total = page(s, "r2", limit=1, offset=29)
                s._conn.set_trace_callback(statements.append)
                totals = counts(s, ["r1", "r2", "r3"])
                self.assertEqual(load.call_count, 1)
        finally:
            s._conn.set_progress_handler(None, 0)
            s._conn.set_trace_callback(None)
        self.assertEqual(([item.id for item in items], total), (["p29"], 31))
        self.assertEqual(totals, {"r1": 1, "r2": 31, "r3": 1})
        self.assertEqual(sum("SELECT" in sql.upper() for sql in statements), 1)
        self.assertEqual(s._conn.total_changes, writes)
        self.assertFalse(s.embedder.mock_calls)
