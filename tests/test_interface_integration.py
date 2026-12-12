"""Scope, lesson and budget rules must hold together on both public interfaces."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from teresis import MemoryStore, cli, clients
from teresis.mcp import MAX_MEMORY_CHARS, MAX_TOOL_OUTPUT_CHARS, Server
from teresis.text import estimate_tokens


class InterfaceIntegrationTests(unittest.TestCase):
    scope = "project/atlas"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "memory.db"
        self.now = 100
        self.s = MemoryStore(self.db, clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        clients.grant(self.s, "reader", self.scope)
        self.server = Server(self.s, self.scope, client="reader")

    def read_cli(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            result = cli.main(["--db", str(self.db), "--client", "reader", *args])
        self.assertEqual(result, code, err.getvalue())
        return out.getvalue()

    def test_grants_and_date_window_apply_before_pricing_a_lesson(self):
        private = self.s.remember("Atlas private checklist", scope="project").id
        step = "Confirm the launch window " + "with dispatch " * 20
        mid = self.s.remember("Atlas checklist", scope=self.scope, kind="lesson", meta={
            "lesson": {"steps": [step]}, "conflicts_with": [private], "corrected_by": private,
            "vault_path": "private/atlas.md",
        }).id
        self.now = 101
        self.s.remember("Atlas next release", scope=self.scope)
        flags = ("recall", "Atlas", "--since", "100", "--until", "101")
        cli_index = json.loads(self.read_cli(*flags, "--json", "--index", "--budget", "80"))
        args = {"query": "Atlas", "since": 100, "until": 101}
        _, preview = self.server.call_tool("memory_recall", {**args, "detail": "index", "budget_tokens": 40})
        for result in (cli_index, preview):
            self.assertEqual(result["cost"]["more"], 0)
            row, = result["index"]
            self.assertEqual((row["id"], row["summary"]), (mid, "Atlas checklist"))
        text, fetched = self.server.call_tool("memory_get", {"ids": [mid]})
        self.assertEqual(preview["index"][0]["tokens"], estimate_tokens(text.rsplit("\n", 1)[0]))
        self.assertIn("Step 1: Confirm", text)
        _, small = self.server.call_tool("memory_recall", {**args, "budget_tokens": 40})
        self.assertEqual(small["memories"], [])
        self.assertEqual(small["cost"]["more_tokens"], fetched["cost"]["shown_tokens"])
        self.assertNotIn(mid, self.read_cli(*flags, "--budget", "40"))
        _, full = self.server.call_tool("memory_recall", args)
        for data in (fetched, full, json.loads(self.read_cli(*flags, "--json", "--budget", "300"))):
            self.assertIn(mid, str(data))
            self.assertNotIn(private, str(data))
            self.assertNotIn("private/atlas.md", str(data))
        self.assertEqual(json.loads(self.read_cli("get", private, "--json", code=1)), [])
        self.assertEqual(self.s.get(mid).access_count, 0)

    def test_hiding_a_private_successor_keeps_the_original_lesson_retired(self):
        old = self.s.remember("Original plan", scope=self.scope, kind="lesson",
                              meta={"lesson": {"steps": ["Withdrawn procedure"]}}).id
        self.now = 120
        private = self.s.remember("Replacement plan", scope="project/private", replaces=old, _any_scope=True).id
        revision = self.s.get(old).revision
        args = {"query": "", "as_of": 110, "since": 100, "until": 120}
        for name, params, field in (
            ("memory_recall", args, "memories"),
            ("memory_recall", {**args, "detail": "index"}, "index"),
            ("memory_get", {"ids": [old]}, "memories"),
            ("memory_history", {"id": old}, "versions"),
        ):
            with self.subTest(name=name, field=field):
                text, data = self.server.call_tool(name, params)
                self.assertEqual(data[field][0]["revision"], revision)
                self.assertNotIn(private, text + str(data))
                self.assertNotIn("Withdrawn procedure", text + str(data))
        for flags in ((), ("--json",), ("--index", "--json")):
            text = self.read_cli("recall", "--as-of", "110", "--budget", "180", *flags)
            self.assertIn(old, text)
            self.assertNotIn(private, text)
            self.assertNotIn("Withdrawn procedure", text)
            if "--index" in flags:
                self.assertEqual(json.loads(text)["index"][0]["revision"], revision)

    def test_exact_context_references_leave_named_client_access_counts_unchanged(self):
        clients.grant(self.s, "reader", "global")
        self.s.remember("Global convention", pinned=True)
        self.s.remember("Hidden parent", scope="project", pinned=True)
        local = self.s.remember("Local convention", scope=self.scope, pinned=True).id
        self.s.remember("Unrelated background", scope=self.scope)
        cli_data = json.loads(self.read_cli("context", "--scope", self.scope, "--json", "--no-inherit",
                                            "--no-background", "--budget", "100"))
        _, mcp_data = self.server.call_tool("memory_context", {
            "include_references": True, "include_background": False, "inherit": False, "budget_tokens": 100,
        })
        self.assertEqual(cli_data, mcp_data)
        self.assertEqual([r["id"] for r in cli_data["references"]], [local])
        self.assertEqual(self.s.get(local).access_count, 0)

    def test_fetch_omits_profile_bookkeeping_but_keeps_the_stored_revision(self):
        meta = {"embedding_owner": "worker-token", "local_review_successor": "private-id",
                "local_review": {"importance": 0.1}, "profile": "work", "promoted_by": "review"}
        mid = self.s.remember("Use the release checklist", scope=self.scope, meta=meta).id
        original = self.s.get(mid)
        _, result = self.server.call_tool("memory_get", {"ids": [mid]})
        memory, = result["memories"]
        cli_row, = json.loads(self.read_cli("get", mid, "--json"))
        saved = next(self.s.export())
        self.assertEqual(memory["revision"], original.revision)
        self.assertEqual(memory["meta"]["profile"], "work")
        for key in ("embedding_owner", "local_review_successor", "local_review"):
            self.assertNotIn(key, memory["meta"])
            self.assertNotIn(key, cli_row["meta"])
            self.assertEqual(saved["meta"][key], meta[key])

    def test_unicode_fetch_prices_the_entire_page_with_missing_references(self):
        mid = self.s.remember("記" * 2750, scope=self.scope).id
        missing = "x" * 5200
        _, data = self.server.call_tool("memory_get", {"ids": [mid, missing]})
        self.assertEqual(data["missing"], [missing])
        self.assertEqual([r["id"] for r in data["memories"]], [mid])
        self.assertLess(len(json.dumps(data, ensure_ascii=False)), MAX_TOOL_OUTPUT_CHARS)

    def test_full_size_unicode_statement_is_fetchable_at_the_advertised_cost(self):
        content = "確" * MAX_MEMORY_CHARS
        mid = self.s.remember(content, scope=self.scope).id
        _, preview = self.server.call_tool("memory_recall", {"query": "", "detail": "index"})
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "memory_get", "arguments": {"ids": [mid]}}}
        output = io.StringIO()
        self.server.serve(io.StringIO(json.dumps(request) + "\n"), output)
        reply = json.loads(output.getvalue())["result"]
        self.assertFalse(reply["isError"])
        self.assertLess(len(output.getvalue()), MAX_TOOL_OUTPUT_CHARS)
        self.assertEqual(reply["structuredContent"]["memories"][0]["content"], content)
        body = reply["content"][0]["text"].rsplit("\n", 1)[0]
        self.assertIn(content, body)
        self.assertEqual(preview["index"][0]["tokens"], estimate_tokens(body))
