"""Speaker preference should not override relevance when both people are mentioned."""
import tempfile
import unittest
from pathlib import Path

try:
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


class ConversationSpeakerTests(unittest.TestCase):
    def test_mixed_pronouns_keep_reply_order_in_either_direction(self):
        with tempfile.TemporaryDirectory() as folder, AgentStore(Path(folder) / "chat.agent") as db:
            db.write("seed", [Entry("chat/1", "user: The cobalt plan is approved."),
                              Entry("chat/2", "assistant: Use the juniper schedule.")])

            def first(query, priority=True):
                return db.conversation(query, k=1, speaker_first=priority)[0].key

            for question, expected in [("I forgot YOUR juniper recommendation", "chat/2"),
                                       ("Can you recall our cobalt plan?", "chat/1")]:
                with self.subTest(question=question):
                    self.assertEqual(first(question, False), expected)
                    self.assertEqual(first(question), expected)
            # With one speaker, the adjacent turn can still outrank the direct match.
            self.assertEqual(first("What did I say about my juniper schedule?"), "chat/1")
            self.assertEqual(first("What did you say about your cobalt plan?"), "chat/2")
