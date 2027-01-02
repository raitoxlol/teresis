import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from teresis.doctor import clients, run_doctor, setup, tomllib


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.home = Path(self.d.name)
        (self.home / ".claude.json").write_text(json.dumps({"numStartups": 3}))
        (self.home / ".cursor").mkdir()
        (self.home / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "config.toml").write_text('model = "gpt-5"\n')

    def tearDown(self):
        self.d.cleanup()

    def test_json_clients_configured_and_preserved(self):
        rows = {r["client"]: r for r in setup(self.home)}
        self.assertEqual(rows["claude-code"]["status"], "configured")
        data = json.loads((self.home / ".claude.json").read_text())
        self.assertEqual(data["numStartups"], 3)
        self.assertIn("teresis", data["mcpServers"])
        self.assertIn("serve", data["mcpServers"]["teresis"]["args"])
        cursor = json.loads((self.home / ".cursor" / "mcp.json").read_text())
        self.assertIn("other", cursor["mcpServers"])
        self.assertIn("teresis", cursor["mcpServers"])

    @unittest.skipIf(tomllib is None, "Codex TOML verification needs a parser")
    def test_toml_appended_and_idempotent(self):
        setup(self.home)
        text = (self.home / ".codex" / "config.toml").read_text()
        self.assertIn('model = "gpt-5"', text)
        self.assertEqual(text.count("[mcp_servers.teresis]"), 1)
        rows = {r["client"]: r for r in setup(self.home)}
        self.assertEqual(rows["codex"]["status"], "already")
        self.assertEqual((self.home / ".codex" / "config.toml").read_text().count("[mcp_servers.teresis]"), 1)

    def test_unparsed_codex_config_is_left_untouched(self):
        config = self.home / ".codex" / "config.toml"
        before = config.read_bytes()
        with patch("teresis.doctor.tomllib", None):
            result = setup(self.home, only=["codex"])[0]
            report = run_doctor(self.home / "doctor.db", home=self.home, only=["codex"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(config.read_bytes(), before)
        codex = next(c for c in report["checks"] if c["name"] == "client:codex")
        self.assertFalse(codex["ok"])
        self.assertIn("tomli", codex["detail"])

    @unittest.skipIf(tomllib is None, "Codex TOML verification needs a parser")
    def test_invalid_codex_config_is_left_untouched(self):
        config = self.home / ".codex" / "config.toml"
        config.write_text("broken = [")
        self.assertEqual(setup(self.home, only=["codex"])[0]["status"], "failed")
        self.assertEqual(config.read_text(), "broken = [")

    def test_dry_run_writes_nothing(self):
        rows = {r["client"]: r for r in setup(self.home, dry_run=True)}
        self.assertEqual(rows["claude-code"]["status"], "configured")
        self.assertNotIn("mcpServers", json.loads((self.home / ".claude.json").read_text()))
        self.assertNotIn("[mcp_servers.teresis]", (self.home / ".codex" / "config.toml").read_text())

    def test_only_filter_and_missing_clients(self):
        rows = {r["client"]: r for r in setup(self.home, only=["cursor", "hermes"])}
        self.assertEqual(set(rows), {"cursor", "hermes"})
        self.assertEqual(rows["hermes"]["status"], "skipped")

    def test_bad_json_is_reported_not_clobbered(self):
        (self.home / ".claude.json").write_text("{not json")
        rows = {r["client"]: r for r in setup(self.home)}
        self.assertEqual(rows["claude-code"]["status"], "failed")
        self.assertEqual((self.home / ".claude.json").read_text(), "{not json")

    def test_hermes_install_is_partial_and_keeps_the_profile(self):
        h = self.home / ".hermes"
        h.mkdir()
        config = h / "config.yaml"
        config.write_text("memory:\n  provider: existing\n")
        db = self.home / "shared.db"
        result = setup(self.home, db=db, only=["hermes"])[0]
        self.assertEqual(result["status"], "partial")
        self.assertIn(str(db), result["detail"])
        self.assertTrue((h / "plugins/teresis/plugin.yaml").is_file())
        self.assertEqual(config.read_text(), "memory:\n  provider: existing\n")
        self.assertFalse(next(c["ok"] for c in run_doctor(db, home=self.home)["checks"]
                              if c["name"] == "client:hermes"))

    def test_general_setup_preserves_existing_hermes_install(self):
        from teresis.hermes import install

        h = self.home / ".hermes"
        h.mkdir()
        config = h / "config.yaml"
        config.write_bytes(b"memory:\n  provider: existing\n")
        dest = install(h, link=True)
        link = dest / "teresis"
        original = os.readlink(link)
        before = config.read_bytes()
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = setup(self.home, db=self.home / "shared.db", only=["hermes"], dry_run=dry_run)[0]
                self.assertEqual(result["status"], "partial")
                self.assertTrue(link.is_symlink())
                self.assertEqual(os.readlink(link), original)
                self.assertEqual(config.read_bytes(), before)
                self.assertIn("unchanged", result["detail"])

    def test_general_setup_preserves_native_hermes_install(self):
        h = self.home / ".hermes"
        dest = h / "plugins" / "teresis"
        dest.mkdir(parents=True)
        config = h / "config.yaml"
        config.write_bytes(b"memory:\n  provider: native\n")
        files = {"__init__.py": b"# native plugin\n", "plugin.yaml": b"name: native\n"}
        for name, content in files.items():
            (dest / name).write_bytes(content)
        before = config.read_bytes()
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = setup(self.home, db=self.home / "shared.db", only=["hermes"], dry_run=dry_run)[0]
                self.assertEqual(result["status"], "partial")
                for name, content in files.items():
                    self.assertEqual((dest / name).read_bytes(), content)
                self.assertFalse((dest / "teresis").exists())
                self.assertEqual(config.read_bytes(), before)
                self.assertIn("unchanged", result["detail"])

    def test_general_setup_preserves_dangling_hermes_plugin_link(self):
        dest = self.home / ".hermes" / "plugins" / "teresis"
        dest.parent.mkdir(parents=True)
        dest.symlink_to("missing-plugin", target_is_directory=True)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = setup(self.home, db=self.home / "shared.db", only=["hermes"], dry_run=dry_run)[0]
                self.assertEqual(result["status"], "partial")
                self.assertTrue(dest.is_symlink())
                self.assertEqual(os.readlink(dest), "missing-plugin")
                self.assertIn("unchanged, not verified", result["detail"])

    def test_general_setup_refuses_symlinked_hermes_plugin_root(self):
        h = self.home / ".hermes"
        h.mkdir()
        target = self.home / "plugin-target"
        target.mkdir()
        (h / "plugins").symlink_to(target, target_is_directory=True)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                result = setup(self.home, db=self.home / "shared.db", only=["hermes"], dry_run=dry_run)[0]
                self.assertEqual(result["status"], "failed")
                self.assertIn("symlinked Hermes plugin directory", result["detail"])
                self.assertEqual(list(target.iterdir()), [])

    def test_setup_pins_two_real_mcp_processes_to_the_same_database(self):
        pinned = self.home / "shared dir" / "service 🪴.db"
        unrelated = self.home / "wrong.db"
        # Claude and Cursor are always testable. Also exercise the actual Codex-generated
        # command, where a genuine TOML parser is available.
        target = "codex" if tomllib is not None else "claude-code"
        source = Path(__file__).resolve().parents[1] / "src"
        env = dict(os.environ, HOME=str(self.home), PYTHONPATH=str(source), PATH=str(self.home / "empty-bin"),
                   XDG_DATA_HOME=str(self.home / "data"), PYTHONDONTWRITEBYTECODE="1",
                   TERESIS_DB=str(unrelated))
        for key in list(env):
            if key.startswith(("TERESIS_EMBED", "TERESIS_RERANK")):
                env.pop(key)
        cli = [sys.executable, "-B", "-m", "teresis"]
        rows = subprocess.run([*cli, "setup", "--only", f"cursor,{target}", "--db", str(pinned), "--json"],
                              env=env, text=True, capture_output=True, timeout=10, check=True)
        self.assertEqual([r["status"] for r in json.loads(rows.stdout)], ["configured", "configured"])
        cursor = json.loads((self.home / ".cursor/mcp.json").read_text())["mcpServers"]["teresis"]
        if target == "codex":
            writer = tomllib.loads((self.home / ".codex/config.toml").read_text())["mcp_servers"]["teresis"]
        else:
            writer = json.loads((self.home / ".claude.json").read_text())["mcpServers"]["teresis"]

        def call_tool(entry, name, arguments, process_env):
            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": name, "arguments": arguments}},
            ]
            result = subprocess.run([entry["command"], *entry["args"]],
                                    env={**process_env, **entry.get("env", {})}, text=True,
                                    input="\n".join(map(json.dumps, messages)) + "\n",
                                    capture_output=True, timeout=10, check=True)
            response = json.loads(result.stdout.splitlines()[-1])["result"]
            self.assertFalse(response["isError"], response)
            return response["structuredContent"]

        nonce = "apricot orbit z27"
        scope = "project/quality"
        written = call_tool(writer, "memory_remember", {"content": nonce, "scope": scope}, env)
        read_env = {k: v for k, v in env.items() if k != "TERESIS_DB"}
        recalled = call_tool(cursor, "memory_recall", {"query": nonce, "scope": scope, "inherit": False}, read_env)
        self.assertEqual([m["id"] for m in recalled["memories"]], [written["id"]])
        self.assertFalse(unrelated.exists())
        self.assertFalse((self.home / "data/teresis/memory.db").exists())


class DoctorTests(unittest.TestCase):
    def test_healthy_on_fresh_db(self):
        # A Codex binary on PATH would require optional tomli on Python 3.10.
        with tempfile.TemporaryDirectory() as d, patch("teresis.doctor.shutil.which", return_value=None):
            home = Path(d)
            db = home / "doctor.db"
            (home / ".claude.json").write_text("{}")
            setup(home, db=db)
            res = run_doctor(db, home=home)
            names = {c["name"]: c for c in res["checks"]}
            self.assertTrue(names["client:claude-code"]["ok"])
            self.assertTrue(names["python"]["ok"])
            self.assertTrue(names["sqlite-fts5"]["ok"])
            self.assertTrue(names["store"]["ok"])
            self.assertTrue(names["graph"]["ok"])
            self.assertEqual(res["failed"], 0)
            self.assertTrue(res["ok"])

    def test_unconfigured_client_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / ".claude.json").write_text(json.dumps({"mcpServers": {}}))
            res = run_doctor(home / "x.db", home=home)
            claude = next(c for c in res["checks"] if c["name"] == "client:claude-code")
            self.assertFalse(claude["ok"])
            self.assertFalse(res["ok"])

    def test_reports_configured_clients(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / ".claude.json").write_text(json.dumps({"mcpServers": {}}))
            res = run_doctor(Path(d) / "x.db", home=home)
            claude = next(c for c in res["checks"] if c["name"] == "client:claude-code")
            self.assertFalse(claude["ok"])
            self.assertIn("teresis setup", claude["detail"])
            setup(home, db=Path(d) / "x.db")
            res = run_doctor(Path(d) / "x.db", home=home)
            claude = next(c for c in res["checks"] if c["name"] == "client:claude-code")
            self.assertTrue(claude["ok"])
            self.assertIn("agent not started", claude["detail"])
            res = run_doctor(Path(d) / "other.db", home=home)
            claude = next(c for c in res["checks"] if c["name"] == "client:claude-code")
            self.assertFalse(claude["ok"])

    def test_nonempty_unpinned_launcher_is_not_healthy(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            config = home / ".claude.json"
            config.write_text(json.dumps({"mcpServers": {"teresis": {"command": "/missing", "args": ["serve"]}}}))
            res = run_doctor(home / "x.db", home=home)
            self.assertFalse(res["ok"])
            self.assertFalse(next(c["ok"] for c in res["checks"] if c["name"] == "client:claude-code"))

    @unittest.skipIf(tomllib is None, "Codex TOML verification needs a parser")
    def test_disabled_codex_launcher_is_not_healthy(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            config = home / ".codex" / "config.toml"
            config.parent.mkdir()
            db = home / "shared.db"
            setup(home, db=db, only=["codex"])
            with config.open("a") as f:
                f.write('"enabled" = false\n')
            res = run_doctor(db, home=home)
            self.assertFalse(res["ok"])
            self.assertFalse(next(c["ok"] for c in res["checks"] if c["name"] == "client:codex"))

    def test_client_detection(self):
        with tempfile.TemporaryDirectory() as d:
            ids = {c.id for c in clients(Path(d))}
            self.assertEqual(ids, {"claude-code", "cursor", "codex", "gemini", "hermes"})


class JournalDoctorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.journal = self.home / "data/teresis/memory.agent"
        self.sqlite = self.journal.with_suffix(".db")
        env = patch.dict(os.environ, XDG_DATA_HOME=str(self.home / "data"), TERESIS_DB="")
        env.start()
        self.addCleanup(env.stop)

    def check_journal(self, db=None, **options):
        with patch("sqlite3.connect", side_effect=AssertionError("unexpected SQLite open")), \
                patch("teresis.doctor.clients", side_effect=AssertionError("unrelated launcher check")), \
                patch("teresis.doctor._check_embedder", side_effect=AssertionError("unexpected network probe")):
            result = run_doctor(db, home=self.home, **options)
        self.assertEqual(result["provenance"], {})
        checks = {c["name"]: c for c in result["checks"]}
        self.assertLessEqual(checks.keys(), {"python", "store", "live_proof", "embedder"})
        return result, checks

    def test_fresh_and_explicit_sqlite_keep_legacy_checks(self):
        with patch("teresis.doctor.shutil.which", return_value=None):
            self.assertTrue(run_doctor(home=self.home)["ok"])
            self.assertTrue(self.sqlite.exists())
            self.assertFalse(self.journal.exists())
            self.journal.touch(mode=0o600)
            with patch.dict(os.environ, TERESIS_DB=str(self.journal)):
                result = run_doctor(self.sqlite, home=self.home, proof=True)
            self.assertTrue(result["ok"], result)
            self.assertIn("live_proof", {c["name"] for c in result["checks"]})
            with patch.dict(os.environ, TERESIS_DB=str(self.sqlite)):
                self.assertTrue(run_doctor(home=self.home)["ok"])

    def test_ambiguous_workspace_preserves_both_files(self):
        self.journal.parent.mkdir(parents=True)
        self.journal.write_bytes(b"native marker")
        self.sqlite.write_bytes(b"legacy marker")
        result, checks = self.check_journal()
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed"], 1)
        self.assertIn("both stores", checks["store"]["detail"])
        self.assertIn("--db", checks["store"]["detail"])
        self.assertEqual(self.sqlite.read_bytes(), b"legacy marker")
        self.assertEqual(self.journal.read_bytes(), b"native marker")

    def test_cli_preserves_json_contract_and_fails_on_missing_journal(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from teresis.__main__ import main

        out = StringIO()
        with redirect_stdout(out):
            status = main(["doctor", "--db", str(self.journal), "--home", str(self.home), "--json"])
        self.assertEqual(status, 1)
        report = json.loads(out.getvalue())
        self.assertEqual(set(report), {"db", "checks", "version", "provenance", "failed", "ok"})
        self.assertEqual(report["db"], str(self.journal))
        self.assertFalse(self.journal.parent.exists())

    def test_missing_or_unavailable_journal_never_creates_a_store(self):
        from teresis.doctor import live_proof

        result, checks = self.check_journal(self.journal)
        self.assertFalse(result["ok"])
        self.assertIn("does not exist", checks["store"]["detail"])
        self.assertFalse(self.journal.parent.exists())
        self.journal.parent.mkdir(parents=True)
        self.journal.touch(mode=0o600)
        with self.assertRaisesRegex(ValueError, "SQLite"):
            live_proof()
        with patch.dict(sys.modules, {"teresis._mmap_native": None}):
            result, checks = self.check_journal()
        self.assertFalse(result["ok"])
        self.assertIn("native support unavailable", checks["store"]["detail"])
        self.assertFalse(self.sqlite.exists())

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
    def test_doctor_keeps_studio_on_its_only_journal(self):
        from teresis.journal_memory import JournalMemory
        from teresis.storage_paths import studio_journal

        with JournalMemory(self.journal) as store:
            store.remember("Private amber lantern")
        self.journal.chmod(0o400)
        original = self.journal.read_bytes()
        self.assertEqual(studio_journal(None), self.journal)
        result, checks = self.check_journal()
        self.assertTrue(result["ok"], checks)
        self.assertEqual(result["db"], str(self.journal))
        self.assertIn("verified through revision 1", checks["store"]["detail"])
        self.assertNotIn("Private amber lantern", json.dumps(result))
        self.assertEqual(studio_journal(None), self.journal)
        self.assertEqual(self.journal.read_bytes(), original)
        self.assertEqual(list(self.journal.parent.iterdir()), [self.journal])

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
    def test_explicit_and_env_journal_do_not_probe_or_repair(self):
        from teresis.journal_memory import JournalMemory

        path = self.home / "project.agent"
        with JournalMemory(path) as store:
            store.remember("Private amber lantern")
        original = path.read_bytes()
        with patch.dict(os.environ, TERESIS_DB=str(path)):
            result, checks = self.check_journal(proof=True, embed=True)
        self.assertEqual(result["db"], str(path))
        self.assertTrue(checks["store"]["ok"])
        self.assertFalse(checks["live_proof"]["ok"])
        self.assertFalse(checks["embedder"]["ok"])
        self.assertEqual(result["failed"], 2)
        self.assertEqual(path.read_bytes(), original)
        path.write_bytes(original[:-1])
        result, checks = self.check_journal(path)
        self.assertFalse(result["ok"])
        self.assertIn("verification failed", checks["store"]["detail"])
        self.assertEqual(path.read_bytes(), original[:-1])
        self.assertFalse(self.sqlite.exists())


class HermesDoctorTests(unittest.TestCase):
    """Doctor reads each Hermes profile: provider, plugin version, db_path and the database."""

    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.home = Path(self.d.name)
        self.root = self.home / ".hermes"
        self.root.mkdir()
        (self.root / "config.yaml").write_text("memory:\n  provider: ''\n")

    def tearDown(self):
        self.d.cleanup()

    def _profile(self, name: str, *, provider: str = "teresis", db: Path | None = None) -> Path:
        from teresis.hermes_setup import install

        home = self.root / "profiles" / name
        home.mkdir(parents=True)
        lines = ["memory: # Selected memory provider", "  memory_enabled: true", f"  provider: '{provider}'"]
        if db is not None:
            lines += ["plugins: # Plugins", "  teresis: # Profile settings", f"    db_path: {db}", "    capture_turns: true"]
        (home / "config.yaml").write_text("\n".join(lines) + "\n")
        install(home)
        return home

    def _hermes_checks(self) -> dict:
        res = run_doctor(self.home / "shared.db", home=self.home)
        return {c["name"]: c for c in res["checks"] if c["name"].startswith("client:hermes")}

    def test_current_profile_is_healthy_and_reports_its_database(self):
        from teresis import MemoryStore

        db = self.home / "max.db"
        with MemoryStore(db) as store:
            store.remember("The deploy box is called hydra.", scope="hermes/max")
        self._profile("max", db=db)
        checks = self._hermes_checks()
        self.assertEqual(set(checks), {"client:hermes/max"})
        max_check = checks["client:hermes/max"]
        self.assertTrue(max_check["ok"], max_check["detail"])
        self.assertIn("turn capture on", max_check["detail"])
        self.assertIn(f"{db} (1 memories)", max_check["detail"])

    def _journal_check(self, home):
        from teresis.doctor import _check_hermes_profile

        with patch("sqlite3.connect", side_effect=AssertionError("unexpected SQLite open")):
            check, selected = _check_hermes_profile(home.name, home)
        self.assertTrue(selected)
        return check

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
    def test_explicit_journal_is_verified_read_only_and_reports_incomplete_writes(self):
        from teresis.journal_memory import JournalMemory

        home = self._profile("max")
        with (home / "config.yaml").open("a") as config:
            config.write("plugins:\n  teresis:\n    db_path: '$HERMES_HOME/teresis/migrated.agent'\n")
        path = home / "teresis" / "migrated.agent"
        with JournalMemory(path) as store:
            store.remember("The lantern is amber.")
        path.with_name("memory.db").touch()  # A migration retains the original.
        original = path.read_bytes()
        path.chmod(0o400)
        check = self._journal_check(home)
        self.assertTrue(check.ok, check.detail)
        self.assertIn(f"native journal {path.resolve()}", check.detail)
        self.assertIn("verified through revision 1", check.detail)
        self.assertEqual(path.read_bytes(), original)
        path.chmod(0o600)
        path.write_bytes(original[:-1])
        check = self._journal_check(home)
        self.assertFalse(check.ok)
        self.assertIn("verification failed", check.detail)
        self.assertEqual(path.read_bytes(), original[:-1])

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
    def test_implicit_journal_is_not_created_and_ambiguous_stores_require_selection(self):
        from teresis.journal_memory import JournalMemory

        home = self._profile("max")
        journal = home / "teresis" / "memory.agent"
        with patch.dict(os.environ, TERESIS_DB="", XDG_DATA_HOME=str(self.home / "xdg")):
            check = self._journal_check(home)
        self.assertTrue(check.ok, check.detail)
        self.assertIn("will be created on first use", check.detail)
        self.assertIn(str(journal.resolve()), check.detail)
        self.assertFalse(journal.parent.exists())
        (home / ".env").write_text(f"TERESIS_DB={self.home / 'legacy.db'}\n")
        with patch.dict(os.environ, TERESIS_DB="", XDG_DATA_HOME=str(self.home / "xdg")):
            self.assertIn(str(journal.resolve()), self._journal_check(home).detail)
        with patch.dict(os.environ, TERESIS_DB=str(self.home / "legacy.db")):
            self.assertIn("memory.db", self._journal_check(home).detail)
        with JournalMemory(journal) as store:
            store.remember("The lantern is amber.")
        self.assertIn("verified through revision", self._journal_check(home).detail)
        journal.with_suffix(".db").touch()
        check = self._journal_check(home)
        self.assertFalse(check.ok)
        self.assertIn("set plugins.teresis.db_path explicitly", check.detail)

    def test_existing_journal_without_native_support_never_falls_back_to_sqlite(self):
        home = self._profile("max")
        path = home / "teresis" / "memory.agent"
        path.parent.mkdir(mode=0o700)
        path.touch(mode=0o600)
        with patch.dict(sys.modules, {"teresis._mmap_native": None}):
            check = self._journal_check(home)
        self.assertFalse(check.ok)
        self.assertIn("native support unavailable", check.detail)
        self.assertFalse(path.with_suffix(".db").exists())

    def test_journal_with_unsupported_turn_capture_is_not_reported_healthy(self):
        home = self._profile("max", db=Path("$HERMES_HOME/teresis/memory.agent"))
        check = self._journal_check(home)
        self.assertFalse(check.ok)
        self.assertIn("plugins.teresis.capture_turns", check.detail)

    def test_stale_plugin_copy_fails_with_the_upgrade_command(self):
        home = self._profile("max", db=self.home / "max.db")
        manifest = home / "plugins/teresis/plugin.yaml"
        manifest.write_text(manifest.read_text().replace("version: ", "version: 0.1.1\nold_version: ", 1))
        check = self._hermes_checks()["client:hermes/max"]
        self.assertFalse(check["ok"])
        self.assertIn("Teresis 0.1.1, older than this CLI", check["detail"])
        self.assertIn("teresis hermes install --activate --profile max", check["detail"])

    def test_unselected_copy_is_harmless_when_another_profile_uses_teresis(self):
        from teresis.hermes_setup import install

        install(self.root)  # what `teresis setup` leaves in the default home
        alone = self._hermes_checks()
        self.assertFalse(alone["client:hermes"]["ok"])  # nothing uses it yet: finish the setup
        self._profile("max", db=self.home / "max.db")
        checks = self._hermes_checks()
        self.assertTrue(checks["client:hermes"]["ok"], checks["client:hermes"]["detail"])
        self.assertTrue(checks["client:hermes/max"]["ok"], checks["client:hermes/max"]["detail"])

    def test_no_profile_using_teresis_is_not_a_failure(self):
        checks = self._hermes_checks()
        self.assertEqual(list(checks), ["client:hermes"])
        self.assertTrue(checks["client:hermes"]["ok"])
        self.assertIn("no Hermes profile uses Teresis", checks["client:hermes"]["detail"])

    def test_newer_database_schema_fails(self):
        import sqlite3

        from teresis.store import SCHEMA_VERSION

        db = self.home / "future.db"
        conn = sqlite3.connect(db)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        conn.close()
        self._profile("max", db=db)
        check = self._hermes_checks()["client:hermes/max"]
        self.assertFalse(check["ok"])
        self.assertIn("newer than this CLI", check["detail"])

    def test_empty_database_file_is_not_reported_unreadable(self):
        db = self.home / "empty.db"
        db.write_bytes(b"")
        self._profile("max", db=db)
        check = self._hermes_checks()["client:hermes/max"]
        self.assertTrue(check["ok"], check["detail"])
        self.assertIn("(0 memories)", check["detail"])


if __name__ == "__main__":
    unittest.main()


class DbPermissionsCheckTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_world_readable_db_warns_but_does_not_fail(self):
        import stat
        from teresis.store import MemoryStore

        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "m.db"
            MemoryStore(db, embedder=None).close()
            os.chmod(db, 0o644)
            res = run_doctor(db, home=Path(d) / "home")
            (perm,) = [c for c in res["checks"] if c["name"] == "db-perms"]
            self.assertFalse(perm["ok"])
            self.assertTrue(perm["warning"])
            self.assertIn("chmod 600", perm["detail"])
            self.assertEqual(res["failed"],
                             sum(1 for c in res["checks"] if not c["ok"] and not c.get("warning")))

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_private_db_is_quiet(self):
        from teresis.store import MemoryStore

        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "m.db"
            MemoryStore(db, embedder=None).close()
            os.chmod(db, 0o600)
            res = run_doctor(db, home=Path(d) / "home")
            (perm,) = [c for c in res["checks"] if c["name"] == "db-perms"]
            self.assertTrue(perm["ok"])
