"""A live support queue is distinct from the historical recheck log."""
import json
import unittest

from teresis import MemoryStore, clients, decisions, evidence
from teresis.mcp import Server


SCOPE = "project/catering"


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.now = 50
        self.store = MemoryStore(":memory:", clock=lambda: self.now)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "author", SCOPE, write=True)
        clients.grant(self.store, "viewer", SCOPE)
        self.viewer = Server(self.store, SCOPE, client="viewer")

    def read(self, operation="list", **kwargs):
        return self.viewer.call_tool("memory_decision", {"operation": operation, **kwargs})[1]

    def record(self, name, *groups):
        decision = self.store.remember(name, scope=SCOPE, kind="decision").id
        Server(self.store, SCOPE, client="author").call_tool(
            "memory_decision", {"operation": "record", "id": decision, "basis": list(groups)})
        return decision

    def test_no_workflow_is_a_read_only_empty_list(self):
        before = self.store._conn.total_changes
        page = self.read()
        self.assertEqual((page["items"], page["total"], page["next_offset"]), ([], 0, None))
        self.assertEqual(before, self.store._conn.total_changes)
        self.assertEqual(self.store._q("SELECT name FROM sqlite_master WHERE name='decision_terms'"), [])
        for args in ({"limit": True}, {"limit": 101}, {"offset": -1}, {"state": "maybe"}, {"id": "x"}):
            with self.assertRaises(ValueError):
                self.read(**args)

    def test_time_loss_recovery_and_inspection(self):
        permit = self.store.remember("Temporary permit", scope=SCOPE, ttl_days=1).id
        seats = self.store.remember("85", scope=SCOPE, key="seats").id
        subject = self.record("Reserve 80 places", [{"source_id": permit}],
                              [{"source_id": seats, "rule": "at_least", "minimum": 80}])
        self.assertEqual(self.read()["items"], [])
        self.assertTrue(self.read(state="supported")["items"][0]["supported"])
        equivalent = self.store.remember("79", scope=SCOPE, key="seats").id
        self.assertEqual(self.read()["items"], [])
        self.now += 86400
        self.assertEqual(self.read("recheck")["rechecks"], [])
        blocked = self.read()["items"]
        self.assertEqual([row["id"] for row in blocked], [subject])
        self.assertEqual(blocked[0]["reasons"], ["expired", "below_minimum"])
        self.assertNotIn("Reserve", json.dumps(blocked))
        terms = self.read("inspect", id=subject)["terms"]
        self.assertEqual([t["status"] for t in terms], ["expired", "below_minimum"])
        self.assertEqual(terms[1]["current_id"], equivalent)
        self.store.remember("80 seats", scope=SCOPE, key="seats")
        self.assertIn("not_integer", self.read()["items"][0]["reasons"])
        self.store.remember("80", scope=SCOPE, key="seats")
        self.assertEqual(self.read()["items"], [])
        self.assertEqual(self.read("inspect", id=subject)["terms"][1]["status"], "met")

    def test_page_scope_subject_retirement_and_revocation(self):
        permit = self.store.remember("Indoor permit", scope=SCOPE).id
        subjects = {self.record(f"Book room {i}", [{"source_id": permit}]) for i in range(4)}
        self.store.forget(permit, hard=True)
        self.store.forget(subjects.pop())
        before = self.store._conn.total_changes
        first = self.read(limit=2)
        self.assertEqual(first["total"], 3)
        self.assertTrue(first["more"])
        second = self.read(offset=first["next_offset"], limit=2)
        self.assertFalse(second["more"])
        rows = first["items"] + second["items"]
        self.assertEqual({row["id"] for row in rows}, subjects)
        self.assertEqual({tuple(row["reasons"]) for row in rows}, {("unavailable",)})
        self.assertNotIn(permit, json.dumps(rows))
        self.assertEqual(self.store._conn.total_changes, before)
        with self.assertRaises(PermissionError):
            self.read(scope=SCOPE + "-private")
        clients.revoke(self.store, "viewer")
        with self.assertRaises(PermissionError):
            self.read()

    def test_receipt_and_value_reasons_explain_individual_checks(self):
        venue = self.store.remember("Ballroom", scope=SCOPE, key="room").id
        subject = self.record("Send invitations", [{"source_id": venue}, {"source_id": venue, "rule": "same_text"}])
        self.store.remember("Annex", scope=SCOPE, key="room")
        self.assertEqual(self.read()["items"][0]["reasons"], ["replaced", "different_text"])
        self.store.remember("Ballroom", scope=SCOPE, key="room")
        self.assertEqual(self.read()["items"][0]["reasons"], ["replaced"])
        self.assertFalse(self.read("inspect", id=subject)["supported"])

    def seed_dependents(self, count):
        venue = self.store.remember("Hall booked", scope=SCOPE).id
        self.record("Notify staff", [{"source_id": venue}])
        self.store.import_({"id": f"event{i}", "scope": SCOPE, "kind": "decision",
                            "content": f"Event {i}", "created_at": i} for i in range(count))
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO decision_terms SELECT id,0,0,?,?,'receipt',NULL FROM memories "
                         "WHERE id GLOB 'event*'", (venue, venue))
        return venue

    def test_inspecting_a_single_decision_does_not_evaluate_every_other_basis(self):
        self.seed_dependents(800)
        self.store._conn.set_progress_handler(lambda: 1, 15_000)
        try:
            self.assertEqual(decisions.live_states(self.store, [SCOPE], subjects=["event1"]), {"event1": True})
        finally:
            self.store._conn.set_progress_handler(None, 0)

    def test_short_reads_only_check_the_decisions_they_use(self):
        source = self.seed_dependents(800)
        subject = self.record("Cygnus ferry departs Monday.", [{"source_id": source}])
        store = self.store
        store.update(subject, pinned=True)
        project = store.project(SCOPE)
        ref = {"id": subject, "revision": store.get(subject).revision}
        store._conn.set_progress_handler(lambda: 1, 25_000)
        try:
            self.assertTrue(project.check_citations([ref])["all_current"])
            self.assertEqual(project.resume(limit=1)["highlights"][0]["id"], subject)
            self.assertEqual(project.ask("Cygnus")["items"][0]["id"], subject)
            self.assertIn("Cygnus", store.context(SCOPE, include_background=False, touch=False))
            packet = evidence.build_packet(store, "Cygnus ferry", [SCOPE], limit=1, budget=500, inherit=False)
            self.assertIn("Cygnus", packet.text)
        finally:
            store._conn.set_progress_handler(None, 0)
        store.forget(source)
        self.assertEqual(project.check_citations([ref])["counts"]["unavailable"], 1)
        self.assertEqual(project.ask("Cygnus")["status"], "no_match")
        self.assertNotIn("Cygnus", store.context(SCOPE, include_background=False, touch=False))

    def check_withdrawal(self, analyze):
        source = self.seed_dependents(400)
        conn = self.store._conn
        if analyze:
            conn.execute("ANALYZE")
        # Reject plans which scan all 401 groups for every affected subject.
        conn.set_progress_handler(lambda: 1, 1_000_000)
        try:
            self.assertEqual(self.store.forget(source), 1)
        finally:
            conn.set_progress_handler(None, 0)
        self.assertEqual(self.read()["total"], 401)
        self.assertEqual(conn.execute("SELECT count(DISTINCT subject) FROM decision_impacts WHERE pending=0"
                                      " AND previous_id=?", (source,)).fetchone()[0], 401)

    def test_withdrawal_many_dependents(self):
        self.check_withdrawal(analyze=False)

    def test_withdrawal_many_dependents_after_analyze(self):
        self.check_withdrawal(analyze=True)
