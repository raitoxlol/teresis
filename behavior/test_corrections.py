"""Corrections: superseding, optimistic concurrency, unkeyed corrections, budgets."""

from __future__ import annotations

import unittest

from .helpers import ScenarioCase


class CorrectionScenarios(ScenarioCase):

    def test_keyed_fact_corrected_by_another_agent_supersedes_and_history_names_both(self):
        """Given claude-code saved user.editor = Vim,
        when codex saves user.editor = Helix in the same scope,
        then recall returns only Helix and history lists both versions with their agents, oldest first."""
        srv = self.server()
        self.remember(srv, "The user's editor is Vim", key="user.editor", scope="user", agent="claude-code")
        self.remember(srv, "The user's editor is Helix", key="user.editor", scope="user", agent="codex")

        _, mems = self.recall(srv, "which editor does the user use", scope="user")
        contents = [m["content"] for m in mems]
        self.assertIn("The user's editor is Helix", contents)
        self.assertNotIn("The user's editor is Vim", contents)

        text, data = self.call(srv, "memory_history", {"scope": "user", "key": "user.editor"})
        versions = data["versions"]
        self.assertEqual([v["content"] for v in versions],
                         ["The user's editor is Vim", "The user's editor is Helix"])
        self.assertEqual([v.get("agent") for v in versions], ["claude-code", "codex"])
        self.assertIn("claude-code", text)
        self.assertIn("codex", text)

    def test_memory_built_on_a_superseded_fact_ranks_below_the_current_fact(self):
        """Given "Kestrel listens on port 4400" and a health-check note that relies on port 4400,
        when another agent supersedes the port with 6600,
        then recalling the health check puts the current port above the stale note."""
        srv = self.server()
        self.remember(srv, "Kestrel listens on port 4400", key="kestrel.port", scope="project", agent="claude-code")
        self.remember(srv, "The Kestrel health check probes port 4400 every minute", scope="project", agent="claude-code")
        _, mems = self.recall(srv, "what port does the kestrel health check probe", scope="project")
        self.assertEqual(mems[0]["content"], "The Kestrel health check probes port 4400 every minute")

        self.remember(srv, "Kestrel listens on port 6600", key="kestrel.port", scope="project", agent="codex")
        _, mems = self.recall(srv, "what port does the kestrel health check probe", scope="project")
        contents = [m["content"] for m in mems]
        self.assertEqual(contents[0], "Kestrel listens on port 6600")
        self.assertIn("The Kestrel health check probes port 4400 every minute", contents)
        self.assertNotIn("Kestrel listens on port 4400", contents)

    def test_recall_and_history_expose_a_string_revision_per_memory(self):
        """Given a saved memory,
        when it is recalled and its history is read,
        then each structured entry carries a non-empty string `revision`, the same in both views."""
        srv = self.server()
        mid = self.remember(srv, "The office wifi network is called larkspur")
        _, mems = self.recall(srv, "office wifi network")
        hit = next(m for m in mems if m["id"] == mid)
        self.assertIsInstance(hit.get("revision"), str)
        self.assertTrue(hit["revision"])
        _, data = self.call(srv, "memory_history", {"id": mid})
        self.assertEqual(data["versions"][-1].get("revision"), hit["revision"])

    def test_update_with_wrong_expected_revision_is_refused_and_changes_nothing(self):
        """Given a memory and its current revision,
        when memory_update is called with a different expected_revision,
        then the call is refused naming the current revision, recall still returns the old text and history is unchanged;
        and when called with the right revision it succeeds."""
        srv = self.server()
        mid = self.remember(srv, "The team standup is at 09:30")
        _, mems = self.recall(srv, "team standup time")
        rev = next(m for m in mems if m["id"] == mid)["revision"]

        res = self.rpc_call(srv, "memory_update", {"id": mid, "content": "The team standup is at 10:00",
                                                  "expected_revision": rev + "-stale"})
        self.assertTrue(res["error"], f"stale update should be refused: {res}")
        self.assertIn(rev, res["text"], "refusal should mention the current revision")
        _, mems = self.recall(srv, "team standup time")
        self.assertEqual([m["content"] for m in mems if "standup" in m["content"]], ["The team standup is at 09:30"])
        _, hist = self.call(srv, "memory_history", {"id": mid})
        self.assertEqual(len(hist["versions"]), 1)

        ok = self.rpc_call(srv, "memory_update", {"id": mid, "content": "The team standup is at 10:00",
                                                 "expected_revision": rev})
        self.assertFalse(ok["error"], ok)
        _, mems = self.recall(srv, "team standup time")
        self.assertEqual([m["content"] for m in mems if "standup" in m["content"]], ["The team standup is at 10:00"])

    def test_forget_with_wrong_expected_revision_is_refused_and_keeps_memory(self):
        """Given a memory and its current revision,
        when memory_forget is called with a stale expected_revision,
        then nothing is deleted and the refusal names the current revision; with the right revision it deletes."""
        srv = self.server()
        mid = self.remember(srv, "The parking spot number is 42B")
        _, mems = self.recall(srv, "parking spot number")
        rev = next(m for m in mems if m["id"] == mid)["revision"]

        res = self.rpc_call(srv, "memory_forget", {"id": mid, "expected_revision": "0" + rev})
        self.assertTrue(res["error"] or (res["data"] or {}).get("forgotten") == 0, res)
        self.assertIn(rev, res["text"])
        self.assertIn("The parking spot number is 42B", self.active_contents())

        ok = self.rpc_call(srv, "memory_forget", {"id": mid, "expected_revision": rev})
        self.assertFalse(ok["error"], ok)
        self.assertNotIn("The parking spot number is 42B", self.active_contents())

    def test_two_agents_racing_on_one_memory_the_second_stale_writer_is_refused(self):
        """Given two agents (separate servers) both read the same memory at the same revision,
        when the first updates it with that revision and the second then updates with the same (now stale) revision,
        then the second write is refused and recall shows the first agent's value."""
        a = self.server(client="claude-code")
        b = self.server(client="codex")
        mid = self.remember(a, "The demo is scheduled for Monday")
        _, ma = self.recall(a, "when is the demo scheduled")
        _, mb = self.recall(b, "when is the demo scheduled")
        rev_a = next(m for m in ma if m["id"] == mid)["revision"]
        rev_b = next(m for m in mb if m["id"] == mid)["revision"]
        self.assertEqual(rev_a, rev_b)

        first = self.rpc_call(a, "memory_update", {"id": mid, "content": "The demo is scheduled for Wednesday",
                                                  "expected_revision": rev_a})
        self.assertFalse(first["error"], first)
        second = self.rpc_call(b, "memory_update", {"id": mid, "content": "The demo is scheduled for Friday",
                                                   "expected_revision": rev_b})
        self.assertTrue(second["error"], second)
        _, mems = self.recall(b, "when is the demo scheduled")
        demo = [m["content"] for m in mems if "demo" in m["content"]]
        self.assertEqual(demo, ["The demo is scheduled for Wednesday"])

    def test_unkeyed_correction_outranks_the_statement_it_corrects(self):
        """Given "My editor is Vim" was saved and later "Actually my editor is Helix, not Vim",
        when an agent recalls "what editor do I use",
        then the Helix memory ranks above the Vim one, or the Vim one is gone/flagged with conflicts_with."""
        srv = self.server()
        vim = self.remember(srv, "My editor is Vim")
        helix = self.remember(srv, "Actually my editor is Helix, not Vim")
        _, mems = self.recall(srv, "what editor do I use")
        ids = [m["id"] for m in mems]
        self.assertIn(helix, ids)
        if vim in ids:
            vim_hit = mems[ids.index(vim)]
            flagged = helix in (vim_hit.get("conflicts_with") or []) or vim_hit.get("superseded_by") == helix
            self.assertTrue(ids.index(helix) < ids.index(vim) or flagged,
                            f"Vim outranks the correction: {[m['content'] for m in mems]}")

    def test_unkeyed_correction_is_marked_as_conflicting_in_recall_data(self):
        """Given an old unkeyed statement and a later explicit correction of it,
        when both are recalled,
        then either the old one is no longer returned or the data links the pair through conflicts_with."""
        srv = self.server()
        old = self.remember(srv, "Our CI provider is Jenkins")
        new = self.remember(srv, "Correction: our CI provider is now Buildkite, not Jenkins")
        _, mems = self.recall(srv, "which CI provider do we use", k=10)
        by_id = {m["id"]: m for m in mems}
        self.assertIn(new, by_id)
        if old in by_id:
            linked = (new in (by_id[old].get("conflicts_with") or [])
                      or old in (by_id[new].get("conflicts_with") or []))
            self.assertTrue(linked, f"old and new statements are not linked: {by_id}")

    def test_small_budget_context_and_recall_never_return_a_superseded_value(self):
        """Given a keyed fact corrected three times among other memories,
        when memory_context and memory_recall run with a tiny token budget,
        then neither ever shows an earlier value."""
        srv = self.server(scope="project/atlas")
        for i in range(15):
            self.remember(srv, f"Atlas background note {i}: the {['red', 'blue', 'green'][i % 3]} rack was audited")
        for city in ("Lisbon", "Porto", "Braga", "Faro"):
            self.remember(srv, f"The Atlas offsite will be held in {city}", key="atlas.offsite")
        for budget in (30, 60, 120):
            text, data = self.call(srv, "memory_context", {"query": "where is the Atlas offsite", "budget_tokens": budget})
            for old in ("Lisbon", "Porto", "Braga"):
                self.assertNotIn(old, text, f"budget {budget}")
            rtext, rdata = self.call(srv, "memory_recall", {"query": "Atlas offsite city", "budget_tokens": budget})
            for old in ("Lisbon", "Porto", "Braga"):
                self.assertNotIn(old, rtext, f"recall budget {budget}")
        text, _ = self.call(srv, "memory_context", {"query": "where is the Atlas offsite", "budget_tokens": 120})
        self.assertIn("Faro", text)


if __name__ == "__main__":
    unittest.main()
