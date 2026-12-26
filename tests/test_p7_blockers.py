"""Practical 7 review blockers: sync scope isolation, no-op updates, named tombstone versions,
multi-scope tombstones, lifecycle past peer metadata edits, and vault replacement races."""

from __future__ import annotations

import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from teresis import sync as _sync
from teresis import vault as V
from teresis.store import MemoryStore, RevisionConflict

T0 = 1_750_000_000.0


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
    def dump(src: MemoryStore) -> list[dict]:
        return list(src.export()) + _sync.tombstone_records(src)

    def ship(self, src: MemoryStore, dst: MemoryStore, **kw):
        return _sync.merge(dst, self.dump(src), **kw)


class SyncScopeMismatch(_Case):
    def test_conflicting_scope_applies_nothing(self):
        for name, delta in (("newer", 100), ("older", -100)):
            with self.subTest(name):
                a = self.store(f"{name}.db")
                mid = a.remember("The shared notice is on the board", scope="global").id
                (rec,) = a.export()
                crafted = {**rec, "scope": "hermes/private", "content": "The private PIN is 9911",
                           "updated_at": rec["updated_at"] + delta, "deleted_at": T0 + 200,
                           "superseded_by": "f" * 16, "superseded_at": T0 + 200}
                counts = _sync.merge(a, [crafted])
                self.assertEqual((counts["updated"], counts["skipped"]), (0, 1), counts)
                (after,) = a.export()
                self.assertEqual(after, rec)
                self.assertEqual(a.recall("private PIN 9911", scope="global"), [])


class NoOpUpdate(_Case):
    def test_unchanged_values_write_nothing(self):
        s = self.store("s.db")
        mid = s.remember("The kiln is fired on Fridays", tags=["a", "b"], meta={"n": 1}, source="me").id
        before = s.get(mid)
        self.clock.now = T0 + 50
        changes = s._conn.total_changes
        for kw in ({"pinned": False}, {"importance": before.importance}, {"kind": before.kind},
                   {"source": "me"}, {"expires_at": None}, {"tags": ["a", "b"]}, {"meta": {"n": 1}}, {"meta": {}},
                   {"content": before.content, "pinned": False}):
            self.assertEqual(s.update(mid, expected_revision=before.revision, **kw).status, "updated")
        self.assertEqual(s._conn.total_changes, changes)
        self.assertEqual(s.get(mid), before)
        with self.assertRaises(RevisionConflict):
            s.update(mid, pinned=False, expected_revision="0" * 16)

    def test_each_real_change_is_written(self):
        s = self.store("s.db")
        mid = s.remember("The kiln is fired on Fridays", meta={"n": 1}).id
        for i, kw in enumerate(({"pinned": True}, {"importance": 0.9}, {"source": "you"},
                                {"expires_at": T0 + 9999}, {"tags": ["x"]}, {"meta": {"n": True}},
                                {"kind": "preference"}), 1):
            self.clock.now = T0 + i * 10
            s.update(mid, **kw)
            self.assertEqual(s.get(mid).updated_at, T0 + i * 10, kw)

    def test_noop_does_not_outlive_a_peer_forget(self):
        a, b = self.store("a.db"), self.store("b.db")
        mid = a.remember("The depot code is 4417").id
        self.ship(a, b)
        self.clock.now = T0 + 10
        a.forget(mid, hard=True)
        self.clock.now = T0 + 20
        b.update(mid, pinned=False)
        self.ship(a, b)
        self.assertIsNone(b.get(mid))


