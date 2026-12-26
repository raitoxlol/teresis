"""Review, maintenance and vault reads agree on revision, visibility and retirement."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

from teresis import MemoryStore, dream, review, vault
from teresis import provenance as P
from teresis.store import DAY, RevisionConflict

LESSON = {"trigger": "The amber lamp flashes", "steps": ["Read the gauge"], "checks": ["Verify the level"]}


class ReviewIntegration(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.store = MemoryStore(":memory:", clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.store.close)

    def test_queue_matches_full_report_with_and_without_review_index(self):
        rows = [
            ("plain", "fact", None, "{}"),
            ("manual", "fact", "manual", "{}"),
            ("candidate", "candidate", None, "{}"),
            ("old", "fact", P.EXTRACT_SOURCES[0], "{}"),
            ("compressed", "preference", P.EXTRACT_SOURCES[1], "{}"),
            ("explicit", "fact", None, json.dumps({"origin": P.AUTO_CANDIDATE})),
            ("escaped", "fact", None, r'{"origin":"auto\u002dcandidate"}'),
            ("promoted", "fact", P.EXTRACT_SOURCES[0], '{"promoted_by":"owner"}'),
            ("override", "fact", P.EXTRACT_SOURCES[1], json.dumps({"origin": P.USER_TOOL})),
            ("episode", "episode", P.EXTRACT_SOURCES[0], "{}"),
        ]
        conn = self.store._conn
        review.prepare_index(self.store)
        conn.executemany(
            "INSERT INTO memories(id,kind,source,meta,scope,content,content_hash,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,0,0)",
            [(mid, kind, source, meta, "private" if mid == "old" else "team", mid, mid)
             for mid, kind, source, meta in rows],
        )
        report = review.report(self.store)
        self.assertEqual(report["active"], len(rows))
        expected = [r["id"] for r in report["queue"]]
        self.assertEqual(expected, ["candidate", "old", "compressed", "explicit", "escaped"])
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                if not indexed:
                    conn.execute("DROP INDEX ix_mem_review")
                self.assertEqual([r["id"] for r in review.queue(self.store)], expected)
                scoped = review.queue(self.store, allowed=lambda scope: scope == "team")
                self.assertEqual([r["id"] for r in scoped], [mid for mid in expected if mid != "old"])

    def test_queue_does_not_hide_malformed_metadata(self):
        review.prepare_index(self.store)
        mid = self.store.remember("Check the pump").id
        self.store._conn.execute("UPDATE memories SET meta='{' WHERE id=?", (mid,))
        with self.assertRaises(json.JSONDecodeError):
            review.queue(self.store)

    def test_studio_index_is_optional_on_existing_stores(self):
        with tempfile.TemporaryDirectory() as root:
            path = f"{root}/studio.db"
            with MemoryStore(path) as store:
                mid = store.remember("Inspect pump", kind="candidate", scope="team").id
                store.remember("Private note", kind="candidate", scope="team/private")
                conn = store._conn
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                conn.execute("PRAGMA busy_timeout=123")
                with closing(sqlite3.connect(path)) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    review.prepare_index(store)
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 123)
                self.assertNotIn("ix_mem_review", {r[1] for r in conn.execute("PRAGMA index_list(memories)")})

            def read():
                with MemoryStore(path, read_only=True) as reader:
                    review.prepare_index(reader)
                    row, = review.queue(reader, allowed=lambda s: s == "team")
                    self.assertEqual(row["id"], mid)
                    return row

            before = read()
            with MemoryStore(path) as store:
                conn = store._conn
                self.assertNotIn("ix_mem_review", {r[1] for r in conn.execute("PRAGMA index_list(memories)")})
                review.prepare_index(store)
                review.prepare_index(store)
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], version)
                self.assertIn("ix_mem_review", {r[1] for r in conn.execute("PRAGMA index_list(memories)")})
            self.assertEqual(read(), before)
            with MemoryStore(path) as store:
                review.promote(store, mid)
                self.assertEqual(review.queue(store, allowed=lambda s: s == "team"), [])

    def test_scoped_queue_keeps_revision_and_reviewer_only_details(self):
        mid = self.store.remember(
            "Inspect the pump", scope="team", kind="candidate", key="pump", source="hermes:session-end",
            tags=["candidate", "equipment"], pinned=True, importance=0.123456, ttl_days=14,
            meta={"candidate_kind": "lesson", "lesson": LESSON, "author": "Ada", "embedding_owner": "owner-a"},
        ).id
        self.store.remember("Private note", kind="candidate", scope="team/private")
        self.now = DAY
        with patch.object(self.store, "export", side_effect=AssertionError("full export")):
            row, = review.queue(self.store, allowed=lambda s: s == "team")
            report = review.report(self.store)
            digest = dream.digest(self.store, scope="team")
        self.assertEqual((row["id"], row["content"], row["age_days"]), (mid, "Inspect the pump", 1))
        self.assertEqual(row["lesson"], LESSON)
        self.assertEqual(row["revision"], self.store.get(mid).revision)
        candidate, = digest["candidates"]
        self.assertEqual(candidate["content"], "Inspect the pump")
        for view in (row, report, digest):
            self.assertNotIn("owner-a", str(view))
        for view in (report, digest):
            self.assertNotIn("Read the gauge", str(view))
        with self.assertRaises(PermissionError):
            review.promote(self.store, mid, by="corroboration")
        self.store.update(mid, pinned=False)
        with self.assertRaises(RevisionConflict):
            review.promote(self.store, mid, expected_revision=row["revision"])
        current, = review.queue(self.store, allowed=lambda s: s == "team")
        promoted = review.promote(self.store, mid, expected_revision=current["revision"])
        self.assertEqual(promoted.kind, "lesson")
        self.assertEqual(promoted.meta["lesson"], LESSON)

    def test_epoch_deletion_blocks_vault_restore_and_hides_lesson_steps(self):
        mid = self.store.remember("Inspect the pump", scope="team", kind="lesson", meta={"lesson": LESSON}).id
        with tempfile.TemporaryDirectory() as root:
            vault.export(self.store, root)
            self.store.forget(mid)
            self.assertTrue(vault._forgotten(self.store, mid, allowed=lambda scope: scope == "team"))
            self.assertFalse(vault._forgotten(self.store, mid, allowed=lambda scope: scope == "other"))
            blocked, = vault.plan(self.store, root)["blocked_forgotten"]
            self.assertEqual(blocked["id"], mid)
        mem = self.store.get(mid)
        self.assertTrue(mem.retired)
        self.assertEqual(mem.to_dict()["meta"]["lesson"], LESSON)
        compact = mem.to_dict(compact=True)
        self.assertEqual(compact["deleted_at"], 0)
        self.assertEqual(compact["meta"]["lesson"], {"trigger": LESSON["trigger"]})
        self.assertEqual(compact["content"], "Inspect the pump")
        with self.assertRaises(KeyError):
            review.promote(self.store, mid)

    def test_dream_summarizes_projected_text_in_duplicates_and_history(self):
        self.now = DAY
        self.store.remember("Inspect the pump", kind="lesson", key="pump", meta={"lesson": LESSON})
        self.store.remember("Replace the pump", kind="lesson", key="pump", meta={"lesson": LESSON})
        duplicate = self.store.remember("Inspect the gauge", kind="candidate",
                                        meta={"candidate_kind": "lesson", "lesson": LESSON})
        self.store.import_([{**self.store.get(duplicate.id).to_dict(), "id": "second"}])
        digest = dream.digest(self.store)
        change, = digest["changes"]
        self.assertEqual([change[k]["content"] for k in ("older", "newer")], ["Inspect the pump", "Replace the pump"])
        pair, = digest["duplicates"]
        self.assertEqual([pair[k]["content"] for k in ("older", "newer")], ["Inspect the gauge"] * 2)
        self.assertNotIn("Read the gauge", str(digest))
