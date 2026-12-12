"""Receipts (memory_why). Numbered in-chat review is retired (see test_review_fail_closed)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import receipt as _receipt
from teresis import review as _review
from teresis import sync as _sync
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import MAX_TOOL_ITEM_CHARS, MAX_TOOL_OUTPUT_CHARS, Server
from teresis.store import MemoryStore

SCOPE = "hermes/max"


class StoreMixin:
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = MemoryStore(str(Path(self.dir) / "t.db"))
        self.addCleanup(self.store.close)


class ReceiptTests(StoreMixin, unittest.TestCase):
    def test_superseded_and_replaced(self):
        old = self.store.remember("Port is 4400", scope="global", key="app.port").id
        new = self.store.remember("Port is 6600", scope="global", key="app.port").id
        r_new = _receipt.receipt(self.store, new)
        self.assertEqual(r_new["status"], "current")
        self.assertIn("4400", r_new["replaced"][-1]["content"])
        r_old = _receipt.receipt(self.store, old)
        self.assertEqual(r_old["status"], "superseded")
        self.assertEqual(r_old["superseded_by"], new)

    def test_receipt_only_reads_the_three_nearest_accessible_predecessors(self):
        self.store.import_([dict(id=f"r{i}", scope="hermes/private" if i == 20 else SCOPE,
                                 created_at=i + 1, content=f"Station {i}",
                                 superseded_by=f"r{i + 1}" if i < 99 else None) for i in range(100)])
        for mid, earlier in (("r0", []), ("r35", ["r32", "r33", "r34"]), ("r23", ["r21", "r22"]),
                             ("r99", ["r96", "r97", "r98"])):
            statements = []
            self.store._conn.set_trace_callback(statements.append)
            try:
                r = _receipt.receipt(self.store, mid, allowed=lambda name: name == SCOPE)
            finally:
                self.store._conn.set_trace_callback(None)
            self.assertEqual([v["id"] for v in r["replaced"]], earlier)
            reads = [q for q in statements if "FROM memories " in q]
            self.assertLessEqual(len(reads), 6)
        self.assertEqual([m.id for m in self.store.history("r21", allowed=lambda name: name == SCOPE)],
                         [f"r{i}" for i in range(21, 100)])

    def test_lesson_receipts_hide_search_suffixes_including_prior_versions(self):
        lesson = {"trigger": "Red light", "steps": ["Retired procedure"]}
        old = self.store.remember("Look at the manual", kind="lesson", key="manual", meta={"lesson": lesson})
        new = self.store.remember("Use the checklist", kind="lesson", key="manual",
                                  meta={"lesson": {"trigger": "Green light", "steps": ["Current procedure"]}})
        self.assertEqual(_receipt.receipt(self.store, old.id)["content"], "Look at the manual")
        current = _receipt.receipt(self.store, new.id)
        self.assertEqual(current["content"], "Use the checklist")
        self.assertEqual(current["replaced"][0]["content"], "Look at the manual")

    def test_origin_wording_platform_profile(self):
        mid = self.store.remember("Tea over coffee", scope="user",
                                  meta={"origin": "user-typed", "platform": "telegram",
                                        "profile": "max"}).id
        text, _ = _receipt.explain(self.store, [mid])
        self.assertIn("you said this", text)
        self.assertIn("telegram", text)
        self.assertIn("max", text)

    def test_forgotten_and_missing(self):
        mid = self.store.remember("gone", scope="global").id
        self.store.forget(mid)
        r = _receipt.receipt(self.store, mid)
        self.assertEqual(r["status"], "forgotten")
        text, data = _receipt.explain(self.store, [mid, "deadbeefdeadbeef"])
        self.assertIn("deadbeefdeadbeef", data["missing"])
        self.assertIn("[deadbeefdeadbeef] not found", text)

    def test_candidate_status(self):
        mid = self.store.remember("maybe", scope="global", kind="candidate").id
        r = _receipt.receipt(self.store, mid)
        self.assertEqual(r["status"], "candidate")
        text, _ = _receipt.explain(self.store, [mid])
        self.assertIn("never injected", text)

    def merged(self, meta):
        """A row written on a peer and merged here: merge clamps its provenance and keeps the claim."""
        writer = MemoryStore(str(Path(self.dir) / "writer.db"))
        self.addCleanup(writer.close)
        mid = writer.remember("Priya owns the billing service", scope="global", meta=meta).id
        rec = next(r for r in writer.export() if r["id"] == mid)
        _sync.merge(self.store, [rec])
        return mid

    def test_peer_provenance_is_surfaced_as_a_claim(self):
        # The writer typed it on the peer; here the row is import-tier. The receipt must say both.
        mid = self.merged({"origin": "user-typed", "trust": "human"})
        r = _receipt.receipt(self.store, mid)
        self.assertEqual((r["origin"], r["trust"]), ("import", "import"))
        self.assertEqual((r["peer_origin"], r["peer_trust"]), ("user-typed", "human"))
        text, _ = _receipt.explain(self.store, [mid])
        self.assertIn("import-tier here", text)
        self.assertIn("the peer claimed user-typed there", text)
        self.assertNotIn("you said this", text)
        self.assertNotIn("imported from Hermes memory files", text)

    def test_peer_trust_redundant_with_the_origin_claim_is_not_repeated(self):
        mid = self.merged({"origin": "user-typed", "trust": "human"})
        text, _ = _receipt.explain(self.store, [mid])
        self.assertNotIn("human trust", text)  # user-typed already implies it

    def test_peer_trust_claim_without_an_origin_claim(self):
        # A valid non-human origin passes the merge unclamped, but an inflated trust claim is kept.
        mid = self.merged({"origin": "assistant-tool", "trust": "human"})
        r = _receipt.receipt(self.store, mid)
        self.assertEqual((r["origin"], r["trust"]), ("assistant-tool", "assistant"))
        self.assertEqual((r["peer_origin"], r["peer_trust"]), (None, "human"))
        text, _ = _receipt.explain(self.store, [mid])
        self.assertIn("the assistant saved this", text)
        self.assertIn("the peer claimed human trust", text)

    def test_peer_row_without_a_claim_stays_silent(self):
        mid = self.merged(None)
        r = _receipt.receipt(self.store, mid)
        self.assertEqual((r["peer_origin"], r["peer_trust"]), (None, None))
        text, _ = _receipt.explain(self.store, [mid])
        self.assertNotIn("the peer claimed", text)

    def test_local_human_row_has_no_peer_wording(self):
        mid = self.store.remember("Tea over coffee", scope="user",
                                  meta={"origin": "user-typed", "trust": "human"}).id
        r = _receipt.receipt(self.store, mid)
        self.assertEqual((r["peer_origin"], r["peer_trust"]), (None, None))
        text, _ = _receipt.explain(self.store, [mid])
        self.assertIn("you said this", text)
        self.assertNotIn("the peer claimed", text)

    def test_mcp_no_id_is_error(self):
        server = Server(self.store)
        resp = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "memory_why", "arguments": {}}})
        self.assertTrue(resp["result"]["isError"])


class ProviderMixin:
    db = ":memory:"

    def provider(self, db=None, session="s1", **kw):
        config = {"db_path": db if db is not None else self.db, "scope": SCOPE,
                  "extra_scopes": "user", "embed": "", "rerank": "", "capture_turns": True, "auto_extract": True, **kw.pop("config", {})}
        init = {"platform": "cli", "agent_identity": "max"}
        init.update(kw.pop("init", {}))
        p = TeresisMemoryProvider(config)
        self.addCleanup(p.shutdown)
        p.initialize(session, **init)
        return p

    def _direct_candidate(self, p, content):
        return p._store.remember(content, scope=SCOPE, kind="candidate",
                                 source="hermes:auto-extract",
                                 meta={"origin": "auto-candidate", "trust": "untrusted",
                                       "candidate_kind": "fact", "seen": []}).id

    def candidates(self, p, *sentences):
        """Create candidates through the real extraction path (human turn, no strong marker)."""
        for s in sentences:
            p.sync_turn(s, "noted.")
        return [r for r in _review.queue(p._store) if r["scope"] in p._read_scopes]


class HermesWhyTests(ProviderMixin, unittest.TestCase):
    def test_memory_why_this_and_previous_turn(self):
        p = self.provider()
        mid = p._store.remember("Priya owns the billing service.", scope=SCOPE, kind="fact").id
        p.on_turn_start(1, "who owns billing?")
        p.prefetch("who owns billing?")
        out = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertIn("This turn", out["result"])
        self.assertIn(mid, out["result"])
        p.on_turn_start(2, "something unrelated entirely")
        p.prefetch("something unrelated entirely")
        out = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertIn("Previous turn", out["result"])
        self.assertIn(mid, out["result"])
        self.assertNotIn("This turn:", out["result"])

    def test_memory_why_nothing_injected(self):
        p = self.provider()
        out = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertIn("Nothing was injected", out["result"])

    def test_memory_why_reports_redacted_prefetch_failure_until_success(self):
        p = self.provider()
        detail = "/home/max/private/memory.db sk-abcdefghijklmnopqrstuvwxyz0123456789"
        with patch.object(p._store, "recall", side_effect=RuntimeError(detail)):
            self.assertEqual(p.prefetch("who owns billing?"), "")
        out = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertIn("prefetch failed", out["result"])
        self.assertIn("memory may exist but was not injected", out["result"])
        self.assertIn("Nothing was injected", out["result"])
        self.assertNotIn(detail, out["result"])
        self.assertNotIn("/home/max", out["result"])
        self.assertNotIn("sk-", out["result"])

        p._store.remember("Priya owns the billing service.", scope=SCOPE, kind="fact")
        p.prefetch("who owns billing?")
        out = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertNotIn("prefetch failed", out["result"])

    def test_memory_why_prefetch_failure_keeps_previous_receipts(self):
        p = self.provider()
        mid = p._store.remember("Priya owns the billing service.", scope=SCOPE, kind="fact").id
        p.on_turn_start(1, "who owns billing?")
        p.prefetch("who owns billing?")
        p.on_turn_start(2, "who owns billing?")
        with patch.object(p._store, "recall", side_effect=RuntimeError("database is locked")):
            p.prefetch("who owns billing?")
        out = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertIn("prefetch failed", out["result"])
        self.assertIn("Previous turn", out["result"])
        self.assertIn(mid, out["result"])

    def test_hermes_writes_carry_platform_profile(self):
        p = self.provider(init={"platform": "telegram", "agent_identity": "max"})
        p.sync_turn("I prefer dark themes in every app.", "ok",
                    turn_author={"name": "Max", "id": "u1", "is_bot": False})
        prefs = [m for m in p._store.recall("", scope=[p._user_scope], k=50) if m.kind == "preference"]
        self.assertTrue(prefs)
        self.assertEqual(prefs[0].meta.get("platform"), "telegram")
        self.assertEqual(prefs[0].meta.get("profile"), "max")


class WhyBoundsTests(ProviderMixin, unittest.TestCase):
    """memory_why is clipped like recall: 1200 characters per text field, 20000 per reply."""

    def big(self, i, n=6000):
        return f"Fact {i}: " + " ".join(f"w{i}x{j}" for j in range(n // 6))[:n]

    def setUp(self):
        self.p = self.provider()
        store = self.p._store
        self.ids = [store.remember(self.big(i), scope=SCOPE, kind="fact").id for i in range(30)]
        store.remember(self.big(100), scope=SCOPE, key="app.notes")
        self.keyed = store.remember(self.big(101), scope=SCOPE, key="app.notes").id

    def check(self, out, requested):
        self.assertEqual({"result", "receipts", "missing"} - set(out), set())
        self.assertLessEqual(len(out["result"]), MAX_TOOL_OUTPUT_CHARS + 60)
        self.assertLessEqual(len(json.dumps(out["receipts"])), MAX_TOOL_OUTPUT_CHARS)
        self.assertTrue(out["receipts"])
        limit = MAX_TOOL_ITEM_CHARS + len("... [truncated, 99999 chars]")
        for r in out["receipts"]:
            self.assertLessEqual(len(r["content"]), limit)
            self.assertIn("truncated", r["content"])
            self.assertTrue({"id", "origin", "status", "replaced"} <= set(r))
            for v in r["replaced"]:
                self.assertLessEqual(len(v["content"]), limit)
        self.assertEqual(len(out["receipts"]) + len(out["missing"]) + out.get("omitted", 0), requested)
        self.assertIn("more not shown", out["result"])

    def test_tool_call_with_ids(self):
        ids = [self.keyed] + self.ids
        out = json.loads(self.p.handle_tool_call("memory_why", {"ids": ids}))
        self.check(out, len(ids))
        self.assertEqual(out["receipts"][0]["id"], self.keyed)
        self.assertTrue(out["receipts"][0]["replaced"])
        text, data = Server(self.p._store, allow_private=True).call_tool("memory_why", {"ids": ids})
        self.assertEqual(text, out["result"])

    def test_no_argument_path(self):
        # What prefetch injected this turn and last turn (set directly: the packet would trim them).
        self.p._last_ids, self.p._prev_ids = self.ids[:15], self.ids[15:]
        out = json.loads(self.p.handle_tool_call("memory_why", {}))
        self.check(out, 30)
        self.assertTrue(out["result"].startswith("This turn:"))

    def test_small_reply_unchanged(self):
        mid = self.p._store.remember("Tea over coffee", scope=SCOPE).id
        out = json.loads(self.p.handle_tool_call("memory_why", {"id": mid}))
        self.assertEqual(out["result"], _receipt.explain(self.p._store, [mid])[0])
        self.assertNotIn("omitted", out)


if __name__ == "__main__":
    unittest.main()
