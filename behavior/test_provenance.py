"""Provenance: which agent wrote a memory, where it came from, and when."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from .helpers import ScenarioCase, origin_of, today_strings

HUMAN_ORIGINS = {"user-explicit-tool", "user-typed"}


class ProvenanceScenarios(ScenarioCase):

    def test_agent_named_on_remember_is_reported_by_why_and_history(self):
        """Given codex saves a fact with agent="codex",
        when anyone asks memory_why and memory_history about it,
        then both answers name codex as the agent that wrote it."""
        srv = self.server()
        mid = self.remember(srv, "The staging database runs Postgres 16", agent="codex")

        why_text, why_data = self.call(srv, "memory_why", {"id": mid})
        self.assertIn("codex", why_text)
        self.assertEqual(why_data["receipts"][0].get("agent"), "codex")

        hist_text, hist_data = self.call(srv, "memory_history", {"id": mid})
        self.assertIn("codex", hist_text)
        self.assertEqual(hist_data["versions"][-1].get("agent"), "codex")

    def test_agent_defaults_to_mcp_client_name_from_initialize(self):
        """Given an MCP client that introduced itself as "claude-code" in initialize.clientInfo,
        when it saves a memory without passing `agent`,
        then memory_why and recall data attribute the memory to claude-code."""
        srv = self.server(client="claude-code")
        mid = self.remember(srv, "The release branch is cut every second Tuesday")

        why_text, why_data = self.call(srv, "memory_why", {"id": mid})
        self.assertIn("claude-code", why_text)
        self.assertEqual(why_data["receipts"][0].get("agent"), "claude-code")

        _, mems = self.recall(srv, "when is the release branch cut")
        hit = [m for m in mems if m["id"] == mid]
        self.assertTrue(hit, "the saved memory should be recalled")
        self.assertEqual(hit[0].get("agent"), "claude-code")

    def test_explicit_agent_argument_beats_client_name(self):
        """Given a client named "claude-code" that passes agent="codex" on remember,
        when the memory is explained,
        then the receipt names codex, not claude-code."""
        srv = self.server(client="claude-code")
        mid = self.remember(srv, "The nightly backup job runs at 03:15", agent="codex")
        _, why_data = self.call(srv, "memory_why", {"id": mid})
        self.assertEqual(why_data["receipts"][0].get("agent"), "codex")

    def test_recall_text_shows_agent_and_date_compactly_per_hit(self):
        """Given codex saved a fact today,
        when another agent recalls it,
        then the recall text line for that hit shows the agent and today's date (e.g. [codex · 2026-11-29])."""
        srv = self.server()
        self.remember(srv, "The marketing site is built with Astro", agent="codex")
        text, mems = self.recall(srv, "what is the marketing site built with")
        self.assertTrue(mems)
        line = next((ln for ln in text.splitlines() if "Astro" in ln), "")
        self.assertIn("codex", line, f"recall line lacks the agent: {line!r}")
        self.assertTrue(any(d in line for d in today_strings()), f"recall line lacks the date: {line!r}")

    def test_recall_data_carries_origin_agent_and_created_at(self):
        """Given codex saved a fact through MCP,
        when it is recalled,
        then each structured hit carries origin=assistant-tool, agent=codex and a created_at timestamp."""
        srv = self.server()
        mid = self.remember(srv, "The CI runners use 8 vCPUs each", agent="codex")
        _, mems = self.recall(srv, "how many vCPUs do the CI runners use")
        hit = next(m for m in mems if m["id"] == mid)
        self.assertEqual(hit.get("origin"), "assistant-tool")
        self.assertEqual(hit.get("agent"), "codex")
        self.assertIsInstance(hit.get("created_at"), (int, float))
        self.assertGreater(hit["created_at"], 0)

    def test_user_stated_and_agent_inferred_facts_are_distinguishable_in_recall(self):
        """Given the user typed a fact on the command line and an agent inferred a related one over MCP,
        when the topic is recalled over MCP,
        then the structured data marks the first as user-stated and the second as agent-inferred."""
        self.cli_ok("remember", "My favourite tea is genmaicha")
        srv = self.server()
        inferred = self.remember(srv, "The user probably likes Japanese green tea", agent="codex")

        _, mems = self.recall(srv, "favourite tea", k=10)
        by_content = {m["content"]: m for m in mems}
        user = by_content.get("My favourite tea is genmaicha")
        agent = next((m for m in mems if m["id"] == inferred), None)
        self.assertIsNotNone(user, "user-stated fact should be recalled")
        self.assertIsNotNone(agent, "agent-inferred fact should be recalled")
        self.assertIn(user.get("origin"), HUMAN_ORIGINS)
        self.assertEqual(agent.get("origin"), "assistant-tool")

    def test_hermes_memory_md_import_is_tagged_import_and_cites_source_file(self):
        """Given a Hermes home with a built-in memories/MEMORY.md,
        when `teresis hermes import` migrates it,
        then the imported memory has origin `import` in recall data and memory_why cites the MEMORY.md path."""
        home = self.tmp / "hermes-home"
        mem_md = home / "memories" / "MEMORY.md"
        mem_md.parent.mkdir(parents=True)
        mem_md.write_text("The homelab NAS is called basalt\n§\nBackups go to the basalt NAS nightly\n",
                          encoding="utf-8")
        self.cli_ok("hermes", "import", "--home", str(home), "--scope", "project/homelab")

        srv = self.server()
        _, mems = self.recall(srv, "what is the homelab NAS called", scope="project/homelab")
        hit = next((m for m in mems if "basalt" in m["content"] and "called" in m["content"]), None)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.get("origin"), "import")

        why_text, why_data = self.call(srv, "memory_why", {"id": hit["id"]})
        blob = why_text + json.dumps(why_data)
        self.assertIn(str(mem_md), blob, "memory_why should cite the source file path")

    def test_origin_survives_into_why_for_cli_and_mcp_writes(self):
        """Given one fact saved by the user via CLI and one by an agent via MCP,
        when both are explained,
        then the receipts report a human origin for the CLI one and assistant-tool for the MCP one."""
        res = self.cli_ok("--json", "remember", "My bike is a green Brompton")
        user_id = json.loads(res.stdout)["id"]
        srv = self.server()
        agent_id = self.remember(srv, "The user commutes by folding bike", agent="codex")
        _, data = self.call(srv, "memory_why", {"ids": [user_id, agent_id]})
        by_id = {r["id"]: r for r in data["receipts"]}
        self.assertIn(origin_of(by_id[user_id]), HUMAN_ORIGINS)
        self.assertEqual(origin_of(by_id[agent_id]), "assistant-tool")
        self.assertEqual(by_id[agent_id].get("agent"), "codex")


if __name__ == "__main__":
    unittest.main()
