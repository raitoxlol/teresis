"""Regression tests for the three exact-head blockers found in p7-recheck."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teresis import cli, sync
from teresis.store import MemoryStore


class EmptyHomeFailsClosed(unittest.TestCase):
    def test_empty_cli_home_flag_exits_nonzero_without_touching_live_home(self):
        with mock.patch("teresis.hermes_setup.install") as install:
            with self.assertRaises(SystemExit) as cm:
                cli.main(["hermes", "install", "--home", ""])
            self.assertNotEqual(cm.exception.code, 0)
            install.assert_not_called()

    def test_empty_hermes_home_env_exits_nonzero_without_touching_live_home(self):
        with mock.patch.dict(os.environ, {"HERMES_HOME": ""}), mock.patch("teresis.hermes_setup.install") as install:
            with self.assertRaises(SystemExit) as cm:
                cli.main(["hermes", "install"])
            self.assertNotEqual(cm.exception.code, 0)
            install.assert_not_called()

    def test_activate_rejects_empty_home_flag(self):
        with mock.patch("teresis.hermes_install.activate") as activate:
            with self.assertRaises(SystemExit) as cm:
                cli.main(["hermes", "install", "--activate", "--profile", "demo", "--home", ""])
            self.assertNotEqual(cm.exception.code, 0)
            activate.assert_not_called()


class HardForgetRevisionIntegrity(unittest.TestCase):
    def test_newer_distinct_revision_does_not_allow_forgotten_revision_to_return_later(self):
        with tempfile.TemporaryDirectory() as td:
            clk = [1_800_000_000.0]
            a = MemoryStore(f"{td}/a.db", embedder=None, reranker=None, clock=lambda: clk[0])
            b = MemoryStore(f"{td}/b.db", embedder=None, reranker=None, clock=lambda: clk[0])
            try:
                mid = a.remember("secret code alpha", scope="user").id
                orig = next(r for r in a.export() if r["id"] == mid)
                sync.merge(b, [orig])
                clk[0] = 1_800_000_010.0
                a.forget(mid, hard=True)
                # B makes a genuine newer distinct edit (pins it) -> A accepts the newer edit.
                clk[0] = 1_800_000_020.0
                b.update(mid, pinned=True)
                sync.merge(a, list(b.export()))
                self.assertTrue(a.get(mid).pinned)
                # Now a stale/replayed copy of the EXACT forgotten revision arrives with a forged later timestamp:
                # it must NOT overwrite A's newer edit or resurrect on a downstream store!
                replayed = {**orig, "updated_at": 1_800_000_050.0}
                sync.merge(a, [replayed])
                self.assertTrue(a.get(mid).pinned)
                c = MemoryStore(f"{td}/c.db", embedder=None, reranker=None, clock=lambda: clk[0])
                try:
                    sync.merge(c, sync.tombstone_records(a))
                    # Replay exact forgotten revision with a timestamp > everything -> must stay blocked!
                    sync.merge(c, [replayed])
                    self.assertIsNone(c.get(mid))
                    c.import_([replayed])
                    self.assertIsNone(c.get(mid))
                finally:
                    c.close()
            finally:
                a.close()
                b.close()

    def test_relay_does_not_turn_revision_only_tombstone_into_cutoff_delete(self):
        with tempfile.TemporaryDirectory() as td:
            clk = [1_800_000_000.0]
            relay = MemoryStore(f"{td}/relay.db", embedder=None, reranker=None, clock=lambda: clk[0])
            peer = MemoryStore(f"{td}/peer.db", embedder=None, reranker=None, clock=lambda: clk[0])
            peer_jsonl = MemoryStore(f"{td}/peer_jsonl.db", embedder=None, reranker=None, clock=lambda: clk[0])
            try:
                mid = peer.remember("current safe version", scope="project/a").id
                row = next(r for r in peer.export() if r["id"] == mid)
                peer_jsonl.import_([row])
                # Revision-only tombstone targeting a DIFFERENT revision hash, with a high deleted_at
                rev_only = {
                    "tombstone": mid,
                    "deleted_at": 1_800_000_100.0,
                    "scope": "project/a",
                    "revision": "deadbeef00000000",
                }
                sync.merge(relay, [rev_only])
                forwarded = sync.tombstone_records(relay)
                # Forwarding through sync.merge must NOT delete the unmatched row on peer!
                res = sync.merge(peer, forwarded)
                self.assertEqual(res["forgotten"], 0)
                self.assertIsNotNone(peer.get(mid))
                # Forwarding through JSONL import_ must NOT delete the unmatched row either!
                peer_jsonl.import_(forwarded)
                self.assertIsNotNone(peer_jsonl.get(mid))
            finally:
                relay.close()
                peer.close()
                peer_jsonl.close()


class MultiScopePerScopeCutoffs(unittest.TestCase):
    def test_later_project_b_proof_does_not_inflate_project_a_cutoff(self):
        with tempfile.TemporaryDirectory() as td:
            clk = [1_800_000_000.0]
            relay = MemoryStore(f"{td}/relay.db", embedder=None, reranker=None, clock=lambda: clk[0])
            peer_a = MemoryStore(f"{td}/peer_a.db", embedder=None, reranker=None, clock=lambda: clk[0])
            try:
                mid = "a1b2c3d4e5f60708"
                # Peer A has a row edited at t=150 (after project/a's proof at t=100, before project/b's proof at t=200)
                peer_a.import_([{
                    "id": mid, "scope": "project/a", "kind": "fact", "key": None,
                    "content": "edited in project/a after t=100", "tags": [], "meta": {},
                    "source": None, "importance": 0.5, "pinned": False,
                    "created_at": 1_800_000_000.0, "updated_at": 1_800_000_150.0,
                    "accessed_at": None, "access_count": 0, "expires_at": None,
                    "superseded_by": None, "superseded_at": None, "deleted_at": None,
                }])
                # Relay receives project/a proof (cutoff=100) then later project/b proof (cutoff=200)
                sync.merge(relay, [{
                    "tombstone": mid, "deleted_at": 1_800_000_100.0,
                    "row_updated_at": 1_800_000_100.0, "scope": "project/a",
                }])
                sync.merge(relay, [{
                    "tombstone": mid, "deleted_at": 1_800_000_200.0,
                    "row_updated_at": 1_800_000_200.0, "scope": "project/b",
                }])
                # Forward scoped project/a bundle from relay to peer_a -> peer_a's t=150 row MUST survive!
                bun = Path(td) / "a.bundle"
                sync.export_bundle(relay, bun, "pw", scopes=["project/a"])
                recs = sync.read_bundle(bun, "pw")
                self.assertEqual(len(recs), 1)
                self.assertEqual(recs[0]["scope"], "project/a")
                self.assertEqual(recs[0]["row_updated_at"], 1_800_000_100.0)
                res = sync.merge(peer_a, recs)
                self.assertEqual(res["forgotten"], 0)
                self.assertIsNotNone(peer_a.get(mid))
                # Also check unsliced JSONL restore preserves per-scope cutoffs!
                peer_a2 = MemoryStore(f"{td}/peer_a2.db", embedder=None, reranker=None, clock=lambda: clk[0])
                try:
                    peer_a2.import_([{
                        "id": mid, "scope": "project/a", "kind": "fact", "key": None,
                        "content": "edited in project/a after t=100", "tags": [], "meta": {},
                        "source": None, "importance": 0.5, "pinned": False,
                        "created_at": 1_800_000_000.0, "updated_at": 1_800_000_150.0,
                        "accessed_at": None, "access_count": 0, "expires_at": None,
                        "superseded_by": None, "superseded_at": None, "deleted_at": None,
                    }])
                    peer_a2.import_(sync.tombstone_records(relay))
                    self.assertIsNotNone(peer_a2.get(mid))
                finally:
                    peer_a2.close()
            finally:
                relay.close()
                peer_a.close()


class RelayOrderingRegressions(unittest.TestCase):
    def test_two_forgets_of_distinct_revisions_propagate(self):
        now = [100.0]
        clock = lambda: now[0]
        with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as origin, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as editor, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as relay:
            mid = origin.remember("Synthetic schedule", scope="project/a").id
            editor.import_(origin.export())
            origin.forget(mid, hard=True)
            sync.merge(relay, sync.tombstone_records(origin))
            now[0] = 110.0
            editor.update(mid, pinned=True)
            sync.merge(relay, editor.export())
            self.assertTrue(relay.get(mid).pinned)
            now[0] = 120.0
            editor.forget(mid, hard=True)
            sync.merge(relay, sync.tombstone_records(editor))
            self.assertIsNone(relay.get(mid))

    def test_proof_arriving_after_newer_row_still_blocks_a_later_replay(self):
        for route in ("sync", "jsonl"):
            with self.subTest(route=route):
                now = [100.0]
                clock = lambda: now[0]
                with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as origin, \
                        MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as relay:
                    mid = origin.remember("Synthetic schedule", scope="project/a").id
                    stale, = origin.export()
                    stale_rev = origin.get(mid).revision
                    relay.import_([stale])
                    now[0] = 110.0
                    origin.forget(mid, hard=True)
                    relay.update(mid, pinned=True)
                    live_rev = relay.get(mid).revision
                    if route == "sync":
                        sync.merge(relay, sync.tombstone_records(origin))
                    else:
                        relay.import_(sync.tombstone_records(origin))
                    self.assertTrue(relay.get(mid).pinned)
                    # Surviving pinned revision must NOT have been hashed into the tombstone!
                    t = relay.tombstones()[0]
                    self.assertIn(stale_rev, t["revisions"])
                    self.assertNotIn(live_rev, t["revisions"])
                    sync.merge(relay, [{**stale, "updated_at": 120.0}])
                    self.assertTrue(relay.get(mid).pinned)
                    # Forwarding relay's tombstone to a peer with live_rev must NOT delete live_rev!
                    with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as peer:
                        peer.import_(relay.export())
                        sync.merge(peer, sync.tombstone_records(relay))
                        self.assertIsNotNone(peer.get(mid))

    def test_a_revision_only_slice_does_not_acquire_b_cutoff(self):
        import json
        with MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as origin, \
                MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as relay, \
                MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as peer:
            mid = origin.remember("Synthetic schedule", scope="project/a").id
            named = origin.get(mid).revision
            origin.update(mid, pinned=True)
            peer.import_(origin.export())
            sync.merge(relay, [{"tombstone": mid, "scope": "project/a",
                                "revisions": [named], "deleted_at": 105.0,
                                "row_updated_at": 100.0}])
            sync.merge(relay, [{"tombstone": mid, "scope": "project/b", "deleted_at": 121.0,
                                "row_updated_at": 120.0}])
            forwarded = [json.loads(line) for line in sync._payload(relay, ["project/a"]).splitlines()]
            sync.merge(peer, forwarded)
            self.assertIsNotNone(peer.get(mid))

    def test_legacy_revision_relay_preserves_row_updated_at_bound(self):
        now = [100.0]
        clock = lambda: now[0]
        with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as origin, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as direct, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as relay, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as receiver, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as jsonl:
            mid = origin.remember("Synthetic schedule", scope="project/a").id
            before = origin.get(mid)
            now[0] = 110.0
            origin.update(mid, expires_at=500.0)
            after = origin.get(mid)
            self.assertEqual(after.legacy_revision, before.legacy_revision)
            self.assertNotEqual(after.revision, before.revision)
            proof = {
                "tombstone": mid, "scope": "project/a", "row_updated_at": before.updated_at,
                "deleted_at": 200.0, "revisions": [before.legacy_revision],
            }
            for peer in (direct, receiver, jsonl):
                peer.import_(origin.export())
            sync.merge(direct, [proof])
            self.assertIsNotNone(direct.get(mid))
            sync.merge(relay, [proof])
            forwarded = sync.tombstone_records(relay)
            self.assertEqual(forwarded[0].get("row_updated_at"), before.updated_at)
            self.assertNotIn("revisions_extend_cutoff", forwarded[0])
            sync.merge(receiver, forwarded)
            jsonl.import_(forwarded)
            self.assertIsNotNone(receiver.get(mid))
            self.assertIsNotNone(jsonl.get(mid))

    def test_legacy_bound_does_not_widen_when_unioned_same_or_cross_scope(self):
        import json
        for variant in ("same_scope", "cross_scope"):
            with self.subTest(variant=variant):
                now = [100.0]
                clock = lambda: now[0]
                with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as origin, \
                        MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as relay, \
                        MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as receiver, \
                        MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as jsonl:
                    mid = origin.remember("Synthetic schedule", scope="project/a").id
                    before = origin.get(mid)
                    now[0] = 110.0
                    origin.update(mid, expires_at=500.0)
                    proof = {
                        "tombstone": mid, "scope": "project/a", "row_updated_at": before.updated_at,
                        "deleted_at": 200.0, "revisions": [before.legacy_revision],
                    }
                    for peer in (receiver, jsonl):
                        peer.import_(origin.export())
                    sync.merge(relay, [proof])
                    if variant == "same_scope":
                        sync.merge(relay, [{**proof, "revisions": ["unrelated"], "row_updated_at": 150.0}])
                        forwarded = sync.tombstone_records(relay)
                    else:
                        sync.merge(relay, [{"tombstone": mid, "scope": "project/b",
                                            "row_updated_at": 150.0, "deleted_at": 200.0}])
                        forwarded = [json.loads(line) for line in sync._payload(relay, ["project/a"]).splitlines()]
                    sync.merge(receiver, forwarded)
                    jsonl.import_(forwarded)
                    self.assertIsNotNone(receiver.get(mid))
                    self.assertIsNotNone(jsonl.get(mid))

    def test_named_stale_row_in_same_batch_does_not_inflate_broad_cutoff(self):
        now = [100.0]
        clock = lambda: now[0]
        with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as origin, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as direct, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as relay, \
                MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as receiver:
            mid = origin.remember("Synthetic schedule", scope="project/a").id
            stale, = origin.export()
            direct.import_([stale])
            receiver.import_([stale])
            origin.forget(mid, hard=True)
            proof, = sync.tombstone_records(origin)
            now[0] = 110.0
            direct.update(mid, pinned=True)
            receiver.update(mid, pinned=True)
            sync.merge(direct, [proof])
            self.assertTrue(direct.get(mid).pinned)
            sync.merge(relay, [proof, {**stale, "updated_at": 130.0}])
            forwarded = sync.tombstone_records(relay)
            self.assertEqual(forwarded[0].get("row_updated_at"), proof["row_updated_at"])
            sync.merge(receiver, forwarded)
            self.assertIsNotNone(receiver.get(mid))
            self.assertTrue(receiver.get(mid).pinned)

    def test_source_only_bump_deleted_by_hash_does_not_raise_broad_cutoff(self):
        for route in ("sync", "jsonl"):
            with self.subTest(route=route):
                now = [100.0]
                clock = lambda: now[0]
                with MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as origin, \
                        MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as relay, \
                        MemoryStore(":memory:", clock=clock, embedder=None, reranker=None) as receiver:
                    mid = origin.remember("Synthetic schedule", scope="project/a").id
                    stale, = origin.export()
                    relay.import_([stale])
                    receiver.import_([stale])
                    origin.forget(mid, hard=True)
                    proof, = sync.tombstone_records(origin)
                    now[0] = 110.0
                    receiver.update(mid, pinned=True)
                    now[0] = 130.0
                    relay.update(mid, source="relay:retag")  # advances updated_at, keeps same revision hash
                    if route == "sync":
                        sync.merge(relay, [proof])
                    else:
                        relay.import_([proof])
                    self.assertIsNone(relay.get(mid))
                    forwarded = sync.tombstone_records(relay)
                    self.assertEqual(forwarded[0].get("row_updated_at"), proof["row_updated_at"])
                    sync.merge(receiver, forwarded)
                    self.assertIsNotNone(receiver.get(mid))
                    self.assertTrue(receiver.get(mid).pinned)

    def test_multi_scope_export_keeps_scope_cutoffs_when_one_scope_is_revision_only(self):
        import json
        with MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as origin, \
                MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as relay, \
                MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as peer:
            mid = origin.remember("Synthetic schedule", scope="project/a").id
            named = origin.get(mid).revision
            origin.update(mid, pinned=True)
            peer.import_(origin.export())
            sync.merge(relay, [{"tombstone": mid, "scope": "project/a", "revisions": [named],
                                "deleted_at": 105.0, "row_updated_at": 100.0}])
            sync.merge(relay, [{"tombstone": mid, "scope": "project/b", "deleted_at": 121.0,
                                "row_updated_at": 120.0}])
            forwarded = [json.loads(line) for line in sync._payload(relay, ["project/a", "project/b"]).splitlines()]
            self.assertEqual(forwarded[0].get("scope_cutoffs"), {"project/b": 120.0})
            sync.merge(peer, forwarded)
            self.assertIsNotNone(peer.get(mid))

    def test_legacy_revision_proof_blocks_incoming_rows_in_all_orders(self):
        for route in ("sync_first", "sync_same_batch", "jsonl_first", "jsonl_same_batch"):
            with self.subTest(route=route):
                with MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as origin, \
                        MemoryStore(":memory:", clock=lambda: 100.0, embedder=None, reranker=None) as receiver:
                    mid = origin.remember("Synthetic schedule", scope="project/a").id
                    row, = origin.export()
                    legacy_rev = origin.get(mid).legacy_revision
                    proof = {"tombstone": mid, "scope": "project/a", "deleted_at": 105.0,
                             "row_updated_at": 100.0, "revisions": [legacy_rev]}
                    if route == "sync_first":
                        sync.merge(receiver, [proof])
                        sync.merge(receiver, [row])
                    elif route == "sync_same_batch":
                        sync.merge(receiver, [proof, row])
                    elif route == "jsonl_first":
                        receiver.import_([proof])
                        receiver.import_([row])
                    else:
                        receiver.import_([proof, row])
                    self.assertIsNone(receiver.get(mid))


if __name__ == "__main__":
    unittest.main()
