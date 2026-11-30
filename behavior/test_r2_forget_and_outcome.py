"""Round 2 - forget-by-query safety and a task outcome for an unkeyed correction under load."""

from __future__ import annotations

import json
import unittest

from .helpers import ScenarioCase

CREWS = ["harbor", "orchard", "glacier", "lantern", "meadow", "quarry", "canyon", "violet",
         "falcon", "juniper", "marble", "saffron", "tundra", "willow", "cobalt"]
TASKS = ["inspected", "painted", "catalogued", "repaired", "photographed", "measured",
         "cleaned", "relabelled", "weighed", "sketched"]


def distractors(n: int) -> list[str]:
    out = []
    for i in range(n):
        a, b = CREWS[i % len(CREWS)], CREWS[(i * 4 + 1) % len(CREWS)]
        out.append(f"Site diary {i}: the {a} team {TASKS[(i // len(CREWS)) % len(TASKS)]} "
                   f"the {b} depot at gate {2000 + i}")
    return out


class R2ForgetByQuery(ScenarioCase):

    def test_confirmed_query_matching_several_memories_deletes_nothing_and_lists_them(self):
        """Given three memories, two of them clearly about the gym membership,
        when memory_forget runs with query "gym membership" and confirm=true,
        then nothing is deleted, forgotten is not 1, and both gym memories' ids are listed as candidates."""
        srv = self.server()
        g1 = self.remember(srv, "My gym membership renews in January")
        g2 = self.remember(srv, "The gym membership card is in the blue wallet")
        self.remember(srv, "My library card number ends in 4471")
        before = sorted(self.active_contents())
        res = self.rpc_call(srv, "memory_forget", {"query": "gym membership", "confirm": True})
        self.assertEqual(sorted(self.active_contents()), before)
        data = res["data"] or {}
        self.assertNotEqual(data.get("forgotten"), 1)
        cand_ids = {c["id"] if isinstance(c, dict) else c for c in data.get("candidates") or []}
        self.assertTrue({g1, g2} <= cand_ids, res)

    def test_confirmed_query_of_only_common_words_deletes_nothing(self):
        """Given a memory that happens to contain everyday words,
        when memory_forget runs with confirm=true and a query made only of common words ("my thing that I have"),
        then nothing is deleted."""
        srv = self.server()
        self.remember(srv, "I have a thing for old nautical maps")
        self.remember(srv, "My car is a grey Skoda")
        before = sorted(self.active_contents())
        for q in ("my thing that I have", "the thing", "I have"):
            res = self.rpc_call(srv, "memory_forget", {"query": q, "confirm": True})
            self.assertEqual(sorted(self.active_contents()), before, f"{q!r} deleted something: {res}")
            self.assertNotEqual((res["data"] or {}).get("forgotten"), 1, q)


class R2UnkeyedCorrectionOutcome(ScenarioCase):

    def seed(self) -> tuple:
        s = self.open_store()
        for text in distractors(150):
            s.remember(text, scope="user")
        old = s.remember("My daily standup is at 9:30", scope="user").id
        for text in ("The standup notes live in the team wiki", "Lunch is usually at 12:30"):
            s.remember(text, scope="user")
        new = s.remember("My standup moved from 9:30 to 10:15", scope="user").id
        s.close()
        return old, new

    def test_recall_returns_the_corrected_standup_time_first(self):
        """Given 150 distractors, "My daily standup is at 9:30" and later the unkeyed correction
        "My standup moved from 9:30 to 10:15",
        when an agent recalls "when is standup",
        then the 10:15 memory is the first hit."""
        old, new = self.seed()
        srv = self.server(scope="user")
        _, mems = self.recall(srv, "when is standup")
        self.assertTrue(mems)
        self.assertEqual(mems[0]["id"], new, [m["content"] for m in mems])

    def test_small_context_carries_10_15_and_omits_the_old_9_30_statement(self):
        """Given the same store,
        when an agent asks memory_context for "when is standup" with a budget under 200 tokens,
        then the block contains 10:15 and does not contain the old 9:30 statement."""
        old, new = self.seed()
        srv = self.server(scope="user")
        text, _ = self.call(srv, "memory_context", {"query": "when is standup", "budget_tokens": 150})
        self.assertIn("10:15", text)
        self.assertNotIn("My daily standup is at 9:30", text)
        self.assertLess(len(text.split()), 200)


if __name__ == "__main__":
    unittest.main()
