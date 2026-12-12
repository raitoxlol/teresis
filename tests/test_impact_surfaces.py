"""Preview direct support changes with the same access checks as inspecting a decision."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, cli, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.http import _NAMES
from teresis.mcp import Server, WORKFLOW_TOOLS

SCOPE = "project/hall"


class ImpactSurfaces(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.db"
        self.store = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "writer", SCOPE, write=True)
        clients.grant(self.store, "reader", SCOPE)
        self.reader = Server(self.store, SCOPE, client="reader")
        self.project = self.store.project(SCOPE, client="reader")
        self.seats = self.store.remember("90", scope=SCOPE).id
        self.extra = self.store.remember("85", scope=SCOPE).id
        self.args = {"operation": "impact", "id": self.seats}

    def base(self, name, term):
        subject = self.store.remember(name, scope=SCOPE, kind="decision").id
        Server(self.store, SCOPE, client="writer").call_tool("memory_decision", {
            "operation": "record", "id": subject, "basis": [[{"source_id": self.seats, **term}]]})
        return subject

    def command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.dict(os.environ, {"HOME": str(self.path.parent)}):
            status = cli.main(["--db", str(self.path), "decision", "impact", self.seats,
                               "--client", "reader", "-s", SCOPE, "--json", *args])
        self.assertEqual(status, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_tool_contract_and_empty_store(self):
        schema = next(t["inputSchema"] for t in WORKFLOW_TOOLS if t["name"] == "memory_decision")
        self.assertIn("impact", schema["properties"]["operation"]["enum"])
        self.assertIn("replace_with", schema["properties"])
        self.assertNotIn("memory_decision", _NAMES)
        self.assertEqual(self.reader.call_tool("memory_decision", self.args)[1]["items"], [])
        self.assertEqual(self.command()["total"], 0)

    def test_cli_impact_leaves_missing_indexes_alone(self):
        self.store._conn.execute("DROP INDEX ix_mem_timeline")
        version = self.store._conn.execute("PRAGMA schema_version").fetchone()[0]
        self.assertEqual(self.command()["total"], 0)
        self.assertEqual(self.store._conn.execute("PRAGMA schema_version").fetchone()[0], version)

    def test_denied_preview_leaves_missing_store_absent(self):
        missing = self.path.with_name("unregistered.db")
        errors = io.StringIO()
        with redirect_stderr(errors), redirect_stdout(io.StringIO()):
            status = cli.main(["--db", str(missing), "decision", "impact", self.seats,
                               "--client", "unknown", "-s", SCOPE])
        self.assertNotEqual(status, 0)
        self.assertNotIn("Traceback", errors.getvalue())
        self.assertFalse(missing.exists())

    def test_mcp_cli_and_python_show_the_same_preview_without_applying_it(self):
        first = self.base("Print all 90 invitations", {})
        second = self.base("Book a room for 80", {"rule": "at_least", "minimum": 80})
        original = self.project.resume()
        self.assertEqual(self.command()["counts"]["would_block"], 2)
        report = self.reader.call_tool("memory_decision", dict(self.args, replace_with=self.extra))[1]
        self.assertEqual(report, self.command("--replace-with", self.extra))
        self.assertEqual(report, self.project.impact(self.seats, replace_with=self.extra))
        self.assertEqual([(r["id"], r["effect"]) for r in report["items"]],
                         [(first, "would_block"), (second, "still_supported")])
        page = self.command("--replace-with", self.extra, "--limit", "1", "--offset", "1")
        self.assertEqual(page["items"], report["items"][1:])
        self.assertNotIn("invitations", json.dumps(report))
        self.assertFalse(self.store.get(self.seats).retired)
        self.assertEqual(self.project.resume()["blocked"], original["blocked"])

    def test_live_grants_legacy_identity_and_hermes_read_only(self):
        self.base("Book the hall", {})
        provider = TeresisMemoryProvider({"db_path": str(self.path), "scope": SCOPE, "client": "reader",
                                          "capture_turns": False, "embed": "", "rerank": ""})
        self.addCleanup(provider.shutdown)
        provider.initialize("session", hermes_home=str(self.path.parent), agent_context="subagent")
        self.assertEqual(json.loads(provider.handle_tool_call("memory_decision", self.args))["total"], 1)
        with self.assertRaises(PermissionError):
            Server(self.store, SCOPE).call_tool("memory_decision", self.args)
        with self.assertRaises(PermissionError):
            self.store.project(SCOPE).impact(self.seats)
        other = self.store.remember("private", scope="project/other").id
        for args in (dict(self.args, state="blocked"), dict(self.args, replace_with=other),
                     dict(self.args, client="writer"), dict(self.args, replace_with=None)):
            with self.assertRaises(ValueError):
                self.reader.call_tool("memory_decision", args)
        clients.revoke(self.store, "reader")
        with self.assertRaises(PermissionError):
            self.reader.call_tool("memory_decision", self.args)
        with self.assertRaises(PermissionError):
            self.project.impact(self.seats)
        self.assertIn("error", json.loads(provider.handle_tool_call("memory_decision", self.args)))
