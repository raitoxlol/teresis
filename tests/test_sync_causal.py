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
        mid = peer.remember("The depot code is zulu-4417").id
        peer.forget(mid, hard=True)
        (rec,) = _sync.tombstone_records(peer)
        self.assertEqual(rec["row_updated_at"], T0)
        for text in ("depot", "zulu"):  # not hex, so a random id or checksum cannot contain them
            self.assertNotIn(text, repr(rec))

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

    def test_head_only_tombstone_spares_unobserved_predecessor(self):
        s, _ = self.store("h.db", T0 + 500)
        head, old = "bbbb0000bbbb0002", "aaaa0000aaaa0001"
        _sync.merge(s, [{"id": old, "scope": "global", "kind": "fact", "content": "old", "created_at": T0 - 300,
                         "updated_at": T0 - 200, "superseded_by": head},
                        {"id": head, "scope": "global", "kind": "fact", "content": "new", "created_at": T0 - 100,
                         "updated_at": T0 - 100}])
        _sync.merge(s, [{"tombstone": head, "deleted_at": T0, "scope": "global"}])
        self.assertIsNone(s.get(head))
        self.assertIsNotNone(s.get(old))

    def test_real_peer_hard_forget_removes_observed_predecessors(self):
        local, _ = self.store("l.db", T0)
        peer, pc = self.store("p.db", T0)
        old = peer.remember("The depot code is 1111", key="depot").id
        pc.now = T0 + 10
        head = peer.remember("The depot code is 2222", key="depot").id
        self.ship(peer, local)
        pc.now = T0 + 20
        peer.forget(head, hard=True)
        self.ship(peer, local)
        self.assertIsNone(local.get(head))
        self.assertIsNone(local.get(old))
        self.assertTrue(local.is_tombstoned(old))

    def test_tombstone_before_edit_matches_same_batch_and_edit_first(self):
        mid = "c0ffee00c0ffee10"
        tomb = {"tombstone": mid, "deleted_at": T0, "row_updated_at": T0, "scope": "global"}
        edit = {"id": mid, "scope": "global", "kind": "fact", "content": "Parcels leave at 4pm",
                "created_at": T0 - 10, "updated_at": T0 + 100}
        stale = dict(edit, updated_at=T0 - 5)
        results = []
        for name, batches in (("a", [[tomb], [edit]]), ("b", [[tomb, edit]]), ("c", [[edit], [tomb]])):
            s, _ = self.store(f"{name}.db", T0 + 500)
            for b in batches:
                _sync.merge(s, b)
            results.append((s.get(mid) is not None, s.is_tombstoned(mid)))
        self.assertEqual(set(results), {(True, False)})
        s, _ = self.store("stale.db", T0 + 500)
        _sync.merge(s, [tomb])
        _sync.merge(s, [stale])
        self.assertIsNone(s.get(mid))
        self.assertTrue(s.is_tombstoned(mid))

    def test_relay_keeps_higher_peer_cutoff(self):
        relay, rc = self.store("r.db", T0)
        peer, pc = self.store("p.db", T0)
        mid = peer.remember("The depot code is 4417").id
        self.ship(peer, relay)
        pc.now = T0 + 50
        peer.update(mid, pinned=True)
        pc.now = T0 + 60
        peer.forget(mid, hard=True)
        (pt,) = _sync.tombstone_records(peer)
        _sync.merge(relay, [pt])
        (rt,) = [t for t in relay.tombstones() if t["id"] == mid]
        self.assertGreaterEqual(rt["row_updated_at"], pt["row_updated_at"])
        self.assertGreater(rt["row_updated_at"], T0)
        _sync.merge(relay, [dict(pt, deleted_at=T0 + 90, row_updated_at=T0 + 80)])
        (rt,) = [t for t in relay.tombstones() if t["id"] == mid]
        self.assertEqual((rt["deleted_at"], rt["row_updated_at"]), (T0 + 90, T0 + 80))

    def test_unscoped_duplicate_tombstone_keeps_scope(self):
        s, _ = self.store("s.db", T0)
        mid = "c0ffee00c0ffee11"
        _sync.merge(s, [{"tombstone": mid, "deleted_at": T0, "scope": "global"},
                        {"tombstone": mid, "deleted_at": T0 + 1}])
        (t,) = s.tombstones()
        self.assertEqual(t["scope"], "global")

    def test_soft_delete_syncs_to_replica_that_already_has_row(self):
        a, _ = self.store("a.db", T0)
        b, bc = self.store("b.db", T0)
        mid = a.remember("The ferry leaves at nine").id
        self.ship(a, b)
        bc.now = T0 + 30
        b.forget(mid)
        self.ship(b, a)
        self.assertIsNotNone(a.get(mid).deleted_at)

    def test_unkeyed_edit_supersession_syncs_to_replica(self):
        a, _ = self.store("a.db", T0)
        b, bc = self.store("b.db", T0)
        old = a.remember("The ferry leaves at nine").id
        self.ship(a, b)
        bc.now = T0 + 30
        new = b.update(old, content="The ferry leaves at ten").id
        self.ship(b, a)
        self.assertIsNotNone(a.get(new))
        self.assertEqual(a.get(old).superseded_by, new)

    def test_legacy_equal_updated_at_lifecycle_merges(self):
        s, _ = self.store("s.db", T0 + 500)
        mid = "c0ffee00c0ffee12"
        base = {"id": mid, "scope": "global", "kind": "fact", "content": "Parcels leave at 4pm",
                "created_at": T0, "updated_at": T0 + 10}
        _sync.merge(s, [base])
        _sync.merge(s, [dict(base, deleted_at=T0 + 10)])
        self.assertIsNotNone(s.get(mid).deleted_at)

    def test_same_ms_keyed_update_current_first_no_cycle(self):
        s, _ = self.store("s.db", T0 + 500)
        old = {"id": "aaaa000000000001", "scope": "global", "kind": "fact", "key": "k",
               "content": "Gate code is 1", "created_at": T0, "updated_at": T0 + 0.001,
               "superseded_by": "aaaa000000000002", "superseded_at": T0 + 0.001}
        cur = {"id": "aaaa000000000002", "scope": "global", "kind": "fact", "key": "k",
               "content": "Gate code is 2", "created_at": T0, "updated_at": T0 + 0.001}
        _sync.merge(s, [cur])
        _sync.merge(s, [old])
        self.assertIsNone(s.get(cur["id"]).superseded_by)
        self.assertIsNone(s.get(cur["id"]).deleted_at)

    def test_legacy_tombstone_cutoff_blocks_mid_version(self):
        s, _ = self.store("s.db", T0 + 500)
        mid = "c0ffee00c0ffee21"
        base = {"id": mid, "scope": "global", "kind": "fact", "content": "Dock code is 77",
                "created_at": T0, "updated_at": T0 + 10}
        _sync.merge(s, [base])
        _sync.merge(s, [{"tombstone": mid, "deleted_at": T0 + 20}])
        self.assertIsNone(s.get(mid))
        _sync.merge(s, [dict(base, content="Dock code is 78", updated_at=T0 + 15)])
        self.assertIsNone(s.get(mid))

    def test_accepted_legacy_soft_delete_not_reversed_by_older_edit(self):
        s, _ = self.store("s.db", T0 + 500)
        mid = "c0ffee00c0ffee22"
        base = {"id": mid, "scope": "global", "kind": "fact", "content": "Parcels leave at 4pm",
                "created_at": T0, "updated_at": T0 + 15}
        _sync.merge(s, [base])
        _sync.merge(s, [dict(base, updated_at=T0 + 15, deleted_at=T0 + 20)])
        self.assertIsNotNone(s.get(mid).deleted_at)
        _sync.merge(s, [dict(base, content="Parcels leave at 5pm", updated_at=T0 + 17)])
        self.assertIsNotNone(s.get(mid).deleted_at)

    def test_export_bundle_uses_exclusive_temp_and_refuses_symlink(self):
        import os
        s, _ = self.store("e.db", T0)
        s.remember("The ferry leaves at nine")
        d = Path(self._tmp.name)
        victim = d / "victim.txt"
        victim.write_text("keep")
        (d / "out.json.tmp").symlink_to(victim)
        _sync.export_bundle(s, d / "out.json", "pw")
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(oct((d / "out.json").stat().st_mode & 0o777), "0o600")
        self.assertEqual([p.name for p in d.iterdir() if p.name.endswith(".tmp") and p.name != "out.json.tmp"], [])
        (d / "link.json").symlink_to(victim)
        with self.assertRaises(ValueError):
            _sync.export_bundle(s, d / "link.json", "pw")
        self.assertEqual(victim.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
