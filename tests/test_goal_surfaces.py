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

    def test_interrupted_switch_and_changed_brief_over_several_days(self):
        from teresis import goal_runner
        from teresis.project import Project
        a = self.offer("Check guide A")
        b = self.offer("Check guide B")
        self.handoff("accept", "first", b)
        self.call("progress", "first", task=b, version=1, event_id="before",
                  done="Caption rewritten", next_check="Try mobile preview B")
        self.call("manifest", version=1, release="winter", items=[
            dict(subject=s, digest=s * 64, check="captions", width=360) for s in ("a","b")])
        data = dict(release="winter", subject="b", digest="b"*64, check="captions", width=360,
                    event_id="p", observed_at=self.now, origin="preview", result="fail")
        self.call("schedule", event_id="due", due=self.now, reason="Check the written brief")
        first = goal_runner.claim(self.owner)
        self.now += 70
        retry = goal_runner.claim(self.owner)
        self.assertEqual(first["id"], retry["id"])
        self.call("receipt", **data)
        self.call("receipt", **data)
        item = self.call("show")["followups"][0]
        self.call("link", task=b, followup=item["id"])
        second = Server(self.s, self.scope, client="next")
        text, report = second.call_tool("memory_resume", {})
        self.assertIn("Try mobile preview B", text)
        self.assertEqual(sum(t["owner"] == "first" for t in report["goals"][0]["tasks"]), 1)
        self.call("transfer", task=b, version=2, to="next")
        self.call("steer", task=b, version=3, brief="Print edition for guide B")
        text, report = second.call_tool("memory_resume", {})
        self.assertNotIn("Try mobile preview B", text)
        self.assertIn("Print edition for guide B", text)
        self.assertEqual(report["next"]["id"], a)
        self.assertEqual(self.call("show")["revision"], 1)
        with self.assertRaises(ValueError):
            self.handoff("submit", "next", b, content="Obsolete")
        with self.assertRaises(ValueError):
            goal_runner.finish(self.owner, first)
        goal_runner.finish(self.owner, retry)
        self.now += 1
        late = dict(data, observed_at=self.now, result="pass", event_id="late")
        for _ in range(2):
            self.assertEqual(self.call("receipt", **late)["status"], "historical")
        self.assertEqual(sum(e["event_id"] == "late" for e in self.call("history", limit=100)["events"]), 1)
        clients.revoke(self.s, "first", self.scope)
        with self.assertRaises(PermissionError):
            Project(self.s, self.scope, "first").resume()
        self.call("pause", version=1)
        self.now += 3*86400
        self.assertFalse(goal_runner.claim(self.owner))
        self.call("activate", version=2)
        self.assertEqual(len(goal_runner.tick(self.owner)["completed"]), 1)
        self.call("close", version=3)
        self.assertFalse(goal_runner.claim(self.owner))
        self.assertNotIn("goals", second.call_tool("memory_resume", {})[1])
