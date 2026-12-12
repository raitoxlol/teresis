"""Read old handovers in a fresh CLI process or a restricted assistant session."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.http import _NAMES
from teresis.mcp import Server, TOOLS

SCOPE = "project/atlas"
TOOL = "memory_check_citations"


class CitationSurfaces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        self.store = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        self.project = self.store.project(SCOPE)
        clients.grant(self.store, "reader", SCOPE)
        self.old = self.store.remember("Meet Friday near the gate.", scope=SCOPE, key="meeting").id

    def cli(self, *args, document="", code=0):
        env = {"HOME": str(self.path.parent), "PATH": os.environ["PATH"],
               "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.run([sys.executable, "-m", "teresis", "--db", str(self.path), *args, "-s", SCOPE],
                           capture_output=True, text=True, input=document, timeout=15, env=env)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        return p

    def test_file_pipe_and_cli_exit_status(self):
        report = self.cli("resume", "--markdown").stdout
        path = self.path.with_suffix(".md")
        path.write_text(report, encoding="utf-8")
        result = self.cli("citations", str(path), "--client", "reader")
        self.assertIn("1 current", result.stdout)
        self.assertNotIn("Friday", result.stdout)
        for output in (self.cli("ask", "gate").stdout, self.cli("ask", "gate", "--json").stdout,
                       self.cli("context", "--json").stdout, self.cli("resume", "--json").stdout):
            self.assertTrue(json.loads(self.cli("citations", "--json", document=output).stdout)["all_current"])
        new = self.store.update(self.old, "Meet Saturday near the gate.").id
        checked = self.cli("citations", "-", "--json", document=report, code=1)
        self.assertEqual(json.loads(checked.stdout)["items"],
                         [dict(position=1, status="replaced", current_id=new, current_revision=self.store.get(new).revision)])
        self.assertNotIn("Saturday", checked.stdout)
        self.assertEqual(checked.stderr, "")
        self.store.forget(new, hard=True)
        missing = self.cli("citations", str(path), code=1)
        self.assertIn("1 unavailable", missing.stdout)
        self.assertNotIn(self.old, missing.stdout)
        invalid = self.cli("citations", document="hidden input", code=1)
        self.assertEqual(invalid.stdout, "")
        self.assertNotIn("hidden input", invalid.stderr)
        self.assertNotIn("Traceback", invalid.stderr)

    def test_agent_checks_fresh_grants_and_never_touches_or_uses_another_scope(self):
        self.assertIn(TOOL, _NAMES)
        self.assertTrue(next(t["annotations"]["readOnlyHint"] for t in TOOLS if t["name"] == TOOL))
        private = self.store.remember("Private conversation.", scope="project/private").id
        reader = Server(self.store, SCOPE, client="reader")
        refs = self.project.ask("Friday")["items"] + [{"id": private, "revision": self.store.get(private).revision}]
        request = {"references": refs}
        before = self.store._conn.total_changes
        text, data = reader.call_tool(TOOL, request)
        self.assertEqual(data, self.project.check_citations(refs))
        self.assertEqual(data["items"][1], {"position": 2, "status": "unavailable"})
        for hidden in ("Friday", private, "conversation"):
            self.assertNotIn(hidden, text + json.dumps(data))
        self.assertEqual(self.store._conn.total_changes, before)
        for additions in ({"client": "owner"}, {"path": "/not/read"}, {"references": []}, {"scope": ["global"]}):
            with self.assertRaises((PermissionError, ValueError)):
                reader.call_tool(TOOL, {**request, **additions})
        with self.assertRaises(PermissionError):
            reader.call_tool(TOOL, {**request, "scope": "project/private"})
        clients.revoke(self.store, "reader")
        with self.assertRaises(PermissionError):
            reader.call_tool(TOOL, request)

    def test_read_only_hermes_can_check_the_references_from_ask(self):
        profile = TeresisMemoryProvider({"db_path": str(self.path), "scope": SCOPE, "client": "reader",
                                         "capture_turns": False, "embed": "", "rerank": ""})
        self.addCleanup(profile.shutdown)
        profile.initialize("test", agent_context="subagent", hermes_home=str(self.path.parent))
        answer = json.loads(profile.handle_tool_call("memory_ask", {"query": "gate"}))
        self.store.update(self.old, pinned=True)
        result = json.loads(profile.handle_tool_call(TOOL, {"references": answer["items"]}))
        summary = result.pop("result")
        self.assertIn("1 edited", summary)
        self.assertIn("versions only", summary)
        self.assertEqual(result, self.project.check_citations(answer["items"]))
        self.assertEqual(result["counts"]["edited"], 1)
