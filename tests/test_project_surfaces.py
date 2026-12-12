"""Project tools must agree across fresh command, agent and profile sessions."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.http import _NAMES as HTTP_TOOLS
from teresis.mcp import Server

SCOPE = "project/atlas"


class ProjectSurfaceTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "memory.db"
        self.store = MemoryStore(self.path)
        self.addCleanup(self.store.close)
        for name in ("owner", "worker", "reader"):
            clients.grant(self.store, name, SCOPE, write=name != "reader")
        self.writer = Server(self.store, SCOPE, client="worker")
        self.old = self.store.remember("Atlas ships Monday.", key="day", scope=SCOPE).id

    def cli(self, *args, ok=True):
        p = subprocess.run([sys.executable, "-m", "teresis", "--db", str(self.path), *args],
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                                "HOME": str(self.path.parent)}, capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 0 if ok else 1, p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        return json.loads(p.stdout) if ok and "--json" in args else p.stdout if ok else p.stderr

    def test_local_owner_saves_compares_and_restores(self):
        self.cli("checkpoint", "save", "monday", "-s", SCOPE)
        new = self.store.remember("Atlas ships Sunday.", key="day", scope=SCOPE).id
        self.assertEqual(self.cli("checkpoint", "list", "-s", SCOPE, "--json")["checkpoints"][0]["size"], 1)
        report = self.cli("resume", "-s", SCOPE, "--since", "monday")
        self.assertIn("1 revised", report)
        self.assertIn("Sunday", report)
        self.assertNotIn("Monday", report)
        self.assertEqual(self.cli("changes", "monday", "-s", SCOPE, "--json")["items"][0]["id"], new)
        preview = self.cli("restore", self.old, "-s", SCOPE, "--json")
        self.assertEqual(preview["current"]["id"], new)
        self.assertFalse(self.store.get(new).retired)
        data = self.cli("restore", self.old, "-s", SCOPE, "--apply", preview["token"], "--json")
        self.assertEqual(self.store.get(data["id"]).meta["trust"], "human")
        self.assertIn("Monday", self.cli("resume", "-s", SCOPE))
        self.assertIn("stale", self.cli("restore", self.old, "-s", SCOPE, "--apply", preview["token"], ok=False))
        self.cli("checkpoint", "drop", "monday", "-s", SCOPE)
        self.assertIn("no such", self.cli("changes", "monday", "-s", SCOPE, ok=False))

    def test_markdown_reports_cover_only_the_selected_scope_and_page(self):
        project = self.store.project(SCOPE)
        project.checkpoint("monday")
        self.store.remember("Private parent", scope="project", pinned=True)
        fresh = self.store.remember("Atlas ships Saturday", scope=SCOPE, key="day").id
        self.store.remember("Send invitations", scope=SCOPE)
        report = self.cli("resume", "-s", SCOPE, "--since", "monday", "--markdown")
        self.assertIn("# Project handover", report)
        self.assertIn(SCOPE, report)
        self.assertIn(fresh, report)
        self.assertIn(self.store.get(fresh).revision, report)
        self.assertIn("Saturday", report)
        self.assertNotIn("Private parent", report)
        self.assertNotIn(self.old, report)
        first, second = project.changes("monday")["items"]
        page = self.cli("changes", "monday", "-s", SCOPE, "--limit", "1", "--offset", "1", "--markdown")
        self.assertIn("# Project changes", page)
        self.assertNotIn(first["id"], page)
        self.assertIn(second["id"], page)
        self.assertIn("--markdown", self.cli("resume", "--json", "--markdown", ok=False))

    def test_private_marks_follow_launcher_identity_between_cli_and_agent(self):
        self.cli("--client", "worker", "checkpoint", "save", "launch")
        self.assertEqual(self.writer.call_tool("memory_checkpoint", {"operation": "list"})[1]["checkpoints"][0]["name"],
                         "launch")
        self.assertNotIn("launch", self.cli("checkpoint", "list", "-s", SCOPE))
        self.assertIn("no such", self.cli("resume", "--client", "owner", "-s", SCOPE, "--since", "launch", ok=False))
        self.store.remember("Atlas ships Tuesday.", scope=SCOPE, key="day")
        self.assertEqual(self.writer.call_tool("memory_resume", {"since": "launch"})[1]["changes"],
                         self.cli("changes", "launch", "--client", "worker", "-s", SCOPE, "--json"))
        self.writer.call_tool("memory_checkpoint", {"operation": "drop", "name": "launch"})
        self.assertEqual(self.cli("checkpoint", "list", "--client", "worker", "--json"), {"checkpoints": []})

    def test_unnamed_tools_never_borrow_private_state(self):
        anonymous = Server(self.store, SCOPE)
        self.store.project(SCOPE).checkpoint("desk")
        self.writer.call_tool("memory_checkpoint", {"operation": "save", "name": "job"})
        self.writer.call_tool("memory_handoff", {"operation": "offer_review", "id": self.old})
        self.assertNotIn("handoffs", anonymous.call_tool("memory_resume", {})[1])
        self.assertIn("memory_resume", HTTP_TOOLS)
        self.assertTrue(HTTP_TOOLS.isdisjoint({"memory_checkpoint", "memory_restore"}))
        for name in ("desk", "job"):
            with self.assertRaises(PermissionError):
                anonymous.call_tool("memory_resume", {"since": name})
        for name in ("memory_checkpoint", "memory_restore"):
            with self.assertRaises(PermissionError):
                anonymous.call_tool(name, {"operation": "list"})
        with self.assertRaises(ValueError):
            self.writer.call_tool("memory_resume", {"client": "owner"})
        with self.assertRaises(PermissionError):
            self.writer.call_tool("memory_resume", {"scope": "project/private"})

    def test_restore_rechecks_identity_permissions_and_reviewed_versions(self):
        new = self.store.remember("Atlas ships Thursday.", scope=SCOPE, key="day").id
        _, preview = self.writer.call_tool("memory_restore", {"operation": "preview", "id": self.old})
        apply = {"operation": "apply", "id": self.old, "token": preview["token"]}
        self.writer.client_name = "display"
        clients.grant(self.store, "worker", SCOPE)
        with self.assertRaises(PermissionError):
            self.writer.call_tool("memory_restore", apply)
        self.assertFalse(self.store.get(new).retired)
        clients.grant(self.store, "worker", SCOPE, write=True)
        with self.assertRaises(ValueError):
            self.writer.call_tool("memory_restore", dict(apply, client="owner"))
        _, restored = self.writer.call_tool("memory_restore", apply)
        meta = self.store.get(restored["id"]).meta
        self.assertEqual((meta["origin"], meta["client"], meta["agent"]), ("assistant-tool", "worker", "display"))
        with self.assertRaises(ValueError):
            self.writer.call_tool("memory_restore", apply)

    def test_hermes_read_only_receives_the_report_without_write_actions(self):
        self.writer.call_tool("memory_checkpoint", {"operation": "save", "name": "draft"})
        new = self.store.remember("Atlas ships Wednesday.", scope=SCOPE, key="day").id
        self.writer.call_tool("memory_handoff", {"operation": "offer_review", "id": new})
        profile = TeresisMemoryProvider({"db_path": str(self.path), "scope": SCOPE, "client": "worker",
                                         "capture_turns": False, "embed": "", "rerank": ""})
        self.addCleanup(profile.shutdown)
        profile.initialize("test", agent_context="subagent", hermes_home=str(self.path.parent))
        report = json.loads(profile.handle_tool_call("memory_resume", {"since": "draft"}))
        self.assertEqual(report["changes"]["items"][0]["id"], new)
        self.assertEqual(report["handoffs"]["items"][0]["action"], "read")
        for name, op in (("memory_checkpoint", "save"), ("memory_checkpoint", "drop"), ("memory_restore", "apply")):
            data = json.loads(profile.handle_tool_call(name, {"operation": op}))
            self.assertIn("disabled", data["error"])
        clients.revoke(self.store, "worker")
        self.assertIn("error", json.loads(profile.handle_tool_call("memory_resume", {})))
