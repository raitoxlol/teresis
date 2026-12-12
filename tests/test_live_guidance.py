"""What a returning agent sees when the basis of a decision stops holding."""

import itertools
import unittest

from teresis import MemoryStore, clients, evidence
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server
from teresis.receipt import receipt


SCOPE = "project/venue"
BOOKING = "Book the Hesperides ballroom."
QUERY = "Which Hesperides ballroom should I book?"


class DecisionGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.now = 1700000000
        self.store = MemoryStore(":memory:", clock=lambda: self.now)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "planner", SCOPE, write=True)
        self.server = Server(self.store, SCOPE, client="planner")
        self.permit = self.store.remember("A permit was issued.", scope=SCOPE, ttl_days=1).id

    def decision(self, *, pin=True, basis=None, text=BOOKING):
        mid = self.store.remember(text, scope=SCOPE, kind="decision", pinned=pin).id
        self.server.call_tool("memory_decision", {
            "operation": "record", "id": mid, "basis": basis or [[{"source_id": self.permit}]],
        })
        return mid

    def packet(self, query=QUERY, *, linked=False):
        return evidence.build_packet(self.store, query, [SCOPE], limit=12, budget=1200,
                                     options=evidence.PacketOptions(linked=linked))

    def test_clock_expiry_removes_guidance_without_a_write_or_access_credit(self):
        mid = self.decision()
        self.assertIn(BOOKING, self.store.context(SCOPE, touch=False))
        self.assertIn(mid, self.packet().ids)
        self.now += 86400
        self.assertEqual(self.server.call_tool("memory_decision", {"operation": "recheck"})[1]["rechecks"], [])
        self.assertEqual(self.store.context(SCOPE, query=QUERY), "")
        self.assertEqual(self.store.context(SCOPE + "/child"), "")
        packet = self.packet()
        self.assertNotIn(mid, packet.ids)
        self.assertEqual({d.reason for d in packet.dropped if d.id == mid}, {"needs_recheck"})
        self.assertEqual(self.store.get(mid).access_count, 0)

    def test_pinned_decision_cannot_outlive_its_gate_during_context_assembly(self):
        mid = self.decision()
        self.store.update(mid, expires_at=self.now + 1)
        self.store.forget(self.permit)
        self.store.clock = itertools.count(self.now).__next__
        self.assertNotIn(BOOKING, self.store.context(SCOPE, touch=False))

    def test_inspect_terms_and_support_use_the_same_clock(self):
        mid = self.decision()
        self.store.update(self.permit, expires_at=self.now + 1)
        self.store.clock = itertools.count(self.now).__next__
        args = {"operation": "inspect", "id": mid}
        response = self.server.call_tool("memory_decision", args)[1]
        self.assertEqual(response["terms"][0]["status"], "met")
        self.assertTrue(response["supported"])
        self.assertFalse(self.server.call_tool("memory_decision", args)[1]["supported"])

    def test_explicit_receipt_keeps_record_and_explains_withdrawal(self):
        mid = self.decision()
        self.assertEqual(receipt(self.store, mid)["status"], "current")
        self.store.forget(self.permit)
        self.assertEqual(receipt(self.store, mid)["status"], "needs_recheck")
        self.assertEqual(self.store.recall(QUERY, scope=SCOPE)[0].id, mid)
        self.assertEqual(self.store.get(mid).content, BOOKING)

    def test_alternate_basis_then_loss_and_recovery(self):
        capacity = self.store.remember("200", key="capacity", scope=SCOPE).id
        mid = self.decision(pin=False, basis=[[{"source_id": self.permit}],
                                             [{"source_id": capacity, "rule": "at_least", "minimum": 150}]])
        self.now += 86400
        self.assertIn(mid, self.packet().ids)
        self.store.remember("140", key="capacity", scope=SCOPE)
        self.assertNotIn(mid, self.packet().ids)
        self.assertNotIn(BOOKING, self.store.context(SCOPE, query=QUERY))
        self.assertNotIn(BOOKING, self.store.context(SCOPE))
        self.store.remember("150", key="capacity", scope=SCOPE)
        self.assertIn(BOOKING, self.store.context(SCOPE))
        self.assertIn(mid, self.packet().ids)
        self.assertEqual(receipt(self.store, mid)["status"], "current")

    def test_linked_memory_also_requires_support(self):
        self.store.remember("Priya owns the billing service.", scope=SCOPE)
        mid = self.decision(pin=False, text="Priya is on leave through October.")
        self.assertIn(mid, self.packet("Is the billing service owner available?", linked=True).ids)
        self.store.forget(self.permit)
        self.assertNotIn(mid, self.packet("Is the billing service owner available?", linked=True).ids)


class ProfileAccessTests(unittest.TestCase):
    def test_primary_episode_scope_stays_fixed_across_revocation(self):
        primary = "hermes/example"
        p = TeresisMemoryProvider({"db_path": ":memory:", "scope": primary, "client": "planner",
                                   "extra_scopes": SCOPE, "capture_turns": True, "embed": "", "rerank": ""})
        self.addCleanup(p.shutdown)
        p.initialize("synthetic", platform="cli")
        clients.grant(p._store, "planner", primary)
        clients.grant(p._store, "planner", SCOPE)
        p._store.remember("Hesperides ballroom primary conversation", kind="episode", scope=primary)
        p._store.remember("Hesperides ballroom other conversation", kind="episode", scope=SCOPE)
        p._store.remember("Hesperides ballroom official capacity", scope=SCOPE)
        self.assertIn("primary conversation", p.prefetch(QUERY))
        clients.revoke(p._store, "planner", primary)
        text = p.prefetch(QUERY)
        self.assertIn("official capacity", text)
        self.assertNotIn("conversation", text)
        clients.revoke(p._store, "planner")
        self.assertEqual(p.prefetch(QUERY), "")
        self.assertEqual(p._last_error, "")
        self.assertEqual(p.build_packet(QUERY).scopes, ())
