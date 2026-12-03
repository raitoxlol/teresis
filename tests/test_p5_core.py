"""Dogfood and round 4 gaps: CLI provenance, HTTP 403, sync delete order and named versions,
revision coverage, stemmed forget-by-query, and recall at scale."""

from __future__ import annotations

import hashlib
import io
import json
import statistics
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path

from teresis import cli, receipt
from teresis import sync as _sync
from teresis.http import make_handler
from teresis.mcp import Server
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

    def store(self, name: str = "m.db", clock=None) -> MemoryStore:
        kw = {"clock": clock} if clock else {}
        s = MemoryStore(str(self.tmp / name), embedder=None, reranker=None, **kw)
        self.addCleanup(s.close)
        return s

    @staticmethod
    def rec(mid: str, content: str, updated: float = T0, **kw) -> dict:
        return {"id": mid, "scope": "global", "kind": "fact", "content": content,
                "created_at": updated, "updated_at": updated, **kw}


class CliUpdateProvenance(_Case):
    def setUp(self):
        super().setUp()
        s = self.store()
        self.mid = s.remember("The deploy runs on Friday", source="mcp",
                              meta={"origin": "assistant-tool", "trust": "assistant", "agent": "codex"}).id

    def update(self, *args: str) -> dict:
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["--db", str(self.tmp / "m.db"), "--json", "update", *args]) or 0, 0)
        return json.loads(out.getvalue())

    def test_new_text_is_attributed_to_the_person(self):
        new = self.update(self.mid, "The deploy runs on Thursday")["id"]
        s = self.store()
        _, data = receipt.explain(s, [new])
        got = data["receipts"][0]
        self.assertEqual((got["origin"], got["trust"], got["said"], got["agent"]),
                         ("user-explicit-tool", "human", "saved from the command line", None))

    def test_metadata_only_and_same_text_keep_provenance(self):
        for args in ((self.mid, "--importance", "0.9"), (self.mid, "The deploy runs on Friday", "--pin")):
            self.assertEqual(self.update(*args)["id"], self.mid)
            m = self.store().get(self.mid)
            self.assertEqual((m.meta["origin"], m.meta["trust"], m.agent), ("assistant-tool", "assistant", "codex"))


class HttpPermission(_Case):
    def test_permission_error_is_403(self):
        server = Server(self.store(), "hermes/ops")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(server, None))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        req = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_address[1]}/tools/memory_recall",
            data=json.dumps({"query": "code", "scope": "hermes/other"}).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=10)
        with caught.exception as err:
            self.assertEqual(err.code, 403)
            self.assertIn("outside this server's scopes", json.loads(err.read())["error"])


class SyncDeleteOrder(_Case):
    def replacement(self, updated: float, dry_run: bool = False):
        s = self.store(f"{updated}-{dry_run}.db")
        _sync.merge(s, [self.rec("a" * 16, "The editor is Vim", T0, key="user.editor")])
        counts = _sync.merge(s, [{"tombstone": "a" * 16, "deleted_at": T0 + 10, "scope": "global"},
                                 self.rec("b" * 16, "The editor is Helix", updated, key="user.editor")],
                             dry_run=dry_run)
        return s, counts

    def test_doomed_keyed_row_does_not_block_its_replacement(self):
        for updated in (T0, T0 - 50):
            s, counts = self.replacement(updated)
            self.assertEqual((counts["inserted"], counts["forgotten"], counts["skipped"], counts["superseded"]),
                             (1, 1, 0, 0), counts)
            self.assertIsNone(s.get("a" * 16))
            self.assertTrue(s.is_tombstoned("a" * 16))
            self.assertIsNone(s.get("b" * 16).superseded_by)

    def test_dry_run_reports_the_same_and_writes_nothing(self):
        s, counts = self.replacement(T0, dry_run=True)
        self.assertEqual((counts["inserted"], counts["forgotten"], counts["skipped"]), (1, 1, 0), counts)
        self.assertIsNotNone(s.get("a" * 16))
        self.assertIsNone(s.get("b" * 16))
        self.assertFalse(s.tombstones())


