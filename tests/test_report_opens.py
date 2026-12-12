"""A report may describe a future command without opening the database for writes."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, cli, clients
from teresis.mcp import Server


SCOPE = "project/forest"


class ReportOpens(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "notes.db"

    def report(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--db", str(self.path), *args, "--json"])
        self.assertEqual(status, 0 if ok else 1, err.getvalue())
        return json.loads(out.getvalue()) if ok else err.getvalue()

    def test_a_first_read_does_not_create_a_database(self):
        self.assertEqual(self.report("resume", "-s", SCOPE)["highlights"], [])
        self.assertFalse(self.path.exists())
        self.assertIn("registered", self.report("resume", "--client", "agent", ok=False))
        self.assertFalse(self.path.exists())

    def test_report_does_not_upgrade_database_or_require_models(self):
        with MemoryStore(self.path, embedder=None, reranker=None) as store:
            for name in ("writer", "reader", "editor"):
                clients.grant(store, name, SCOPE, write=name != "reader")
            task = store.remember("Write a bird guide", scope=SCOPE).id
            Server(store, SCOPE, client="editor").call_tool("memory_handoff", {"operation": "offer_review", "id": task})
            store._conn.execute("DROP INDEX ix_mem_superseded")
            with patch.dict(os.environ, {"TERESIS_EMBED": "unconfigured", "TERESIS_RERANK": "unconfigured"}):
                self.assertEqual(self.report("resume", "-s", SCOPE)["highlights"][0]["id"], task)
                self.assertEqual(self.report("get", task)[0]["id"], task)
                self.assertEqual(self.report("timeline", task)[0]["id"], task)
                for client, action in (("writer", "accept"), ("reader", "read"), ("editor", "wait")):
                    options = ["--client", client, "-s", SCOPE]
                    project = self.report("resume", *options)
                    page = self.report("handoff", "list", *options)
                    self.assertEqual(project["handoffs"]["items"], page["items"])
                    self.assertEqual(page["items"][0]["action"], action)
                    self.assertEqual(self.report("handoff", "resume", task, *options)["id"], task)
            self.assertFalse(store._q("SELECT 1 FROM sqlite_master WHERE name='ix_mem_superseded'"))

    def test_workflow_metadata_never_uses_model_settings(self):
        with MemoryStore(self.path, embedder=None, reranker=None) as store:
            task = store.remember("Draft the guide", scope=SCOPE).id
            clients.grant(store, "editor", SCOPE, write=True)
        with patch.dict(os.environ, {"TERESIS_RERANK": "unconfigured"}):
            self.assertEqual(self.report("checkpoint", "save", "draft", "-s", SCOPE)["size"], 1)
            self.assertTrue(self.report("checkpoint", "drop", "draft", "-s", SCOPE)["removed"])
            self.assertEqual(self.report("handoff", "offer_review", task, "-s", SCOPE,
                                         "--client", "editor")["status"], "planned")

    def test_read_only_hosts_cannot_take_actions_even_when_the_client_can_write(self):
        with MemoryStore(self.path, embedder=None, reranker=None) as store:
            clients.grant(store, "writer", SCOPE, write=True)
            clients.grant(store, "editor", SCOPE, write=True)
            task = store.remember("Check nesting dates", scope=SCOPE).id
            Server(store, SCOPE, client="editor").call_tool("memory_handoff", {"operation": "offer_review", "id": task})
        with MemoryStore(self.path, read_only=True, embedder=None, reranker=None) as store:
            project = store.project(SCOPE, client="writer")
            self.assertEqual(project.resume()["handoffs"]["items"][0]["action"], "read")
            with self.assertRaises(PermissionError):
                project.checkpoint("draft")
            agent = Server(store, SCOPE, client="writer")
            page = agent.call_tool("memory_handoff", {"operation": "list"})[1]
            self.assertEqual(page["items"][0]["action"], "read")
