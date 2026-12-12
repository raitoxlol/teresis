"""Browse converging version paths without treating sibling records as successive edits."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from teresis import MemoryStore, clients
from teresis.cli import main
from teresis.mcp import MAX_TOOL_OUTPUT_CHARS, Server, TOOLS

SCOPE = "project/harbor"


class ParentHistory(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "memory.db"
        self.s = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        clients.grant(self.s, "reader", SCOPE)
        self.reader = Server(self.s, SCOPE, client="reader")
        self.head = self.s.remember("Sail from the jetty.", scope=SCOPE).id
        self.left = self.s.remember("Depart from Pier A.", scope=SCOPE).id
        self.first = self.s.remember("Book the catamaran.", scope=SCOPE).id
        self.right = self.s.update(self.first, "Take the water taxi.").id
        self.secret = self.s.remember("Hidden dock location", scope="hermes/private").id
        self.s.supersede(self.secret, self.head)
        self.s.resolve_conflict(self.head, self.left)
        self.s.resolve_conflict(self.head, self.right)

    def cli(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(["--db", str(self.path), "--client", "reader", "history", *args])
        self.assertEqual(result, 0 if ok else 1, err.getvalue())
        return out.getvalue() if ok else err.getvalue()

    def test_parents_match_in_cli_python_and_agent_and_can_be_followed_individually(self):
        history = next(t for t in TOOLS if t["name"] == "memory_history")
        self.assertIn("parents", history["inputSchema"]["properties"])
        self.assertTrue(history["annotations"]["readOnlyHint"])
        rows, total = self.s.predecessors(self.head)
        self.assertEqual(total, 2)
        self.assertEqual({r.id for r in rows}, {self.left, self.right})
        prior = self.s._conn.total_changes
        first, second = [json.loads(self.cli(self.head, "--parents", "--limit", "1", "--offset", str(i), "--json"))
                         for i in (0, 1)]
        self.assertEqual((first["total"], first["next_offset"], second["more"]), (2, 1, False))
        self.assertEqual({p["versions"][0]["id"] for p in (first, second)}, {self.left, self.right})
        text = self.cli(self.head, "--parents")
        self.assertIn("water taxi", text)
        self.assertIn("Pier A", text)
        self.assertNotIn("diff:", text)
        self.assertNotIn("Hidden", text)
        page = json.loads(self.cli(self.right, "--parents", "--json"))
        self.assertEqual(page["versions"][0]["id"], self.first)
        self.assertEqual(json.loads(self.cli(self.first, "--parents", "--json"))["versions"], [])
        self.assertEqual(self.s._conn.total_changes, prior)
        call = {"id": self.head, "parents": True, "limit": 1}
        self.assertEqual(self.reader.call_tool("memory_history", call)[1], first)
        self.assertEqual(self.reader.call_tool("memory_history", {**call, "offset": 1})[1], second)
        self.assertNotIn(self.secret, json.dumps(first) + json.dumps(second))
        legacy = json.loads(self.cli(self.right, "--json"))
        self.assertEqual([r["id"] for r in legacy], [self.first, self.right, self.head])

    def test_version_window_clamps_both_directions_and_respects_access(self):
        self.assertEqual([v.id for v in self.s.history(self.right, window=0)], [self.right])
        self.assertEqual([v.id for v in self.s.history(self.right, window=1)], [self.first, self.right, self.head])
        self.assertEqual(self.s.history(self.secret, allowed=lambda name: name == SCOPE, window=2), [])
        for value in (-1, 0.25, True):
            with self.assertRaises(ValueError):
                self.s.history(self.right, window=value)
        with self.assertRaises(ValueError):
            self.s.history(scope=SCOPE, key="booking", window=1)

    def test_owner_metadata_and_restricted_metadata_match_ordinary_history(self):
        s = self.s
        old = s.remember("Passes at the gate", scope=SCOPE, meta={"source_file": "/local/bookings.md"}).id
        head = s.update(old, "Passes online").id
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--db", str(self.path), "history", head, "--parents", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["versions"][0]["meta"]["source_file"], "/local/bookings.md")
        self.assertNotIn("/local/", self.cli(head, "--parents", "--json"))
        query = {"id": head, "parents": True}
        self.assertNotIn("/local/", json.dumps(self.reader.call_tool("memory_history", query)))
        admin = Server(s, SCOPE, allow_private=True)
        self.assertIn("/local/", json.dumps(admin.call_tool("memory_history", query)))
        admin.local_import_paths = False
        self.assertNotIn("/local/", json.dumps(admin.call_tool("memory_history", query)))

    def test_permissions_and_bad_queries(self):
        query = {"id": self.head, "parents": True}
        for args in ({"parents": True}, {"id": self.head, "limit": 1}, {**query, "key": "seat"},
                     {**query, "parents": 1}, {**query, "offset": -1}, {**query, "limit": 0}):
            with self.assertRaises(ValueError):
                self.reader.call_tool("memory_history", args)
        self.assertIn("--parents", self.cli(self.head, "--limit", "1", ok=False))
        self.assertIn("id", self.cli("--parents", ok=False).lower())
        self.assertIn("key", self.cli(self.head, "--parents", "--key", "seat", ok=False))
        self.assertIn("no such memory", self.cli(self.secret, "--parents", ok=False))
        clients.revoke(self.s, "reader")
        with self.assertRaises((KeyError, PermissionError)):
            self.reader.call_tool("memory_history", query)
        self.assertIn("no such memory", self.cli(self.head, "--parents", ok=False))

    def test_paginate_using_the_last_row_that_fit_even_with_large_metadata(self):
        ids = [f"prior{i:03d}" for i in range(36)]
        self.s.import_(dict(id=mid, content="記録 " * 1000 + mid, scope=SCOPE, created_at=10, superseded_at=11,
                            superseded_by=self.head, meta={"large": "k" * 22000, "conflicts_with": [self.secret]})
                       for mid in ids)
        expected = [m.id for m in self.s.predecessors(self.head, limit=100)[0]]
        self.assertEqual(len(expected), len(ids) + 2)
        received = []
        while True:
            args = {"id": self.head, "parents": True, "offset": len(received), "limit": 100}
            text, page = self.reader.call_tool("memory_history", args)
            self.assertLessEqual(max(len(text), len(json.dumps(page))), MAX_TOOL_OUTPUT_CHARS)
            self.assertNotIn(self.secret, text + json.dumps(page))
            self.assertTrue(page["versions"])
            received.extend(m["id"] for m in page["versions"])
            self.assertEqual(received, expected[:len(received)])
            if not page["more"]:
                break
            self.assertEqual(page["next_offset"], len(received))
            self.assertIn(str(len(received)), text)
        self.assertEqual(received, expected)
