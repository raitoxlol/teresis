import tempfile
import unittest
from pathlib import Path

from bench.witness import WitnessIndex
from teresis import MemoryStore


class WitnessTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.now = 1_700_000_000.0
        self.store = MemoryStore(Path(root.name) / "events.db", clock=lambda: self.now,
                                 embedder=None, reranker=None)
        self.addCleanup(self.store.close)

    def put(self, content, **kwargs):
        self.now += 1
        return self.store.remember(content, scope="work", kind="episode", **kwargs).id

    def test_reference_outside_shortlist_with_no_query_terms(self):
        head = self.put("The in-house compiler is maintained by Blue Otter.")
        tail = self.put("Blue Otter\nA cooperative based in Lisbon.")
        self.put("Otters\nA different organization.")
        index = WitnessIndex(self.store, "work")
        base = self.store.recall("compiler", scope="work", touch=False, k=1)
        plan = index.plan("compiler headquarters", base)
        self.assertEqual(plan.operator, "reference")
        self.assertEqual(plan.ranked, (head, tail))
        self.assertEqual(index.plan("compiler", base, k=1).ranked, (head,))

    def test_time_join_binds_landmark_on_the_correct_subject(self):
        prior = self.put("Nuri transferred to operations.")
        pivot = self.put("Nuri moved to finance.")
        next_state = self.put("Nuri joined research.")
        head = self.put("Nuri manages renewals.")
        self.put("Rowan moved to finance.")
        index = WitnessIndex(self.store, "work")
        base = self.store.recall("renewals", scope="work", touch=False)
        self.assertEqual(index.plan("renewals before finance", base).witnesses, (head, pivot, prior))
        self.assertEqual(index.plan("renewals after finance", base).witnesses, (head, pivot, next_state))
        # The landmark alone is enough to enter the same chain from the other end.
        base = [index.rows[pivot]]
        self.assertEqual(index.plan("renewals before finance", base).ranked, (head, pivot, prior))
        self.assertEqual(index.plan("missing before finance", base).ranked, (pivot,))

    def test_landmark_and_predecessor_can_repeat_the_focus(self):
        previous = self.put("Ari ran renewals in sales.")
        head = self.put("Ari moved renewals to finance.")
        index = WitnessIndex(self.store, "work")
        self.assertEqual(index.plan("renewals before finance", [index.rows[head]]).witnesses, (head, previous))

    def test_titled_event_can_have_an_explicit_subject(self):
        previous = self.put("the routing changed", meta={"title": "Routing", "subject": "team"})
        head = self.put("the renewal moved", meta={"title": "Renewal", "subject": "team"})
        index = WitnessIndex(self.store, "work")
        self.assertEqual(index.plan("renewal", [index.rows[head]]).witnesses, (head, previous))

    def test_reciprocal_link_keeps_multiword_title(self):
        a = self.put("Marlin\nPartners with Blue Cove.")
        b = self.put("Blue Cove\nHosts Marlin.")
        index = WitnessIndex(self.store, "work")
        self.assertEqual(index.links[a][b], "blue cove")
        self.assertEqual(index.links[b][a], "blue cove")

    def test_heading_substring_is_not_a_reference(self):
        a = self.put("Mercury Records\nProduces music.")
        b = self.put("Mercury\nA planet.")
        index = WitnessIndex(self.store, "work")
        self.assertNotIn(b, index.links[a])

    def test_ambiguous_title_does_not_invent_a_link(self):
        head = self.put("We bought pottery from Atlas.")
        self.put("Atlas (company)\nMakes ceramic bowls.")
        self.put("Atlas (shop)\nTrades in antiques.")
        index = WitnessIndex(self.store, "work")
        self.assertEqual(index.plan("pottery", [index.rows[head]]).ranked, (head,))

    def test_concurrent_events_have_no_inferred_order(self):
        head = self.put("Ari started training.")
        self.now -= 1
        self.put("Ari transferred to sales.")
        index = WitnessIndex(self.store, "work")
        self.assertEqual(index.plan("training", [index.rows[head]]).operator, "identity")

    def test_reassigned_subject_and_as_of_boundary(self):
        old = self.put("Casey oversees training.", key="owner")
        team = self.put("Casey joined operations.")
        when = self.now
        new = self.put("Samir oversees training.", key="owner")
        moved = self.put("Samir joined audit.")
        foreign = self.store.remember("Samir joined operations.", scope="global").id
        past = WitnessIndex(self.store, "work", as_of=when)
        current = WitnessIndex(self.store, "work")
        self.assertEqual(set(past.rows), {old, team})
        self.assertEqual(set(current.rows), {team, new, moved})
        self.assertEqual(current.plan("training", [current.rows[new]]).ranked, (new, moved))
        self.assertEqual(past.plan("training", [past.rows[old]]).ranked, (old, team))
        for i in (new, foreign):
            with self.assertRaises(ValueError):
                past.plan("training", [self.store.get(i)])

    def test_residual_requires_a_rare_bridge_and_an_uncovered_term(self):
        head = self.put("the warehouse handles zircon")
        tail = self.put("a zircon supplier exports glass")
        noise = [self.put(f"the warehouse stores item {i}") for i in range(8)]
        index = WitnessIndex(self.store, "work")
        base = [index.rows[i] for i in [head, *noise[:4]]]
        plan = index.plan("warehouse supplier", base)
        self.assertEqual(plan.witnesses, (head, tail))
        self.assertEqual(plan.ranked, (head, *noise[:2], tail, noise[2]))
        self.assertEqual(index.plan("warehouse", base).operator, "identity")
        self.assertEqual(index.plan("warehouse supplier", [*base[:2], index.rows[tail]]).operator, "identity")
        self.assertEqual(index.plan("supplier", []).ranked, ())
