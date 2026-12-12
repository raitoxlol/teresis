"""The same review contract across CLI processes, stdio dispatch, and Hermes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server


SCOPE = "project/release"


class ReviewHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.db"
        self.store = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        for name in ("editor", "writer", "reader"):
            clients.grant(self.store, name, SCOPE, write=name != "reader")
        self.task = self.store.remember("Draft the release announcement.", scope=SCOPE).id
        self.editor = Server(self.store, SCOPE, client="editor")
        self.writer = Server(self.store, SCOPE, client="writer")

    def cli(self, actor, operation, *args):
        result = subprocess.run(
            [sys.executable, "-m", "teresis", "handoff", operation, *args, "--db", str(self.path),
             "--scope", SCOPE, "--client", actor, "--json"],
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                 "HOME": str(self.path.parent)}, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def call(self, server, operation, **kwargs):
        return server.call_tool("memory_handoff", {"operation": operation, **kwargs})[1]

    def test_review_amend_and_approve_across_restarts(self):
        self.cli("editor", "offer_review", self.task)
        self.assertEqual(self.call(self.writer, "list")["items"][0]["action"], "accept")
        self.cli("writer", "accept", self.task)
        first = self.call(self.writer, "submit", id=self.task, content="Release day is near.")
        notice = self.cli("editor", "list", "--limit", "1")["items"][0]
        self.assertNotIn("Release day", str(notice))
        self.assertEqual(notice["action"], "review")
        self.cli("editor", "reject", self.task, "--artifact-id", first["artifact_id"],
                 "--sha256", first["sha256"], "--feedback", "Include the date.")
        self.assertEqual(self.call(self.writer, "resume")["feedback"], "Include the date.")
        final = self.cli("writer", "submit", self.task, "--content", "We launch on Friday.")
        approved = self.call(self.editor, "approve", id=self.task, artifact_id=final["artifact_id"],
                             sha256=final["sha256"])
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(self.cli("editor", "list")["total"], 0)
        self.assertEqual(self.cli("editor", "list", "--state", "done")["items"][0]["id"], self.task)
        self.assertEqual(self.cli("reader", "resume", self.task)["content"], "We launch on Friday.")

    def test_list_is_read_only_and_all_review_writes_require_live_grants(self):
        reader = Server(self.store, SCOPE, client="reader")
        self.assertEqual(self.call(reader, "list")["items"], [])
        self.call(self.editor, "offer_review", id=self.task)
        self.assertEqual(self.call(reader, "list")["items"][0]["action"], "read")
        for op, fields in (("offer_review", {}), ("approve", {"artifact_id": "x", "sha256": "a" * 64}),
                           ("reject", {"artifact_id": "x", "sha256": "a" * 64})):
            with self.assertRaises(PermissionError):
                self.call(reader, op, id=self.task, **fields)
        for fields in ({"id": self.task}, {"state": "new"}, {"feedback": "foo"}):
            with self.assertRaises(ValueError):
                self.call(self.editor, "list", **fields)
        with self.assertRaises(PermissionError):
            self.call(Server(self.store, SCOPE), "list")
        clients.revoke(self.store, "reader")
        with self.assertRaises(PermissionError):
            self.call(reader, "list")

    def test_write_disabled_hermes_can_list_but_cannot_review(self):
        self.call(self.editor, "offer_review", id=self.task)
        provider = TeresisMemoryProvider({"db_path": str(self.path), "scope": SCOPE, "client": "editor",
                                          "capture_turns": False, "embed": "", "rerank": ""})
        self.addCleanup(provider.shutdown)
        provider.initialize("session", hermes_home=str(self.path.parent), agent_context="subagent")
        inbox = json.loads(provider.handle_tool_call("memory_handoff", {"operation": "list"}))
        self.assertEqual(inbox["items"][0]["id"], self.task)
        self.assertEqual(inbox["items"][0]["action"], "read")
        for op in ("offer_review", "approve", "reject"):
            reply = json.loads(provider.handle_tool_call("memory_handoff", {"operation": op, "id": self.task}))
            self.assertIn("disabled", reply["error"])
