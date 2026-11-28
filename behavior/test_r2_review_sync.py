"""Round 2 review regressions, finding 4: sync tombstones are applied without a time check and
non-atomically."""

from __future__ import annotations

import unittest

from teresis import sync as _sync
from teresis.store import MemoryStore

from .helpers import ScenarioCase


class _Clock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class R2ReviewSyncTombstones(ScenarioCase):

    def clocked_store(self, clock: _Clock, db: str | None = None) -> MemoryStore:
        s = MemoryStore(db or self.db, embedder=None, reranker=None, clock=clock)
        self.addCleanup(s.close)
        return s

    def fresh_get(self, mid: str):
        s = MemoryStore(self.db, embedder=None, reranker=None)
        try:
            return s.get(mid), s.is_tombstoned(mid)
        finally:
            s.close()

    def test_stale_peer_tombstone_does_not_delete_newer_local_edit(self):
        clk = _Clock(1000.0)
        s = self.clocked_store(clk)
        mid = s.remember("The primary NAS is at 10.0.0.20").id
        clk.t = 3000.0
        s.update(mid, pinned=True, tags=["infra"])  # a local edit, newer than the peer's delete
        self.assertEqual(s.get(mid).updated_at, 3000.0)
        _sync.merge(s, [{"tombstone": mid, "deleted_at": 2000.0}])
        row, _ = self.fresh_get(mid)
        self.assertIsNotNone(row, "a peer deletion older than the local edit deleted the memory")
        self.assertIsNone(row.deleted_at)
        self.assertTrue(row.pinned)

    def test_cli_sync_merge_stale_peer_delete_keeps_newer_local_edit(self):
        local = self.open_store()
        mid = local.remember("Backups are copied to the B2 bucket nightly").id
        rec = local.get(mid).to_dict()
        peer_db = str(self.tmp / "peer.db")
        peer = MemoryStore(peer_db, embedder=None, reranker=None)
        try:
            peer.import_([rec])
            self.assertEqual(peer.forget(mid, hard=True), 1)  # the peer deletes first...
        finally:
            peer.close()
        local.update(mid, pinned=True)                         # ...then the user edits it here
        local.close()
        self.cli_ok("sync", "merge", "--from", peer_db)
        row, _ = self.fresh_get(mid)
        self.assertIsNotNone(row, "sync merge applied a peer deletion older than the local edit")
        self.assertIsNone(row.deleted_at)

    def test_valid_tombstone_is_applied_atomically(self):
        clk = _Clock(1000.0)
        s = self.clocked_store(clk)
        mid = s.remember("The old build server was ci-01").id

        def boom(*a, **kw):
            raise RuntimeError("simulated interruption during the delete step")

        s.forget = boom  # only this process's store object
        try:
            _sync.merge(s, [{"tombstone": mid, "deleted_at": 5000.0}])
        except Exception:
            pass
        row, tomb = self.fresh_get(mid)
        self.assertEqual(row is None, tomb,
                         f"row present={row is not None} but tombstoned={tomb}: the merge left the "
                         "memory and its tombstone inconsistent")


if __name__ == "__main__":
    unittest.main()
