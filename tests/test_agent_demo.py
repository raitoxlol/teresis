"""Offline meeting demo on both Python-only and native installs."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from teresis import cli

NATIVE = find_spec("teresis._mmap_native") is not None


class MeetingDemoTests(unittest.TestCase):
    def invoke(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = cli.main(list(args))
        self.assertEqual(result, status, err.getvalue())
        if status:
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_only_reports_checks_that_ran(self):
        text = self.invoke("demo")
        self.assertIn("North Pier", text)
        self.assertIn("Friday at 9 am", text)
        self.assertIn("Saturday at 10 am", text)
        self.assertIn("Only the meeting time changed", text)
        self.assertEqual("refused to save" in text, NATIVE)
        self.assertEqual("saved a reminder for Saturday" in text, NATIVE)
        self.assertEqual("Skipped the reminder check" in text, not NATIVE)

    def test_repeatable_offline_and_disposable(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            db = root / "owner.db"
            db.write_bytes(b"leave this alone")
            env = {"HOME": home, "HERMES_HOME": str(root / "profile"), "TERESIS_DB": str(db),
                   "TERESIS_EMBED": "invalid", "TERESIS_RERANK": "invalid", "TERESIS_WEIGHTS": "invalid"}
            with (patch.dict(os.environ, env), patch.object(tempfile, "tempdir", home),
                  patch("socket.socket.connect") as connect, patch("teresis.sessions.sync") as sync,
                  patch.object(cli, "_open_store", side_effect=AssertionError("opened the user store"))):
                result = self.invoke("demo", "--json")
                self.assertEqual(result, self.invoke("--json", "--db", str(root / "other.db"), "demo"))
                connect.assert_not_called()
                sync.assert_not_called()
            self.assertEqual(list(root.iterdir()), [db])
            self.assertEqual(db.read_bytes(), b"leave this alone")
        self.assertEqual(json.loads(result), {
            "venue": "The field guide team meets at North Pier.",
            "before": "Friday at 9 am", "after": "Saturday at 10 am", "citation": "replaced",
            "reminder": "Saturday at 10 am" if NATIVE else None,
        })

    def test_failed_citation_check_never_reports_success(self):
        unchanged = {"items": [{"status": "current"}, {"status": "current"}]}
        with patch("teresis.project.Project.check_citations", return_value=unchanged):
            self.assertIn("meeting time", self.invoke("demo", "--json", status=1))

    @unittest.skipUnless(NATIVE, "native extension not built")
    def test_requires_real_rejection_and_cleans_up_on_failure(self):
        from teresis.agent_store import AgentStore

        with tempfile.TemporaryDirectory() as folder, patch.object(tempfile, "tempdir", folder):
            with patch.object(AgentStore, "publish", return_value=None):
                self.assertIn("outdated reminder was accepted", self.invoke("demo", status=1))
            with patch.object(AgentStore, "publish", side_effect=ValueError("invalid request")):
                self.assertIn("invalid request", self.invoke("demo", status=1))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_cli_startup_does_not_load_demo_or_native_engine(self):
        code = ("import sys, teresis.cli\n"
                "teresis.cli.build_parser()\n"
                "for name in ('meeting_demo', 'witness', 'agent_store', '_mmap_native'):\n"
                "    if 'teresis.' + name in sys.modules: print(name)\n")
        result = subprocess.run([sys.executable, "-c", code], text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout, "")