class NamedVersionsTravel(_Case):
    # A numeric code alone can occur by chance in a hexadecimal revision ID.
    DEPOT_CODE = "QZ4417"

    def forgotten(self):
        """A forgets a row; ``stale`` is that exact version carrying a later timestamp."""
        a = self.store("a.db")
        mid = a.remember(f"The depot code is {self.DEPOT_CODE}").id
        (rec,) = a.export()
        revision = a.get(mid).revision
        self.clock.now = T0 + 10
        a.forget(mid, hard=True)
        return a, mid, revision, {**rec, "updated_at": T0 + 500}

    def test_delete_records_revision_without_text(self):
        a, mid, revision, _ = self.forgotten()
        self.assertEqual(a.tombstones()[0]["revisions"], [revision])
        (tomb,) = _sync.tombstone_records(a)
        self.assertEqual(tomb["revisions"], [revision])
        self.assertNotIn(self.DEPOT_CODE, repr(tomb))

    def test_relay_forwards_names_and_blocks_the_version(self):
        a, mid, revision, stale = self.forgotten()
        relay, c = self.store("relay.db"), self.store("c.db")
        self.ship(a, relay)
        self.assertEqual(relay.tombstones()[0]["revisions"], [revision])
        _sync.merge(relay, [stale])
        self.assertIsNone(relay.get(mid))
        self.assertEqual(relay.import_([stale]), 0)
        self.assertTrue(relay.is_tombstoned(mid))
        _sync.merge(c, [stale])
        self.ship(relay, c)
        self.assertIsNone(c.get(mid))
        _sync.merge(c, [stale])
        self.assertIsNone(c.get(mid))

    def test_jsonl_restore_keeps_names(self):
        a, mid, revision, stale = self.forgotten()
        fresh, held = self.store("fresh.db"), self.store("held.db")
        held.import_([stale])
        self.assertEqual(fresh.import_([stale, *_sync.tombstone_records(a)]), 0)
        self.assertEqual(fresh.tombstones()[0]["revisions"], [revision])
        held.import_(_sync.tombstone_records(a))
        self.assertIsNone(held.get(mid))

    def test_flagged_tombstone_still_covers_older_versions(self):
        a, peer = self.store("a.db"), self.store("peer.db")
        mid = a.remember("The depot code is 4417").id
        self.ship(a, peer)
        self.clock.now = T0 + 10
        a.update(mid, pinned=True)
        a.forget(mid, hard=True)
        self.ship(a, peer)
        self.assertIsNone(peer.get(mid))

    def test_revisions_are_unioned(self):
        s = self.store("s.db")
        mid = "c" * 16
        for rev in ("b" * 16, "a" * 16):
            _sync.merge(s, [{"tombstone": mid, "deleted_at": T0, "row_updated_at": T0, "revisions": [rev]}])
        self.assertEqual(s.tombstones()[0]["revisions"], ["a" * 16, "b" * 16])

    def test_old_tombstone_table_gains_the_column(self):
        s = self.store("s.db")
        with s._write() as c:
            c.execute(s._TOMBSTONES_DDL)
            c.execute("INSERT INTO tombstones VALUES ('old', ?, NULL)", [T0])
        self.assertEqual(s._tombstone_state(s._conn, ["old"])["old"], (T0, None, frozenset()))
        mid = s.remember("The depot code is 4417").id
        s.forget(mid, hard=True)
        self.assertEqual(len(s.tombstones()), 2)


class MultiScopeTombstones(_Case):
    MID = "d" * 16

    def tomb(self, scope: str) -> dict:
        return {"tombstone": self.MID, "deleted_at": T0 + 10, "row_updated_at": T0, "scope": scope}

    def row(self, scope: str) -> dict:
        return {"id": self.MID, "scope": scope, "kind": "fact", "content": f"fact in {scope}",
                "created_at": T0, "updated_at": T0}

    def test_slices_merge_on_a_relay(self):
        for way in ("merge-separate", "merge-batch", "import"):
            with self.subTest(way):
                relay = self.store(f"{way}.db")
                slices = [self.tomb("project/a"), self.tomb("project/b")]
                if way == "merge-separate":
                    for t in slices:
                        _sync.merge(relay, [t])
                elif way == "merge-batch":
                    _sync.merge(relay, slices)
                else:
                    relay.import_(slices)
                (t,) = relay.tombstones()
                self.assertEqual(_sync._tomb_scopes(t["scope"]), ["project/a", "project/b"])
                for scope in ("project/a", "project/b"):
                    peer = self.store(f"{way}-{scope[-1]}.db")
                    _sync.merge(peer, [self.row(scope)])
                    path = self.tmp / "scoped.bundle"
                    _sync.export_bundle(relay, path, "pw", [scope])
                    _sync.merge(peer, _sync.read_bundle(path, "pw"))
                    self.assertIsNone(peer.get(self.MID), scope)

    def test_jsonl_restore_blocks_every_listed_scope(self):
        multi = self.tomb(_sync._scope_field(["project/a", "project/b"]))
        for scope in ("project/a", "project/b"):
            with self.subTest(scope):
                s = self.store(f"r-{scope[-1]}.db")
                self.assertEqual(s.import_([multi, self.row(scope)]), 0)
                self.assertEqual(s.import_([self.row(scope)]), 0)
                held = self.store(f"h-{scope[-1]}.db")
                held.import_([self.row(scope)])
                held.import_([multi])
                self.assertIsNone(held.get(self.MID))

    def test_unscoped_stored_tombstone_stays_unscoped(self):
        s = self.store("u.db")
        _sync.merge(s, [{"tombstone": self.MID, "deleted_at": T0}])
        _sync.merge(s, [self.tomb("project/a")])
        self.assertIsNone(s.tombstones()[0].get("scope"))


