"""Private native Hermes memory, exercised independently of the SQLite provider."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

import teresis
from teresis.hermes import TeresisMemoryProvider
from teresis.hermes_agent import JournalProvider, journal_path, validate_settings
from teresis.hermes_install import activate

NATIVE = find_spec("teresis._mmap_native") is not None
DB = "$HERMES_HOME/teresis/memory.agent"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "profiles/work"
        self.home.mkdir(parents=True)
        self.path = self.home / "teresis/memory.agent"
        env = patch.dict(os.environ, {"HERMES_HOME": str(self.home), "XDG_DATA_HOME": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_explicit_path_never_falls_back(self):
        p = TeresisMemoryProvider({"db_path": DB})
        self.assertIsInstance(p, JournalProvider)
        with patch.object(p, "is_available", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "native wheel"):
                p.initialize("s", hermes_home=self.home)
        self.assertFalse(self.path.parent.exists())

    def test_implicit_choice_preserves_existing_data(self):
        with patch("teresis.hermes._load_config", return_value={}):
            self.assertEqual(isinstance(TeresisMemoryProvider(), JournalProvider), NATIVE)
            self.path.parent.mkdir(mode=0o700)
            self.path.with_suffix(".db").touch()
            self.assertNotIsInstance(TeresisMemoryProvider(), JournalProvider)
            self.path.touch(mode=0o600)
            with self.assertRaisesRegex(ValueError, "plugins.teresis.db_path"):
                TeresisMemoryProvider().initialize("s", hermes_home=self.home)
            self.assertNotIsInstance(TeresisMemoryProvider({"db_path": "$HERMES_HOME/teresis/memory.db"}), JournalProvider)

    def test_native_configuration_fails_closed(self):
        for name, value in (("client", "app"), ("scope", "team"), ("share_user_scope", True),
                            ("extra_scopes", "other"), ("embed", "ollama"), ("capture_turns", True),
                            ("auto_extract", "true"), ("prefetch_k", 32), ("prefetch_budget_tokens", -1)):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                validate_settings({name: value})
        self.assertFalse(self.path.parent.exists())

    def test_journal_requires_a_private_profile_directory(self):
        with self.assertRaisesRegex(ValueError, "private"):
            journal_path(self.home, "/shared/memory.agent")
        self.path.parent.mkdir(mode=0o700)
        self.path.parent.chmod(0o755)
        with self.assertRaises(PermissionError):
            journal_path(self.home)
        self.path.parent.chmod(0o700)
        self.path.symlink_to(self.home / "other.agent")
        with self.assertRaises(PermissionError):
            journal_path(self.home)
        self.path.unlink()
        self.path.parent.rmdir()
        self.path.parent.symlink_to(self.home)
        with self.assertRaises(PermissionError):
            journal_path(self.home)

    def test_activation_checks_settings_before_installing(self):
        values = {"plugins.teresis": {"capture_turns": True}}

        def run_cli(args, **_):
            op, *tail = args[4:]
            if op == "path":
                return subprocess.CompletedProcess(args, 0, str(self.home / "config.yaml"), "")
            if op == "get":
                return subprocess.CompletedProcess(args, 0, json.dumps(values.get(tail[0])), "")
            self.assertEqual(op, "set")
            values[tail[0]] = tail[1]
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("teresis.hermes_install.shutil.which", return_value="/fixture/hermes"), \
                patch("teresis.hermes_install.subprocess.run", side_effect=run_cli):
            with self.assertRaisesRegex(ValueError, "capture_turns" if NATIVE else "native Teresis wheel"):
                activate("work", self.path)
            self.assertFalse((self.home / "plugins").exists())
            self.assertEqual(list(values), ["plugins.teresis"])
            if NATIVE:
                values.clear()
                self.path.parent.mkdir(mode=0o700)
                self.path.write_bytes(b"TRAG0001truncated")
                self.path.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "verification failed"):
                    activate("work", self.path)
                self.assertFalse(values)
                self.assertFalse((self.home / "plugins").exists())
                self.path.unlink()
                result = activate("work", self.path)
                self.assertEqual(result["backend"], "native")
                self.assertEqual(values, {"plugins.teresis.db_path": str(self.path), "memory.provider": "teresis"})
                self.assertTrue(list(Path(result["plugin"]).glob("teresis/_mmap_native.*.so")))
                self.assertFalse(self.path.exists())


@unittest.skipUnless(NATIVE, "native wheel required")
class NativeToolsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "profiles/work"
        self.home.mkdir(parents=True)
        self.provider = TeresisMemoryProvider({"db_path": DB})
        self.addCleanup(self.provider.shutdown)
        # MemoryManager caches routes before calling initialize_all.
        self.routes = {tool["name"] for tool in self.provider.get_tool_schemas()}
        self.provider.initialize("s", agent_identity="work", hermes_home=self.home)

    def call(self, name, **args):
        self.assertIn("memory_" + name, self.routes)
        return json.loads(self.provider.handle_tool_call("memory_" + name, args))

    def test_current_ids_corrections_and_forget(self):
        first = self.call("remember", key="desk", content="Office is in Kyoto")["id"]
        self.assertIn("Kyoto", self.provider.prefetch("Office location"))
        self.assertEqual(self.provider.prefetch("/office"), "")
        self.assertIn("error", self.call("remember", key="desk", content="Office is in Paris"))
        self.assertIn("error", self.call("update", id=first, content=None))
        second = self.call("update", id=first, content="Office is in Nagoya")["id"]
        self.assertIn("error", self.call("forget", id=first))
        self.provider.initialize("restart", hermes_home=self.home)
        self.assertEqual(self.call("recall", query="Office")["memories"],
                         [{"id": second, "key": "desk", "content": "Office is in Nagoya"}])
        self.assertEqual(self.call("forget", id=second)["forgotten"], second)
        self.provider.initialize("restart", hermes_home=self.home)
        self.assertFalse(self.call("recall", query="Office")["memories"])
        self.assertEqual(self.provider.backup_paths(), [str(self.home / "teresis/memory.agent")])

    def test_write_guards_and_no_implicit_capture(self):
        self.provider.sync_turn("I prefer apricots", "Okay")
        self.assertIn("error", self.call("remember", content="password=" + "a1B2" * 8))
        self.assertIn("error", self.call("remember", content="Desk by window", key="@hermes/memory/test"))
        self.assertIn("error", self.call("remember", content="Desk by window", scope="other"))
        for options in ({"hermes_home": self.home.parent}, {"agent_identity": "other"}):
            self.assertIn("error", json.loads(self.provider.handle_tool_call(
                "memory_remember", {"content": "Desk by window"}, **options)))
        for context in ("cron", "flush", "subagent"):
            self.provider.initialize("readonly", hermes_home=self.home, agent_context=context)
            self.assertEqual([t["name"] for t in self.provider.get_tool_schemas()], ["memory_recall"])
            self.assertIn("error", self.call("remember", content="Desk by window"))
            self.provider.on_memory_write("add", "user", "Desk by window")
        self.assertEqual(self.provider._store.browse()[1], 0)

    def test_mirror_preserves_distinct_targets_and_readded_original(self):
        write = self.provider.on_memory_write
        a, b = "Office is in Kyoto", "Office is in Nagoya"
        write("add", "user", a)
        write("add", "memory", a)
        write("replace", "memory", b, {"previous_content": a})
        write("add", "memory", a)
        write("add", "memory", a)
        self.assertEqual(self.provider._store.browse()[1], 3)
        write("remove", "memory", a)
        rows, total = self.provider._store.browse()
        self.assertEqual(total, 2)
        self.assertEqual({r.key.split("/")[1]: r.text for r in rows}, {"user": a, "memory": b})
        self.assertIn("error", self.call("forget", id=rows[0].id))

    def test_fresh_import_and_store_without_sqlite(self):
        code = """
import sys, json
class Block:
    def find_spec(self, fullname, *args):
        if fullname in {"sqlite3", "_sqlite3", "teresis.store", "teresis.mcp"}:
            raise AssertionError(fullname)
sys.meta_path.insert(0, Block())
from teresis.hermes import TeresisMemoryProvider
p = TeresisMemoryProvider()
p.initialize("fixture")
assert p._store.native_journal
assert "id" in json.loads(p.handle_tool_call("memory_remember", {"content": "Sky is blue"}))
p.shutdown()
"""
        root = Path(teresis.__file__).resolve().parents[1]
        env = {"HERMES_HOME": str(self.home / "other"), "PYTHONPATH": str(root),
               "XDG_DATA_HOME": str(self.home / "data")}
        result = subprocess.run([sys.executable, "-c", code], cwd=self.home, env=env, text=True,
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
