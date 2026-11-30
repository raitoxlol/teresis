import os
import tempfile
import unittest

from teresis.store import MemoryStore


class CorrectionConfirmTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = MemoryStore(os.path.join(self.dir.name, "m.db"))

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def test_value_change_reports_old_and_new(self):
        self.store.remember("Kestrel runs on port 4400")
        r = self.store.remember("Kestrel runs on port 6600")
        self.assertEqual(r.correction, "port 4400 → 6600")

    def test_negation_reports_both_sentences(self):
        self.store.remember("We deploy on Fridays")
        r = self.store.remember("We do not deploy on Fridays")
        self.assertIn("We do not deploy on Fridays", r.correction)

    def test_plain_write_has_no_correction(self):
        self.assertIsNone(self.store.remember("Kestrel runs on port 4400").correction)
        self.assertIsNone(self.store.remember("The cat is called Miso").correction)

    def test_tool_message_tells_agent(self):
        from teresis.mcp import Server
        srv = Server(self.store)
        srv.call_tool("memory_remember", {"content": "Kestrel runs on port 4400"})
        text, data = srv.call_tool("memory_remember", {"content": "Kestrel runs on port 6600"})
        self.assertIn("updated port 4400 → 6600", text)
        self.assertEqual(data["correction"], "port 4400 → 6600")
