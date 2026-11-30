"""Round 2 review regressions: forget-by-query safety (finding 5) and what a revision covers
(finding 8: importance and provenance)."""

from __future__ import annotations

import unittest

from teresis.store import MemoryStore

from .helpers import ScenarioCase


class _Base(ScenarioCase):

    def fresh(self, mid: str):
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return s.get(mid)
        finally:
            s.close()

    def assert_alive(self, mid: str, msg: str) -> None:
        m = self.fresh(mid)
        self.assertIsNotNone(m, msg)
        self.assertIsNone(m.deleted_at, msg)


# --------------------------------------------------------------------------- finding 5
class R2ReviewForgetByQuery(_Base):

    def test_confirm_refuses_one_term_overlap(self):
        srv = self.server()
        mid = self.remember(srv, "The production database runs on Postgres 16")
        self.rpc_call(srv, "memory_forget", {"query": "staging database", "confirm": True})
        self.assert_alive(mid, "forget 'staging database' deleted the production database memory")

    def test_confirm_honors_preview_revision_when_memory_was_replaced(self):
        srv = self.server()
        self.remember(srv, "The production database runs on Postgres 16")
        q = "production database Postgres"
        _, prev = self.call(srv, "memory_forget", {"query": q})
        self.assertEqual(prev["forgotten"], 0)
        self.assertEqual(len(prev["candidates"]), 1, prev)
        cand = prev["candidates"][0]
        _, upd = self.call(srv, "memory_update", {"id": cand["id"],
                                                  "content": "The production database runs on Postgres 17"})
        new_id = upd["id"]
        self.assertNotEqual(new_id, cand["id"])
        self.rpc_call(srv, "memory_forget", {"query": q, "confirm": True,
                                             "expected_revision": cand["revision"]})
        self.assert_alive(new_id, "confirm deleted the replacement the user never previewed")

    def test_confirm_honors_preview_revision_when_memory_changed_in_place(self):
        srv = self.server()
        mid = self.remember(srv, "The production database runs on Postgres 16")
        q = "production database Postgres"
        _, prev = self.call(srv, "memory_forget", {"query": q})
        cand = prev["candidates"][0]
        self.assertEqual(cand["id"], mid)
        self.call(srv, "memory_update", {"id": mid, "pinned": True})  # someone pins it meanwhile
        self.assertNotEqual(self.fresh(mid).revision, cand["revision"])
        self.rpc_call(srv, "memory_forget", {"query": q, "confirm": True,
                                             "expected_revision": cand["revision"]})
        self.assert_alive(mid, "confirm ignored the revision the preview returned")


# --------------------------------------------------------------------------- finding 8
class R2ReviewRevisionCoverage(_Base):

    def test_second_importance_update_with_same_revision_is_refused(self):
        srv = self.server()
        mid = self.remember(srv, "Backups run nightly at 02:00")
        _, hist = self.call(srv, "memory_history", {"id": mid})
        rev = hist["versions"][-1]["revision"]
        first = self.rpc_call(srv, "memory_update", {"id": mid, "importance": 0.9, "expected_revision": rev})
        self.assertFalse(first["error"], first)
        second = self.rpc_call(srv, "memory_update", {"id": mid, "importance": 0.1, "expected_revision": rev})
        self.assertTrue(second["error"],
                        "a stale expected_revision was accepted because importance is not in the revision")
        self.assertAlmostEqual(self.fresh(mid).importance, 0.9)

    def test_same_text_update_by_admin_keeps_original_attribution(self):
        srv = self.server()
        text = "The team standup is at 09:30 Berlin time"
        mid = self.remember(srv, text, agent="alice")
        before = self.fresh(mid)
        self.assertEqual(before.agent, "alice")
        origin = before.meta.get("origin")
        _, upd = self.call(srv, "memory_update", {"id": mid, "content": text, "agent": "admin"})
        head = self.fresh(upd["id"])
        self.assertEqual(head.content, text)
        self.assertEqual(head.agent, "alice", "a no-op text update rewrote who wrote the memory")
        self.assertEqual(head.meta.get("origin"), origin, "a no-op text update rewrote the memory's origin")
        _, why = self.call(srv, "memory_why", {"id": upd["id"]})
        self.assertTrue(why["receipts"], why)
        self.assertNotEqual(why["receipts"][0].get("agent"), "admin",
                            f"the receipt now credits admin: {why['receipts'][0]}")


if __name__ == "__main__":
    unittest.main()
