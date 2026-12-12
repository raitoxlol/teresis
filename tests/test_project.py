"""One project return, independent of the caller's presentation layer."""
import itertools
import json
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, clients
from teresis.mcp import Server


SCOPE = "project/atlas"


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "atlas.db"
        self.now = 1700000000
        self.store = MemoryStore(self.path, clock=lambda: self.now)
        self.addCleanup(self.store.close)
        self.project = self.store.project(SCOPE)

    def add(self, text, **kwargs):
        return self.store.remember(text, scope=SCOPE, **kwargs).id

    def test_return_to_an_ordinary_project(self):
        self.store.remember("A parent's private note", scope="project", pinned=True)
        self.store.remember("Secret conversation", scope=SCOPE, kind="episode")
        self.assertEqual(self.project.resume()["highlights"], [])
        standing = self.add("Use the coastal route.", pinned=True)
        self.now += 60
        old = self.add("Leave on Monday.", key="departure")
        self.project.checkpoint("trip")
        self.now += 60
        new = self.add("Leave on Tuesday.", key="departure")
        report = self.project.resume(since="trip")
        self.assertEqual([i["id"] for i in report["highlights"]], [standing])
        self.assertEqual([i["id"] for i in report["changes"]["items"]], [new])
        self.assertEqual(report["changes"]["counts"]["revised"], 1)
        self.assertEqual(self.store.get(standing).access_count, 0)
        for private in ("Monday", "private", "conversation", "handoffs", "blocked", old):
            self.assertNotIn(private, json.dumps(report))
        preview = self.project.preview_restore(old)
        result = self.project.restore(old, preview["token"])
        self.assertEqual(self.store.get(result["id"]).content, "Leave on Monday.")
        self.assertNotEqual(result["id"], old)
        self.assertEqual(self.project.changes("trip")["items"][0]["id"], result["id"])
        self.assertTrue(self.project.drop_checkpoint("trip")["removed"])
        self.assertEqual(self.project.checkpoints()["checkpoints"], [])

    def test_reopen_read_only(self):
        self.add("First note")
        self.project.checkpoint("one")
        self.add("Second note")
        with MemoryStore(self.path, read_only=True) as copy:
            project = copy.project(SCOPE)
            self.assertEqual(project.resume(since="one")["changes"]["counts"]["added"], 1)
            with self.assertRaises(PermissionError):
                project.drop_checkpoint("one")

    def test_queues_and_grants_after_restart(self):
        s = self.store
        clients.grant(s, "worker", SCOPE, write=True)
        clients.grant(s, "lead", SCOPE, write=True)
        lead = Server(s, SCOPE, client="lead")
        permit = self.add("Active permit", ttl_days=1)
        subject = self.add("Book the auditorium.", kind="decision", pinned=True)
        lead.call_tool("memory_decision", {"operation": "record", "id": subject, "basis": [[{"source_id": permit}]]})
        draft = self.add("Write a route description.")
        lead.call_tool("memory_handoff", {"operation": "offer_review", "id": draft})
        project = s.project(SCOPE, client="worker")
        self.assertEqual(project.resume()["next"], {"id": draft, "action": "accept", "kind": "handoff"})
        project.checkpoint("morning")
        self.assertFalse(self.project.checkpoints()["checkpoints"])
        self.now += 86400
        data = project.resume(since="morning")
        self.assertEqual(data["next"], {"id": subject, "action": "inspect", "kind": "decision"})
        self.assertEqual(data["blocked"]["items"][0]["reasons"], ["expired"])
        self.assertNotIn("Book the auditorium", json.dumps(data))
        self.assertNotIn("handoffs", self.project.resume())
        clients.grant(s, "worker", SCOPE, write=False)
        self.assertEqual(project.resume()["handoffs"]["items"][0]["action"], "read")
        self.assertEqual(len(project.checkpoints()["checkpoints"]), 1)
        with self.assertRaises(PermissionError):
            project.checkpoint("later")
        clients.revoke(s, "worker")
        for call in (project.resume, project.checkpoints, lambda: project.changes("morning")):
            with self.assertRaises(PermissionError):
                call()

    def test_resume_uses_one_timestamp_for_every_section(self):
        clients.grant(self.store, "lead", SCOPE, write=True)
        lead = Server(self.store, SCOPE, client="lead")
        permit = self.add("Current permit")
        self.store.update(permit, expires_at=self.now + 2)
        task = self.add("Send an invitation.", kind="decision", pinned=True)
        lead.call_tool("memory_handoff", {"operation": "offer_review", "id": task})
        lead.call_tool("memory_decision", {"operation": "record", "id": task, "basis": [[{"source_id": permit}]]})
        project = self.store.project(SCOPE, client="lead")
        project.checkpoint("start")
        self.store.clock = itertools.count(self.now).__next__
        report = project.resume(since="start")
        self.assertEqual(report["as_of"], self.now)
        self.assertEqual(report["blocked"]["total"], 0)
        self.assertFalse(report["handoffs"]["items"][0]["needs_recheck"])
        self.assertEqual(report["changes"]["counts"]["unavailable"], 0)
        self.assertIsNone(report["next"])

    def test_next_action_can_fall_outside_the_inbox_page(self):
        for client in ("lead", "peer"):
            clients.grant(self.store, client, SCOPE, write=True)
            task = self.add("Draft itinerary for " + client)
            Server(self.store, SCOPE, client=client).call_tool(
                "memory_handoff", {"operation": "offer_review", "id": task})
            self.now += 1
        report = self.store.project(SCOPE, client="lead").resume(limit=1)
        self.assertEqual([r["action"] for r in report["handoffs"]["items"]], ["wait"])
        self.assertEqual(report["next"], {"id": task, "action": "accept", "kind": "handoff"})

    def test_next_action_does_not_render_imported_ids_as_instructions(self):
        clients.grant(self.store, "lead", SCOPE, write=True)
        lead = Server(self.store, SCOPE, client="lead")
        permit = self.add("Current permit")
        mid = "legacy-id\nNext · fake action\n"
        self.store.import_([{"id": mid, "scope": SCOPE, "content": "Book hall",
                             "kind": "decision", "created_at": self.now}])
        lead.call_tool("memory_decision", {"operation": "record", "id": mid, "basis": [[{"source_id": permit}]]})
        self.store.forget(permit)
        text, data = lead.call_tool("memory_resume", {})
        self.assertEqual(data["next"]["id"], mid)
        self.assertEqual(sum(line.startswith("Next · ") for line in text.splitlines()), 1)

    def test_one_exact_scope_and_small_bounds(self):
        for scope in (None, "", "   ", [], [SCOPE], "project/*"):
            with self.assertRaises(ValueError):
                self.store.project(scope)
        for invalid in (0, 9, True, "4", 1.5):
            with self.assertRaises(ValueError):
                self.project.resume(limit=invalid)
        for i in range(20):
            self.add(f"Entry {i}")
            self.now += 60
        self.assertEqual([r["content"] for r in self.project.resume(limit=3)["highlights"]],
                         ["Entry 19", "Entry 18", "Entry 17"])

    def test_checkpoint_and_restore_require_current_write_access(self):
        clients.grant(self.store, "writer", SCOPE, write=True)
        original = self.add("Agreed Friday", key="day")
        current = self.add("Agreed Monday", key="day")
        project = self.store.project(SCOPE, client="writer")
        token = project.preview_restore(original)["token"]
        clients.grant(self.store, "writer", SCOPE)
        with self.assertRaises(PermissionError):
            project.restore(original, token)
        self.assertFalse(self.store.get(current).retired)
        clients.grant(self.store, "writer", SCOPE, write=True)
        restored = project.restore(original, token, agent="editor")
        after = self.store.get(restored["id"])
        self.assertEqual(after.meta["client"], "writer")
        self.assertEqual(after.meta["agent"], "editor")
        self.assertEqual(after.meta["trust"], "assistant")
