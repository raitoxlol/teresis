"""Round 2 - Hermes provider parity with MCP: optimistic concurrency, agent attribution and origin
through the provider's own tools, and the no-write contract for subagent/cron/flush contexts."""

from __future__ import annotations

import json
import unittest

from teresis.hermes import TeresisMemoryProvider

from .helpers import ScenarioCase, origin_of


class R2HermesParity(ScenarioCase):

    def hermes(self, identity: str = "atlas", context: str = "primary") -> TeresisMemoryProvider:
        home = self.tmp / f"hermes-{identity}-{context}"
        home.mkdir(exist_ok=True)
        p = TeresisMemoryProvider(config={"db_path": self.db, "extra_scopes": "user"})
        p.initialize(f"sess-{identity}", hermes_home=str(home), agent_identity=identity, platform="cli",
                     agent_context=context)
        self.addCleanup(p.shutdown)
        return p

    @staticmethod
    def htool(p: TeresisMemoryProvider, name: str, args: dict) -> dict:
        return json.loads(p.handle_tool_call(name, args))

    def current_revision(self, p, mid: str) -> str:
        hist = self.htool(p, "memory_history", {"id": mid})
        self.assertNotIn("error", hist, hist)
        return hist["versions"][-1]["revision"]

    def assert_hermes_agent(self, agent, identity: str = "atlas") -> None:
        self.assertTrue(agent, "the provider should record which agent wrote the memory")
        self.assertTrue("hermes" in str(agent).casefold() or identity in str(agent),
                        f"agent {agent!r} does not identify Hermes or the profile")

    def test_provider_remember_records_hermes_agent_and_assistant_origin(self):
        """Given the Hermes provider for profile atlas,
        when the model calls memory_remember through the provider,
        then memory_why (MCP, any agent) names Hermes/atlas as the agent and assistant-tool as the origin."""
        p = self.hermes()
        res = self.htool(p, "memory_remember", {"content": "The atlas profile deploys with Ansible playbooks"})
        self.assertNotIn("error", res, res)
        srv = self.server(scope="hermes/atlas")
        _, why = self.call(srv, "memory_why", {"id": res["id"]})
        receipt = why["receipts"][0]
        self.assert_hermes_agent(receipt.get("agent"))
        self.assertEqual(origin_of(receipt), "assistant-tool")

    def test_provider_update_honours_expected_revision_and_attributes_the_new_version(self):
        """Given a memory the provider saved,
        when the provider updates it with a stale expected_revision,
        then the update is refused naming the current revision and nothing changes;
        with the current revision it succeeds and the new version is attributed to Hermes."""
        p = self.hermes()
        mid = self.htool(p, "memory_remember", {"content": "The atlas backup window opens at 01:00"})["id"]
        rev = self.current_revision(p, mid)
        stale = self.htool(p, "memory_update", {"id": mid, "content": "The atlas backup window opens at 02:00",
                                                "expected_revision": rev + "x"})
        self.assertIn("error", stale, stale)
        self.assertIn(rev, stale["error"])
        self.assertIn("The atlas backup window opens at 01:00", self.active_contents())
        self.assertNotIn("The atlas backup window opens at 02:00", self.active_contents())

        ok = self.htool(p, "memory_update", {"id": mid, "content": "The atlas backup window opens at 02:00",
                                             "expected_revision": rev})
        self.assertNotIn("error", ok, ok)
        _, hist = self.call(self.server(scope="hermes/atlas"), "memory_history", {"id": ok["id"]})
        self.assertEqual(hist["versions"][-1]["content"], "The atlas backup window opens at 02:00")
        self.assert_hermes_agent(hist["versions"][-1].get("agent"))
        self.assertEqual(origin_of(hist["versions"][-1]), "assistant-tool")

    def test_provider_forget_with_stale_revision_is_refused(self):
        """Given a memory in the provider's scope that another agent then changed,
        when the provider forgets it with the revision it read before the change,
        then nothing is deleted; with the fresh revision the forget succeeds."""
        p = self.hermes()
        mid = self.htool(p, "memory_remember", {"content": "The atlas status page lives at status.atlas.test"})["id"]
        old_rev = self.current_revision(p, mid)
        s = self.open_store()
        s.update(mid, pinned=True)  # another writer pins it: revision changes, same id
        s.close()
        res = self.htool(p, "memory_forget", {"id": mid, "expected_revision": old_rev})
        self.assertTrue("error" in res or res.get("forgotten") == 0, res)
        self.assertIn("The atlas status page lives at status.atlas.test", self.active_contents())
        fresh = self.current_revision(p, mid)
        self.assertNotEqual(fresh, old_rev)
        ok = self.htool(p, "memory_forget", {"id": mid, "expected_revision": fresh})
        self.assertNotIn("error", ok, ok)
        self.assertNotIn("The atlas status page lives at status.atlas.test", self.active_contents())

    def test_subagent_cron_and_flush_contexts_never_write(self):
        """Given providers initialized as subagent, cron and flush on a DB with one memory,
        when each tries memory_remember/update/forget tools, sync_turn and the built-in memory mirror,
        then the tools return errors and the database is unchanged (regression of the existing contract)."""
        seed = self.open_store()
        mid = seed.remember("The atlas on-call rotation changes on Mondays", scope="hermes/atlas").id
        seed.close()
        before = sorted(self.active_contents())
        for ctx in ("subagent", "cron", "flush"):
            p = self.hermes(context=ctx)
            for name, args in (("memory_remember", {"content": f"A {ctx} wrote this note"}),
                               ("memory_update", {"id": mid, "content": f"A {ctx} rewrote the rotation"}),
                               ("memory_forget", {"id": mid})):
                self.assertIn("error", self.htool(p, name, args), f"{ctx} {name}")
            p.sync_turn("I always want answers in British English, remember that.", "Noted.")
            p.on_memory_write("add", "user", f"The user said {ctx} contexts are fine")
            p.on_memory_write("remove", "memory", "The atlas on-call rotation changes on Mondays")
        self.assertEqual(sorted(self.active_contents()), before)


if __name__ == "__main__":
    unittest.main()
