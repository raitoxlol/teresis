"""Round 2 - scope safety: one Hermes profile cannot touch another profile's memories by id,
whether it goes through the Hermes provider or a plain MCP Server scoped to its profile."""

from __future__ import annotations

import json
import unittest

from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server

from .helpers import ScenarioCase

VOLATILE = ("accessed_at", "access_count")


class R2ScopeSafety(ScenarioCase):

    def hermes(self, identity: str, **cfg) -> TeresisMemoryProvider:
        home = self.tmp / f"hermes-{identity}"
        home.mkdir(exist_ok=True)
        p = TeresisMemoryProvider(config={"db_path": self.db, "extra_scopes": "user", **cfg})
        p.initialize(f"sess-{identity}", hermes_home=str(home), agent_identity=identity, platform="cli")
        self.addCleanup(p.shutdown)
        return p

    @staticmethod
    def htool(p: TeresisMemoryProvider, name: str, args: dict) -> dict:
        return json.loads(p.handle_tool_call(name, args))

    def state(self) -> list[str]:
        s = self.open_store()
        rows = []
        for r in s.export():
            rows.append(json.dumps({k: v for k, v in r.items() if k not in VOLATILE}, sort_keys=True, default=str))
        return sorted(rows)

    def seed_b(self) -> str:
        s = self.open_store()
        mid = s.remember("Profile B keeps its trading journal password hint as the cat's birthday",
                         scope="hermes/b").id
        s.update(mid, "Profile B keeps its trading journal hint as the dog's birthday")
        head = [r for r in s.export() if r["scope"] == "hermes/b" and not r.get("superseded_by")][0]["id"]
        return head

    def assert_refused(self, reply: dict, *leaks: str) -> None:
        self.assertIn("error", reply, f"expected a refusal, got {reply}")
        blob = json.dumps(reply)
        for leak in leaks:
            self.assertNotIn(leak, blob, "the refusal leaked the other profile's text")

    def test_provider_profile_cannot_update_or_forget_another_profiles_memory_by_id(self):
        """Given profile hermes/b's memory in a shared DB,
        when profile hermes/a calls memory_update and memory_forget on its id through the provider,
        then both are refused and the database is byte-for-byte the same."""
        b_id = self.seed_b()
        a = self.hermes("a")
        before = self.state()
        self.assert_refused(self.htool(a, "memory_update", {"id": b_id, "content": "Profile A overwrote this"}))
        self.assert_refused(self.htool(a, "memory_forget", {"id": b_id}))
        self.assert_refused(self.htool(a, "memory_forget", {"id": b_id, "hard": False}))
        self.assertEqual(self.state(), before)
        self.assertIn("Profile B keeps its trading journal hint as the dog's birthday", self.active_contents())

    def test_provider_profile_cannot_read_history_or_why_of_another_profile(self):
        """Given profile hermes/b's memory (with an older version),
        when profile hermes/a asks memory_history and memory_why (single id and ids list) for it,
        then each is refused and no text from hermes/b appears in any reply."""
        b_id = self.seed_b()
        a = self.hermes("a")
        own = json.loads(a.handle_tool_call("memory_remember", {"content": "Profile A prefers tea"}))
        for name, args in (("memory_history", {"id": b_id}), ("memory_why", {"id": b_id}),
                           ("memory_why", {"ids": [own.get("id", ""), b_id]})):
            self.assert_refused(self.htool(a, name, args), "trading journal", "birthday")

    def test_mcp_server_scoped_to_a_profile_cannot_touch_another_profile_by_id(self):
        """Given a plain MCP Server whose default_scope is hermes/a, on a DB holding hermes/b's memory,
        when it calls memory_update, memory_forget, memory_history and memory_why with hermes/b's id,
        then every call is refused (error) and nothing in the DB changes."""
        b_id = self.seed_b()
        srv = Server(self.open_store(), default_scope="hermes/a")
        self.initialize(srv, "claude-code")
        before = self.state()
        calls = [("memory_update", {"id": b_id, "content": "Overwritten from profile A"}),
                 ("memory_forget", {"id": b_id}),
                 ("memory_history", {"id": b_id}),
                 ("memory_why", {"id": b_id})]
        for i, (name, args) in enumerate(calls):
            res = self.rpc_call(srv, name, args, mid=20 + i)
            self.assertTrue(res["error"], f"{name} on another profile's id should be refused: {res}")
            self.assertNotIn("trading journal", res["text"] + json.dumps(res["data"] or {}))
        self.assertEqual(self.state(), before)


if __name__ == "__main__":
    unittest.main()
