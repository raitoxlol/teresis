"""Tests for UX upgrades: core blocks, memory:// URIs, 3-layer timeline, MCP graph,
context profile/task split + no-match, conflict resolution, feedback provenance, doctor proof, UI studio."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from teresis import doctor, relations, ui
from teresis.mcp import Server
from teresis.store import MemoryStore


class UxUpgradesTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db = Path(self.td.name) / "mem.db"
        self.store = MemoryStore(self.db, embedder=None)
        self.mcp = Server(self.store, default_scope="project/atlas")

    def tearDown(self):
        self.store.close()
        self.td.cleanup()

    def test_core_blocks_lifecycle_and_budget(self):
        _, res = self.mcp.call_tool("memory_blocks", {
            "action": "set", "name": "user", "scope": "user",
            "content": "Prefers Rust and concise replies.", "max_chars": 200,
        })
        self.assertEqual(res["block"]["name"], "user")
        self.assertEqual(res["block"]["uri"], "memory://user/block.user")
        self.assertGreater(res["block"]["tokens"], 0)

        _, app = self.mcp.call_tool("memory_blocks", {
            "action": "append", "name": "user", "scope": "user",
            "content": "Uses Neovim.",
        })
        self.assertIn("Rust", app["block"]["content"])
        self.assertIn("Neovim", app["block"]["content"])

        _, lst = self.mcp.call_tool("memory_blocks", {"action": "list", "scope": "user"})
        self.assertEqual(len(lst["blocks"]), 1)

        with self.assertRaises(ValueError):
            self.store.set_block("tiny", "x" * 100, scope="user", max_chars=64)

        _, d = self.mcp.call_tool("memory_blocks", {"action": "delete", "name": "user", "scope": "user"})
        self.assertEqual(d["deleted"], 2)  # both set + appended versions purged cleanly

    def test_uri_addressing_and_scope_guard(self):
        self.store.remember("Atlas runs on port 8080.", scope="project/atlas", key="atlas.port")
        self.store.remember("Secret client rate.", scope="project/other", key="rate")

        m = self.store.resolve_uri("memory://project/atlas/atlas.port")
        self.assertIsNotNone(m)
        self.assertIn("8080", m.content)

        restricted = Server(self.store, default_scope="project/atlas",
                            scope_guard=lambda sc: sc in ("global", "project", "project/atlas"))
        _, ok = restricted.call_tool("memory_get", {"ids": ["memory://project/atlas/atlas.port"]})
        self.assertEqual(len(ok["memories"]), 1)
        _, denied = restricted.call_tool("memory_get", {"ids": ["memory://project/other/rate"]})
        self.assertEqual(denied["memories"], [])
        self.assertEqual(denied["missing"], ["memory://project/other/rate"])

    def test_progressive_timeline_window(self):
        t = 1_700_000_000.0
        self.store.clock = lambda: t
        m1 = self.store.remember("Step 1 auth setup.", scope="project/atlas")
        t += 10
        m2 = self.store.remember("Step 2 billing setup.", scope="project/atlas")
        t += 10
        m3 = self.store.remember("Step 3 deploy setup.", scope="project/atlas")

        _, res = self.mcp.call_tool("memory_timeline", {"id": m2.id, "before": 2, "after": 2})
        ids = [m["id"] for m in res["memories"]]
        self.assertEqual(ids, [m1.id, m2.id, m3.id])
        self.assertEqual(res["anchor_id"], m2.id)

    def test_owns_relation_and_mcp_graph(self):
        rel = relations.extract("Priya owns the billing service.")
        self.assertIsNotNone(rel)
        self.assertEqual((rel.subject, rel.predicate, rel.object), ("Priya", "owns", "billing service"))

        self.store.remember("Priya owns the billing service.", scope="project/atlas")
        _, res = self.mcp.call_tool("memory_graph", {"scope": "project/atlas", "query": "billing"})
        self.assertTrue(res["relations"])
        self.assertEqual(res["relations"][0]["predicate"], "owns")

    def test_context_profile_task_split_and_no_match(self):
        self.store.remember("User works in Tokyo.", scope="user", key="user.tz", pinned=True, source="user:setup")
        self.store.remember("Atlas runs on port 8080.", scope="project/atlas", key="atlas.port", source="user:setup")

        matched = self.store.context(["project/atlas", "user"], query="Atlas port", budget_tokens=800)
        self.assertIn("Standing profile:", matched)
        self.assertIn("Relevant to task:", matched)
        self.assertIn("source=user:setup", matched)
        self.assertNotIn("no stored memory matched", matched.lower())

        nomatch = self.store.context("project/atlas", query="quantum hyperdrive warp core", budget_tokens=800)
        self.assertIn("no stored memory matched", nomatch.lower())

    def test_feedback_verification_and_conflict_resolve(self):
        c1 = self.store.remember("Release reviews need approval from backend lead.", scope="project/atlas")
        c2 = self.store.remember("Release reviews need approval from platform team.", scope="project/atlas")
        fb = self.store.feedback(c2.id, helpful=True, by="codex")
        self.assertEqual(fb["helpful_count"], 1)
        self.assertIsNotNone(fb["verified_at"])
        m2 = self.store.get(c2.id)
        self.assertEqual(m2.meta.get("verified_by"), "codex")

        res = self.store.resolve_conflict(c2.id, c1.id, action="keep")
        self.assertTrue(res["changed"])
        self.assertEqual(self.store.conflicts("project/atlas"), [])

    def test_doctor_live_proof_cleans_up(self):
        pr = doctor.live_proof(self.db)
        self.assertTrue(pr["ok"])
        self.assertTrue(pr["cleaned"])
        self.assertGreaterEqual(pr["recall_ms"], 0.0)
        self.assertEqual(self.store.stats()["active"], 0)

    def test_ui_studio_endpoints(self):
        self.store.set_block("user", "Prefers plain English.", scope="user")
        self.store.remember("Priya owns the billing service.", scope="project/atlas")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), ui.make_handler(self.store, None))
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            for path, key in (("/api/blocks", "blocks"), ("/api/timeline", "events"), ("/api/graph", "relations")):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    data = json.loads(r.read().decode())
                    self.assertIn(key, data)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
