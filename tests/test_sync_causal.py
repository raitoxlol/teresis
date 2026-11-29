"""Causal ordering for sync tombstones: edits a delete never saw must survive it."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from teresis import sync as _sync
from teresis.store import MemoryStore

T0 = 1_750_000_000.0


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class CausalSyncTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def store(self, name: str, now: float) -> tuple[MemoryStore, _Clock]:
        clock = _Clock(now)
        s = MemoryStore(str(Path(self._tmp.name) / name), embedder=None, reranker=None, clock=clock)
        self.addCleanup(s.close)
        return s, clock

    @staticmethod
    def ship(src: MemoryStore, dst: MemoryStore):
        return _sync.merge(dst, list(src.export()) + _sync.tombstone_records(src))

    def test_tombstone_records_carry_version_not_text(self):
        peer, _ = self.store("p.db", T0)
        mid = peer.remember("The depot code is 4417").id
        peer.forget(mid, hard=True)
        (rec,) = _sync.tombstone_records(peer)
        self.assertEqual(rec["row_updated_at"], T0)
        self.assertNotIn("4417", repr(rec))

    def test_peer_edit_then_delete_removes_stale_local_copy(self):
        local, lc = self.store("l.db", T0)
        peer, pc = self.store("p.db", T0)
        mid = peer.remember("The garage door code is rotated monthly").id
        self.ship(peer, local)
        pc.now = T0 + 50
        peer.update(mid, pinned=True)
        pc.now = T0 + 60
        peer.forget(mid, hard=True)
        lc.now = T0 + 70
        self.ship(peer, local)
        self.assertIsNone(local.get(mid))
        self.assertTrue(local.is_tombstoned(mid))

    def test_fast_peer_delete_keeps_concurrent_local_edit(self):
        local, lc = self.store("l.db", T0)
        peer, pc = self.store("p.db", T0 + 3600)
        mid = peer.remember("The boiler service is booked for March").id
        self.ship(peer, local)
        pc.now = T0 + 3630
        peer.forget(mid, hard=True)
        lc.now = T0 + 60
        local.update(mid, importance=0.9)
        self.assertGreater(local.get(mid).updated_at, T0 + 3600)
        lc.now = T0 + 90
        self.ship(peer, local)
        self.assertIsNotNone(local.get(mid))
        self.assertFalse(local.is_tombstoned(mid))

    def test_fast_peer_delete_removes_unedited_local_copy(self):
        local, lc = self.store("l.db", T0)
        peer, pc = self.store("p.db", T0 + 3600)
        mid = peer.remember("The boiler service is booked for March").id
        self.ship(peer, local)
        peer.forget(mid, hard=True)
        self.ship(peer, local)
        self.assertIsNone(local.get(mid))

    def test_update_never_moves_updated_at_backwards(self):
        s, c = self.store("s.db", T0 + 100)
        mid = s.remember("The kiln is fired on Fridays").id
        c.now = T0
        s.update(mid, pinned=True)
        self.assertGreaterEqual(s.get(mid).updated_at, T0 + 100)

    def test_fresh_replica_keeps_record_newer_than_tombstone(self):
        s, _ = self.store("f.db", T0 + 500)
        mid = "c0ffee00c0ffee01"
        _sync.merge(s, [{"tombstone": mid, "deleted_at": T0, "scope": "global"},
                        {"id": mid, "scope": "global", "kind": "fact", "content": "Parcels leave at 4pm",
                         "created_at": T0 - 10, "updated_at": T0 + 100}])
        self.assertIsNotNone(s.get(mid))
        self.assertFalse(s.is_tombstoned(mid))

    def test_fresh_replica_drops_record_older_than_tombstone(self):
        s, _ = self.store("f.db", T0 + 500)
        mid = "c0ffee00c0ffee02"
        _sync.merge(s, [{"tombstone": mid, "deleted_at": T0, "scope": "global"},
                        {"id": mid, "scope": "global", "kind": "fact", "content": "Parcels leave at 4pm",
                         "created_at": T0 - 10, "updated_at": T0 - 5}])
        self.assertIsNone(s.get(mid))
        self.assertTrue(s.is_tombstoned(mid))

    def test_head_tombstone_spares_newer_and_foreign_scope_predecessors(self):
        s, _ = self.store("h.db", T0 + 500)
        head, newer, other = "bbbb0000bbbb0002", "aaaa0000aaaa0001", "aaaa0000aaaa0003"

        def rec(i, scope, updated, **kw):
            return {"id": i, "scope": scope, "kind": "fact", "content": f"fact {i}",
                    "created_at": updated - 50, "updated_at": updated, **kw}
        _sync.merge(s, [rec(newer, "global", T0 + 200, superseded_by=head),
                        rec(other, "project/x", T0 - 200, superseded_by=head),
                        rec(head, "global", T0 - 100)])
        _sync.merge(s, [{"tombstone": head, "deleted_at": T0, "scope": "global"}])
        self.assertIsNone(s.get(head))
        self.assertIsNotNone(s.get(newer))
        self.assertIsNotNone(s.get(other))

    def test_head_tombstone_still_purges_older_predecessor(self):
        s, _ = self.store("h.db", T0 + 500)
        head, old = "bbbb0000bbbb0002", "aaaa0000aaaa0001"
        _sync.merge(s, [{"id": old, "scope": "global", "kind": "fact", "content": "old", "created_at": T0 - 300,
                         "updated_at": T0 - 200, "superseded_by": head},
                        {"id": head, "scope": "global", "kind": "fact", "content": "new", "created_at": T0 - 100,
                         "updated_at": T0 - 100}])
        _sync.merge(s, [{"tombstone": head, "deleted_at": T0, "scope": "global"}])
        self.assertIsNone(s.get(old))
        self.assertIsNone(s.get(head))


if __name__ == "__main__":
    unittest.main()
