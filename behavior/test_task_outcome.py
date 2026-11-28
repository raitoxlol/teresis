"""Task outcome: the right current fact reaches the agent under realistic load, and recall abstains
when the answer was never stored."""

from __future__ import annotations

import unittest

from .helpers import ScenarioCase

SUBJECTS = ["harbor", "orchard", "glacier", "lantern", "meadow", "quarry", "canyon", "violet",
            "falcon", "juniper", "marble", "saffron", "tundra", "willow", "cobalt", "ember",
            "sparrow", "thistle", "basil", "pebble"]
ACTIONS = ["inspected", "painted", "catalogued", "repaired", "photographed", "measured",
           "cleaned", "relabelled", "weighed", "sketched"]


def distractors(n: int) -> list[str]:
    out = []
    for i in range(n):
        a = SUBJECTS[i % len(SUBJECTS)]
        b = SUBJECTS[(i * 7 + 3) % len(SUBJECTS)]
        act = ACTIONS[(i // len(SUBJECTS)) % len(ACTIONS)]
        out.append(f"Field log {i}: the {a} crew {act} the {b} shed near marker {1000 + i}")
    return out


class TaskOutcomeScenarios(ScenarioCase):

    def test_context_with_small_budget_carries_only_the_current_value_after_many_updates(self):
        """Given 200 distractor memories and a keyed fact updated three times (4 values),
        when an agent asks memory_context for the task with a 300-token budget,
        then the block contains the current value and none of the three old ones."""
        s = self.open_store()
        for text in distractors(200):
            s.remember(text, scope="project/atlas")
        values = ["SQLite", "MySQL", "Postgres", "CockroachDB"]
        for v in values:
            s.remember(f"Project Atlas stores its data in {v}", scope="project/atlas", key="atlas.database")
        srv = self.server(scope="project/atlas")
        text, _ = self.call(srv, "memory_context", {"query": "which database does Project Atlas use",
                                                   "budget_tokens": 300})
        self.assertIn("CockroachDB", text)
        for old in values[:-1]:
            self.assertNotIn(old, text)
        _, mems = self.recall(srv, "which database does Project Atlas use", k=5)
        self.assertTrue(mems)
        self.assertIn("CockroachDB", mems[0]["content"])

    def test_recall_abstains_for_a_fact_that_was_never_stated(self):
        """Given 200 unrelated memories,
        when an agent recalls a fact that was never saved (the user's blood type),
        then MCP recall returns no hits above the relevance floor."""
        s = self.open_store()
        for text in distractors(200):
            s.remember(text, scope="user")
        srv = self.server(scope="user")
        text, mems = self.recall(srv, "What is my blood type?")
        self.assertEqual(mems, [], [m["content"] for m in mems])

    def test_recall_abstains_even_when_query_words_overlap_weakly(self):
        """Given 200 field-log memories that share filler words with the question,
        when an agent asks for the user's passport expiry date (never stored),
        then recall returns nothing rather than a weak lexical match."""
        s = self.open_store()
        for text in distractors(200):
            s.remember(text, scope="user")
        srv = self.server(scope="user")
        _, mems = self.recall(srv, "When does the user's passport expire, near which date?")
        self.assertEqual(mems, [], [m["content"] for m in mems])


if __name__ == "__main__":
    unittest.main()
