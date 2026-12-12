"""Check the preview against committed changes to disposable stores."""
import tempfile
import unittest
from pathlib import Path

from teresis import MemoryStore, decisions, handoff
from teresis.schema import _execute_schema


SCOPE = "project/conference"


class ImpactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 1000
        self.store = MemoryStore(Path(tmp.name) / "memory.db", embedder=None, reranker=None, clock=lambda: self.now)
        self.addCleanup(self.store.close)

    def memory(self, text, scope=SCOPE, **kw):
        return self.store.remember(text, scope=scope, **kw).id

    def record(self, text, *groups, scope=SCOPE, **kw):
        subject = self.memory(text, scope, kind="decision", **kw)
        with self.store.transaction() as conn:
            if not decisions.installed(self.store):
                _execute_schema(conn, handoff.SCHEMA + decisions.SCHEMA)
            decisions.record(self.store, scope, subject, list(groups))
        return subject

    def check_change(self, source, replacement, subjects):
        before = decisions.live_states(self.store, [SCOPE])
        writes = self.store._conn.total_changes
        report = decisions.impact(self.store, SCOPE, source, replace_with=replacement)
        self.assertEqual(self.store._conn.total_changes, writes)
        if replacement is None:
            self.assertEqual(self.store.forget(source), 1)
        else:
            self.assertTrue(self.store.supersede(source, replacement))
        after = decisions.live_states(self.store, [SCOPE])
        counts, items = {}, []
        for effect, old, new in (("would_block", True, False), ("would_recover", False, True),
                                 ("still_supported", True, True), ("still_blocked", False, False)):
            ids = sorted(mid for mid in subjects if (before[mid], after[mid]) == (old, new))
            counts[effect] = len(ids)
            items.extend({"id": mid, "effect": effect, "supported": old, "would_support": new} for mid in ids)
        self.assertEqual(report, {"id": source, "replace_with": replacement, "counts": counts,
                                  "total": len(items), "items": items, "more": False, "next_offset": None})
        return report

    def test_replacement_follows_current_receipts_and_pages_by_effect(self):
        original = self.memory("80", key="capacity")
        exact = self.record("Use original certificate", [{"source_id": original}])
        same = self.record("Match floor plan", [{"source_id": original, "rule": "same_text"}])
        floor = self.record("Seat 80", [{"source_id": original, "rule": "at_least", "minimum": 80}])
        source = self.memory("64", key="capacity")
        current = self.record("Use reduced certificate", [{"source_id": source}])
        small = self.record("Seat 50", [{"source_id": source, "rule": "at_least", "minimum": 50}])
        replacement = self.memory("80", key="proposal")
        pages = [decisions.impact(self.store, SCOPE, source, replace_with=replacement, limit=2, offset=i)
                 for i in (0, 2, 4, 2**63 - 1)]
        report = self.check_change(source, replacement, [current, same, floor, small, exact])
        self.assertEqual(report["counts"], {"would_block": 1, "would_recover": 2,
                                            "still_supported": 1, "still_blocked": 1})
        self.assertEqual([p["next_offset"] for p in pages], [2, 4, None, None])
        self.assertEqual([p["more"] for p in pages], [True, True, False, False])
        self.assertEqual([p["items"] for p in pages], [report["items"][i:i + 2] for i in (0, 2, 4, 6)])
        for page in pages:
            self.assertEqual((page["total"], page["counts"]), (5, report["counts"]))

    def test_withdrawal_checks_all_groups_once_per_subject_at_expiry(self):
        source = self.memory("Venue permit")
        permit = {"source_id": source}
        spare = {"source_id": self.memory("Annex permit")}
        temporary = {"source_id": self.memory("Temporary approval", ttl_days=1)}
        repeated = self.record("Main event", [permit, permit], [permit, spare])
        covered = self.record("Reception", [permit], [spare])
        exposed = self.record("Breakfast", [permit], [temporary])
        blocked = self.record("Dinner", [permit, temporary])
        self.now += 86400
        report = self.check_change(source, None, [repeated, covered, exposed, blocked])
        self.assertEqual(report["counts"], {"would_block": 2, "would_recover": 0,
                                            "still_supported": 1, "still_blocked": 1})

    def test_integer_replacements_reject_prefixes_and_overflow(self):
        source = self.memory("12")
        decision = self.record("Use tally", [{"source_id": source, "rule": "at_least", "minimum": -(2**63)}])
        for text in ("12 seats", "+12", "012", "-0", "9223372036854775808",
                     "-9223372036854775809", "-9223372036854775808"):
            with self.subTest(text=text):
                replacement = self.memory(text, key=text)
                report = self.check_change(source, replacement, [decision])
                self.assertIs(report["items"][0]["would_support"], text == "-9223372036854775808")
                source = replacement

    def test_only_live_direct_subjects_in_exact_scope(self):
        old = self.memory("Earlier agreement")
        source = self.record("New agreement", [{"source_id": old}])
        self.store.supersede(old, source)  # A current_id can now point to its own subject.
        term = {"source_id": source}
        other = SCOPE + "/private"
        backup = self.memory("Reserve permit")
        hidden = self.memory("Private source", other)
        self.record("Private plan", [{"source_id": hidden}], scope=other)
        visible = self.record("Public plan", [term], [{"source_id": backup, "rule": "same_text"}])
        self.store.supersede(backup, self.memory("Reserve permit", other))
        self.store.supersede(hidden, source)
        self.record("Indirect plan", [{"source_id": visible}])
        self.record("Expired plan", [term], ttl_days=1)
        self.store.forget(self.record("Deleted plan", [term]))
        self.store.supersede(self.record("Retired plan", [term]), self.memory("Successor"))
        self.now += 86400
        report = self.check_change(source, None, [visible])
        self.assertEqual(report["items"][0]["effect"], "would_block")

    def test_read_only_handoff_uses_one_snapshot_and_clock(self):
        source = self.memory("Day permit", ttl_days=1)
        replacement = self.memory("Evening permit", ttl_days=1)
        task = self.memory("Prepare a room schedule", meta={"private": "notes"})
        with self.store.transaction() as conn:
            _execute_schema(conn, handoff.SCHEMA + decisions.SCHEMA)
            handoff.run(self.store, SCOPE, "owner", "offer_review", {"id": task})
            decisions.record(self.store, SCOPE, task, [[{"source_id": source}]])
            handoff.run(self.store, SCOPE, "worker", "accept", {"id": task})
            handoff.run(self.store, SCOPE, "worker", "submit", {"id": task, "content": "Private draft"})
        ticks = iter([self.now])
        with MemoryStore(self.store.path, read_only=True, embedder=None, reranker=None, clock=lambda: next(ticks)) as ro:
            preview = decisions.impact(ro, SCOPE, source, replace_with=replacement)
            self.assertEqual(ro._conn.total_changes, 0)
        self.assertEqual(preview, self.check_change(source, replacement, [task]))

    def test_plain_store_still_checks_ids_and_page_without_installing(self):
        source = self.memory("Current permit")
        replacement = self.memory("Future permit")
        deleted = self.memory("Revoked permit")
        self.store.forget(deleted)
        expired = self.memory("Past permit", ttl_days=-1)
        old = self.memory("Old permit")
        self.store.supersede(old, source)
        hidden = self.memory("Private permit", SCOPE + "/private")
        writes = self.store._conn.total_changes
        report = decisions.impact(self.store, SCOPE, source, replace_with=replacement, limit=100)
        self.assertEqual(report, {"id": source, "replace_with": replacement, "total": 0,
                                  "counts": {"would_block": 0, "would_recover": 0, "still_supported": 0,
                                             "still_blocked": 0}, "items": [], "more": False, "next_offset": None})
        for invalid in ("", False, "missing", deleted, expired, old, hidden):
            with self.subTest(source=invalid), self.assertRaises(ValueError):
                decisions.impact(self.store, SCOPE, invalid)
            with self.subTest(replacement=invalid), self.assertRaises(ValueError):
                decisions.impact(self.store, SCOPE, source, replace_with=invalid)
        for args in ({"replace_with": source}, {"limit": True}, {"limit": 0}, {"limit": 101},
                     {"limit": 1.5}, {"offset": False}, {"offset": -1}, {"offset": 2**63}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                decisions.impact(self.store, SCOPE, source, **args)
        self.assertFalse(decisions.installed(self.store))
        self.assertEqual(self.store._conn.total_changes, writes)

    def test_unrelated_decisions_do_not_require_a_scan(self):
        source = self.memory("Local permit")
        subject = self.record("Open the hall", [{"source_id": source}])
        spare = self.memory("Separate permit")
        self.store.import_({"id": f"p{i}", "scope": SCOPE, "kind": "decision", "content": f"Plan {i}", "created_at": i}
                           for i in range(3500))
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO decision_terms SELECT id,0,0,?,?,'receipt',NULL FROM memories "
                         "WHERE id GLOB 'p*'", (spare, spare))
        for analyzed in (False, True):
            if analyzed:
                self.store._conn.execute("ANALYZE")
            self.store._conn.set_progress_handler(lambda: 1, 10_000)
            try:
                report = decisions.impact(self.store, SCOPE, source)
            finally:
                self.store._conn.set_progress_handler(None, 0)
            self.assertEqual([item["id"] for item in report["items"]], [subject])