class PeerMetadataEdit(_Case):
    def pair(self):
        a, b = self.store("a.db"), self.store("b.db")
        old = a.remember("The staging port is 4400", scope="project/x", key="port").id
        self.ship(a, b)
        return a, b, old

    def test_correction_syncs_past_a_later_pin(self):
        a, b, old = self.pair()
        self.clock.now = T0 + 10
        new = a.remember("The staging port is 6600", scope="project/x", key="port").id
        self.clock.now = T0 + 20
        b.update(old, pinned=True)
        dry = self.ship(a, b, dry_run=True)
        self.assertIsNone(b.get(new))
        counts = self.ship(a, b)
        self.assertEqual(counts, dry)
        self.assertEqual((counts["inserted"], counts["updated"]), (1, 1), counts)
        self.assertEqual(b.get(old).superseded_by, new)
        self.assertEqual(b.get(old).updated_at, T0 + 20)
        self.assertTrue(b.get(old).pinned)
        self.assertEqual([m.id for m in b.recall("staging port", scope="project/x")], [new])
        self.ship(b, a)
        self.assertEqual([m.id for m in a.recall("staging port", scope="project/x")], [new])

    def test_new_row_listed_before_the_old_one(self):
        a, b, old = self.pair()
        self.clock.now = T0 + 10
        new = a.remember("The staging port is 6600", scope="project/x", key="port").id
        self.clock.now = T0 + 20
        b.update(old, pinned=True)
        _sync.merge(b, list(reversed(self.dump(a))))
        self.assertEqual([m.id for m in b.recall("staging port", scope="project/x")], [new])

    def test_soft_delete_syncs_past_a_later_pin(self):
        a, b, old = self.pair()
        self.clock.now = T0 + 10
        a.forget(old)
        self.clock.now = T0 + 20
        b.update(old, pinned=True)
        self.ship(a, b)
        self.assertEqual(b.get(old).deleted_at, T0 + 10)
        self.assertEqual(b.get(old).updated_at, T0 + 20)
        self.assertEqual(b.recall("staging port", scope="project/x"), [])

    def test_opposing_replacements_do_not_form_a_loop(self):
        a, b, old = self.pair()
        self.clock.now = T0 + 10
        new = a.remember("The staging port is 6600", scope="project/x", key="port").id
        self.ship(a, b)
        (rec,) = [r for r in a.export() if r["id"] == new]
        _sync.merge(b, [{**rec, "superseded_by": old, "superseded_at": T0 + 5, "updated_at": T0 + 5}])
        self.assertIsNone(b.get(new).superseded_by)


class VaultReplaceRaces(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.note = self.root / "a.md"
        self.note.write_text("original")

    def race(self, fail: int | None) -> tuple[str, dict[str, str]]:
        """A save recreates the note just as the new text is installed (after the preflight probe);
        ``fail`` breaks every link from then on."""
        real = os.link
        installing = []

        def link(src, dst, **kw):
            if dst == "a.md":
                if str(src).endswith(".teresis-tmp"):
                    installing.append(True)
                    self.note.write_text("fresh save")
                if fail is not None and installing:
                    raise OSError(fail, os.strerror(fail))
            return real(src, dst, **kw)

        with mock.patch.object(V.os, "link", link), self.assertRaises(V.Refused) as cm:
            V._write_if_changed(self.root, self.note, "replacement", "original")
        return str(cm.exception), {p.name: p.read_text() for p in self.root.iterdir()}

    def test_fresh_save_wins_and_previous_copy_stays(self):
        for fail in (None, errno.EPERM, errno.EOPNOTSUPP):
            with self.subTest(fail=fail):
                for f in self.root.iterdir():
                    f.unlink()
                self.note.write_text("original")
                reason, files = self.race(fail)
                self.assertEqual(files.pop("a.md"), "fresh save")
                ((bak, text),) = files.items()
                self.assertTrue(bak.endswith(".teresis-bak"), bak)
                self.assertEqual(text, "original")
                self.assertIn(str(self.root / bak), reason)


class JsonlReverseLifecycle(unittest.TestCase):
    def test_reverse_jsonl_import_supersedes_without_dual_active(self):
        with tempfile.TemporaryDirectory() as td:
            clk = [1_800_000_000.0]
            a = MemoryStore(f"{td}/a.db", embedder=None, reranker=None, clock=lambda: clk[0])
            b = MemoryStore(f"{td}/b.db", embedder=None, reranker=None, clock=lambda: clk[0])
            try:
                old = a.remember("Casey lives in Paris", scope="user", key="casey.city").id
                b.import_(a.export())
                clk[0] += 10
                new = a.update(old, "Casey lives in Lisbon").id
                clk[0] += 10
                b.update(old, pinned=True)
                b.import_(a.export())
                self.assertEqual(b.get(old).superseded_by, new)
                self.assertEqual([m.content for m in b.recall("Casey lives", scope="user", touch=False)],
                                 ["Casey lives in Lisbon"])
            finally:
                a.close()
                b.close()


if __name__ == "__main__":
    unittest.main()
