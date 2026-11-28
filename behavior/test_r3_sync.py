"""Round 3 review regressions: sync merge must not drop newer data (finding 4)."""

from __future__ import annotations

import unittest

from teresis import sync as _sync
from teresis.store import MemoryStore

from .helpers import ScenarioCase

T0 = 1_750_000_000.0


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class R3SyncKeepsNewer(ScenarioCase):

    def store_at(self, name: str, clock) -> MemoryStore:
        s = MemoryStore(str(self.tmp / name), embedder=None, reranker=None, clock=clock)
        self.addCleanup(s.close)
        return s

    @staticmethod
    def rec(mid: str, content: str, updated: float, **kw) -> dict:
        return {"id": mid, "scope": "global", "kind": "fact", "content": content,
                "created_at": kw.pop("created", updated), "updated_at": updated, **kw}

    def test_fresh_replica_keeps_record_newer_than_its_tombstone(self):
        s = self.store_at("fresh.db", _Clock(T0 + 500))
        mid = "c0ffee00c0ffee01"
        _sync.merge(s, [{"tombstone": mid, "deleted_at": T0, "scope": "global"},
                        self.rec(mid, "The courier picks up parcels at 4pm", T0 + 100, created=T0 - 100)])
        m = s.get(mid)
        self.assertIsNotNone(m, "a record written after its tombstone was dropped on a fresh replica")
        self.assertEqual(m.content, "The courier picks up parcels at 4pm")
        self.assertIsNone(m.deleted_at)

    def test_tombstone_for_head_does_not_purge_newer_predecessor(self):
        s = self.store_at("local.db", _Clock(T0 + 500))
        old, head = "aaaa0000aaaa0001", "bbbb0000bbbb0002"
        _sync.merge(s, [self.rec(old, "The lab freezer is set to minus 80", T0 + 200, created=T0 - 300,
                                 superseded_by=head, superseded_at=T0 - 100),
                        self.rec(head, "The lab freezer is set to minus 70", T0 - 100, created=T0 - 100)])
        self.assertIsNotNone(s.get(old))
        _sync.merge(s, [{"tombstone": head, "deleted_at": T0, "scope": "global"}])
        kept = s.get(old)
        self.assertIsNotNone(kept, "deleting a head purged a predecessor written after the delete")
        self.assertEqual(kept.content, "The lab freezer is set to minus 80")

    def test_fast_peer_clock_tombstone_does_not_erase_later_local_edit(self):
        local_clock, peer_clock = _Clock(T0), _Clock(T0 + 3600)  # the peer runs one hour fast
        local, peer = self.store_at("local.db", local_clock), self.store_at("peer.db", peer_clock)
        mid = peer.remember("The boiler service is booked for March").id
        _sync.merge(local, list(peer.export()) + _sync.tombstone_records(peer))
        self.assertIsNotNone(local.get(mid))
        # Real time T0+30: the peer forgets the memory (its clock says T0+3630).
        peer_clock.now = T0 + 3630
        self.assertEqual(peer.forget(mid, hard=True), 1)
        # Real time T0+60: the user pins and re-weights it locally, after the peer's delete.
        local_clock.now = T0 + 60
        local.update(mid, pinned=True, importance=0.9)
        edited = local.get(mid)
        self.assertTrue(edited.pinned)
        local_clock.now = T0 + 90
        _sync.merge(local, list(peer.export()) + _sync.tombstone_records(peer))
        m = local.get(mid)
        self.assertIsNotNone(m, "a tombstone from a peer with a fast clock erased a later local edit")
        self.assertTrue(m.pinned)
        self.assertEqual(m.content, "The boiler service is booked for March")


if __name__ == "__main__":
    unittest.main()
