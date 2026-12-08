"""Cross-profile sharing is opt-in: per-profile database by default, USER facts stay in the profile,
and backup_paths() follows Hermes core's per-profile home."""

import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from teresis import hermes_setup  # noqa: E402
from teresis.hermes import TeresisMemoryProvider  # noqa: E402
from teresis.store import MemoryStore  # noqa: E402


class ProfileDefaultsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.shared = self.root / "shared" / "memory.db"
        self.homes = {name: self.root / "profiles" / name for name in ("atlas", "birch")}
        self.current = "atlas"
        constants = types.ModuleType("hermes_constants")
        constants.get_hermes_home = lambda: self.homes[self.current]
        for patcher in (
            patch.dict(sys.modules, {"hermes_constants": constants}),
            patch.dict(os.environ, {"HERMES_HOME": str(self.root / "stale-env-home"), "TERESIS_DB": str(self.shared)}),
            patch("teresis.hermes.default_db_path", return_value=self.shared),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def provider(self, name, **config):
        self.current = name
        p = TeresisMemoryProvider(config=config)
        p.initialize(f"s-{name}", hermes_home=str(self.homes[name]), agent_identity=name)
        self.addCleanup(p.shutdown)
        return p

    def recalled(self, p, query):
        hits = p._store.recall(query, scope=p._read_scopes, inherit=False, touch=False)
        return [getattr(getattr(h, "memory", h), "content", "") for h in hits]

    def test_default_database_is_inside_each_profile_home(self):
        a, b = self.provider("atlas"), self.provider("birch")
        self.assertEqual(Path(a._store.path), self.homes["atlas"] / "teresis" / "memory.db")
        self.assertEqual(Path(b._store.path), self.homes["birch"] / "teresis" / "memory.db")
        self.assertFalse(self.shared.exists())
        if os.name == "posix":
            self.assertEqual((self.homes["atlas"] / "teresis").stat().st_mode & 0o777, 0o700)

    def test_default_read_scopes_do_not_include_the_shared_user_scope(self):
        p = self.provider("atlas")
        self.assertEqual(p._read_scopes, ["hermes/atlas", "hermes/atlas/user"])
        self.assertNotIn("user", p._read_scopes)

    def test_user_writes_stay_in_the_profile_and_are_recalled_by_it(self):
        p = self.provider("atlas")
        p.on_memory_write("add", "user", "Wright prefers dark mode in every editor")
        p.on_memory_write("add", "memory", "The billing service lives in the payments repo")
        fact = "Wright prefers dark mode in every editor"
        self.assertIsNotNone(p._store.find(fact, scope="hermes/atlas/user"))
        self.assertIsNone(p._store.find(fact, scope="user"))
        self.assertTrue(any("dark mode" in c for c in self.recalled(p, "dark mode editor")))

    def test_two_profiles_do_not_see_each_others_user_facts(self):
        a = self.provider("atlas")
        a.on_memory_write("add", "user", "Wright prefers dark mode in every editor")
        b = self.provider("birch")
        self.assertEqual(self.recalled(b, "dark mode editor"), [])

    def test_even_on_one_shared_file_user_facts_stay_private_without_the_setting(self):
        a = self.provider("atlas", db_path=str(self.shared))
        b = self.provider("birch", db_path=str(self.shared))
        a.on_memory_write("add", "user", "Wright prefers dark mode in every editor")
        self.assertEqual(self.recalled(b, "dark mode editor"), [])

    def test_explicit_sharing_needs_the_shared_path_and_the_user_scope_setting(self):
        a = self.provider("atlas", db_path="shared", share_user_scope=True, extra_scopes="")
        b = self.provider("birch", db_path="shared", share_user_scope=True)
        self.assertEqual(Path(a._store.path), self.shared)
        self.assertEqual(b._read_scopes, ["hermes/birch", "user"])
        a.on_memory_write("add", "user", "Wright prefers dark mode in every editor")
        self.assertTrue(self.recalled(b, "dark mode editor"))

    def test_explicit_extra_scopes_still_work(self):
        p = self.provider("atlas", extra_scopes="user, project/x")
        self.assertEqual(p._read_scopes, ["hermes/atlas", "hermes/atlas/user", "user", "project/x"])

    def test_db_path_templates_still_resolve(self):
        p = self.provider("atlas", db_path="$HERMES_HOME/custom.db")
        self.assertEqual(Path(p._store.path), self.homes["atlas"] / "custom.db")

    def test_notice_when_a_shared_database_from_an_older_install_exists(self):
        MemoryStore(self.shared).close()
        with self.assertLogs("teresis.hermes", level=logging.WARNING) as logs:
            self.provider("atlas")
        text = "\n".join(logs.output)
        self.assertIn("db_path", text)
        self.assertIn("shared", text)
        # Not repeated once the profile database exists.
        with self.assertNoLogs("teresis.hermes", level=logging.WARNING):
            self.provider("atlas")

    def test_no_notice_without_an_older_shared_database(self):
        with self.assertNoLogs("teresis.hermes", level=logging.WARNING):
            self.provider("atlas")

    def test_backup_paths_use_hermes_core_home_not_the_environment(self):
        p = self.provider("atlas")
        p._store.remember("a fact to back up", scope="hermes/atlas")
        paths = p.backup_paths()
        self.assertIn(str(self.homes["atlas"] / "teresis" / "memory.db"), paths)
        self.assertFalse(any("stale-env-home" in x for x in paths))
        self.current = "birch"  # core now reports another profile
        p2 = TeresisMemoryProvider(config={})
        self.assertEqual(p2.backup_paths(), [])  # birch has no database yet, and atlas's is not offered

    def test_backup_paths_fall_back_to_the_environment_without_hermes_core(self):
        with patch.dict(sys.modules, {"hermes_constants": None}):
            home = hermes_setup.resolve_hermes_home()
        self.assertEqual(home, self.root / "stale-env-home")

    def test_schema_documents_the_new_defaults(self):
        schema = {f["key"]: f for f in TeresisMemoryProvider(config={}).get_config_schema()}
        self.assertEqual(schema["extra_scopes"]["default"], "")
        self.assertIs(schema["share_user_scope"]["default"], False)
        self.assertIn("teresis/memory.db", schema["db_path"]["description"])


class ImportDefaultsTest(unittest.TestCase):
    def test_user_md_imports_into_the_profile_scope_unless_sharing_is_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "profiles" / "work"
            (home / "memories").mkdir(parents=True)
            (home / "memories" / "USER.md").write_text("Prefers short answers\n", encoding="utf-8")
            (home / "memories" / "MEMORY.md").write_text("Repo is on GitHub\n", encoding="utf-8")
            res = hermes_setup.import_memories(home)
            self.assertEqual(res["db_path"], str(home / "teresis" / "memory.db"))
            self.assertEqual(res["user_scope"], "hermes/work/user")
            (home / "config.yaml").write_text(
                "plugins:\n  teresis:\n    share_user_scope: true\n    db_path: '" + str(home / "s.db") + "'\n",
                encoding="utf-8")
            self.assertEqual(hermes_setup.import_memories(home, dry_run=True)["user_scope"], "user")
            self.assertEqual(hermes_setup.import_memories(home, user_scope="user", dry_run=True)["user_scope"], "user")


if __name__ == "__main__":
    unittest.main()
