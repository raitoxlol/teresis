"""Release-blocker fixes: tombstone safety, maintain scrub, replace provenance, entity scope, conflicts speed."""

from __future__ import annotations

import io
import json
import logging
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from teresis import provenance as _prov
from teresis import sync as _sync
from teresis.hermes import TeresisMemoryProvider
from teresis.store import MemoryStore

T0 = 1_750_000_000.0


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


class P4CoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def store(self, name: str, now: float = T0):
        clock = _Clock(now)
        s = MemoryStore(str(Path(self._tmp.name) / name), embedder=None, reranker=None, clock=clock)
        self.addCleanup(s.close)
        return s, clock

    def test_duplicate_save_does_not_advance_updated_at_or_resurrect(self):
        a, ca = self.store("a.db")
        b, cb = self.store("b.db")
        mid = a.remember("The depot code is 4417").id
        _sync.merge(b, list(a.export()))
        ca.now = T0 + 10
        upd = a.get(mid).updated_at
        self.assertEqual(a.remember("The depot code is 4417").status, "duplicate")
        row = a.get(mid)
        self.assertEqual(row.updated_at, upd)
        self.assertEqual(row.access_count, 1)
        cb.now = T0 + 20
        b.forget(mid, hard=True)
        _sync.merge(a, list(b.export()) + _sync.tombstone_records(b))
        self.assertIsNone(a.get(mid))
        self.assertFalse(a.recall("depot code"))

    def test_duplicate_with_higher_importance_still_bumps(self):
        a, ca = self.store("a.db")
        mid = a.remember("Standup is at nine", importance=0.3).id
        ca.now = T0 + 5
        a.remember("Standup is at nine", importance=0.9)
        m = a.get(mid)
        self.assertEqual(m.importance, 0.9)
        self.assertEqual(m.updated_at, T0 + 5)

    def test_maintain_removes_orphan_entities_and_scrubs(self):
        s, c = self.store("m.db")
        s.remember("Zebulonquux owns the [[project:Zorgblatt]] rollout", ttl_days=1)
        self.assertTrue(s._q("SELECT 1 FROM entities"))
        c.now = T0 + 3 * 86400
        with patch.object(s, "_scrub_indexes", wraps=s._scrub_indexes) as sc:
            self.assertEqual(s.maintain()["expired"], 1)
        sc.assert_called()
        self.assertFalse(s._q("SELECT 1 FROM entities"))

    def test_wal_busy_sets_retry_flag_and_retries(self):
        s, _ = self.store("w.db")
        busy = [1]

        class Conn:
            def __init__(self, real):
                self.real = real

            def execute(self, sql, *a):
                if "wal_checkpoint" in sql:
                    cur = self.real.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    cur.fetchall()
                    return self.real.execute(f"SELECT {busy[0]}, 0, 0")
                return self.real.execute(sql, *a)

            def __getattr__(self, n):
                return getattr(self.real, n)

        real = s._conn
        s._conn = Conn(real)
        with self.assertLogs("teresis", level=logging.WARNING) as cm:
            s._scrub_indexes()
        self.assertTrue(any("could not truncate WAL" in m for m in cm.output))
        self.assertTrue(s._wal_scrub_pending)
        busy[0] = 0
        s.remember("anything at all")
        self.assertFalse(s._wal_scrub_pending)
        busy[0] = 1
        s._checkpoint_truncate()
        self.assertTrue(s._wal_scrub_pending)
        busy[0] = 0
        s._conn = real
        s.close()
        self.assertFalse(s._wal_scrub_pending)
        s._conn = real

    def test_jsonl_roundtrip_carries_tombstones_and_blocks_old_backup(self):
        src, c = self.store("src.db")
        mid = src.remember("Secret launch codename is Bluebird").id
        keep = src.remember("Office wifi is on the third floor").id
        old_backup = [json.loads(json.dumps(r)) for r in src.export()]
        c.now = T0 + 50
        src.forget(mid, hard=True)
        from teresis import cli
        out = io.StringIO()
        with redirect_stdout(out):
            with patch.object(cli, "MemoryStore", lambda *a, **k: src), patch.object(src, "close", lambda: None):
                try:
                    cli.main(["export", "--db", str(src.path)])
                except SystemExit:
                    pass
        lines = [json.loads(x) for x in out.getvalue().splitlines() if x]
        tombs = [r for r in lines if "tombstone" in r]
        self.assertEqual([t["tombstone"] for t in tombs], [mid])
        self.assertNotIn("content", tombs[0])
        self.assertEqual([r["id"] for r in lines if "id" in r], [keep])
        self.assertEqual([r["id"] for r in src.export()], [keep])
        fresh, _ = self.store("fresh.db", T0 + 100)
        fresh.import_(lines)
        self.assertTrue(fresh.is_tombstoned(mid))
        fresh.import_(old_backup)
        self.assertIsNone(fresh.get(mid))
        self.assertIsNotNone(fresh.get(keep))

    def test_import_tombstone_prunes_stale_local_row_but_not_newer_edit(self):
        s, c = self.store("p.db")
        a = s.remember("alpha record one").id
        b = s.remember("beta record two").id
        c.now = T0 + 10
        s.update(b, importance=0.9)
        recs = [{"tombstone": a, "deleted_at": T0 + 5, "row_updated_at": T0},
                {"tombstone": b, "deleted_at": T0 + 5, "row_updated_at": T0}]
        s.import_(recs)
        self.assertIsNone(s.get(a))
        self.assertIsNotNone(s.get(b))

    def test_import_legacy_tombstone_keeps_deleted_at_cutoff(self):
        s, c = self.store("l.db")
        a = s.remember("alpha record one").id
        rec = next(s.export())
        s.import_([{"tombstone": a, "deleted_at": T0 + 5}])
        self.assertIsNone(s.get(a))
        self.assertEqual(s._tombstone_state(s._conn, [a])[a][0], T0 + 5)
        old = {**rec, "updated_at": T0 + 3}
        s.import_([old])
        self.assertIsNone(s.get(a))
        s.import_([{**old, "updated_at": T0 + 6}])  # exactly the deleted version: never back
        self.assertIsNone(s.get(a))
        s.import_([{**old, "pinned": True, "updated_at": T0 + 6}])  # a later edit the delete never saw
        self.assertIsNotNone(s.get(a))
        self.assertTrue(s.get(a).pinned)
        # Cutoff was cleared, while the deleted revision hash stays blocked against replay.
        self.assertEqual(s._tombstone_rules(s._conn, [a])[a][0], {})

    def test_hermes_replace_stamps_assistant_provenance(self):
        db = str(Path(self._tmp.name) / "h.db")
        p = TeresisMemoryProvider(config={"db_path": db})
        self.addCleanup(p.shutdown)
        p.initialize("sess-9", hermes_home=self._tmp.name, platform="cli", agent_identity="max")
        old = p._store.remember("User lives in Tokyo", scope=p._user_scope, kind="preference", source="user:cli",
                                meta={"origin": _prov.USER_TYPED, "trust": _prov.trust_of(_prov.USER_TYPED)})
        p.on_memory_write("replace", "user", "User lives in Osaka", {"previous_content": "User lives in Tokyo"})
        new = p._store.recall("Osaka", scope=p._user_scope, k=3)[0]
        self.assertEqual(new.meta["origin"], _prov.ASSISTANT_TOOL)
        self.assertEqual(new.meta["trust"], _prov.trust_of(_prov.ASSISTANT_TOOL))
        self.assertEqual(new.source, "hermes:memory-tool")
        hist = p._store.history(old.id)
        self.assertEqual(hist[0].meta["origin"], _prov.USER_TYPED)
        self.assertEqual(hist[0].source, "user:cli")

    def test_expand_entities_ignores_other_scope_mentions(self):
        s, c = self.store("e.db")
        h = s.remember("Priya owns billing", scope="b")
        s.remember("Priya reviews the invoices", scope="b")
        s.remember("Priya wrote the ledger", scope="a")
        s.remember("Priya joined last year", scope="c")
        head = s.get(h.id)
        head.score = 1.0
        self.assertGreaterEqual(s._q("SELECT mentions FROM entities WHERE key='priya'")[0][0], 2)
        out = s._expand_entities([head], "m.scope=?", ["a"], 5, T0, False)
        self.assertEqual([m.id for m in out], [h.id])
        out = s._expand_entities([head], "m.scope IN (?, ?)", ["a", "c"], 5, T0, False)
        self.assertGreater(len(out), 1)

    def test_superseded_index_used_and_created_on_existing_db(self):
        s, _ = self.store("i.db")
        s.remember("v1 of the thing", key="k")
        s.remember("v2 of the thing", key="k")
        plan = " ".join(str(tuple(r)) for r in s._conn.execute(
            "EXPLAIN QUERY PLAN SELECT id FROM memories WHERE superseded_by=? ORDER BY created_at", ["x"]))
        self.assertIn("ix_mem_superseded", plan)
        path = s.path
        s.close()
        import sqlite3
        raw = sqlite3.connect(str(path))
        raw.execute("DROP INDEX ix_mem_superseded")
        raw.commit()
        raw.close()
        s2 = MemoryStore(str(path), embedder=None, reranker=None)
        self.addCleanup(s2.close)
        self.assertTrue(s2._q("SELECT 1 FROM sqlite_master WHERE name='ix_mem_superseded'"))

    def test_conflicts_equivalent_to_naive_and_fast(self):
        from teresis import text as T
        s, _ = self.store("c.db")
        words = [f"w{i}" for i in range(60)]
        import random
        rng = random.Random(7)
        with s._write() as c:
            for n in range(2000):
                sc = f"s{n % 4}"
                content = " ".join(rng.sample(words, 9)) + f" uniq{n}"
                c.execute(
                    "INSERT INTO memories (id, scope, kind, key, content, tags, meta, importance, pinned, content_hash,"
                    " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [f"id{n:05d}", sc, "fact", f"k{n % 50}" if n % 7 == 0 else None, content, "", "{}", 0.5, 0,
                     T.content_hash(content), T0 + n, T0 + n])
        t = time.perf_counter()
        got = s.conflicts(scope="s1", limit=20, low=0.3, high=0.9)
        fast = time.perf_counter() - t
        rows = [r for r in s._q("SELECT * FROM memories m WHERE m.scope='s1' ORDER BY updated_at DESC LIMIT 2000")]
        ts = [T.term_set(r["content"]) for r in rows]
        naive = []
        for i in range(len(rows)):
            for k in range(i + 1, len(rows)):
                if rows[i]["key"] and rows[i]["key"] == rows[k]["key"]:
                    continue
                j = T.jaccard(ts[i], ts[k])
                if 0.3 <= j < 0.9 and len(ts[i] & ts[k]) >= 2:
                    naive.append((round(j, 3), rows[i]["id"], rows[k]["id"]))
        naive.sort(key=lambda x: -x[0])
        self.assertEqual([(g["similarity"], g["newer"]["id"], g["older"]["id"]) for g in got], naive[:20])
        self.assertLess(fast, 1.0)


if __name__ == "__main__":
    unittest.main()
