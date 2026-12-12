"""Derived data must not outlive the version it describes."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from teresis import MemoryStore, sync
from teresis import embed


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

    def test_hard_forget_scrubs_relations_for_the_entire_chain(self):
        s = self.s
        old = s.remember("Alina owns ProjectAurora", key="owner")
        new = s.remember("Lara owns ProjectJuniper", key="owner")
        keep = s.remember("Morgan owns ProjectMaple", scope="other")
        self.assertEqual({r["object"] for r in s.relations()}, {"ProjectJuniper", "ProjectMaple"})
        self.assertEqual(s.forget(new.id, hard=True), 2)
        self.assertEqual([row[0] for row in s._q("SELECT evidence_id FROM relations")], [keep.id])
        self.assertTrue(s.is_tombstoned(old.id))
        s.close()
        data = self.db.read_bytes()
        self.assertIn(b"ProjectMaple", data)
        self.assertNotIn(b"ProjectAurora", data)
        self.assertNotIn(b"ProjectJuniper", data)

    def test_maintenance_purges_expired_soft_deleted_and_orphaned_relations(self):
        s = self.s
        expired = s.remember("Alina owns ProjectAurora", ttl_days=1)
        gone = s.remember("Lara owns ProjectJuniper")
        keep = s.remember("Morgan owns ProjectMaple")
        s.forget(gone.id)
        # Simulate an older release which removed the evidence and left a relation.
        with s.transaction() as c:
            c.execute("INSERT INTO relations VALUES ('r', 'global', 'Evan', 'owns', "
                      "'ProjectGhost', 'missing', 'rule-extract', 123)")
        self.now += 2 * 86400
        self.assertEqual(s.maintain(purge_deleted_days=1), {"expired": 1, "purged": 1})
        self.assertEqual([row[0] for row in s._q("SELECT evidence_id FROM relations")], [keep.id])
        self.assertEqual({t["id"] for t in s.tombstones()}, {expired.id, gone.id})
        self.assertEqual(s.maintain(), {"expired": 0, "purged": 0})

    def test_peer_edit_replaces_content_indexes_and_preserves_unrelated_links(self):
        s = self.s
        mid = s.remember("Alina owns ProjectAurora").id
        s.link(mid, "Operations")
        s.remember("Alina collects stamps.", scope="other")
        rec = next(r for r in s.export() if r["id"] == mid)
        with s.transaction() as c:
            c.execute("INSERT INTO vectors VALUES (?, 'sample', ?)", [mid, embed.pack([1.0, 0.0])])
        incoming = {**rec, "content": "Lara owns ProjectJuniper", "updated_at": self.now + 1}
        sync.merge(s, [incoming], dry_run=True)
        self.assertEqual([r["object"] for r in s.relations()], ["ProjectAurora"])
        self.assertEqual(s.stats()["vectors"], 1)
        self.assertEqual(sync.merge(s, [incoming])["updated"], 1)
        self.assertEqual([r["object"] for r in s.relations()], ["ProjectJuniper"])
        self.assertEqual({e["name"] for e in s.entities_for(mid)}, {"Lara", "ProjectJuniper", "Operations"})
        self.assertEqual([m.content for m in s.entity_memories("Alina")], ["Alina collects stamps."])
        self.assertNotIn("ProjectAurora", {e["name"] for e in s.top_entities()})
        self.assertEqual(s.stats()["vectors"], 0)
        self.assertEqual(sync.merge(s, [incoming])["updated"], 0)

    def test_peer_edit_invalidates_an_in_flight_embedding(self):
        s = self.s
        mid = s.remember("Alina owns ProjectAurora", kind="episode", scope="hermes/team",
                         meta={"profile": "team", "capture_id": "thread"}, embedding_owner="worker").id
        self.assertEqual(s.pending_embeddings("worker"), [(mid, "Alina owns ProjectAurora")])
        rec = next(s.export())
        sync.merge(s, [{**rec, "content": "Lara owns ProjectJuniper", "updated_at": self.now + 1}])
        s.complete_embeddings("worker", "sample", [(mid, "Alina owns ProjectAurora", embed.pack([1.0, 0.0]))])
        self.assertEqual(s.get(mid).content, "Lara owns ProjectJuniper")
        self.assertEqual(s.stats()["vectors"], 0)
        self.assertEqual(s.pending_embeddings("worker"), [(mid, "Lara owns ProjectJuniper")])
        self.assertEqual(s.pending_embeddings("other"), [])
        s.embedder = Mock()
        s.embedder.name = "other"
        self.assertEqual(s.embed_missing(), 0)
        s.embedder.embed.assert_not_called()
        s.complete_embeddings("worker", "sample", [(mid, "Lara owns ProjectJuniper", embed.pack([0.0, 1.0]))])
        self.assertEqual(s.pending_embeddings("worker"), [])
        self.assertEqual(s.stats()["vectors"], 1)

    def test_backfill_checks_the_actual_content_again_after_embedding(self):
        s = self.s
        s.remember("Alina owns ProjectAurora")
        record = next(s.export())
        calls = []

        class ChangingEmbedder:
            name = "sample"

            def embed(self, texts):
                calls.extend(texts)
                if len(calls) == 1:
                    sync.merge(s, [{**record, "content": "Lara owns ProjectJuniper",
                                    "updated_at": record["updated_at"] + 1}])
                    return [[1.0, 0.0]]
                return [[0.0, 1.0]]

        s.embedder = ChangingEmbedder()
        self.assertEqual(s.embed_missing(), 1)
        self.assertEqual(calls, ["Alina owns ProjectAurora", "Lara owns ProjectJuniper"])
        self.assertEqual(s._q("SELECT vec FROM vectors")[0][0], embed.pack([0.0, 1.0]))
