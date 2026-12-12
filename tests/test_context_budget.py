"""The context budget applies to the complete prompt, including citations and pins."""

import unittest

from teresis import MemoryStore
from teresis.text import estimate_tokens


class ContextBudgetTests(unittest.TestCase):
    def setUp(self):
        self.store = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.store.close)

    def test_whole_pins_fit_or_are_skipped_even_in_a_tiny_budget(self):
        s = self.store
        big = s.set_block("notes", "Release notes. " * 60, scope="user")
        pin = s.remember("Use concise Japanese.", scope="user", pinned=True, importance=0.9)
        block = s.context("user", budget_tokens=80)
        self.assertLessEqual(estimate_tokens(block), 80)
        self.assertIn("Standing profile:", block)
        self.assertIn("Use concise Japanese.", block)
        self.assertIn(pin.id, block)
        self.assertNotIn("Release notes.", block)
        self.assertTrue(block.endswith("</memory>"))
        self.assertEqual(s.get(big["id"]).access_count, 0)
        self.assertEqual(s.get(pin.id).access_count, 1)
        self.assertEqual(s.context("user", budget_tokens=1), "")
        self.assertEqual(s.context("user", budget_tokens=0), "")
        self.assertEqual(s.get(pin.id).access_count, 1)

    def test_only_records_actually_delivered_get_access_credit_once(self):
        s = self.store
        pin = s.remember("Atlas billing belongs to Marie.", pinned=True)
        task = s.remember("Atlas billing runs on PostgreSQL.", key="billing.engine")
        extra = s.remember("Background reference. " * 40)
        s.remember("Internal Atlas billing transcript.", kind="episode", pinned=True)
        s.remember("Candidate Atlas billing location.", kind="candidate", pinned=True)
        query = "Atlas billing"
        block = s.context(query=query, budget_tokens=120)
        self.assertIn(pin.id, block)
        self.assertIn(task.id, block)
        self.assertNotIn(extra.id, block)
        self.assertNotIn("transcript", block)
        self.assertNotIn("Candidate", block)
        self.assertEqual({r["id"]: r["access_count"] for r in s.export() if r["access_count"]},
                         {pin.id: 1, task.id: 1})
        s.context(query=query, budget_tokens=2000, touch=False)
        self.assertEqual(sum(r["access_count"] for r in s.export()), 2)

    def test_imported_correction_lists_skip_only_when_a_correction_is_visible(self):
        s = self.store
        fix = s.remember("Atlas moved to Bergen.", key="office", pinned=True)
        old = s.remember("Atlas started in Oslo.", key="past",
                         meta={"corrected_by": ["outside", fix.id, {}]})
        self.assertIn(fix.id, s.context(query="Atlas"))
        self.assertNotIn(old.id, s.context())
        s.forget(fix.id)
        self.assertIn(old.id, s.context(query="Atlas"))

    def test_expanded_reply_requires_its_question_even_if_the_question_is_too_long(self):
        s = self.store
        episode = {"kind": "episode", "meta": {"session_id": "one"}}
        question = s.remember("Which database backs the Atlas migration " + "in this release " * 35 + "?", **episode)
        answer = s.remember("PostgreSQL", **episode)
        refs = []
        args = {"query": "Atlas migration", "exclude_kinds": ("candidate",), "references": refs}
        for background in (False, True):
            self.assertEqual(s.context(**args, budget_tokens=80, include_background=background), "")
            self.assertEqual(refs, [])
            self.assertEqual(s.get(answer.id).access_count, 0)
        prompt = s.context(**args, budget_tokens=300, include_background=False)
        self.assertIn("PostgreSQL", prompt)
        self.assertEqual([r["id"] for r in refs], [question.id, answer.id])

    def test_exact_fit_counts_the_wrapper_note_and_line_breaks(self):
        s = self.store
        s.remember("Use UTC for reports.", pinned=True, source="user:setup")
        query = "quasar submarine flippers"
        full = s.context(query=query, touch=False)
        self.assertIn("no stored memory matched", full)
        limit = estimate_tokens(full)
        self.assertEqual(s.context(query=query, budget_tokens=limit), full)
        self.assertEqual(s.context(query=query, budget_tokens=limit - 1), "")

    def test_focused_context_carries_only_pins_and_relevant_references(self):
        s = self.store
        pin = s.remember("Time zone is Tokyo.", pinned=True)
        hit = s.remember("Atlas database runs PostgreSQL.", scope="project/atlas")
        s.remember("Tomorrow is a holiday.", scope="project/atlas")
        s.remember("Atlas database private notes.", scope="project/other", pinned=True)
        refs = []
        block = s.context("project/atlas", query="Atlas database", include_background=False,
                          references=refs, touch=False)
        self.assertIn("Time zone is Tokyo.", block)
        self.assertIn("Atlas database runs PostgreSQL.", block)
        self.assertNotIn("holiday", block)
        self.assertNotIn("private", block)
        self.assertEqual(refs, [
            {"section": "standing", "id": pin.id, "revision": s.get(pin.id).revision, "scope": "global"},
            {"section": "relevant", "id": hit.id, "revision": s.get(hit.id).revision, "scope": "project/atlas"},
        ])
        self.assertEqual(s.context("project/atlas", include_background=False, inherit=False), "")
        self.assertIn("holiday", s.context("project/atlas"))


