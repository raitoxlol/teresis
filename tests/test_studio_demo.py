"""The practice app should be useful without ever opening a configured database."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from teresis import answers, cli, review, sessions


class PracticeTests(unittest.TestCase):
    def test_cli_demo_checks_citations_without_opening_real_data(self):
        native = find_spec("teresis._mmap_native") is not None
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "owner.db"
            env = {"TERESIS_DB": str(db), "TERESIS_EMBED": "invalid"}
            out = io.StringIO()
            with patch.dict(os.environ, env), patch.object(sessions, "sync") as sync, redirect_stdout(out):
                self.assertEqual(cli.main(["--db", str(db), "demo", "--json"]), 0)
            result = json.loads(out.getvalue())
            self.assertIn("North Pier", result["venue"])
            self.assertEqual(result["before"], "Friday at 9 am")
            self.assertEqual(result["after"], "Saturday at 10 am")
            self.assertEqual(result["citation"], "replaced")
            self.assertEqual(result["reminder"], result["after"] if native else None)
            sync.assert_not_called()
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_cli_describes_only_the_checks_it_ran(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["demo"]), 0)
        text = out.getvalue()
        self.assertIn("Only the meeting time changed", text)
        native = find_spec("teresis._mmap_native") is not None
        self.assertEqual("refused to save" in text, native)
        self.assertEqual("saved a reminder for Saturday" in text, native)
        self.assertEqual("Skipped the reminder check" in text, not native)

    def test_cli_does_not_report_success_when_a_check_fails(self):
        out, err = io.StringIO(), io.StringIO()
        with patch("teresis.demo.correction_demo", side_effect=RuntimeError("unexpected save")):
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(cli.main(["--json", "demo"]), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("unexpected save", err.getvalue())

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
