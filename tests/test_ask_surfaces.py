"""Citations, visibility and abstention must travel together through each entry point."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, cli, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.http import _NAMES
from teresis.mcp import Server, TOOLS

SCOPE = "project/atlas"


class AskSurfaces(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.db"
        self.store = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "reader", SCOPE)
        self.note = self.store.remember("Atlas ships Friday.", scope=SCOPE, key="release",
                                        meta={"source_file": "/private/host/path"}).id
        self.parent = self.store.remember("Atlas has a separate parent.", scope="project").id
        self.private = self.store.remember("Atlas private project.", scope="hermes/other").id

    def command(self, *args, ok=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch.dict(os.environ, {"HOME": str(self.path.parent)}):
            result = cli.main(["--db", str(self.path), *args])
        self.assertEqual(result, 0 if ok else 1, err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        if "--json" in args and ok:
            return json.loads(out.getvalue())
        return out.getvalue() if ok else err.getvalue()

    def test_ask_and_inspect_as_reader_from_all_surfaces(self):
        query = "What do you remember about Atlas?"
        actual = self.store.project(SCOPE, client="reader").ask(query)
        self.assertEqual(actual, self.store.ask(query, scope=SCOPE, inherit=False))
        self.assertEqual([r["id"] for r in actual["items"]], [self.note])
        self.assertNotIn("/private/", json.dumps(actual))
        reader = Server(self.store, SCOPE, client="reader")
        text, data = reader.call_tool("memory_ask", {"query": query})
        self.assertEqual((text, data), (actual["text"], actual))
        self.assertEqual(self.command("--client", "reader", "ask", query).strip(), text)
        self.assertEqual(self.command("ask", query, "-s", SCOPE, "--no-inherit", "--json"), data)
        got = self.command("--client", "reader", "why", self.note, self.private, "--json")
        self.assertEqual([r["id"] for r in got["receipts"]], [self.note])
        self.assertEqual(got["missing"], [self.private])
        self.assertNotIn("/private/", json.dumps(got))
        why = reader.call_tool("memory_why", {"id": self.note})
        self.assertNotIn("/private/", json.dumps(why))
        self.assertEqual(self.store.get(self.note).access_count, 0)

    def test_hermes_import_path_is_local_to_the_owner(self):
        path = "/private/other-profile/memories/MEMORY.md"
        mid = self.store.remember("Use a navy raincoat.", scope=SCOPE, source="hermes:import:MEMORY.md",
                                  meta={"origin": "import", "trust": "import", "source_file": path}).id
        self.assertIn(path, str(Server(self.store, SCOPE).call_tool("memory_why", {"id": mid})))
        for server in (Server(self.store, SCOPE, client="reader"),
                       Server(self.store, SCOPE, scope_guard=lambda scope: scope == SCOPE)):
            text, data = server.call_tool("memory_why", {"id": mid})
            self.assertNotIn(path, text + json.dumps(data))
            self.assertEqual(data["receipts"][0]["origin"], "import")
        self.assertNotIn(path, str(self.command("why", mid, "--client", "reader", "--json")))

    def test_scope_expansion_and_live_grants(self):
        reader = Server(self.store, SCOPE, client="reader")
        owner = Server(self.store, [SCOPE, "shared"], allow_private=True)
        args = {"query": "Atlas"}
        hits = owner.call_tool("memory_ask", args)[1]["items"]
        self.assertEqual({r["id"] for r in hits}, {self.parent, self.note})
        with self.assertRaises(PermissionError):
            Server(self.store).call_tool("memory_ask", dict(args, scope="hermes/other"))
        with self.assertRaises(PermissionError):
            reader.call_tool("memory_ask", dict(args, scope="project"))
        clients.grant(self.store, "reader", "project")
        self.assertEqual(len(reader.call_tool("memory_ask", args)[1]["items"]), 2)
        self.assertEqual(len(reader.call_tool("memory_ask", dict(args, inherit=False))[1]["items"]), 1)
        project = self.store.project(SCOPE, client="reader")
        clients.revoke(self.store, "reader")
        with self.assertRaises(PermissionError):
            project.ask("Atlas")
        self.assertNotIn(self.note, json.dumps(reader.handle({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "memory_ask", "arguments": args},
        })))
        revoked = self.command("--client", "reader", "ask", "Atlas", "--json")
        self.assertEqual((revoked["status"], revoked["items"]), ("no_match", []))
        self.assertIn("grants", self.command("ask", "Atlas", "--client", "reader", "-s", SCOPE, ok=False))
        clients.remove(self.store, "reader")
        self.assertIn("not registered", self.command("--client", "reader", "ask", "Atlas", ok=False))

    def test_no_match_and_budget_are_not_composed_answers(self):
        server = Server(self.store, SCOPE)
        self.assertIn("memory_ask", _NAMES)
        spec = next(t for t in TOOLS if t["name"] == "memory_ask")
        self.assertTrue(spec["annotations"]["readOnlyHint"])
        for query, budget, status in [("Atlas", 3, "over_budget"), ("Hazelnut", 100, "no_match")]:
            text, data = server.call_tool("memory_ask", {"query": query, "budget_tokens": budget})
            self.assertTrue(text)
            self.assertEqual(data["status"], status)
            self.assertFalse(data["items"])
            self.assertNotIn(self.note, text)
            self.assertEqual(self.command("ask", query, "-s", SCOPE, "--budget", str(budget)).strip(), text)
        for args in ({"scope": []}, {"inherit": "false"}, {"client": "reader"}, {"profile_user_scope": SCOPE},
                     {"scope": ""}, {"limit": -1}, {"query": "a" * 4001}, {"budget_tokens": True}):
            with self.assertRaises(ValueError):
                server.call_tool("memory_ask", {"query": "Atlas", **args})

    def test_hermes_answer_and_prompt_agree_on_private_overrides(self):
        profile = TeresisMemoryProvider({"db_path": str(self.path), "share_user_scope": True,
                                         "capture_turns": False, "embed": "", "rerank": ""})
        self.addCleanup(profile.shutdown)
        profile.initialize("work", agent_context="subagent", agent_identity="work", hermes_home=str(self.path.parent))
        shared = self.store.remember("Atlas shared editor is Olive.", scope="user", key="editor", pinned=True).id
        local = self.store.remember("Atlas personal editor is Birch.", scope="hermes/work/user", key="editor").id
        result = json.loads(profile.handle_tool_call("memory_ask", {"query": "Atlas editor"}))
        self.assertEqual([item["id"] for item in result["items"]], [local])
        self.assertNotIn(shared, json.dumps(result))
        context = json.loads(profile.handle_tool_call("memory_context", {"query": "Atlas editor"}))["context"]
        self.assertIn("Birch", context)
        self.assertNotIn("Olive", context)
        own = json.loads(profile.handle_tool_call("memory_ask", {"query": "Atlas editor", "scope": "user"}))
        self.assertEqual([item["id"] for item in own["items"]], [shared])
        self.store.forget(local)
        fallback = json.loads(profile.handle_tool_call("memory_ask", {"query": "Atlas editor"}))
        self.assertEqual([item["id"] for item in fallback["items"]], [shared])