class SyncNamedVersions(_Case):
    MID = "c" * 16

    def seeded(self, name: str = "m.db") -> MemoryStore:
        s = self.store(name)
        _sync.merge(s, [self.rec(self.MID, "The code is 4417", T0)])
        return s

    def tomb(self, at: float = T0 + 10, **kw) -> dict:
        return {"tombstone": self.MID, "deleted_at": at, "scope": "global", **kw}

    def test_unnamed_version_is_kept(self):
        s = self.seeded()
        counts = _sync.merge(s, [self.tomb(revisions=["0" * 16])])
        self.assertEqual((counts["forgotten"], counts["kept_newer"]), (0, 1))
        self.assertIsNotNone(s.get(self.MID))
        self.assertFalse(s.is_tombstoned(self.MID))

    def test_current_revision_is_deleted_even_past_the_cutoff(self):
        for field in ("revision", "revisions"):
            s = self.seeded(f"{field}.db")
            rev = s.get(self.MID).revision
            counts = _sync.merge(s, [self.tomb(T0 - 100, **{field: rev if field == "revision" else [rev]})])
            self.assertEqual(counts["forgotten"], 1, field)
            self.assertIsNone(s.get(self.MID))
            _sync.merge(s, [self.rec(self.MID, "The code is 4417", T0)])  # the stored tombstone blocks it
            self.assertIsNone(s.get(self.MID))

    def test_older_formats_count_only_up_to_the_cutoff(self):
        for i in range(3):
            s = self.seeded(f"{i}.db")
            old = s.get(self.MID).legacy_revisions
            rev = old[min(i, len(old) - 1)]
            _sync.merge(s, [self.tomb(T0 - 100, revision=rev)])
            self.assertIsNotNone(s.get(self.MID), "an older format outranked a later write")
            _sync.merge(s, [self.tomb(revision=rev)])
            self.assertIsNone(s.get(self.MID))

    def test_tombstones_apply_independently(self):
        s = self.seeded()
        _sync.merge(s, [self.tomb(revision="0" * 16), self.tomb()])  # the unnamed one covers by cutoff
        self.assertIsNone(s.get(self.MID))

    def test_without_names_the_cutoff_rules(self):
        s = self.seeded()
        _sync.merge(s, [self.tomb(T0 - 1)])
        self.assertIsNotNone(s.get(self.MID))
        _sync.merge(s, [self.tomb(T0 + 1, revisions=[])])
        self.assertIsNone(s.get(self.MID))

    def test_named_record_in_the_same_batch_stays_forgotten(self):
        record = self.rec(self.MID, "The code is 4417", T0)
        probe = self.seeded("probe.db")
        rev = probe.get(self.MID).revision
        s = self.store("fresh.db")
        _sync.merge(s, [self.tomb(T0 - 100, revision=rev), record])
        _sync.merge(s, [record])
        self.assertIsNone(s.get(self.MID))

    def test_unnamed_newer_record_in_the_same_batch_survives(self):
        s = self.store("fresh.db")
        _sync.merge(s, [self.tomb(T0 - 100, revision="0" * 16), self.rec(self.MID, "The code is 9000", T0)])
        self.assertEqual(s.get(self.MID).content, "The code is 9000")


def _digest(parts: list) -> str:
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class Revisions(_Case):
    def test_all_three_older_formats(self):
        s = self.store()
        mid = s.remember("The shed key is blue", tags=["home"], importance=0.123456,
                         meta={"origin": "assistant-tool", "trust": "assistant", "agent": "codex",
                               "author": "sam"}, ttl_days=3).id
        m = s.get(mid)
        base = [mid, "global", "fact", "", "The shed key is blue", ["home"], False, "", False]
        who = ["assistant-tool", "assistant", "codex"]
        expected = (_digest(base), _digest(base + [0.1235, who]), _digest(base + [(0.123456).hex(), who]))
        self.assertEqual(m.legacy_revisions, expected)
        self.assertEqual(m.legacy_revision, expected[0])
        self.assertNotIn(m.revision, expected)

    def test_expiry_and_author_invalidate_a_revision(self):
        s = self.store()
        mid = s.remember("The shed key is blue").id
        for change in ({"expires_at": s.clock() + 3600}, {"expires_at": s.clock() + 7200},
                       {"meta": {"author": "sam"}}, {"meta": {"author": "alex"}}, {"expires_at": None}):
            old = s.get(mid).revision
            s.update(mid, **change)
            self.assertNotEqual(s.get(mid).revision, old, change)
            with self.assertRaises(RevisionConflict):
                s.update(mid, importance=0.9, expected_revision=old)


