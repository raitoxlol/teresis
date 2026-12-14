"""Project goal lifecycle, work ownership and event history."""
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, clients
from teresis.mcp import Server
from teresis.project import Project


class GoalCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "goals.db"
        self.now = 100000
        self.s = MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        self.scope = "project/atlas"
        self.owner = Project(self.s, self.scope)
        for client in ("editor", "first", "next", "reader"):
            clients.grant(self.s, client, self.scope, write=client != "reader")
        self.goal = self.owner.goal("create", outcome="Keep every public guide readable",
                                    metric="Zero clipped captions", interval=3600)
        self.gid = self.goal["id"]

    def call(self, op, client=None, **data):
        return Project(self.s, self.scope, client).goal(op, id=self.gid, **data)

    def handoff(self, op, client, task, **data):
        return Server(self.s, self.scope, client=client).call_tool(
            "memory_handoff", {"operation": op, "id": task, **data})[1]

    def offer(self, title="Review the mobile guide"):
        task = self.s.remember(title, scope=self.scope).id
        self.handoff("offer_review", "editor", task)
        self.call("link", task=task)
        return task


class Goals(GoalCase):
    def test_empty_read_is_compatible_and_state_survives_reconnect(self):
        self.assertNotIn("goals", Project(self.s, "project/other").resume())
        with MemoryStore(self.path, embedder=None, clock=lambda: self.now) as s:
            fresh = Project(s, self.scope, "next")
            self.assertEqual(fresh.resume()["goals"][0]["outcome"], self.goal["outcome"])
            with self.assertRaises(PermissionError):
                fresh.goal("pause", id=self.gid, version=1)
            clients.revoke(self.s, "next", self.scope)
            with self.assertRaises(PermissionError):
                fresh.resume()
        with self.assertRaises(ValueError):
            Project(self.s, "project/other").goal("show", id=self.gid)

    def test_transfer_guard_and_late_work(self):
        task = self.offer()
        self.handoff("accept", "first", task)
        progress = dict(task=task, version=1, event_id="p1", done="Edited introduction",
                        failed="A narrow caption clipped", next_check="Check preview")
        saved = self.call("progress", "first", **progress)
        self.assertEqual(saved["version"], 2)
        self.assertEqual(self.call("progress", "first", **progress), saved)
        with self.assertRaises(ValueError):
            self.call("progress", "first", **dict(progress, done="Something else"))
        with self.assertRaises(ValueError):
            self.call("progress", "first", **dict(progress, event_id="new"))
        with self.assertRaises(PermissionError):
            self.call("transfer", "next", task=task, version=2, to="next")
        with self.assertRaises(PermissionError):
            self.call("transfer", task=task, version=2, to="editor")
        self.call("transfer", task=task, version=2, to="next")
        self.assertEqual(self.call("show", "next")["tasks"][0]["owner"], "next")
        with self.assertRaises(PermissionError):
            self.handoff("submit", "first", task, content="Stale result")
        with self.assertRaises(PermissionError):
            self.call("progress", "first", **dict(progress, version=3, event_id="late"))
        self.call("pause", version=1)
        with self.assertRaises(ValueError):
            self.handoff("submit", "next", task, content="Not while paused")
        self.assertNotEqual(Project(self.s, self.scope, "next").resume()["next"]["action"], "submit")
        self.call("activate", version=2)
        self.handoff("submit", "next", task, content="Fresh draft")
        with self.assertRaises(ValueError):
            self.call("transfer", task=task, version=3, to="first")

    def test_deleted_or_replaced_premise_cannot_drive_a_next_action(self):
        task = self.offer()
        fact = self.s.remember("Web edition", scope=self.scope, key="brief").id
        Server(self.s, self.scope, client="editor").call_tool("memory_decision", {
            "operation": "record", "id": task, "basis": [[{"source_id": fact}]]})
        self.call("progress", task=task, event_id="owner", version=1, next_check="Run narrow preview")
        self.s.remember("Print edition", scope=self.scope, key="brief")
        view = self.call("show", "next")
        self.assertTrue(view["tasks"][0]["needs_recheck"])
        self.assertNotIn("narrow preview", str(view))
        self.s.forget(task, hard=True)
        self.assertFalse(self.call("show")["tasks"])
        self.assertNotIn("narrow preview", str(self.call("history")))

    def test_release_coverage_duplicate_receipts_and_late_verdict(self):
        self.call("manifest", version=1, release="A", items=[
            {"subject": "intro", "digest": "a"*64, "check": "preview-v1", "width": 360},
            {"subject": "index", "digest": "b"*64, "check": "preview-v1", "width": 360}])
        data = dict(origin="ci", event_id="1", release="A", subject="intro", digest="a"*64,
                    check="preview-v1", width=360, result="fail", observed_at=self.now)
        self.call("receipt", **data)
        self.call("receipt", **data)
        with self.assertRaises(ValueError):
            self.call("receipt", **dict(data, result="pass"))
        with self.assertRaises(PermissionError):
            self.call("receipt", "first", **data)
        show = self.call("show")
        self.assertEqual(show["coverage"]["fail"], 1)
        self.assertEqual(show["coverage"]["pending"], 1)
        self.assertEqual(len(show["followups"]), 1)
        self.now += 100
        self.call("receipt", **dict(data, event_id="2", result="pass", observed_at=self.now))
        old_result = self.call("receipt", **dict(data, event_id="3", observed_at=self.now-50))
        self.assertEqual(old_result["status"], "historical")
        show = self.call("show")
        self.assertFalse(show["followups"])
        self.assertEqual(show["coverage"]["pass"], 1)
        duplicates = [r for r in self.call("history")["events"] if r.get("event_id") == "1"]
        self.assertEqual(len(duplicates), 1)
        self.call("edit", version=1, outcome="Print edition")
        self.assertEqual(self.call("receipt", **dict(data, event_id="4"))["status"], "historical")
        self.assertIsNone(self.call("show")["coverage"])

    def test_optimistic_edits_and_scope_denial(self):
        self.call("close", version=1)
        with self.assertRaises(ValueError):
            self.call("activate", version=1)
        self.assertNotIn("goals", self.owner.resume())
        self.assertEqual(self.call("activate", version=2)["revision"], 2)
        with self.assertRaises(PermissionError):
            self.call("edit", "reader", version=3, outcome="Claim")
        with self.assertRaises(ValueError):
            self.call("edit", version=3, outcome=" ")
        with self.assertRaises(ValueError):
            self.call("pause", version=True)
