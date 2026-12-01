"""Round 7: a newer peer row keeps local supersession, delete and scope; multi-scope tombstones."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from teresis import sync as _sync
from teresis.store import MemoryStore

T0 = 1_750_000_000.0
KEY = "r7 continuity test passphrase"


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.clock = _Clock(T0)

    def store(self, name: str) -> MemoryStore:
        s = MemoryStore(str(self.tmp / name), embedder=None, reranker=None, clock=self.clock)
        self.addCleanup(s.close)
        return s

    @staticmethod
    def ship(src: MemoryStore, dst: MemoryStore):
        return _sync.merge(dst, list(src.export()) + _sync.tombstone_records(src))


class NewerRowKeepsLifecycle(_Case):
    def test_newer_edit_does_not_revive_replaced_row(self):
        a, b = self.store("a.db"), self.store("b.db")
        old = a.remember("The staging database port is 4400", scope="project/x").id
        self.ship(a, b)
        self.clock.now = T0 + 10
        new = a.update(old, "The staging database port is 6600").id
        self.assertNotEqual(new, old)
        replaced_at = a.get(old).superseded_at
        self.clock.now = T0 + 20
        b.update(old, pinned=True)
        self.assertIsNone(b.get(old).superseded_by)

        self.ship(b, a)

        row = a.get(old)
        self.assertTrue(row.pinned, "the peer's newer edit should still apply")
        self.assertEqual(row.superseded_by, new)
        self.assertEqual(row.superseded_at, replaced_at)
        hits = a.recall("staging database port", scope="project/x")
        self.assertEqual([h.id for h in hits], [new])

    def test_newer_edit_does_not_revive_soft_deleted_row(self):
        a, b = self.store("a.db"), self.store("b.db")
        mid = a.remember("The loading dock opens at seven", scope="project/x").id
        self.ship(a, b)
        self.clock.now = T0 + 10
        a.forget(mid)
        deleted_at = a.get(mid).deleted_at
        self.clock.now = T0 + 20
        b.update(mid, pinned=True)

        self.ship(b, a)

        self.assertTrue(a.get(mid).pinned)
        self.assertEqual(a.get(mid).deleted_at, deleted_at)
        self.assertEqual(a.recall("loading dock opens", scope="project/x"), [])

    def test_newer_record_cannot_move_row_to_another_profile(self):
        a = self.store("a.db")
        mid = a.remember("The release branch is called harbor", scope="hermes/alpha").id
        (rec,) = list(a.export())
        crafted = {**rec, "scope": "hermes/beta", "updated_at": rec["updated_at"] + 100}

        _sync.merge(a, [crafted])

        self.assertEqual(a.get(mid).scope, "hermes/alpha")
        self.assertEqual(a.recall("release branch harbor", scope="hermes/beta"), [])
        self.assertEqual([h.id for h in a.recall("release branch harbor", scope="hermes/alpha")], [mid])


class MultiScopeTombstones(_Case):
    def forgotten_pair(self, scope_value: str):
        """A source with a multi-scope tombstone, and a peer still holding the row in project/a."""
        src, peer = self.store("src.db"), self.store("peer.db")
        mid = src.remember("The badge printer lives in room nine", scope="project/a").id
        other = src.remember("The kettle lives in room two", scope="project/c").id
        self.ship(src, peer)
        self.clock.now = T0 + 10
        src.forget(mid, hard=True)
        with src._write() as c:
            c.execute("UPDATE tombstones SET scope=? WHERE id=?", [scope_value, mid])
        return src, peer, mid, other

    def bundle(self, src: MemoryStore, *scopes: str) -> list[dict]:
        path = self.tmp / "scoped.bundle"
        _sync.export_bundle(src, path, KEY, list(scopes))
        return _sync.read_bundle(path, KEY)

    @staticmethod
    def tombs(records: list[dict]) -> list[dict]:
        return [r for r in records if r.get("tombstone")]

    def test_tomb_scopes_forms(self):
        both = ["project/a", "project/b"]
        self.assertEqual(_sync._tomb_scopes("project/a"), ["project/a"])
        self.assertEqual(_sync._tomb_scopes(json.dumps(both)), both)
        self.assertEqual(_sync._tomb_scopes(both), both)
        for empty in (None, "", [], "[]"):
            self.assertEqual(_sync._tomb_scopes(empty), [])

    def test_scoped_bundle_carries_matched_scope_and_deletes_only_it(self):
        src, peer, mid, other = self.forgotten_pair(json.dumps(["project/a", "project/b"]))
        records = self.bundle(src, "project/a")
        (tomb,) = self.tombs(records)
        self.assertEqual((tomb["tombstone"], tomb["scope"]), (mid, "project/a"))
        self.assertNotIn("project/b", json.dumps(records))

        counts = _sync.merge(peer, records)

        self.assertEqual(counts["forgotten"], 1)
        self.assertIsNone(peer.get(mid))
        self.assertTrue(peer.is_tombstoned(mid))
        self.assertIsNotNone(peer.get(other))

    def test_uncovered_scope_gets_no_tombstone(self):
        src, _, _, _ = self.forgotten_pair(json.dumps(["project/a", "project/b"]))
        self.assertEqual(self.tombs(self.bundle(src, "project/c")), [])

    def test_two_matched_scopes_stay_a_list_and_apply(self):
        src, peer, mid, other = self.forgotten_pair(json.dumps(["project/a", "project/b", "project/z"]))
        records = self.bundle(src, "project/a", "project/b")
        (tomb,) = self.tombs(records)
        self.assertEqual(json.loads(tomb["scope"]), ["project/a", "project/b"])
        _sync.merge(peer, records)
        self.assertIsNone(peer.get(mid))
        self.assertIsNotNone(peer.get(other))

    def test_list_object_scope_applies(self):
        src, peer, mid, _ = self.forgotten_pair("project/a")
        records = [{**t, "scope": ["project/a", "project/b"]} for t in _sync.tombstone_records(src)]
        _sync.merge(peer, records)
        self.assertIsNone(peer.get(mid))

    def test_multi_scope_tombstone_spares_row_in_unlisted_scope(self):
        src, peer, mid, _ = self.forgotten_pair(json.dumps(["project/b", "project/d"]))
        counts = _sync.merge(peer, _sync.tombstone_records(src))
        self.assertEqual(counts["forgotten"], 0)
        self.assertIsNotNone(peer.get(mid))
        self.assertFalse(peer.is_tombstoned(mid))

    def test_stored_multi_scope_tombstone_blocks_stale_copy_and_yields_to_newer(self):
        src, peer, mid, _ = self.forgotten_pair(json.dumps(["project/a", "project/b"]))
        stale = next(r for r in peer.export() if r["id"] == mid)
        _sync.merge(peer, _sync.tombstone_records(src))
        _sync.merge(peer, [stale])
        self.assertIsNone(peer.get(mid))

        _sync.merge(peer, [{**stale, "updated_at": T0 + 100}])  # exactly the deleted version: never back
        self.assertIsNone(peer.get(mid))

        _sync.merge(peer, [{**stale, "pinned": True, "updated_at": T0 + 100}])
        self.assertIsNotNone(peer.get(mid))
        self.assertTrue(peer.get(mid).pinned)
        # Project/a's cutoff is cleared, while project/b's cutoff and the forgotten revision stay protected.
        _sync.merge(peer, [{**stale, "updated_at": T0 + 200}])
        self.assertTrue(peer.get(mid).pinned)


if __name__ == "__main__":
    unittest.main()
