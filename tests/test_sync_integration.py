"""Review state and capture identity across portable transfers and read-only previews."""

import json
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, hermes_capture, review, sync


class SyncIntegration(unittest.TestCase):
    def test_stale_delete_then_newer_edit_without_prior_tombstones(self):
        with MemoryStore(":memory:", embedder=None) as store:
            record = dict(id="one", scope="team", content="Original", updated_at=10)
            sync.merge(store, [record])
            batch = [dict(tombstone="one", scope="team", deleted_at=5),
                     dict(record, content="Edited", updated_at=20)]
            plan = sync.merge(store, batch, dry_run=True)
            self.assertEqual(sync.merge(store, batch), plan)
            self.assertEqual(store.get("one").content, "Edited")
            self.assertEqual(store.tombstones(), [])

    def test_repeated_peer_edits_keep_or_release_a_locally_approved_key(self):
        for change_text in (False, True):
            with self.subTest(change_text=change_text), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "local.db"
                with MemoryStore(path, clock=lambda: 100, embedder=None) as store:
                    mid = store.remember(
                        "Mira owns ProjectAmber", scope="team", key="owner", kind="candidate",
                        meta={"review_only": True, "candidate_kind": "fact", "profile": "local",
                              "embedding_owner": "local-worker"},
                    ).id
                    review.promote(store, mid)
                    original, = store.export(portable=True)
                    before = list(store.export())
                peer = {**original, "updated_at": 200, "pinned": True,
                        "meta": {**original["meta"], "profile": "remote", "embedding_owner": "remote-worker"}}
                later = {**peer, "updated_at": 300}
                if change_text:
                    later["content"] = "Lara owns ProjectJuniper"
                competing = dict(id="other", scope="team", key="owner", content="Sam owns ProjectMaple",
                                 updated_at=250)
                batch = [peer, later, competing]
                with MemoryStore(path, read_only=True, embedder=None) as reader:
                    plan = sync.merge(reader, batch, dry_run=True)
                    self.assertEqual(list(reader.export()), before)
                    self.assertEqual(reader._conn.total_changes, 0)
                with MemoryStore(path, embedder=None) as store:
                    self.assertEqual(sync.merge(store, batch), plan)
                    self.assertEqual(plan["updated"], 2)
                    self.assertEqual(plan["inserted"], int(change_text))
                    self.assertEqual(plan["superseded"], 0)
                    row = store.get(mid)
                    self.assertEqual(row.kind, "candidate" if change_text else "fact")
                    self.assertEqual(row.meta["profile"], "local")
                    self.assertEqual(row.meta["embedding_owner"], "local-worker")
                    if change_text:
                        self.assertEqual(store.pending_embeddings("local-worker"), [])
                        self.assertFalse(store._q("SELECT 1 FROM relations WHERE evidence_id=?", [mid]))

    def test_older_review_mark_frees_a_key_for_a_standing_fact_in_preview(self):
        with MemoryStore(":memory:", embedder=None) as store:
            old = dict(id="proposal", scope="team", key="editor", content="Editor is blue", updated_at=30)
            sync.merge(store, [old])
            marked = {**old, "meta": {"review_only": True}, "updated_at": 10}
            fact = {**old, "id": "standing", "content": "Editor is green", "updated_at": 20}
            batch = [marked, marked, fact]
            plan = sync.merge(store, batch, dry_run=True)
            self.assertEqual(store.get("proposal").kind, "fact")
            self.assertEqual(store.review_marks(["proposal"]), set())
            self.assertEqual(sync.merge(store, batch), plan)
            self.assertEqual(plan["inserted"], 1)
            self.assertEqual(store.get("proposal").kind, "candidate")
            self.assertIsNone(store.get("standing").superseded_by)

    def test_database_and_scoped_bundle_transfer_the_same_proposal_and_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "source.db", Path(tmp) / "target.db"
            with MemoryStore(source, clock=lambda: 100, embedder=None) as peer:
                mid = peer.remember("Use the amber editor", kind="candidate", scope="team",
                                    meta={"review_only": True, "candidate_kind": "preference"},
                                    ttl_days=2, importance=0.2).id
                deadline = peer.get(mid).expires_at
                review.promote(peer, mid)
                with peer.transaction() as conn:
                    hermes_capture.save_source_keys(conn, mid, ["a" * 16])
                peer.remember("Other scope", scope="other")
                payload, count = sync._encode_payload(peer, ["/team/"])
                self.assertEqual(count, 1)
                record = json.loads(payload)
                self.assertEqual(record["kind"], "candidate")
                self.assertNotIn("local_review", record["meta"])
                self.assertEqual(record["hermes_source_keys"], ["a" * 16])
            preview = sync.merge_database(source, target, dry_run=True)
            self.assertFalse(target.exists())
            self.assertEqual(sync.merge_database(source, target), preview)
            with MemoryStore(target, read_only=True, embedder=None) as store:
                restored, = store.export(scope="team")
                self.assertEqual(restored["expires_at"], deadline)
                self.assertEqual(restored["importance"], 0.2)
                self.assertEqual(restored["kind"], "candidate")
                self.assertEqual(restored["hermes_source_keys"], ["a" * 16])

    def test_import_counts_and_indexes_newer_memory_with_already_stored_alias(self):
        keys = ["a" * 16]
        tomb = dict(tombstone="one", scope="team", deleted_at=10, hermes_source_keys=keys)
        newer = dict(id="one", scope="team", content="Mira owns ProjectAmber",
                     created_at=10, updated_at=20, hermes_source_keys=keys)
        with MemoryStore(":memory:", embedder=None) as store:
            self.assertEqual(store.import_([tomb]), 0)
            self.assertEqual(store.import_([newer]), 1)
            self.assertEqual(store.import_([newer]), 0)
            self.assertEqual([r["evidence_id"] for r in store.relations()], ["one"])
            self.assertEqual(next(store.export())["hermes_source_keys"], keys)

    def test_repeated_id_does_not_import_aliases_from_a_rejected_scope(self):
        record = dict(id="shared", scope="team", content="Synthetic test", created_at=10, updated_at=10,
                      hermes_source_keys=["a" * 16])
        foreign = {**record, "scope": "other", "hermes_source_keys": ["b" * 16], "updated_at": 20}
        batch = [record, foreign]
        for transfer in ("merge", "import"):
            for existing in (False, True):
                with self.subTest(transfer=transfer, existing=existing), \
                        MemoryStore(":memory:", embedder=None) as store:
                    if existing:
                        store.import_([{**record, "hermes_source_keys": []}])
                    if transfer == "merge":
                        self.assertEqual(sync.merge(store, batch, dry_run=True), sync.merge(store, batch))
                    else:
                        self.assertEqual(store.import_(batch), int(not existing))
                    stored, = store.export()
                    self.assertEqual(stored["hermes_source_keys"], ["a" * 16])
