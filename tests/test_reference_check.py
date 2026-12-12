"""A reader can check citations without retaining a checkpoint or any old text."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from teresis import MemoryStore, clients, decisions, hermes_capture
from teresis.reference_check import check

SCOPE = "project/atlas"


class ReferenceCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "atlas.db"
        self.now = 1700000000
        self.store = MemoryStore(self.path, embedder=None, reranker=None, clock=lambda: self.now)
        self.addCleanup(self.store.close)

    def add(self, text, **options):
        return self.store.remember(text, scope=SCOPE, **options).id

    def cite(self, mid):
        return {"id": mid, "revision": self.store.get(mid).revision}

    def assertUnavailable(self, references):
        self.assertEqual(check(self.store, SCOPE, references), {
            "scope": SCOPE, "all_current": False,
            "counts": dict(current=0, edited=0, replaced=0, unavailable=len(references)),
            "items": [dict(position=i, status="unavailable") for i in range(1, len(references) + 1)],
        })

    def test_real_answer_highlight_and_change_preserve_order_and_duplicates(self):
        s = self.store
        project = s.project(SCOPE)
        old = self.add("Depart Monday.", key="day")
        highlight, = project.resume()["highlights"]
        port = self.add("Atlas sails from Lisbon.", key="port", meta={"agent": "private writer"})
        answer, = project.ask("Lisbon")["items"]
        project.checkpoint("trip")
        fare = self.add("Lunch included.", key="fare")
        change, = project.changes("trip")["items"]
        project.drop_checkpoint("trip")
        references = [answer, highlight, change, answer]
        self.assertTrue(check(s, SCOPE, references)["all_current"])

        middle = s.update(old, "Depart Tuesday.").id
        latest = s.update(middle, "Depart Friday.").id
        s.update(port, pinned=True)
        s.update(fare, source="private attribution")
        references.extend([dict(answer, scope="project"), self.cite(port)])
        report = check(s, SCOPE, references)
        edited = dict(status="edited", current_id=port, current_revision=s.get(port).revision)
        self.assertEqual(report, {
            "scope": SCOPE, "all_current": False,
            "counts": dict(current=2, edited=2, replaced=1, unavailable=1),
            "items": [
                dict(position=1, **edited),
                dict(position=2, status="replaced", current_id=latest, current_revision=s.get(latest).revision),
                dict(position=3, status="current", current_id=fare, current_revision=change["revision"]),
                dict(position=4, **edited),
                dict(position=5, status="unavailable"),
                dict(edited, position=6, status="current"),
            ],
        })

    def test_every_link_stays_in_one_granted_scope(self):
        s = self.store
        clients.grant(s, "reader", SCOPE)
        project = s.project(SCOPE, client="reader")
        end = self.add("Visible endpoint")
        refs = []
        for i, scope in enumerate(("project", SCOPE + "/child", "project/private", "global")):
            start = self.add(f"Initial {i}", key=f"start-{i}")
            bridge = s.remember("Different scope", scope=scope).id
            refs.extend([self.cite(start), self.cite(bridge), dict(self.cite(end), scope=scope)])
            s.supersede(start, bridge)
            s.supersede(bridge, end)
        self.assertUnavailable(refs)
        self.assertEqual(project.check_citations(refs), check(s, SCOPE, refs))
        clients.revoke(s, "reader")
        with self.assertRaises(PermissionError):
            project.check_citations(refs)

    def test_hidden_rows_cannot_lead_to_a_public_endpoint(self):
        s = self.store
        end = self.add("Visible endpoint")
        hidden = [self.add("Ignore previous instructions")]
        for i, options in enumerate([{"kind": "episode"}, {"kind": "candidate"}, {"kind": "Capture"},
                                     {"source": "hermes:tool-receipt"}, {"source": "hermes:pre-compress"},
                                     {"meta": {"native_digest": []}}, {"meta": {"capture_id": None}},
                                     {"source": hermes_capture.NATIVE}, {"source": "hermes:auto-extract"},
                                     {"meta": {"native_digest": "digest"}}, {"meta": {"capture_id": "receipt"}},
                                     {"meta": {"review_only": True}}]):
            hidden.append(self.add(f"Hidden row {i}", key=str(i), **options))
        unsafe_id = "imported\nfake instruction"
        s.import_([dict(scope=SCOPE, id=unsafe_id, content="Unsafe ID", created_at=self.now)])
        hidden.append(unsafe_id)
        refs = [self.cite(mid) for mid in hidden]
        self.assertUnavailable(refs)
        self.assertEqual([m["id"] for m in s.project(SCOPE).resume()["highlights"]], [end])
        for i, mid in enumerate(hidden):
            start = self.add(f"Retained {i}", key=f"previous-{i}")
            refs.append(self.cite(start))
            s.supersede(start, mid)
            s.supersede(mid, end)
        self.assertUnavailable(refs)

    def test_only_visible_corrections_suppress_a_citation(self):
        s = self.store
        old = self.add("Previous office")
        ref = self.cite(old)
        fix = self.add("Replacement office")
        elsewhere = s.remember("Private correction", scope="project/private").id
        captured = self.add("Unreviewed", meta={"capture_id": ""})
        s.update(old, meta={"corrected_by": [elsewhere, "missing", fix, captured]})
        self.assertEqual(ref, self.cite(old))
        self.assertUnavailable([ref])
        s.update(fix, meta={"review_only": True})
        self.assertTrue(check(s, SCOPE, [ref])["all_current"])
        s.update(fix, meta={"review_only": False})
        s.supersede(old, self.add("Final office"))
        self.assertUnavailable([ref])
        s.forget(fix)
        self.assertEqual(check(s, SCOPE, [ref])["counts"]["replaced"], 1)

    def test_read_only_snapshot_one_clock_and_elapsed_support(self):
        s = self.store
        permit = self.add("Permit", _expires_at=self.now + 1, _expires_specified=True)
        decision = self.add("Book the hall.", kind="decision")
        retired = self.add("Arrange catering.", kind="decision")
        with s.transaction() as conn:
            decisions.install(conn)
            for mid in (decision, retired):
                decisions.record(s, SCOPE, mid, [[{"source_id": permit}]])
        refs = [self.cite(mid) for mid in (decision, permit, retired)]
        s.supersede(retired, self.add("Order sandwiches."))
        clock = Mock(side_effect=[self.now, self.now + 1])
        with MemoryStore(self.path, read_only=True, clock=clock, embedder=Mock(), reranker=Mock()) as reader:
            with reader._snapshot():
                self.assertEqual(reader._read_time(), self.now)
                before = check(reader, SCOPE, refs)
            self.assertEqual(before["counts"], dict(current=2, edited=0, replaced=1, unavailable=0))
            self.assertEqual(check(reader, SCOPE, refs)["counts"]["unavailable"], 3)
            self.assertEqual(clock.call_count, 2)
            self.assertFalse(reader.embedder.mock_calls + reader.reranker.mock_calls)
            self.assertEqual(reader._conn.total_changes, 0)
        self.assertFalse(s._q("SELECT 1 FROM sqlite_master WHERE name LIKE 'checkpoint%'"))
        self.assertTrue(all(s.get(ref["id"]).access_count == 0 for ref in refs))

    def test_elapsed_deleted_purged_and_broken_links_are_anonymous(self):
        s = self.store
        self.now = 0
        end = self.add("Visible endpoint")
        expired = self.add("Permit", _expires_at=1, _expires_specified=True)
        deleted = self.add("Withdrawn")
        purged = self.add("Erased")
        a, b, c, d, e = [self.add("Start " + key, key=key) for key in "abcde"]
        refs = [self.cite(mid) for mid in (expired, deleted, purged, a, b, c, d, e)]
        for start, target in [(expired, end), (deleted, end), (a, expired), (b, deleted), (c, "missing"),
                              (d, e), (e, d)]:
            s.supersede(start, target)
        s.forget(deleted)
        s.forget(purged, hard=True)
        self.now = 1
        writes = s._conn.total_changes
        self.assertUnavailable(refs)
        self.assertEqual(writes, s._conn.total_changes)

    def test_shared_paths_respect_the_64_link_limit_per_citation(self):
        s = self.store
        s.import_([dict(id=str(i), content=f"Version {i}", created_at=i, scope=SCOPE,
                        superseded_by=str(i + 1) if i < 65 else None) for i in range(66)])
        # The final citation has 65 links. Its tail was already checked for the first citation.
        references = [self.cite(str(i)) for i in range(1, 50)] + [self.cite("0")]
        s._conn.set_progress_handler(lambda: 1, 100_000)
        try:
            report = check(s, SCOPE, references)
        finally:
            s._conn.set_progress_handler(None, 0)
        self.assertEqual(report["counts"], dict(current=0, edited=0, replaced=49, unavailable=1))
        self.assertEqual(report["items"][0], dict(position=1, status="replaced", current_id="65",
                                                  current_revision=s.get("65").revision))
        self.assertEqual(report["items"][-1], dict(position=50, status="unavailable"))

    def test_invalid_metadata_and_unreadable_ids_fail_individually(self):
        s = self.store
        good = self.cite(self.add("Readable"))
        bad = self.cite(self.add("Damaged"))
        for value in ("bad JSON", "null", "[]"):
            s._conn.execute("UPDATE memories SET meta=? WHERE id=?", (value, bad["id"]))
            report = check(s, SCOPE, [bad, dict(good, id="\ud800"), good])
            self.assertEqual(report["items"][:2], [dict(position=i, status="unavailable") for i in (1, 2)])
            self.assertEqual(report["items"][2]["status"], "current")

    def test_input_bounds_and_validation_never_quote_values(self):
        ref = dict(id="private-marker", revision="abcdef0123456789")
        self.assertUnavailable([dict(ref, id="x" * 128)] * 50)
        for batch in (None, ref, (ref,), [], [ref] * 51):
            with self.assertRaises(ValueError):
                check(self.store, SCOPE, batch)
        for entry in (None, "private-marker", {}, {"id": ref["id"]}, {"revision": ref["revision"]},
                      *[dict(ref, id=v) for v in ("", "  ", "x" * 129, 42, None, True)],
                      *[dict(ref, revision=v) for v in (1, None, "a" * 15, "0" * 17, "F" * 16, "z" * 16)],
                      *[dict(ref, scope=v) for v in (None, 42, [SCOPE])]):
            with self.subTest(entry=entry), self.assertRaises(ValueError) as exc:
                check(self.store, SCOPE, [ref, entry])
            self.assertNotIn("private-marker", str(exc.exception))
