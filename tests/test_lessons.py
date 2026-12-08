from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from teresis import vault
from teresis.evidence import build_packet
from teresis.mcp import Server
from teresis.store import MemoryStore
from teresis.text import estimate_tokens


LESSON = {
    "trigger": "Amber indicator flashes",
    "steps": ["Read the tachometer", "Close the bypass"],
    "checks": ["Confirm pressure is steady"],
    "why": "This isolates the return loop",
    "dead_ends": ["Resetting the panel only clears the indicator"],
}


class StructuredLessons(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "memory.db"
        self.store = self.open()

    def open(self, db=None):
        store = MemoryStore(db or self.db, embedder=None, reranker=None)
        self.addCleanup(store.close)
        return store

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "teresis", "--db", str(self.db), *args],
            env={**os.environ, "TERESIS_EMBED": ""}, text=True, capture_output=True, check=True,
        ).stdout

    def test_cli_recall_and_context(self):
        self.cli("remember", "Recover the pump", "--kind", "lesson",
                 "--trigger", LESSON["trigger"], "--step", LESSON["steps"][0],
                 "--step", LESSON["steps"][1], "--check", LESSON["checks"][0],
                 "--why", LESSON["why"], "--dead-end", LESSON["dead_ends"][0])
        text = self.cli("recall", "tachometer")
        self.assertIn("When: Amber indicator flashes", text)
        self.assertLess(text.index("Step 1: Read the tachometer"), text.index("Step 2: Close the bypass"))
        self.assertIn("Dead end: Resetting the panel", text)
        context = self.store.context(query="tachometer", budget_tokens=300)
        self.assertIn("Check: Confirm pressure is steady", context)
        self.assertLessEqual(estimate_tokens(context), 300)
        self.assertEqual(self.store.recall("tachometer", budget_tokens=10), [])

    def test_mcp_and_hermes_packet(self):
        server = Server(self.store)
        _, saved = server._call_tool("memory_remember", {
            "content": "Recover the pump", "kind": "lesson", "lesson": LESSON,
        })
        with self.assertRaisesRegex(ValueError, "kind lesson"):
            server._call_tool("memory_remember", {"content": "Pump", "lesson": LESSON})
        text, result = server._call_tool("memory_recall", {"query": "Amber indicator"})
        self.assertIn("Why: This isolates the return loop", text)
        self.assertEqual(result["memories"][0]["meta"]["lesson"], LESSON)
        packet = build_packet(self.store, "Amber indicator", ["global"], limit=4, budget=180)
        self.assertIn(saved["id"], packet.text)
        self.assertIn("Step 1: Read the tachometer", packet.text)
        self.assertLessEqual(estimate_tokens(packet.text), 180)
        small = build_packet(self.store, "Amber indicator", ["global"], limit=4, budget=12)
        self.assertNotIn(saved["id"], small.text)
        self.assertLessEqual(estimate_tokens(small.text), 12)

    def test_normalization_and_revisions(self):
        store = self.store
        plain = store.remember("Recover the pump", kind="lesson")
        saved = store.remember("Recover the pump", kind="lesson", meta={
            "lesson": {**LESSON, "trigger": " Amber indicator flashes "}, "custom": True,
        })
        self.assertNotEqual(plain.id, saved.id)
        self.assertEqual(store.get(saved.id).meta, {"lesson": LESSON, "custom": True})
        self.assertEqual(store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON}).id, saved.id)
        changed = store.update(saved.id, meta={"lesson": {"steps": ["Inspect the impeller"]}})
        self.assertIn("impeller", store.get(changed.id).content)
        self.assertNotIn("tachometer", store.get(changed.id).content)
        self.assertEqual(store.get(plain.id).content, "Recover the pump")
        for fields in (None, {"steps": "one"}, {"why": " "}, {"unknown": []}, {"checks": [True]}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                store.remember("Invalid lesson", kind="lesson", meta={"lesson": fields})

    def test_export_and_vault_round_trip(self):
        saved = self.store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
        imported = self.open(self.root / "imported.db")
        self.assertEqual(imported.import_(json.loads(json.dumps(list(self.store.export())))), 1)
        self.assertEqual(imported.get(saved.id).meta["lesson"], LESSON)
        self.assertEqual(imported.recall("tachometer")[0].id, saved.id)

        folder = self.root / "vault"
        vault.export(self.store, folder)
        restored = self.open(self.root / "restored.db")
        report = vault.import_(restored, folder)
        self.assertTrue(report["applied"], report)
        self.assertEqual(restored.recall("tachometer")[0].meta["lesson"], LESSON)
        self.assertEqual(vault.import_(restored, folder)["unchanged"], 1)
        note, = folder.rglob("*.md")
        note.write_text(note.read_text().replace("Recover the pump", "Recover the standby pump"))
        update = vault.import_(self.store, folder)
        self.assertTrue(update["applied"], update)
        self.assertEqual(self.store.recall("tachometer")[0].meta["lesson"], LESSON)

    def test_vault_step_edit_replaces_search_content(self):
        self.store.remember("Recover the pump", kind="lesson", meta={"lesson": LESSON})
        folder = self.root / "vault"
        vault.export(self.store, folder)
        note, = folder.rglob("*.md")
        text = note.read_text()
        self.assertEqual(vault.parse(text)[1].strip(), "Recover the pump")
        note.write_text(text.replace("Close the bypass", "Open the return valve"))
        vault.export(self.store, folder)
        self.assertIn("Open the return valve", note.read_text())
        report = vault.import_(self.store, folder)
        self.assertTrue(report["applied"], report)
        current = self.store.recall("valve")[0]
        self.assertEqual(current.meta["lesson"]["steps"], ["Read the tachometer", "Open the return valve"])
        self.assertNotIn("Close the bypass", current.content)
        vault.export(self.store, folder)
        self.assertEqual(vault.import_(self.store, folder)["unchanged"], 1)
