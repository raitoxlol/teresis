import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from teresis.hermes_install import activate


class HermesActivationTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name) / "profiles/work"
        self.home.mkdir(parents=True)
        self.db = Path(d.name) / "chosen 🪴.db"
        self.values = {"memory.provider": "builtin", "plugins.disabled": []}
        self.writes = []
        self.drop = set()
        self.provider_after_db = None
        self.hermes = patch("teresis.hermes_install.shutil.which", return_value="/fixture/hermes")
        self.run = patch("teresis.hermes_install.subprocess.run", side_effect=self.run_cli)
        self.hermes.start()
        self.run.start()
        self.addCleanup(self.hermes.stop)
        self.addCleanup(self.run.stop)

    def run_cli(self, args, **_):
        self.assertEqual(args[:4], ["/fixture/hermes", "--profile", "work", "config"])
        op, *tail = args[4:]
        if op == "path":
            return subprocess.CompletedProcess(args, 0, str(self.home / "config.yaml") + "\n", "")
        if op == "get":
            key, flag = tail
            self.assertEqual(flag, "--json")
            if key not in self.values:
                return subprocess.CompletedProcess(args, 1, "", f"Config key not set: {key}")
            return subprocess.CompletedProcess(args, 0, json.dumps(self.values[key]), "")
        key, val = tail
        self.writes.append((key, val))
        if key not in self.drop:
            self.values[key] = val
        if key == "plugins.teresis.db_path" and self.provider_after_db:
            self.values["memory.provider"] = self.provider_after_db
        return subprocess.CompletedProcess(args, 0, "", "")

    def test_named_profile_install_is_pinned_and_repeat_does_not_write(self):
        res = activate("work", self.db)
        self.assertEqual(res["status"], "configured")
        self.assertEqual(self.writes, [("plugins.teresis.db_path", str(self.db)), ("memory.provider", "teresis"),
                                       ("plugins.teresis.capture_turns", "true")])
        plugin = Path(res["plugin"]) / "plugin.yaml"
        self.assertTrue(plugin.is_file())
        before = plugin.stat().st_mtime_ns
        self.writes.clear()
        self.assertEqual(activate("work", self.db)["status"], "already")
        self.assertEqual(plugin.stat().st_mtime_ns, before)
        self.assertFalse(self.db.exists())  # selecting a provider does not open or initialize the store
        self.assertEqual(self.writes, [])

    def test_existing_absolute_and_templated_pins_are_reused_without_rewriting(self):
        for pin, expected in ((str(self.db), self.db), ("$HERMES_HOME/work memory.db", self.home / "work memory.db"),
                              ("${HERMES_HOME}/work memory.db", self.home / "work memory.db")):
            with self.subTest(pin=pin):
                self.values["plugins.teresis.db_path"] = pin
                self.values["memory.provider"] = "builtin"
                self.writes.clear()
                res = activate("work")
                self.assertEqual((res["status"], res["db"]), ("configured", str(expected)))
                self.assertEqual(self.writes, [("memory.provider", "teresis")])
                self.assertEqual(self.values["plugins.teresis.db_path"], pin)
                self.writes.clear()
                self.assertEqual(activate("work")["status"], "already")
                self.assertEqual(activate("work", expected)["status"], "already")
                self.assertEqual(self.writes, [])
                self.assertEqual(self.values["plugins.teresis.db_path"], pin)

    def test_relative_pin_is_rejected_before_install(self):
        self.values["plugins.teresis.db_path"] = "relative/memory.db"
        with self.assertRaisesRegex(ValueError, "absolute"):
            activate("work")
        self.assertFalse((self.home / "plugins").exists())
        self.assertEqual(self.writes, [])

    def test_unexpandable_user_pin_is_rejected_before_install(self):
        self.values["plugins.teresis.db_path"] = "~teresis-user-that-does-not-exist/file.db"
        original = Path.expanduser

        def expand(path):
            if str(path).startswith("~teresis-user-that-does-not-exist"):
                raise RuntimeError("Could not determine home directory.")
            return original(path)

        with patch.object(Path, "expanduser", expand):
            with self.assertRaisesRegex(ValueError, "cannot expand the user home"):
                activate("work")
        self.assertFalse((self.home / "plugins").exists())
        self.assertEqual(self.writes, [])
        self.assertEqual(self.values["memory.provider"], "builtin")

    def test_whitespace_pin_is_replaced_with_the_profile_default(self):
        self.values["plugins.teresis.db_path"] = "   "
        own = str((self.home / "teresis" / "memory.db").resolve())
        res = activate("work")
        self.assertEqual(res["db"], own)
        self.assertEqual(self.writes, [("plugins.teresis.db_path", own), ("memory.provider", "teresis"),
                                       ("plugins.teresis.capture_turns", "true")])

    def test_activation_never_pins_the_shared_database_unasked(self):
        with patch("teresis.hermes_install.default_db_path", return_value=self.db, create=True):
            res = activate("work")
        self.assertNotEqual(res["db"], str(self.db))
        self.assertTrue(res["db"].startswith(str(self.home.resolve())))

    def test_upgrade_with_legacy_shared_database_stops_and_changes_nothing(self):
        # Review blocker 3: empty db_path on an existing Teresis profile meant the shared file.
        legacy = self.home.parent.parent / "legacy-shared.db"
        legacy.write_bytes(b"")  # exists; never opened
        self.values["memory.provider"] = "teresis"
        with patch("teresis.hermes_install.default_db_path", return_value=legacy):
            with self.assertRaises(ValueError) as cm:
                activate("work")
        msg = str(cm.exception)
        self.assertIn(str(legacy), msg)
        self.assertIn("--db", msg)
        self.assertIn("extra_scopes", msg)
        self.assertIn(str(self.home.resolve() / "teresis" / "memory.db"), msg)
        self.assertEqual(self.writes, [])
        self.assertFalse((self.home / "plugins").exists())
        self.assertFalse((self.home / "teresis").exists())
        self.assertEqual(legacy.read_bytes(), b"")
        # Choosing explicitly proceeds, keeping the old file in place.
        with patch("teresis.hermes_install.default_db_path", return_value=legacy):
            res = activate("work", legacy)
        self.assertEqual(res["db"], str(legacy.resolve()))

    def test_upgrade_stops_even_when_the_shared_database_is_not_visible_here(self):
        # The provider may resolve TERESIS_DB from the profile .env or a service unit; fail closed.
        hidden = self.home.parent.parent / "elsewhere.db"
        (self.home / ".env").write_text(f'OTHER=1\nexport TERESIS_DB="{hidden}"  # old DB\n', encoding="utf-8")
        self.values["memory.provider"] = "teresis"
        with patch("teresis.hermes_install.default_db_path", return_value=self.home.parent / "absent.db"):
            with self.assertRaises(ValueError) as cm:
                activate("work")
        self.assertNotIn(str(hidden), str(cm.exception))
        self.assertIn("--db", str(cm.exception))
        self.assertNotIn("old DB", str(cm.exception))
        self.assertEqual(self.writes, [])
        self.assertFalse(hidden.exists())

    def test_shared_writes_require_a_known_destination(self):
        from teresis.hermes_setup import import_memories

        self.values["plugins.teresis.db_path"] = "shared"
        (self.home / "config.yaml").write_text("plugins:\n  teresis:\n    db_path: shared\n")
        (self.home / ".env").write_text(f"TERESIS_DB={self.db}\n")
        (self.home / "memories").mkdir()
        (self.home / "memories/USER.md").write_text("I prefer mint tea")
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.home)}, clear=True):
            with self.assertRaisesRegex(ValueError, "TERESIS_DB"):
                activate("work", import_existing=True)
            with self.assertRaisesRegex(ValueError, "--db"):
                import_memories(self.home)
            self.assertFalse(self.writes)
            self.assertFalse(self.db.exists())
            self.assertFalse((self.home / "teresis/memory.db").exists())
            os.environ["TERESIS_DB"] = "relative.db"
            with self.assertRaisesRegex(ValueError, "absolute"):
                import_memories(self.home)
            self.assertEqual(import_memories(self.home, db_path=self.db)["created"], 1)
            os.environ["TERESIS_DB"] = str(self.db)
            self.assertEqual(activate("work", import_existing=True)["db"], str(self.db))

    def test_shared_uses_process_environment_without_opening_profile_env(self):
        from teresis.hermes_setup import _profile_db_path
        with patch.object(Path, "read_text", side_effect=AssertionError("unexpected file read")):
            with patch.dict(os.environ, TERESIS_DB=str(self.db)):
                self.assertEqual(_profile_db_path("shared", self.home), self.db)
            with patch.dict(os.environ, TERESIS_DB="", XDG_DATA_HOME=str(self.home)):
                self.assertEqual(_profile_db_path("shared", self.home), self.home / "teresis/memory.db")

    def test_reactivating_a_profile_that_already_has_its_private_database_proceeds(self):
        self.values["memory.provider"] = "teresis"
        own = self.home.resolve() / "teresis" / "memory.db"
        own.parent.mkdir()
        own.write_bytes(b"")
        res = activate("work")
        self.assertEqual(res["db"], str(own))

    def test_first_install_with_an_unrelated_shared_database_stays_private(self):
        legacy = self.home.parent.parent / "legacy-shared.db"
        legacy.write_bytes(b"")
        with patch("teresis.hermes_install.default_db_path", return_value=legacy):
            res = activate("work")
        self.assertTrue(res["db"].startswith(str(self.home.resolve())))

    def test_activation_hint_quotes_profile_and_dry_run_and_json_are_unchanged(self):
        from teresis.cli import main

        result = {"status": "configured", "profile": "work team", "db": "/tmp/example.db", "plugin": "/tmp/plugin"}
        with patch("teresis.hermes_install.activate", return_value=result):
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["hermes", "install", "--activate", "--profile", "work team"]), 0)
            self.assertIn("Check: hermes --profile 'work team' memory status\n", out.getvalue())
            self.assertIn("Start a new Hermes session to use Teresis.\n", out.getvalue())
            self.assertIn("To let recall use past conversation, turn capture on: "
                          "hermes --profile 'work team' config set plugins.teresis.capture_turns true\n",
                          out.getvalue())
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["hermes", "install", "--activate", "--profile", "work team", "--dry-run"]), 0)
            self.assertNotIn("Check:", out.getvalue())
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["hermes", "install", "--activate", "--profile", "work team", "--json"]), 0)
            self.assertEqual(json.loads(out.getvalue()), result)

    def test_dry_run_and_other_provider_do_not_change_profile(self):
        self.assertEqual(activate("work", self.db, dry_run=True)["status"], "planned")
        self.values["memory.provider"] = "holographic"
        with self.assertRaisesRegex(ValueError, "already selects"):
            activate("work", self.db)
        self.assertFalse((self.home / "plugins").exists())
        self.assertEqual(self.writes, [])

    def test_parked_or_different_database_is_rejected_before_install(self):
        self.values["plugins.disabled"] = ["teresis"]
        with self.assertRaisesRegex(ValueError, "explicitly disabled"):
            activate("work", self.db)
        self.values["plugins.disabled"] = []
        self.values["plugins.teresis.db_path"] = str(self.db.with_name("different.db"))
        with self.assertRaisesRegex(ValueError, "different Teresis db_path"):
            activate("work", self.db)
        self.assertFalse((self.home / "plugins").exists())
        self.assertEqual(self.writes, [])

    def test_db_must_persist_before_selection(self):
        self.drop.add("plugins.teresis.db_path")
        with self.assertRaisesRegex(ValueError, "provider not switched"):
            activate("work", self.db)
        self.assertEqual(self.values["memory.provider"], "builtin")
        self.assertEqual(self.writes, [("plugins.teresis.db_path", str(self.db))])

    def test_slot_is_rechecked_before_switching(self):
        self.provider_after_db = "holographic"
        with self.assertRaisesRegex(ValueError, "already selects"):
            activate("work", self.db)
        self.assertEqual(self.values["memory.provider"], "holographic")
        self.assertEqual(self.writes, [("plugins.teresis.db_path", str(self.db))])

    def _assert_untouched(self):
        self.assertEqual(self.writes, [])
        self.assertFalse((self.home / "plugins").exists())
        self.assertEqual(self.values["memory.provider"], "builtin")

    def test_directory_db_rejected(self):
        self.db.mkdir()
        for dry in (False, True):
            with self.assertRaisesRegex(ValueError, "directory"):
                activate("work", self.db, dry_run=dry)
        self._assert_untouched()

    def test_corrupt_db_rejected(self):
        self.db.write_text("this is not a sqlite database " * 50)
        for dry in (False, True):
            with self.assertRaisesRegex(ValueError, "SQLite"):
                activate("work", self.db, dry_run=dry)
        self._assert_untouched()

    def test_newer_schema_db_rejected(self):
        import sqlite3
        from teresis.store import SCHEMA_VERSION
        c = sqlite3.connect(self.db)
        c.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        c.execute("CREATE TABLE t(x)")
        c.commit()
        c.close()
        for dry in (False, True):
            with self.assertRaisesRegex(ValueError, "newer"):
                activate("work", self.db, dry_run=dry)
        self._assert_untouched()

    def _sqlite(self, *statements):
        import sqlite3
        self.db.unlink(missing_ok=True)
        c = sqlite3.connect(self.db)
        for sql in statements:
            c.execute(sql)
        c.commit()
        c.close()

    def test_stamped_or_foreign_db_without_memories_table_rejected(self):
        from teresis.store import SCHEMA_VERSION
        for statements, message in (
            ((f"PRAGMA user_version={SCHEMA_VERSION}",), "no memories table"),
            ((f"PRAGMA user_version={SCHEMA_VERSION}", "CREATE TABLE t(x)"), "no memories table"),
            (("PRAGMA user_version=1", "CREATE VIEW memories AS SELECT 1"), "no memories table"),
            (("CREATE TABLE bookmarks(url)",), "another SQLite database"),
        ):
            with self.subTest(statements=statements):
                self._sqlite(*statements)
                before = self.db.read_bytes()
                for dry in (False, True):
                    with self.assertRaisesRegex(ValueError, message):
                        activate("work", self.db, dry_run=dry)
                self.assertEqual(self.db.read_bytes(), before)
        self._assert_untouched()

    def test_unversioned_db_with_views_only_rejected(self):
        for view in ("memories", "bookmarks"):
            with self.subTest(view=view):
                self._sqlite(f"CREATE VIEW {view} AS SELECT 1")
                before = self.db.read_bytes()
                for dry in (False, True):
                    with self.assertRaisesRegex(ValueError, "no memories table"):
                        activate("work", self.db, dry_run=dry)
                self.assertEqual(self.db.read_bytes(), before)
        self._assert_untouched()

    def test_empty_sqlite_file_and_real_store_are_accepted(self):
        from teresis.store import MemoryStore
        self.db.touch()
        self.assertEqual(activate("work", self.db, dry_run=True)["status"], "planned")
        self.db.unlink()
        MemoryStore(self.db, embedder=None, reranker=None).close()
        self.assertEqual(activate("work", self.db)["status"], "configured")

    def test_parent_is_file_rejected(self):
        blocker = self.db.parent / "blocker"
        blocker.write_text("x")
        with self.assertRaisesRegex(ValueError, "not a directory"):
            activate("work", blocker / "m.db")
        self._assert_untouched()

    def test_dry_run_does_not_create_db(self):
        self.assertEqual(activate("work", self.db, dry_run=True)["status"], "planned")
        self.assertFalse(self.db.exists())

    def test_capture_turns_opt_in_writes_the_key_after_provider(self):
        res = activate("work", self.db, capture_turns=True)
        self.assertEqual(res["capture_turns"], "on")
        self.assertEqual(self.writes, [("plugins.teresis.db_path", str(self.db)),
                                       ("memory.provider", "teresis"),
                                       ("plugins.teresis.capture_turns", "true")])

    def test_capture_turns_on_an_already_configured_profile(self):
        activate("work", self.db, capture_turns=False)
        self.writes.clear()
        res = activate("work", self.db, capture_turns=True)
        self.assertEqual((res["status"], res["capture_turns"]), ("already", "on"))
        self.assertEqual(self.writes, [("plugins.teresis.capture_turns", "true")])

    def test_capture_turns_already_on_writes_nothing(self):
        self.values["plugins.teresis.capture_turns"] = True
        res = activate("work", self.db, capture_turns=True)
        self.assertEqual(res["capture_turns"], "on")
        self.assertNotIn(("plugins.teresis.capture_turns", "true"), self.writes)

    def test_capture_turns_must_persist(self):
        self.drop.add("plugins.teresis.capture_turns")
        with self.assertRaisesRegex(ValueError, "capture_turns"):
            activate("work", self.db, capture_turns=True)

    def test_capture_turns_dry_run_writes_nothing(self):
        res = activate("work", self.db, dry_run=True, capture_turns=True)
        self.assertEqual(res["capture_turns"], "planned")
        self.assertEqual(self.writes, [])

    def test_first_install_saves_conversations_and_says_so(self):
        from teresis.cli import main
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["hermes", "install", "--activate", "--profile", "work", "--db", str(self.db)]), 0)
        self.assertIn(("plugins.teresis.capture_turns", "true"), self.writes)
        self.assertIn("Conversations are saved on this computer", out.getvalue())
        self.assertIn("config set plugins.teresis.capture_turns false", out.getvalue())

    def test_first_install_can_decline_saving_conversations(self):
        res = activate("work", self.db, capture_turns=False)
        self.assertNotIn("capture_turns", res)
        self.assertFalse([k for k, _ in self.writes if k == "plugins.teresis.capture_turns"])

    def test_existing_install_keeps_conversation_saving_off(self):
        activate("work", self.db, capture_turns=False)
        self._make_stale_copy("0.4.0")
        self.writes.clear()
        self.assertEqual(activate("work", self.db)["status"], "updated")
        self.assertFalse([k for k, _ in self.writes if k == "plugins.teresis.capture_turns"])

    def test_no_capture_turns_turns_it_off(self):
        self.values["plugins.teresis.capture_turns"] = True
        self.assertNotIn("capture_turns", activate("work", self.db, capture_turns=False))
        self.assertIn(("plugins.teresis.capture_turns", "false"), self.writes)

    def test_capture_turns_flag_requires_activate(self):
        from teresis.cli import main
        err = StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit):
                main(["hermes", "install", "--capture-turns"])
        self.assertIn("apply to hermes install --activate", err.getvalue())

    def _make_stale_copy(self, version="0.2.0"):
        """Downgrade the installed copy so it looks like an older CLI put it there."""
        dest = Path(self.home) / "plugins" / "teresis"
        store_py = dest / "teresis" / "store.py"
        store_py.write_text("# old\n", encoding="utf-8")
        manifest = dest / "plugin.yaml"
        manifest.write_text(
            re.sub(r"^version:.*$", f"version: {version}", manifest.read_text(encoding="utf-8"),
                   count=1, flags=re.M), encoding="utf-8")
        return dest, store_py, manifest

    def test_stale_plugin_copy_is_refreshed(self):
        activate("work", self.db)
        dest, store_py, manifest = self._make_stale_copy("0.2.0")
        res = activate("work", self.db)
        import teresis
        self.assertEqual(res["status"], "updated")
        self.assertEqual(res["plugin_update"], f"0.2.0 → {teresis.__version__}")
        pkg = Path(teresis.__file__).resolve().parent
        self.assertEqual(store_py.read_bytes(), (pkg / "store.py").read_bytes())
        self.assertEqual(manifest.read_text(encoding="utf-8"),
                         (pkg / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertTrue(dest.is_dir())

    def test_upgrade_from_before_0_2_names_defaults_that_turn_off(self):
        """0.1.x captured turns and auto-extracted by default; a profile relying on that is told."""
        activate("work", self.db, capture_turns=False)
        self._make_stale_copy("0.1.1")
        res = activate("work", self.db, dry_run=True)
        self.assertEqual(res["defaults_now_off"],
                         ["plugins.teresis.capture_turns", "plugins.teresis.auto_extract"])
        self.values["plugins.teresis.auto_extract"] = True  # set explicitly: nothing changes for it
        res = activate("work", self.db, capture_turns=True)
        self.assertEqual(res["status"], "updated")
        self.assertNotIn("defaults_now_off", res)
        self.assertEqual(res["capture_turns"], "on")

    def test_upgrade_from_a_shared_user_plugin_says_user_facts_are_no_longer_read(self):
        # Sol round 5: a pinned 0.6.1 profile must not lose sight of its USER facts silently.
        activate("work", self.db)
        dest, _, _ = self._make_stale_copy("0.6.1")
        (dest / "teresis" / "hermes.py").write_text("# old plugin: USER facts in 'user'\n", encoding="utf-8")
        res = activate("work", self.db)
        self.assertTrue(res.get("user_scope_now_private"))
        self._make_stale_copy("0.6.1")
        (dest / "teresis" / "hermes.py").write_text("# old plugin\n", encoding="utf-8")
        self.values["plugins.teresis.extra_scopes"] = "project/alpha"
        res = activate("work", self.db)
        self.assertEqual(res["extra_scopes_with_user"], "project/alpha,user")  # existing scope kept
        self._make_stale_copy("0.6.1")
        (dest / "teresis" / "hermes.py").write_text("# old plugin\n", encoding="utf-8")
        self.values["plugins.teresis.extra_scopes"] = "project/alpha,user"
        self.assertNotIn("user_scope_now_private", activate("work", self.db))

    def test_upgrade_from_0_2_or_later_has_no_defaults_note(self):
        activate("work", self.db)
        self._make_stale_copy("0.2.0")
        self.assertNotIn("defaults_now_off", activate("work", self.db))

    def test_cli_prints_the_commands_that_keep_old_defaults(self):
        from teresis.cli import main
        activate("work", self.db)
        self._make_stale_copy("0.1.1")
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["hermes", "install", "--activate", "--profile", "work",
                                   "--db", str(self.db), "--capture-turns"]), 0)
        text = out.getvalue()
        self.assertIn("Plugin files: 0.1.1 → ", text)
        self.assertIn("the old plugin had auto_extract on by default. This version has it off", text)
        self.assertIn("hermes --profile work config set plugins.teresis.auto_extract true", text)
        self.assertNotIn("config set plugins.teresis.capture_turns true", text)

    def test_stale_plugin_copy_dry_run_reports_update_without_writing(self):
        activate("work", self.db)
        _, store_py, _ = self._make_stale_copy("0.2.0")
        res = activate("work", self.db, dry_run=True)
        self.assertEqual(res["status"], "planned")
        self.assertIn("plugin_update", res)
        self.assertEqual(store_py.read_text(encoding="utf-8"), "# old\n")

    def test_identical_plugin_copy_reports_already_without_update(self):
        activate("work", self.db)
        res = activate("work", self.db)
        self.assertEqual(res["status"], "already")
        self.assertNotIn("plugin_update", res)

    def test_newer_profile_plugin_is_refused(self):
        activate("work", self.db)
        _, _, manifest = self._make_stale_copy("99.0.0")
        values_before = dict(self.values)
        writes_before = list(self.writes)
        manifest_bytes = manifest.read_bytes()
        with self.assertRaisesRegex(ValueError, "newer than this CLI"):
            activate("work", self.db)
        self.assertEqual(manifest.read_bytes(), manifest_bytes)
        self.assertEqual(self.values, values_before)
        self.assertEqual(self.writes, writes_before)

    def test_linked_plugin_copy_is_left_alone(self):
        activate("work", self.db)
        target = Path(self.home) / "plugins" / "teresis" / "teresis"
        shutil.rmtree(target)
        import teresis.hermes_install
        target.symlink_to(Path(teresis.hermes_install.__file__).resolve().parent,
                          target_is_directory=True)
        res = activate("work", self.db)
        self.assertEqual(res["status"], "already")
        self.assertTrue(target.is_symlink())
        self.assertNotIn("plugin_update", res)

    def test_pycache_in_the_copy_does_not_make_it_stale(self):
        activate("work", self.db)
        cache = Path(self.home) / "plugins" / "teresis" / "teresis" / "__pycache__"
        cache.mkdir(exist_ok=True)
        (cache / "x.pyc").write_bytes(b"")
        res = activate("work", self.db)
        self.assertEqual(res["status"], "already")
        self.assertNotIn("plugin_update", res)

    def test_activation_without_flag_reports_capture_already_on(self):
        self.values["plugins.teresis.capture_turns"] = True
        res = activate("work", self.db)
        self.assertEqual(res["capture_turns"], "on")

    def test_cli_does_not_hint_capture_when_already_on(self):
        from teresis.cli import main
        self.values["plugins.teresis.capture_turns"] = True
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["hermes", "install", "--activate", "--profile", "work",
                                   "--db", str(self.db)]), 0)
        self.assertIn("Conversations are saved on this computer", out.getvalue())
        self.assertNotIn("To let recall use past conversation", out.getvalue())
