"""Final release-candidate blockers: claim hashes in restore/sync, mixed tombstone cutoffs, the
post-forget scrub under concurrency, and per-link entity explicitness."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from teresis import sync as _sync
from teresis import vault as _vault
from teresis.store import SCHEMA_VERSION, MemoryStore, Weights

T0 = 1_750_000_000.0


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def store(self, name: str, now: float = T0, **kw) -> tuple[MemoryStore, _Clock]:
        clock = _Clock(now)
        s = MemoryStore(self.dir / name, embedder=None, reranker=None, clock=clock, **kw)
        self.addCleanup(s.close)
        return s, clock


class ClaimHashTests(_Base):
    NOTES = {
        "plain.md": "The depot gate opens with the blue token.\n",
        "custom.md": "---\naliases: [yard]\ncssclasses: wide\n---\nThe yard forklift is serviced in March.\n",
    }

    def forgotten(self) -> tuple[Path, MemoryStore, list[str]]:
        notes = self.dir / "vault"
        notes.mkdir()
        for name, text in self.NOTES.items():
            (notes / name).write_text(text, encoding="utf-8")
        src, clock = self.store("src.db")
        res = _vault.import_(src, notes)
        self.assertTrue(res["applied"])
        ids = sorted(c["id"] for c in res["creates"])
        self.assertEqual(len(ids), 2)
        clock.now = T0 + 10
        for mid in ids:
            self.assertEqual(src.forget(mid, hard=True), 1)
        return notes, src, ids

    def assert_blocked(self, store: MemoryStore, notes: Path, ids: list[str]) -> None:
        res = _vault.import_(store, notes)
        self.assertEqual(res["creates"], [])
        self.assertEqual(sorted(b["id"] for b in res["blocked_forgotten"]), ids)
        self.assertEqual(list(store.export()), [])

    def test_jsonl_roundtrip_into_fresh_db_blocks_forgotten_notes(self):
        notes, src, ids = self.forgotten()
        lines = [json.dumps(r) for r in [*src.export(), *_sync.tombstone_records(src)]]
        for text in ("depot gate", "forklift", str(notes)):
            self.assertNotIn(text, "\n".join(lines))
        for rec in map(json.loads, lines):
            self.assertRegex(rec["claim_hash"], r"^[0-9a-f]{32}$")
        fresh, _ = self.store("fresh.db", T0 + 100)
        fresh.import_(map(json.loads, lines))
        self.assert_blocked(fresh, notes, ids)

    def test_sync_merge_into_fresh_db_and_over_stale_rows_keeps_claims(self):
        notes, src, ids = self.forgotten()
        fresh, _ = self.store("fresh.db", T0 + 100)
        _sync.merge(fresh, _sync.tombstone_records(src))
        self.assert_blocked(fresh, notes, ids)
        # A replica holding the rows without vault metadata can only learn the claim from the peer.
        for name, apply in (("m.db", _sync.merge), ("i.db", MemoryStore.import_)):
            replica, _ = self.store(name, T0 + 100)
            replica.import_([{"id": mid, "scope": "global", "content": f"stale {mid}", "created_at": T0 - 5}
                             for mid in ids])
            apply(replica, _sync.tombstone_records(src))
            self.assert_blocked(replica, notes, ids)

    def test_claim_fills_an_existing_tombstone_and_non_hash_is_dropped(self):
        s, _ = self.store("s.db")
        _sync.merge(s, [{"tombstone": "a", "deleted_at": T0}])
        _sync.merge(s, [{"tombstone": "a", "deleted_at": T0, "claim_hash": "ab" * 16}])
        s.import_([{"tombstone": "b", "deleted_at": T0, "claim_hash": "/home/someone/notes secret text"}])
        got = {t["id"]: t["claim_hash"] for t in s.tombstones()}
        self.assertEqual(got, {"a": "ab" * 16, "b": None})


class MixedTombstoneTests(_Base):
    LEGACY = {"tombstone": "x", "deleted_at": T0 + 180}
    VERSIONED = {"tombstone": "x", "deleted_at": T0 + 110, "row_updated_at": T0 + 100}
    ROW = {"id": "x", "scope": "global", "content": "edited between the two cutoffs",
           "created_at": T0, "updated_at": T0 + 150}

    def test_batch_and_separate_delivery_agree(self):
        deliveries = {
            "batch": [[self.LEGACY, self.VERSIONED]],
            "batch-reversed": [[self.VERSIONED, self.LEGACY]],
            "legacy-first": [[self.LEGACY], [self.VERSIONED]],
            "versioned-first": [[self.VERSIONED], [self.LEGACY]],
        }
        for apply in (_sync.merge, MemoryStore.import_):
            for name, batches in deliveries.items():
                with self.subTest(apply=apply.__name__, order=name):
                    s, _ = self.store(f"{apply.__name__}-{name}.db", T0 + 500)
                    for batch in batches:
                        apply(s, batch)
                    self.assertEqual(s._tombstone_state(s._conn, ["x"])["x"][0], T0 + 180)
                    apply(s, [self.ROW])
                    self.assertIsNone(s.get("x"))

    def test_row_in_same_batch_and_local_row_are_covered(self):
        a, _ = self.store("a.db", T0 + 500)
        _sync.merge(a, [self.ROW, self.LEGACY, self.VERSIONED])
        self.assertIsNone(a.get("x"))
        b, _ = self.store("b.db", T0 + 500)
        _sync.merge(b, [self.ROW])
        self.assertEqual(_sync.merge(b, [self.LEGACY, self.VERSIONED])["forgotten"], 1)
        self.assertIsNone(b.get("x"))
        self.assertEqual(b._tombstone_state(b._conn, ["x"])["x"][0], T0 + 180)


class TombstonePrecedenceTests(_Base):
    def test_local_vault_claim_beats_a_peer_claim_for_a_locally_deleted_row(self):
        notes = self.dir / "vault"
        notes.mkdir()
        (notes / "gate.md").write_text("The depot gate opens with the blue token.\n", encoding="utf-8")
        src, _ = self.store("src.db")
        (mid,) = [c["id"] for c in _vault.import_(src, notes)["creates"]]
        row = next(iter(src.export()))
        peer = {"tombstone": mid, "deleted_at": T0 + 10, "row_updated_at": row["updated_at"],
                "claim_hash": "ab" * 16}
        expected = MemoryStore.vault_claim_hash(row["meta"]["vault_root"], row["content"])
        for apply in (_sync.merge, MemoryStore.import_):
            with self.subTest(apply=apply.__name__):
                s, _ = self.store(f"{apply.__name__}.db", T0 + 100)
                s.import_([row])
                apply(s, [peer])
                self.assertIsNone(s.get(mid))
                self.assertEqual([t["claim_hash"] for t in s.tombstones()], [expected])
                self.assertEqual(_vault.import_(s, notes)["creates"], [])

    def test_versioned_tombstone_never_lowers_a_legacy_cutoff(self):
        legacy = (T0 + 180, None)
        versioned = (T0 + 110, T0 + 100)
        for name, order in (("legacy-first", (legacy, versioned)), ("versioned-first", (versioned, legacy))):
            with self.subTest(order=name):
                s, _ = self.store(f"{name}.db", T0 + 500)
                for at, seen in order:
                    with s._write() as c:
                        s._add_tombstones(c, ["x"], at=at, versions={"x": seen})
                self.assertEqual(s._tombstone_state(s._conn, ["x"])["x"][0], T0 + 180)
        s, _ = self.store("both-legacy.db", T0 + 500)
        for at in (T0 + 180, T0 + 110):
            with s._write() as c:
                s._add_tombstones(c, ["x"], at=at)
        (t,) = s.tombstones()
        self.assertIsNone(t.get("row_updated_at"))
        self.assertEqual(s._tombstone_state(s._conn, ["x"])["x"][0], T0 + 180)


class ScrubSchedulingTests(_Base):
    def test_scrub_runs_after_commit_inside_and_outside_a_transaction(self):
        s, _ = self.store("s.db")
        ids = [s.remember(f"record number {w}").id for w in ("alpha", "bravo", "charlie")]
        in_tx: list[bool] = []
        real = s._scrub_indexes

        def scrub():
            in_tx.append(s._conn.in_transaction)
            real()

        with patch.object(s, "_scrub_indexes", scrub):
            s.forget(ids[0], hard=True)
            self.assertEqual(in_tx, [False])
            with s.transaction():
                s.forget(ids[1], hard=True)
                self.assertEqual(in_tx, [False])
            self.assertEqual(in_tx, [False, False])
            with self.assertRaises(RuntimeError):
                with s.transaction():
                    s.forget(ids[2], hard=True)
                    raise RuntimeError("roll back")
            s.remember("a later unrelated write")
            self.assertEqual(in_tx, [False, False])
        self.assertIsNotNone(s.get(ids[2]))
        self.assertFalse(s._pending_scrub)

    def test_other_threads_rollback_cannot_cancel_a_committed_scrub(self):
        s, _ = self.store("s.db")
        mid = s.remember("record to be erased").id
        committed, other_inside, release = threading.Event(), threading.Event(), threading.Event()
        real_write, me, depth, errors = s._write, threading.get_ident(), [0], []

        def other():
            try:
                committed.wait(10)
                with s.transaction():
                    other_inside.set()
                    release.wait(10)
                    raise KeyError("unrelated rollback")
            except KeyError:
                pass
            except BaseException as exc:  # surfaced below
                errors.append(exc)

        @contextmanager
        def write():
            # Once the deleting transaction has committed, let the other thread open its own
            # before forget() goes on.
            if threading.get_ident() != me:
                with real_write() as c:
                    yield c
                return
            depth[0] += 1
            try:
                with real_write() as c:
                    yield c
            finally:
                depth[0] -= 1
            if depth[0] == 0 and not committed.is_set():
                committed.set()
                self.assertTrue(other_inside.wait(10))

        t = threading.Thread(target=other)
        t.start()
        with patch.object(s, "_write", write), patch.object(s, "_scrub_indexes", wraps=s._scrub_indexes) as scrub:
            try:
                self.assertEqual(s.forget(mid, hard=True), 1)
            finally:
                committed.set()
                release.set()
                t.join(10)
        self.assertEqual(errors, [])
        scrub.assert_called_once()
        self.assertFalse(s._pending_scrub)


class LinkExplicitTests(_Base):
    FIRST = "Priya owns the billing service"
    SECOND = "Priya is on leave through October"

    def hits(self, s: MemoryStore) -> list[str]:
        return [m.content for m in s.recall("billing service", scope="global", k=5, touch=False)]

    def test_private_explicit_entity_does_not_change_global_recall(self):
        s, _ = self.store("e.db", weights=Weights(entity_min_mentions=3))
        first = s.remember(self.FIRST).id
        s.remember(self.SECOND)
        before = self.hits(s)
        self.assertEqual(before, [self.FIRST])
        private = s.remember("Ask @priya about the vault rota", scope="hermes/private").id
        self.assertEqual(self.hits(s), before)
        s.link(private, "Priya", kind="person")
        self.assertEqual(self.hits(s), before)
        s.link(first, "Priya", kind="person")  # an explicit link on a readable row does expand
        self.assertEqual(self.hits(s), [self.FIRST, self.SECOND])

    def test_read_only_recall_keeps_explicit_links_before_index_upgrade(self):
        weights = Weights(entity_min_mentions=3)
        s, _ = self.store("links.db", weights=weights)
        first = s.remember(self.FIRST).id
        s.remember(self.SECOND)
        s.remember("Ask @priya about the vault rota", scope="hermes/private")
        s.link(first, "Priya")
        self.assertEqual(self.hits(s), [self.FIRST, self.SECOND])
        s._conn.execute("DROP INDEX ix_me_explicit")  # v0.8.5 has the column without the index
        s.close()
        for mode in (True, "query_only"):
            with self.subTest(mode=mode):
                reader, _ = self.store("links.db", weights=weights, read_only=mode)
                self.assertEqual(self.hits(reader), [self.FIRST, self.SECOND])

    def test_extracted_explicit_entity_is_recorded_per_link(self):
        s, _ = self.store("x.db")
        a = s.remember("Ping @priya about invoices", scope="a").id
        b = s.remember("Priya joined the team", scope="b").id
        flags = {r[0]: r[1] for r in s._q("SELECT memory_id, explicit FROM memory_entities WHERE entity_key='priya'")}
        self.assertEqual(flags, {a: 1, b: 0})
        s.link(b, "Priya")
        s._link_entities(s._conn, b, "Priya joined the team", T0)  # relinking inferred never downgrades
        self.assertEqual(s._q("SELECT explicit FROM memory_entities WHERE memory_id=?", [b])[0][0], 1)

    def old_database(self) -> Path:
        path = self.dir / "old.db"
        with MemoryStore(path, embedder=None, reranker=None) as s:
            s.remember(self.FIRST)
            s.remember(self.SECOND)
        c = sqlite3.connect(path)
        c.execute("DROP INDEX IF EXISTS ix_me_explicit")
        c.execute("ALTER TABLE memory_entities DROP COLUMN explicit")
        c.commit()
        c.close()
        return path

    @staticmethod
    def columns(s: MemoryStore) -> list[str]:
        return [r[1] for r in s._q("PRAGMA table_info(memory_entities)")]

    def test_existing_database_gains_the_column_without_a_version_bump(self):
        path = self.old_database()
        for _ in range(2):  # idempotent
            with MemoryStore(path, embedder=None, reranker=None) as s:
                self.assertIn("explicit", self.columns(s))
                self.assertEqual(s._q("PRAGMA user_version")[0][0], SCHEMA_VERSION)
                self.assertIn(self.SECOND, self.hits(s))
                s.remember("Zed reviews @priya requests")

    def test_busy_upgrade_is_finished_by_the_first_write(self):
        path = self.old_database()
        blocker = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        with MemoryStore(path, embedder=None, reranker=None, busy_timeout=0) as s:
            self.assertNotIn("explicit", self.columns(s))
            self.assertEqual(self.hits(s), [self.FIRST, self.SECOND])
            blocker.execute("ROLLBACK")
            with self.assertRaises(KeyError):
                with s.transaction():
                    raise KeyError("rolled back")
            self.assertNotIn("explicit", self.columns(s))
            self.assertEqual(self.hits(s), [self.FIRST, self.SECOND])
            s.remember("Ask @priya about Fridays")
            self.assertIn("explicit", self.columns(s))
            self.assertTrue(s._link_explicit)

    def test_interrupted_upgrade_cannot_leave_the_first_write_in_autocommit(self):
        path = self.old_database()
        blocker = sqlite3.connect(path, isolation_level=None)
        self.addCleanup(blocker.close)
        blocker.execute("BEGIN IMMEDIATE")
        with MemoryStore(path, embedder=None, reranker=None, busy_timeout=0) as s:
            blocker.execute("ROLLBACK")
            before = list(s.export())

            def interrupt_upgrade(sql):
                if sql.startswith("ALTER TABLE memory_entities"):
                    s._conn.set_progress_handler(interrupt_once, 1)

            def interrupt_once():
                s._conn.set_progress_handler(None, 0)
                return 1

            s._conn.set_trace_callback(interrupt_upgrade)
            try:
                with self.assertRaisesRegex(sqlite3.OperationalError, "interrupted"):
                    s.remember("The interrupted write must disappear")
            finally:
                s._conn.set_trace_callback(None)
                s._conn.set_progress_handler(None, 0)
            self.assertEqual(list(s.export()), before)
            s.remember("A later write retries the upgrade")
            self.assertIn("explicit", self.columns(s))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file modes")
    def test_read_only_old_database_still_recalls(self):
        path = self.old_database()
        os.chmod(path, 0o444)
        os.chmod(self.dir, 0o555)
        try:
            with MemoryStore(path, embedder=None, reranker=None) as s:
                self.assertEqual(self.hits(s), [self.FIRST, self.SECOND])
        finally:
            os.chmod(self.dir, 0o755)
            os.chmod(path, 0o644)


if __name__ == "__main__":
    unittest.main()