class ForgetByStemmedQuery(_Case):
    def test_generic_words_in_any_form_never_delete(self):
        s = self.store()
        mid = s.remember("The upload script places nightly archives remotely").id
        server = Server(s)
        for query in ("places remotely", "nightly archives", "remotely placed entries"):
            _, data = server.call_tool("memory_forget", {"query": query, "confirm": True})
            self.assertEqual(data["forgotten"], 0, query)
            self.assertIsNotNone(s.get(mid), query)
        _, data = server.call_tool("memory_forget", {"query": "upload script", "confirm": True})
        self.assertEqual(data["forgotten"], 1)


class RecallCaches(_Case):
    QUERY = "orchid greenhouse"

    def scores(self, s: MemoryStore) -> list[tuple[str, float]]:
        return [(m.content, m.score) for m in s.recall(self.QUERY, scope="project/a", k=5, touch=False)]

    def fresh_scores(self, clock) -> list[tuple[str, float]]:
        return self.scores(self.store(clock=clock))

    def test_writes_expiry_and_rollbacks_never_leave_stale_statistics(self):
        clock = _Clock(T0)
        s = self.store(clock=clock)
        s.remember("Orchid shelf is in the hall", scope="project/a")
        s.remember("The greenhouse door sticks", scope="project/a")
        s.remember("Greenhouse heater is rented until spring", scope="project/a", ttl_days=1)
        first = self.scores(s)
        self.assertEqual(first, self.fresh_scores(clock))
        clock.now += 60
        self.assertEqual(self.scores(s), self.fresh_scores(clock))
        other = self.store(clock=clock)  # another connection writes
        other.remember("Orchid food is under the sink and the orchid pots are stacked", scope="project/a")
        self.assertEqual(self.scores(s), self.fresh_scores(clock))
        before = self.scores(s)
        with self.assertRaises(RuntimeError), s.atomic_write():
            s.remember("Orchid orchid greenhouse greenhouse delivery note", scope="project/a")
            self.assertNotEqual(self.scores(s), before)
            raise RuntimeError("roll back")
        self.assertEqual(self.scores(s), before)
        clock.now += 2 * 86400  # the rented heater expires without any write
        after = self.scores(s)
        self.assertEqual(after, self.fresh_scores(clock))
        self.assertNotIn("Greenhouse heater is rented until spring", [c for c, _ in after])

    def test_hard_forget_empties_the_caches(self):
        s = self.store()
        mid = s.remember("Orchid shelf is in the hall", scope="project/a").id
        self.assertTrue(self.scores(s))
        self.assertTrue(s._term_cache._rows)
        s.forget(mid, hard=True)
        self.assertFalse(s._term_cache._rows)
        self.assertFalse(s._stats_cache)

    def test_linked_rows_are_capped_and_a_correction_beyond_the_cap_still_demotes(self):
        s = self.store()
        old, fix = "0" * 16, "f" * 16
        recs = [self.rec(f"{i:016x}", f"Orchid log {i} for [[project:Zorgblatt]]", T0) for i in range(200)]
        recs[0]["meta"] = {"corrected_by": fix}
        recs.append(self.rec(fix, "[[project:Zorgblatt]] moved elsewhere", T0))
        _sync.merge(s, recs)
        # A token budget returns every scored row: the 60 best matches, then at most 60 linked rows
        # and the correction, which sorts after the cap.
        got = {m.id: m.score for m in s.recall("orchid log", budget_tokens=10**6, touch=False)}
        self.assertEqual(len(got), 121)
        self.assertIn(fix, got)
        self.assertLess(got[old], got[fix])


class RecallAtScale(_Case):
    def test_8000_matching_rows_recall_under_600ms(self):
        s = self.store()
        now = s.clock()
        _sync.merge(s, [self.rec(
            f"{i:016x}", f"Orchid greenhouse potting log entry {i}: tray {i % 97} moved to bench {i % 13} "
            f"by crew {i % 31} after the morning check", now - 3600, scope="project/a") for i in range(8000)])
        times = []
        for _ in range(5):
            start = time.perf_counter()
            got = s.recall("orchid greenhouse potting", scope="project/a", k=8)
            times.append(time.perf_counter() - start)
            self.assertEqual(len(got), 8)
        self.assertLess(statistics.median(times), 0.6, [round(t, 3) for t in times])


if __name__ == "__main__":
    unittest.main()
