"""Recall adds the turn next to a matching episode (conversation context), without widening access."""

import unittest
from dataclasses import replace

from teresis.store import MemoryStore


class NeighborTurnTest(unittest.TestCase):
    def setUp(self):
        self.t = [1_800_000_000.0]
        self.s = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: self.t[0])
        self.addCleanup(self.s.close)

    def turn(self, text, scope="hermes/max", session="s1", step=30.0):
        self.t[0] += step
        meta = {"session_id": session} if session else {}
        return self.s.remember(text, scope=scope, kind="episode", meta=meta).id

    def ids(self, query, **kw):
        return [m.id for m in self.s.recall(query, scope="hermes/max", inherit=False, k=10, touch=False, **kw)]

    def test_reply_without_query_words_is_returned_after_its_question(self):
        self.turn("assistant: Which database does the billing service use?")
        reply = self.turn("user: Postgres, mostly, with a read replica")
        self.turn("user: unrelated chatter about lunch plans")
        self.assertIn(reply, self.ids("billing service database"))

    def test_off_switch(self):
        self.turn("assistant: Which database does the billing service use?")
        reply = self.turn("user: Postgres, mostly, with a read replica")
        self.s.w = replace(self.s.w, neighbor=0.0)
        self.assertNotIn(reply, self.ids("billing service database"))

    def test_neighbor_never_crosses_scope_session_time_or_forget(self):
        self.turn("assistant: Which database does the billing service use?")
        # Same instant range, other profile: must never leak into hermes/max recall.
        other = self.turn("user: Postgres in the other profile", scope="hermes/coach", step=1.0)
        other_session = self.turn("user: Postgres from another chat", session="s2", step=1.0)
        self.assertEqual(self.ids("billing service database")[1:], [])
        forgotten = self.turn("user: Postgres, the secret one", step=1.0)
        self.s.forget(forgotten, hard=True)
        got = self.ids("billing service database")
        for leaked in (other, other_session, forgotten):
            self.assertNotIn(leaked, got)
        late = self.turn("user: Postgres, said much later", step=4 * 3600.0)
        self.assertNotIn(late, self.ids("billing service database"))

    def test_kind_filter_still_applies(self):
        self.turn("assistant: Which database does the billing service use?")
        self.turn("user: Postgres, mostly, with a read replica")
        got = self.s.recall("billing service database", scope="hermes/max", inherit=False, k=10,
                            touch=False, exclude_kinds=["episode"])
        self.assertEqual(got, [])

    def test_explain_names_the_hit(self):
        q = self.turn("assistant: Which database does the billing service use?")
        reply = self.turn("user: Postgres, mostly, with a read replica")
        got = {m.id: m for m in self.s.recall("billing service database", scope="hermes/max", inherit=False,
                                              k=10, touch=False, explain=True)}
        self.assertEqual(got[reply].why.get("neighbor_of"), q)
        self.assertLess(got[reply].score, got[q].score)


class NeighborToolTest(unittest.TestCase):
    """The recall tool's weak-hit filter keeps a reply exactly when it keeps the question it answers."""

    def setUp(self):
        from teresis.mcp import Server
        self.t = [1_800_000_000.0]
        self.s = MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: self.t[0])
        self.addCleanup(self.s.close)
        self.srv = Server(self.s, default_scope="hermes/max")
        for text in ("User: set up the greenhouse sensor rig\nAssistant: Which wireless protocol should the rig use?",
                     "User: The quartz lantern mesh, with two relays.\nAssistant: Noted.",
                     "User: lunch was good\nAssistant: Nice."):
            self.t[0] += 5
            self.s.remember(text, scope="hermes/max", kind="episode", meta={"session_id": "s1"})
        other = Server(self.s, default_scope="hermes/coach")
        other.call_tool("memory_remember", {"content": "Coach notes: greenhouse sensor rig budget"})

    def test_reply_survives_tool_filter_and_names_its_question(self):
        _, data = self.srv.call_tool("memory_recall", {"query": "greenhouse sensor rig protocol"})
        rows = data["memories"]
        reply = [r for r in rows if "quartz lantern" in r["content"]]
        self.assertEqual(len(reply), 1, rows)
        self.assertEqual(reply[0]["context_of"], rows[0]["id"])
        self.assertFalse(any("Coach" in r["content"] or "lunch" in r["content"] for r in rows), rows)

    def test_reply_is_not_kept_without_its_question(self):
        _, data = self.srv.call_tool("memory_recall", {"query": "quartz relays budget weather"})
        self.assertFalse(any("context_of" in r for r in data["memories"]))


if __name__ == "__main__":
    unittest.main()
