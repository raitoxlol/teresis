"""Activating a named client alone should not put goal management in its prompt."""
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server


class MemoryDefaults(unittest.TestCase):
    def test_default_setup_has_no_workflow_questions(self):
        settings = TeresisMemoryProvider({}).get_config_schema()
        self.assertFalse([item["key"] for item in settings if item["key"].startswith("goal_")])
        configured = TeresisMemoryProvider({"client": "writer", "goal_id": "guides"})
        self.assertIn("goal_task", [item["key"] for item in configured.get_config_schema()])

    def test_tool_discovery_tracks_accessible_goals_and_never_creates_schema(self):
        with tempfile.TemporaryDirectory() as tmp, MemoryStore(Path(tmp)/"memory.db", embedder=None) as store:
            scope = "project/atlas"
            clients.grant(store, "writer", scope, write=True)
            mcp = Server(store, scope, client="writer")
            p = TeresisMemoryProvider(dict(db_path=str(store.path), scope=scope, client="writer"))
            p.initialize("one", hermes_home=tmp)
            try:
                def advertised():
                    tools = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
                    names = {tool["name"] for tool in tools}
                    self.assertEqual(names, {item["name"] for item in p.get_tool_schemas()})
                    self.assertIn("memory_recall", names)
                    self.assertIn("memory_decision", names)
                    return "memory_goal" in names

                self.assertFalse(advertised())
                self.assertFalse(store._conn.execute("SELECT 1 FROM sqlite_master WHERE name='goals'").fetchone())
                text, _ = mcp.call_tool("memory_resume", {})
                self.assertNotIn("Open handoffs", text)
                self.assertNotIn("Needs a check", text)
                store.project("project/elsewhere").goal("create", outcome="Private")
                self.assertFalse(advertised())
                owner = store.project(scope)
                gid = owner.goal("create", outcome="Keep guides readable")["id"]
                self.assertTrue(advertised())
                clients.revoke(store, "writer", scope)
                self.assertFalse(advertised())
                clients.grant(store, "writer", scope, write=True)
                self.assertTrue(advertised())
                owner.goal("close", id=gid, version=1)
                self.assertFalse(advertised())
            finally:
                p.shutdown()
