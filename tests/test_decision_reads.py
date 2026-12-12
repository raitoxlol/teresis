"""A direct lookup may show a withdrawn decision, but must say why it is unsafe to rely on."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from teresis import MemoryStore, cli, clients
from teresis.mcp import Server

SCOPE = "project/kestrel"


class ExplicitReadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "local.db"
        self.now = 1700000000
        self.store = MemoryStore(self.path, clock=lambda: self.now)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "editor", SCOPE, write=True)
        self.agent = Server(self.store, SCOPE, client="editor")
        self.source = self.store.remember("12", scope=SCOPE, key="quota").id
        self.mid = self.store.remember("Approve Kestrel transport.", scope=SCOPE, kind="decision", pinned=True).id
        self.agent.call_tool("memory_decision", {"operation": "record", "id": self.mid,
                             "basis": [[{"source_id": self.source, "rule": "at_least", "minimum": 10}]]})
        self.now += 5
        self.store.remember("3", scope=SCOPE, key="quota")

    def command(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["--db", str(self.path), *args]), 0)
        return json.loads(out.getvalue()) if "--json" in args else out.getvalue()

    def test_tool_text_and_json_point_to_a_recheck(self):
        cases = [
            ("memory_get", {"ids": [self.mid]}, "memories"),
            ("memory_recall", {"query": "Kestrel"}, "memories"),
            ("memory_recall", {"query": "Kestrel", "detail": "index"}, "index"),
            ("memory_history", {"id": self.mid}, "versions"),
            ("memory_timeline", {"id": self.mid}, "memories"),
        ]
        writes = self.store._conn.total_changes
        for name, args, key in cases:
            with self.subTest(name=name, mode=key):
                text, data = self.agent.call_tool(name, args)
                item = next(r for r in data[key] if r["id"] == self.mid)
                self.assertTrue(item["needs_recheck"])
                self.assertIn("needs_recheck", text)
                self.assertNotIn(self.source, text)
        self.assertEqual(self.store._conn.total_changes, writes)
        self.assertNotIn("needs_recheck", json.dumps(list(self.store.export())))
        self.store.remember("15", scope=SCOPE, key="quota")
        reply = self.agent.call_tool("memory_get", {"ids": [self.mid]})
        self.assertNotIn("needs_recheck", json.dumps(reply))

    def test_explicit_as_of_does_not_project_todays_verdict(self):
        args = {"query": "Kestrel", "as_of": self.now - 2}
        text, hits = self.agent.call_tool("memory_recall", args)
        self.assertIn(self.mid, text)
        self.assertNotIn("needs_recheck", json.dumps(hits))
        self.assertNotIn("needs_recheck", self.command("recall", "Kestrel", "-s", SCOPE, "--as-of", str(self.now - 2)))

    def test_tool_budget_counts_warning_and_get_cost(self):
        query = {"query": "Kestrel"}
        text, _ = self.agent.call_tool("memory_recall", query)
        self.assertIn("needs_recheck", text)
        small, data = self.agent.call_tool("memory_recall", dict(query, budget_tokens=(len(text) - 1) // 4))
        self.assertFalse(data["memories"])
        self.assertNotIn(self.mid, small)
        index = self.agent.call_tool("memory_recall", dict(query, detail="index"))[1]["index"]
        get = self.agent.call_tool("memory_get", {"ids": [self.mid]})[1]
        self.assertEqual(index[0]["tokens"], get["cost"]["shown_tokens"])

    def test_cli_explains_live_blockers_and_shared_user_overrides(self):
        for args in (("recall", "Kestrel", "-s", SCOPE), ("get", self.mid), ("timeline", self.mid),
                     ("history", self.mid)):
            self.assertIn("needs_recheck", self.command(*args))
            item = next(r for r in self.command(*args, "--json") if r["id"] == self.mid)
            self.assertTrue(item["needs_recheck"])
        index = self.command("recall", "Kestrel", "-s", SCOPE, "--index", "--json")
        self.assertTrue(index["index"][0]["needs_recheck"])
        self.store.remember("Profile editor", scope="hermes/max/user", key="editor")
        self.store.remember("Shared editor", scope="user", key="editor")
        self.store.remember("Private parent", scope="hermes", pinned=True)
        text = self.command("user", "-s", SCOPE, "-s", "hermes/max/user", "-s", "user")
        self.assertIn("needs_recheck", text)
        self.assertIn("Profile editor", text)
        self.assertNotIn("Shared editor", text)
        self.assertNotIn("Private parent", text)
