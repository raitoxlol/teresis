"""First use, repeat setup and disconnect in a disposable home."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import doctor


class AgentSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = self.home / "my data" / "shared.db"
        self.config = self.home / ".gemini/settings.json"
        self.config.parent.mkdir()
        self.config.write_text('{"ui":{"theme":"light"},"mcpServers":{"other":{"command":"x"}}}')
        self.cli = [sys.executable, "-m", "teresis"]
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("TERESIS_")}
        self.env.update(HOME=str(self.home), PATH=str(self.home / "empty"),
                        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))

    def run_cli(self, *args, code=0):
        p = subprocess.run([*self.cli, *args, "--home", str(self.home), "--db", str(self.db)],
                           env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        self.assertNotIn("Traceback", p.stderr)
        return p

    def configure(self, **options):
        return doctor.setup(self.home, db=self.db, only=["gemini"], **options)[0]

    def test_first_use_repeat_and_remove(self):
        before = self.config.read_bytes()
        listing = json.loads(self.run_cli("setup", "--list", "--json").stdout)
        self.assertEqual(next(r["detail"] for r in listing if r["client"] == "gemini"), str(self.config))
        args = ("setup", "--only", "gemini")
        self.assertIn("would write", self.run_cli(*args, "--dry-run").stdout)
        self.assertEqual(before, self.config.read_bytes())
        self.assertFalse(self.db.parent.exists())
        self.assertIn("teresis doctor --only gemini --proof", self.run_cli(*args).stdout)
        saved = self.config.read_bytes()
        self.assertEqual(json.loads(self.run_cli(*args, "--json").stdout)[0]["status"], "already")
        self.assertEqual(saved, self.config.read_bytes())
        (self.home / ".claude.json").write_text("invalid unrelated config")
        report = json.loads(self.run_cli("doctor", "--proof", "--only", "gemini", "--json").stdout)
        checks = {c["name"]: c for c in report["checks"]}
        self.assertTrue(checks["client:gemini"]["ok"])
        self.assertTrue(checks["mcp_proof"]["ok"])
        self.assertNotIn("client:claude-code", checks)
        self.assertEqual(report["provenance"]["active"], 0)
        self.assertIn("would remove", self.run_cli(*args, "--remove", "--dry-run").stdout)
        self.assertEqual(saved, self.config.read_bytes())
        self.run_cli(*args, "--remove")
        self.assertEqual(json.loads(before), json.loads(self.config.read_bytes()))
        self.assertIn("absent", self.run_cli(*args, "--remove").stdout)
        self.assertTrue(self.db.is_file())

    def test_bad_selection_never_writes(self):
        before = self.config.read_bytes()
        for invalid in ("", "gemini,codez", ",gemini"):
            self.run_cli("setup", "--only", invalid, code=2)
        self.run_cli("doctor", "--only", "codez", code=2)
        self.run_cli("setup", "--remove", code=2)
        self.run_cli("setup", "--only", "hermes", "--hermes-profile", "test", code=2)
        self.run_cli("setup", "--only", "codex", code=1)
        self.assertFalse(self.db.exists())
        self.assertEqual(before, self.config.read_bytes())

    def test_explicit_hermes_requires_a_selected_profile(self):
        (self.home / ".hermes").mkdir()
        self.assertFalse(doctor.run_doctor(self.db, home=self.home, only=["hermes"])["ok"])

    def test_refuse_custom_entries_and_policy_conflicts(self):
        for entry in (None, {"disabled": True}, {"command": "/custom", "args": ["serve"]},
                      {"command": "teresis", "args": ["serve"], "env": {"X": "custom"}},
                      {"command": "teresis", "args": ["serve", "--db", str(self.home / "other.db")]},
                      {"command": "teresis", "args": ["serve", "--scope", 1]}):
            self.config.write_text(json.dumps({"mcpServers": {"teresis": entry}}))
            before = self.config.read_bytes()
            for remove in (False, True):
                self.assertEqual(self.configure(remove=remove)["status"], "failed")
                self.assertEqual(before, self.config.read_bytes())
        for policy in ({"allowed": ["other"]}, {"excluded": ["teresis"]}):
            self.config.write_text(json.dumps({"mcp": policy}))
            self.assertIn("blocks teresis", self.configure()["detail"])
            self.assertFalse(doctor.run_doctor(self.db, home=self.home, only=["gemini"])["ok"])

    def test_duplicate_json_symlink_and_write_failure(self):
        self.config.write_text('{"mcpServers":{},"mcpServers":{}}')
        self.assertEqual(self.configure()["status"], "failed")
        self.config.write_text("{}")
        with patch("teresis.doctor.os.replace", side_effect=OSError("disk full")):
            self.assertEqual(self.configure()["status"], "failed")
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])
        self.assertEqual(self.config.read_text(), "{}")
        target = self.config.rename(self.home / "other")
        self.config.symlink_to(target)
        self.assertEqual(self.configure()["status"], "failed")
        self.assertEqual(target.read_text(), "{}")

    def test_respect_alternate_client_directories(self):
        alternate = self.home / "elsewhere"
        with patch.dict(os.environ, {k: str(alternate) for k in ("GEMINI_CLI_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR")}):
            paths = {c.id: c.config for c in doctor.clients()}
            self.assertEqual(paths["gemini"], alternate / ".gemini/settings.json")
            self.assertEqual(paths["codex"], alternate / "config.toml")
            self.assertEqual(paths["claude-code"], alternate / ".claude.json")
            self.assertEqual(next(c.config for c in doctor.clients(self.home) if c.id == "gemini"), self.config)

    @unittest.skipIf(doctor.tomllib is None, "needs TOML parser")
    def test_codex_remove_preserves_neighbors_and_refuses_modified_launcher(self):
        config = self.home / ".codex/config.toml"
        config.parent.mkdir()
        before = b'# keep this comment\r\nmodel = "custom"\r\n'
        config.write_bytes(before)

        def setup(remove=False):
            return doctor.setup(self.home, db=self.db, only=["codex"], remove=remove)[0]["status"]

        self.assertEqual(setup(), "configured")
        generated = config.read_bytes()
        edited = generated + b'enabled = false\n'
        config.write_bytes(edited)
        self.assertEqual(setup(), "failed")
        self.assertEqual(setup(True), "failed")
        self.assertEqual(config.read_bytes(), edited)
        config.write_bytes(generated + b'# next\n[other]\nvalue = 1\n')
        self.assertEqual(setup(True), "removed")
        self.assertEqual(config.read_bytes(), before + b'# next\n[other]\nvalue = 1\n')

    def test_bad_database_and_failed_probe(self):
        for bad in (self.home / "private.agent", self.config, self.home):
            with self.assertRaises(ValueError):
                doctor.setup(self.home, db=bad, only=["gemini"])
        self.assertNotIn("teresis", self.config.read_text())
        with patch("teresis.doctor.subprocess.run", side_effect=subprocess.TimeoutExpired("test", 15)):
            self.assertFalse(doctor._mcp_proof().ok)
