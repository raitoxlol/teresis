"""A report may describe a future command without opening the database for writes."""

import io
import json
import os
import sqlite3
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
        self.assertEqual(self.report("blocks", "list"), [])
        self.assertIn("not found", self.report("blocks", "get", "notes", ok=False))
        self.assertFalse(self.path.exists())

    def test_a_zero_byte_file_stays_empty_and_an_unrelated_database_is_refused(self):
        self.path.touch()
        self.assertEqual(self.report("resume", "-s", SCOPE)["highlights"], [])
        self.assertEqual(self.report("timeline", "absent"), [])
        self.assertIn("not found", self.report("get", "absent", ok=False))
        self.assertEqual(self.path.stat().st_size, 0)
        conn = sqlite3.connect(self.path)
        try:
            conn.execute("CREATE TABLE other (id)")
        finally:
            conn.close()
        before = self.path.read_bytes()
        self.assertIn("no compatible", self.report("resume", "-s", SCOPE, ok=False))
        self.assertEqual(self.path.read_bytes(), before)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs enforced directory permissions")
    def test_closed_wal_in_a_read_only_directory_still_serves_guarded_reports(self):
        with MemoryStore(self.path, embedder=None, reranker=None) as store:
            clients.grant(store, "reader", SCOPE)
            task = store.remember("Write a bird guide", scope=SCOPE).id
            other = store.remember("Other project", scope="project/other").id
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        before = self.path.read_bytes()
        self.path.chmod(0o444)
        self.path.parent.chmod(0o555)
        self.addCleanup(self.path.parent.chmod, 0o755)
        self.assertEqual(self.report("get", task)[0]["id"], task)
        self.assertEqual(self.report("timeline", task)[0]["id"], task)
        self.assertEqual(self.report("resume", "--client", "reader", "-s", SCOPE)["highlights"][0]["id"], task)
        self.assertEqual(self.report("handoff", "list", "-s", SCOPE, "--client", "reader")["items"], [])
        self.assertIn("not found", self.report("--client", "reader", "get", other, ok=False))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), before)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs enforced directory permissions")
    def test_fallback_refuses_to_ignore_a_wal_without_shared_memory(self):
        source = self.path.with_suffix(".source")
        with MemoryStore(source, embedder=None, reranker=None) as store:
            clients.grant(store, "reader", SCOPE)
            store.remember("Private notes", scope=SCOPE)
            store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            clients.revoke(store, "reader")
            self.path.write_bytes(source.read_bytes())
            Path(str(self.path) + "-wal").write_bytes(Path(str(source) + "-wal").read_bytes())
        self.path.chmod(0o444)
        self.path.parent.chmod(0o555)
        self.addCleanup(self.path.parent.chmod, 0o755)
        try:
            reader = MemoryStore(self.path, read_only=True, embedder=None, reranker=None)
        except sqlite3.OperationalError:
            return  # This SQLite build cannot open the WAL without creating -shm.
        with reader:
            self.assertFalse(clients.load_or_deny(reader, "reader").can_read(SCOPE))

    def test_an_active_wal_is_never_bypassed(self):
        with MemoryStore(self.path, embedder=None, reranker=None) as store:
            clients.grant(store, "reader", SCOPE)
            store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            task = store.remember("A new bird guide", scope=SCOPE).id
            self.assertGreater(Path(str(self.path) + "-wal").stat().st_size, 0)
            self.assertEqual(self.report("--client", "reader", "get", task)[0]["id"], task)
            clients.revoke(store, "reader")
            self.assertIn("not found", self.report("--client", "reader", "get", task, ok=False))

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
                self.assertEqual(self.report("blocks", "list", "-s", SCOPE), [])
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
