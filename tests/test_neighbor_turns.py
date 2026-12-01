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

    def test_review_edge_cases(self):
        # A non-scalar session id is skipped instead of crashing recall.
        self.s.remember("assistant: Which kiln glaze fits stoneware?", scope="hermes/max", kind="episode",
                        meta={"session_id": {"bad": 1}})
        self.assertTrue(self.ids("kiln glaze stoneware"))
        # A question without a session never pulls a reply from a session.
        self.t[0] += 10_000
        self.turn("assistant: Which harbour ferry leaves first?", session=None)
        sessioned = self.turn("user: The 7am boat", session="s9")
        self.assertNotIn(sessioned, self.ids("harbour ferry leaves"))
        # A reply written in the same clock tick as its question is still found.
        self.t[0] += 10_000
        self.turn("assistant: Which orchard ladder did you buy?")
        same_tick = self.turn("user: The tall aluminium one", step=0.0)
        self.assertIn(same_tick, self.ids("orchard ladder buy"))

    def test_reply_never_returned_without_its_question_under_a_budget(self):
        q = self.turn("assistant: " + "detail " * 300 + "Which telescope mount do you want?")
        reply = self.turn("user: An equatorial one")
        full = [m.id for m in self.s.recall("telescope mount", scope="hermes/max", inherit=False,
                                            budget_tokens=5000, touch=False)]
        self.assertEqual(full, [q, reply])  # the pair is linked
        got = [m.id for m in self.s.recall("telescope mount", scope="hermes/max", inherit=False,
                                           budget_tokens=60, touch=False)]
        self.assertNotIn(reply, got)

    def test_abstain_weak_keeps_reply_wherever_it_ranks(self):
        q = self.turn("assistant: Which greenhouse sensor rig protocol should we use?")
        reply = self.turn("user: The quartz lantern mesh")
        mems = self.s.recall("greenhouse sensor rig protocol", scope="hermes/max", inherit=False, k=10, touch=False)
        mems.reverse()  # e.g. a correction demoted the question below its reply
        kept = [m.id for m in self.s.abstain_weak("greenhouse sensor rig protocol", mems, scope="hermes/max")]
        self.assertIn(reply, kept)
        self.assertIn(q, kept)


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
