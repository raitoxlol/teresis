"""Derived data must not outlive the version it describes."""

import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore


class DerivedRecords(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "memory.db"
        self.now = 1_800_000_000
        self.s = MemoryStore(self.db, embedder=None, reranker=None, clock=lambda: self.now)
        self.addCleanup(self.s.close)

    def test_deletion_at_zero_is_visible_in_history_but_never_as_a_live_record(self):
        from teresis import receipt, review, vault
        from teresis.mcp import Server

        s = self.s
        self.now = 0
        mid = s.remember("Old routing advice", kind="candidate").id
        other = s.remember("Current routing advice").id
        version = s.get(mid).revision
        s.forget(mid)
        self.assertNotEqual(s.get(mid).revision, version)
        self.assertIsNone(s.resolve_uri(mid))
        self.assertEqual(s.timeline(mid), [])
        self.assertTrue(vault._forgotten(s, mid))
        self.assertIsNone(vault._head(s, mid))
        self.assertEqual(receipt.receipt(s, mid)["status"], "forgotten")
        self.assertEqual(s.get(mid).to_dict(compact=True)["deleted_at"], 0)
        self.assertEqual(Server(s).call_tool("memory_get", {"ids": [mid]})[1]["missing"], [mid])
        with self.assertRaises(KeyError):
            review.promote(s, mid)
        with self.assertRaises(KeyError):
            s.update(mid, pinned=True)
        with self.assertRaises(KeyError):
            s.resolve_conflict(other, mid, action="dismiss")
