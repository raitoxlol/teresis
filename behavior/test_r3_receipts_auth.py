"""Round 3 review regressions: receipts after an assistant rewrite (finding 7) and version
traversal across Hermes profiles (finding 8)."""

from __future__ import annotations

import json
import unittest

from teresis import provenance as P
from teresis import vault as _vault
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server

from .helpers import ScenarioCase

B_TEXT = "Profile B's locker combination hint is the harbor lighthouse"
B_LEAK = "lighthouse"


class R3ReceiptAfterRewrite(ScenarioCase):

    def test_assistant_rewrite_receipt_describes_new_version(self):
        s = self.open_store()
        old = s.remember("The team offsite is in Lisbon", meta={
            "origin": P.USER_TYPED, "trust": P.trust_of(P.USER_TYPED), "author": "Dana",
            "platform": "telegram", "source_file": "/notes/offsite-old.md", "session_id": "sess-old"}).id
        srv = Server(s, default_scope="global")
        self.initialize(srv, "codex-cli")
        _, data = self.call(srv, "memory_update", {"id": old, "content": "The team offsite is in Porto"})
        new = data["id"]
        self.assertNotEqual(new, old)
        _, why = self.call(srv, "memory_why", {"id": new})
        r = why["receipts"][0]
        self.assertEqual(r["content"], "The team offsite is in Porto")
        self.assertEqual(r["origin"], P.ASSISTANT_TOOL)
        self.assertEqual(r["agent"], "codex-cli")
        self.assertNotEqual(r.get("author"), "Dana", "the rewrite's receipt names the previous author")
        self.assertNotEqual(r.get("source_file"), "/notes/offsite-old.md",
                            "the rewrite's receipt names the previous version's source file")


class R3ProfileVersionChain(ScenarioCase):

    def setUp(self) -> None:
        super().setUp()
        s = self.open_store()
        self.b_id = s.remember(B_TEXT, scope="hermes/b").id
        vault = self.tmp / "vault"
        _vault.export(s, vault)
        note = next(vault.rglob("*.md"))
        text = note.read_text(encoding="utf-8").replace('scope: "hermes/b"', 'scope: "hermes/a"')
        note.write_text(text.replace(B_TEXT, "Profile A notes the locker is in the east wing"), encoding="utf-8")
        res = _vault.import_(s, vault)
        self.assertTrue(res["applied"], res)
        heads = [r["id"] for r in s.export() if r["scope"] == "hermes/a" and not r.get("superseded_by")]
        self.assertEqual(len(heads), 1)
        self.a_id = heads[0]
        self.assertEqual(s.get(self.b_id).superseded_by, self.a_id, "setup: no cross-profile chain")

    def hermes(self, identity: str) -> TeresisMemoryProvider:
        home = self.tmp / f"hermes-{identity}"
        home.mkdir(exist_ok=True)
        p = TeresisMemoryProvider(config={"db_path": self.db, "extra_scopes": "user"})
        p.initialize(f"sess-{identity}", hermes_home=str(home), agent_identity=identity, platform="cli")
        self.addCleanup(p.shutdown)
        return p

    def assert_b_intact(self) -> None:
        m = self.open_store().get(self.b_id)
        self.assertIsNotNone(m, "profile A's hard forget deleted profile B's row")
        self.assertEqual(m.content, B_TEXT)

    def test_history_and_why_from_profile_a_do_not_show_profile_b_rows(self):
        a = self.hermes("a")
        for name in ("memory_history", "memory_why"):
            reply = a.handle_tool_call(name, {"id": self.a_id})
            self.assertNotIn(B_LEAK, reply, f"{name} from profile A returned profile B's text")
        srv = Server(self.open_store(), default_scope="hermes/a")
        self.initialize(srv, "claude-code")
        for i, name in enumerate(("memory_history", "memory_why")):
            res = self.rpc_call(srv, name, {"id": self.a_id}, mid=30 + i)
            blob = res["text"] + json.dumps(res["data"] or {})
            self.assertNotIn(B_LEAK, blob, f"MCP {name} scoped to hermes/a returned profile B's text")

    def test_hard_forget_from_profile_a_keeps_profile_b_rows(self):
        a = self.hermes("a")
        a.handle_tool_call("memory_forget", {"id": self.a_id, "hard": True})
        self.assert_b_intact()

    def test_mcp_hard_forget_scoped_to_profile_a_keeps_profile_b_rows(self):
        srv = Server(self.open_store(), default_scope="hermes/a")
        self.initialize(srv, "claude-code")
        self.rpc_call(srv, "memory_forget", {"id": self.a_id, "hard": True})
        self.assert_b_intact()


if __name__ == "__main__":
    unittest.main()
