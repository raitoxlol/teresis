"""A block name is a key in exactly one scope, even when a URI has several possible splits."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from teresis import MemoryStore, cli, clients
from teresis.mcp import Server


SCOPE = "project/atlas"


class Blocks(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "notes.db"
        self.store = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "writer", SCOPE, write=True)
        clients.grant(self.store, "reader", SCOPE)
        self.agent = Server(self.store, SCOPE, client="writer")

    def tool(self, action, name="notes", **options):
        return self.agent.call_tool("memory_blocks", {"name": name, "action": action, **options})[1]

    def command(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--db", str(self.path), "blocks", *args, "--json"])
        self.assertEqual(status, 0 if ok else 1, err.getvalue())
        return json.loads(out.getvalue()) if ok else err.getvalue()

    def test_a_parent_key_is_never_used_as_a_named_block(self):
        prior = self.store.remember("Parent itinerary", scope="project", key="atlas/block.notes").id
        self.assertEqual(self.store.resolve_uri("memory://project/atlas/block.notes").id, prior)
        self.assertIsNone(self.tool("get")["block"])
        got = self.tool("append", content="Child itinerary")["block"]
        self.assertEqual(got["scope"], SCOPE)
        self.assertEqual(got["content"], "Child itinerary")
        self.assertEqual(self.tool("get")["block"]["id"], got["id"])
        self.assertFalse(self.store.get(prior).retired)

    def test_unrestricted_get_still_requires_an_exact_block_key(self):
        self.store.remember("A route", scope="project", key="atlas/block.notes", pinned=True)
        owner = Server(self.store, SCOPE)
        self.assertIsNone(owner.call_tool("memory_blocks", {"action": "get", "name": "notes"})[1]["block"])
        self.assertIn("not found", self.command("get", "notes", "-s", SCOPE, ok=False))

    def test_reserved_id_scope_still_round_trips_by_block_name(self):
        saved = self.store.set_block("notes", "First entry.", scope="id")
        self.assertEqual(self.store.resolve_uri(saved["uri"]).id, saved["id"])
        self.assertEqual(self.command("get", "notes", "-s", "id")["id"], saved["id"])
        appended = self.store.set_block("notes", "Second entry.", scope="id", append=True)
        self.assertEqual(appended["content"], "First entry.\nSecond entry.")
