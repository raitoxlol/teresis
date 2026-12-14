"""The practice app should be useful without ever opening a configured database."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import answers, cli, review, sessions


class PracticeTests(unittest.TestCase):
    def test_demo_is_an_independent_disposable_store(self):
        calls = 0

        def inspect(store, *, demo, **options):
            nonlocal calls
            calls += 1
            self.assertTrue(demo)
            self.assertEqual(str(store.path), ":memory:")
            self.assertIsNone(store.embedder)
            self.assertIsNone(store.reranker)
            scope = "project/atlas"
            project = store.project(scope)
            changes = project.changes("before-fieldwork")
            self.assertEqual(changes["counts"]["revised"], 1)
            self.assertGreater(changes["counts"]["added"], 0)
            current = next(r for r in changes["items"] if r["key"] == "meeting")
            first, latest = store.history(current["id"])
            self.assertEqual(latest.id, current["id"])
            plan = project.preview_restore(first.id)
            self.assertIn("Saturday", plan["current"]["content"])
            self.assertIn("Friday", plan["source"]["content"])
            self.assertTrue(store.conflicts(scope))
            booth = answers.ask(store, "What color is the ticket booth?", scope=scope)
            self.assertEqual(booth["status"], "needs_review")
            self.assertTrue(store.list_blocks("user"))
            self.assertTrue(review.queue(store))
            for query in ("When does the last ferry leave?", "Where do we meet?"):
                result = answers.ask(store, query, scope=scope, inherit=False)
                self.assertEqual(result["status"], "found", query)
                self.assertNotIn(first.id, result["text"])
            listed = sessions.recent(store)
            self.assertEqual(len(listed), 3)  # sample sessions; the real home is never read
            self.assertEqual({r["harness"] for r in listed}, {"claude-code", "codex"})
            self.assertTrue(sessions.search(store, "offline edition"))
            self.assertFalse(store.recall("aardvark", scope=scope))
            store.remember("aardvark", scope=scope)

        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "owner.sqlite"
            with patch.dict(os.environ, {"TERESIS_DB": str(db)}), patch("teresis.ui.serve", inspect):
                for args in (["ui", "--demo"], ["--db", str(db), "ui", "--demo", "--no-browser"]):
                    self.assertEqual(cli.main(args), 0)
            self.assertEqual(calls, 2)
            self.assertFalse(db.exists())
