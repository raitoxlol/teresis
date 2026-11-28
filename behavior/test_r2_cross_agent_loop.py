"""Round 2 - cross-agent loop: Claude Code writes, Hermes injects and explains, Codex corrects,
Hermes injects only the correction."""

from __future__ import annotations

import json
import unittest

from teresis.hermes import TeresisMemoryProvider

from .helpers import ScenarioCase

QUERY = "Which region does the Orbit staging cluster run in?"


class R2CrossAgentLoop(ScenarioCase):

    def hermes(self) -> TeresisMemoryProvider:
        home = self.tmp / "hermes-home"
        home.mkdir(exist_ok=True)
        p = TeresisMemoryProvider(config={"db_path": self.db, "extra_scopes": "user,project/orbit"})
        p.initialize("sess-main", hermes_home=str(home), agent_identity="main", platform="cli")
        self.addCleanup(p.shutdown)
        return p

    def seed_background(self, srv) -> None:
        for text in ("The Orbit design review happens every other Wednesday",
                     "Orbit uses Terraform for infrastructure changes",
                     "The Orbit mobile app ships through TestFlight"):
            self.remember(srv, text)

    def test_claude_code_fact_is_injected_by_hermes_and_why_names_claude_code(self):
        """Given Claude Code (MCP clientInfo claude-code) saved an Orbit fact in project/orbit,
        when Hermes (reading project/orbit) prefetches for a related question and then calls memory_why
        with no arguments,
        then the injected block contains the fact and the explanation names claude-code."""
        cc = self.server(scope="project/orbit", client="claude-code")
        self.seed_background(cc)
        mid = self.remember(cc, "The Orbit staging cluster runs in eu-central-1 (Frankfurt)")
        h = self.hermes()
        h.on_turn_start(1, QUERY)
        block = h.prefetch(QUERY)
        self.assertIn("eu-central-1", block)
        why = json.loads(h.handle_tool_call("memory_why", {}))
        self.assertNotIn("error", why, why)
        self.assertIn("claude-code", why["result"])
        rec = next(r for r in why["receipts"] if r["id"] == mid)
        self.assertEqual(rec.get("agent"), "claude-code")

    def test_codex_correction_supersedes_and_next_hermes_prefetch_injects_only_the_new_value(self):
        """Given Claude Code's Orbit fact was injected by Hermes on one turn,
        when Codex (MCP, agent codex) corrects it with memory_update at the revision it read,
        then the next Hermes prefetch injects the new region only, and memory_why names codex for it."""
        cc = self.server(scope="project/orbit", client="claude-code")
        self.seed_background(cc)
        mid = self.remember(cc, "The Orbit staging cluster runs in eu-central-1 (Frankfurt)")
        h = self.hermes()
        h.on_turn_start(1, QUERY)
        self.assertIn("eu-central-1", h.prefetch(QUERY))

        cx = self.server(scope="project/orbit", client="codex")
        _, mems = self.recall(cx, "Orbit staging cluster region")
        rev = next(m for m in mems if m["id"] == mid)["revision"]
        _, upd = self.call(cx, "memory_update", {"id": mid, "agent": "codex", "expected_revision": rev,
                                                 "content": "The Orbit staging cluster runs in eu-west-1 (Ireland)"})

        h.on_turn_start(2, QUERY)
        block = h.prefetch(QUERY)
        self.assertIn("eu-west-1", block)
        self.assertNotIn("eu-central-1", block)
        self.assertNotIn("Frankfurt", block)
        why = json.loads(h.handle_tool_call("memory_why", {"id": upd["id"]}))
        self.assertIn("codex", why["result"])
        self.assertEqual(why["receipts"][0].get("agent"), "codex")


if __name__ == "__main__":
    unittest.main()
