import contextlib
import io
import json

from teresis import cli, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server, WORKFLOW_TOOLS
from tests.test_goals import GoalCase


class Surfaces(GoalCase):
    def cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["--db", str(self.path), *args]), 0)
        return out.getvalue()

    def test_owner_cli_create_review_and_pause(self):
        goal = json.loads(self.cli("goal", "create", "-s", "project/mobile", "--outcome",
                                   "Keep captions readable", "--learning", "--json"))
        self.assertTrue(goal["learning"])
        self.assertIn("Keep captions readable", self.cli("resume", "-s", "project/mobile"))
        self.assertIn("Keep captions readable", self.cli("resume", "-s", "project/mobile", "--markdown"))
        self.cli("goal", "pause", goal["id"], "-s", "project/mobile", "--version", "1")
        status = self.cli("goal", "show", goal["id"], "-s", "project/mobile")
        self.assertIn("paused", status)
        self.assertIn("completed", self.cli("goal", "tick", "-s", "project/mobile", "--json"))

    def test_client_can_continue_without_becoming_owner(self):
        self.assertIn("memory_goal", {tool["name"] for tool in WORKFLOW_TOOLS})
        task = self.offer()
        self.handoff("accept", "first", task)
        provider = TeresisMemoryProvider({"db_path": str(self.path), "scope": self.scope, "client": "first",
                                          "goal_id": self.gid, "goal_family": "public guide"})
        provider.initialize("one", hermes_home=str(self.path.parent))
        self.addCleanup(provider.shutdown)
        result = provider.handle_tool_call("memory_goal", dict(operation="progress", id=self.gid, task=task,
                                           version=1, event_id="one", done="Header complete", next_check="Check caption"))
        self.assertIn("Header complete", result)
        self.assertIn("Check caption", provider.prefetch("continue"))
        second = Server(self.s, self.scope, client="next")
        text, report = second.call_tool("memory_resume", {})
        self.assertIn("Header complete", text)
        self.assertIn("Check caption", text)
        self.assertEqual(report["goals"][0]["tasks"][0]["owner"], "first")
        with self.assertRaises(ValueError):
            second.call_tool("memory_goal", dict(operation="approve", id=self.gid))
        with self.assertRaises(PermissionError):
            Server(self.s, self.scope).call_tool("memory_goal", dict(operation="list"))
        clients.revoke(self.s, "first", self.scope)
        self.assertNotIn("Check caption", provider.prefetch("continue"))
        clients.revoke(self.s, "next", self.scope)
        with self.assertRaises(PermissionError):
            second.call_tool("memory_goal", dict(operation="show", id=self.gid))

    def test_manual_context_and_trusted_identity(self):
        self.call("edit", version=1, learning=True)
        client = Server(self.s, self.scope, client="next")
        args = dict(operation="context", id=self.gid, family="public guide")
        self.assertEqual(client.call_tool("memory_goal", args)[1]["variant"], "standard")
        with self.assertRaises(ValueError):
            client.call_tool("memory_goal", dict(args, model="fake@1"))
        self.assertNotIn("goals", self.s.project("project/different").resume())
