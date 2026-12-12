"""A new process picks up a project without relying on the previous session's transcript."""

import json

from teresis import clients
from teresis.mcp import Server

from .helpers import ScenarioCase


SCOPE = "project/atlas"


class ProjectReturn(ScenarioCase):
    def setUp(self):
        super().setUp()
        self.store = self.open_store()
        for name in ("editor", "writer"):
            clients.grant(self.store, name, SCOPE, write=True)
        self.editor = Server(self.store, SCOPE, client="editor")

    def test_corrected_meeting_across_sessions_and_stale_restore(self):
        writer = Server(self.open_store(), SCOPE, client="writer")
        original = self.remember(writer, "We meet at North Pier on Friday.", key="meeting")
        self.call(writer, "memory_checkpoint", {"operation": "save", "name": "trip"})
        saturday = self.remember(self.editor, "We meet at North Pier on Saturday.", key="meeting")
        self.store.remember("We meet underground.", scope="project/private", key="meeting")
        _, report = self.cli_json("resume", "--client", "writer", "--since", "trip", "-s", SCOPE, "--json")
        self.assertEqual([item["id"] for item in report["changes"]["items"]], [saturday])
        self.assertNotIn("Friday", json.dumps(report))
        self.assertNotIn("underground", json.dumps(report))
        reopened = Server(self.open_store(), SCOPE, client="writer")
        answer = self.rpc_call(reopened, "memory_ask", {"query": "Where do we meet?"})
        self.assertEqual([item["id"] for item in answer["data"]["items"]], [saturday])
        self.assertIn(saturday, answer["text"])
        citations = {"references": answer["data"]["items"]}
        self.assertTrue(self.rpc_call(reopened, "memory_check_citations", citations)["data"]["all_current"])
        _, plan = self.cli_json("restore", original, "-s", SCOPE, "--client", "writer", "--json")
        sunday = self.remember(self.editor, "We meet at North Pier on Sunday.", key="meeting")
        restore = {"operation": "apply", "id": original, "token": plan["token"]}
        self.assertTrue(self.rpc_call(reopened, "memory_restore", restore)["error"])
        self.assertEqual(self.store.project(SCOPE).ask("Where do we meet?")["items"][0]["id"], sunday)
        restore["token"] = self.call(reopened, "memory_restore", {"operation": "preview", "id": original})[1]["token"]
        fresh = self.call(reopened, "memory_restore", restore)[1]["id"]
        self.assertEqual([row.id for row in self.store.history(fresh)], [original, saturday, sunday, fresh])
        checked = self.rpc_call(reopened, "memory_check_citations", citations)
        self.assertEqual(checked["data"]["items"][0]["current_id"], fresh)
        self.assertEqual(checked["data"]["counts"]["replaced"], 1)
        self.assertNotIn("North Pier", json.dumps(checked))
        clients.revoke(self.store, "writer")
        for name, args in (("memory_resume", {"since": "trip"}), ("memory_check_citations", citations),
                           ("memory_ask", {"query": "North Pier", "scope": SCOPE})):
            denied = self.rpc_call(reopened, name, args)
            self.assertTrue(denied["error"])
            self.assertNotIn("North Pier", json.dumps(denied))

    def test_handoff_pauses_when_evidence_changes_and_recovers_with_a_new_receipt(self):
        writer = Server(self.open_store(), SCOPE, client="writer")
        seats = self.remember(self.editor, "90", key="seats")
        task = self.remember(self.editor, "Print 80 invitations to the field trip.", pinned=True)
        self.call(self.editor, "memory_handoff", {"operation": "offer_review", "id": task})
        self.call(self.editor, "memory_decision", {"operation": "record", "id": task,
                  "basis": [[{"source_id": seats, "rule": "at_least", "minimum": 80}]]})
        self.call(writer, "memory_handoff", {"operation": "accept", "id": task})
        self.remember(self.editor, "65", key="seats")
        resumed = Server(self.open_store(), SCOPE, client="writer")
        report = self.rpc_call(resumed, "memory_resume", {})["data"]
        self.assertEqual(report["next"], {"kind": "decision", "id": task, "action": "inspect"})
        self.assertEqual(report["blocked"]["items"][0]["reasons"], ["below_minimum"])
        self.assertNotIn("invitations", self.cli_ok("context", "-s", SCOPE).stdout)
        submit = {"operation": "submit", "id": task, "content": "A ticket for the field trip"}
        self.assertTrue(self.rpc_call(resumed, "memory_handoff", submit)["error"])
        new_seats = self.remember(self.editor, "80", key="seats")
        _, evidence = self.cli_json("decision", "inspect", task, "-s", SCOPE, "--client", "writer", "--json")
        self.assertEqual(evidence["terms"][0]["current_id"], new_seats)
        self.assertIn("invitations", self.cli_ok("context", "-s", SCOPE).stdout)
        draft = self.rpc_call(resumed, "memory_handoff", submit)["data"]
        _, receipt = self.cli_json("handoff", "approve", task, "-s", SCOPE, "--client", "editor",
                                   "--artifact-id", draft["artifact_id"], "--sha256", draft["sha256"], "--json")
        self.assertEqual(receipt["status"], "approved")
        self.assertEqual(self.rpc_call(resumed, "memory_resume", {})["data"]["handoffs"]["total"], 0)