class ContextSurfaceTests(unittest.TestCase):
    def test_mcp_references_follow_read_grants_and_exact_scope(self):
        from teresis import clients
        from teresis.mcp import Server

        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            s.remember("Always work in UTC.", pinned=True)
            local = s.remember("Use ISO dates.", scope="project/atlas", pinned=True)
            s.remember("No public access.", scope="project/other", pinned=True)
            s.remember("Use compact reports.", scope="project/atlas")
            clients.grant(s, "tester", "project/atlas")
            srv = Server(s, "project/atlas", client="tester")
            args = {"include_background": False, "include_references": True, "budget_tokens": 101}
            block, data = srv.call_tool("memory_context", args)
            self.assertIn("Use ISO dates.", block)
            self.assertNotIn("compact", block)
            self.assertNotIn("UTC", block)
            self.assertEqual(data["context"], block)
            self.assertEqual(data["tokens"], estimate_tokens(block))
            self.assertEqual(data["budget_tokens"], 101)
            self.assertEqual(data["references"], [{"id": local.id, "scope": "project/atlas",
                                                   "section": "standing", "revision": s.get(local.id).revision}])
            clients.grant(s, "tester", "global")
            self.assertIn("UTC", srv.call_tool("memory_context", {**args, "budget_tokens": 300})[0])
            self.assertNotIn("UTC", srv.call_tool("memory_context", {**args, "inherit": False})[0])
            _, empty = srv.call_tool("memory_context", {**args, "budget_tokens": 1})
            self.assertEqual((empty["context"], empty["tokens"], empty["references"]), ("", 0, []))
            self.assertNotIn("references", srv.call_tool("memory_context", {})[1])

    def test_cli_reports_only_included_records_and_preview_cost(self):
        import contextlib
        import io
        import json
        import tempfile
        from pathlib import Path

        from teresis.cli import main

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "memory.db"
            with MemoryStore(db, embedder=None, reranker=None) as s:
                s.remember("Use UTC for reports.", pinned=True)
                hit = s.remember("Atlas builds run at noon.", scope="project/atlas")
                s.remember("Team break on Wednesday.", scope="project/atlas")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                result = main(["context", "--db", str(db), "--json", "--no-inherit", "--no-background",
                               "-s", "project/atlas", "-q", "Atlas builds", "--budget", "100"])
            self.assertEqual(result, 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["tokens"], estimate_tokens(data["context"]))
            self.assertEqual(data["budget_tokens"], 100)
            self.assertEqual([r["id"] for r in data["references"]], [hit.id])
            self.assertIn("noon", data["context"])
            self.assertNotIn("UTC", data["context"])
            self.assertNotIn("Wednesday", data["context"])
