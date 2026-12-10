"""Outcome feedback and the Hermes "(confirm?)" note: a stale report asks for confirmation,
and a fresh helped report clears it."""

import unittest

from teresis.mcp import Server
from teresis.store import MemoryStore
from teresis.hermes import TeresisMemoryProvider

SCOPE = "hermes/strength"
FACT = "Standup is always at 09:30"


class ConfirmNoteTests(unittest.TestCase):
    def setUp(self):
        self.p = TeresisMemoryProvider({"db_path": ":memory:", "scope": SCOPE, "embed": "",
                                        "rerank": "", "capture_turns": False})
        self.addCleanup(self.p.shutdown)
        self.p.initialize("synthetic", platform="cli")
        self.mid = self.p._store.remember(FACT, scope=SCOPE, kind="fact",
                                          source="hermes:memory-tool").id
        self.p._store.update(self.mid, pinned=True)

    def line(self):
        text = self.p.prefetch("what time is the standup")
        return next(l for l in text.splitlines() if self.mid in l)

    def test_no_feedback_no_note(self):
        self.assertNotIn("(confirm?)", self.line())

    def test_stale_report_adds_note(self):
        self.p._store.feedback(self.mid, False, outcome="stale", agent="a", session="s1")
        self.assertIn("(confirm?)", self.line())

    def test_fresh_helped_clears_stale_note(self):
        self.p._store.feedback(self.mid, False, outcome="stale", agent="a", session="s1")
        self.p._store.feedback(self.mid, True, outcome="helped", agent="b", session="s2")
        self.assertNotIn("(confirm?)", self.line())
        meta = self.p._store.get(self.mid).meta
        self.assertEqual(meta["feedback_outcomes"]["stale"], 1)  # history kept

    def test_stale_after_helped_brings_note_back(self):
        self.p._store.feedback(self.mid, True, outcome="helped", agent="b", session="s2")
        self.p._store.feedback(self.mid, False, outcome="stale", agent="a", session="s3")
        self.assertIn("(confirm?)", self.line())


class McpFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.s = MemoryStore(":memory:", embedder=None, reranker=None)
        self.addCleanup(self.s.close)
        self.srv = Server(self.s)
        self.mid = self.s.remember(FACT, scope="project/x", kind="fact").id

    def test_outcome_without_helpful(self):
        self.srv.call_tool("memory_feedback", {"id": self.mid, "helpful": False})
        _, r = self.srv.call_tool("memory_feedback", {"id": self.mid, "outcome": "helped",
                                                      "agent": "b", "session": "s2"})
        self.assertEqual(r["outcome"], "helped")
        self.assertNotIn("stale_count", self.s.get(self.mid).meta)

    def test_needs_helpful_or_outcome(self):
        with self.assertRaises(ValueError):
            self.srv.call_tool("memory_feedback", {"id": self.mid})


if __name__ == "__main__":
    unittest.main()
