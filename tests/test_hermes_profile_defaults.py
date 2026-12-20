"""Cross-profile sharing is opt-in: per-profile database by default, USER facts stay in the profile,
and backup_paths() follows Hermes core's per-profile home."""

import json
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if "teresis" not in sys.modules:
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
        self.assertEqual(b._read_scopes, ["hermes/birch", "hermes/birch/user", "user"])
        a.on_memory_write("add", "user", "Wright prefers dark mode in every editor")
        self.assertTrue(self.recalled(b, "dark mode editor"))

        b._store.remember("Preferred editor is Vim.", scope="user", key="user.editor")
        b._store.remember("Preferred editor is Helix.", scope="hermes/birch/user", key="user.editor")
        self.assertIn("Preferred editor is Vim.", a.prefetch("How should I deploy the billing service?"))
        packet = b.prefetch("How should I deploy the billing service?")
        self.assertIn("Preferred editor is Helix.", packet)
        self.assertNotIn("Preferred editor is Vim.", packet)

    def test_explicit_extra_scopes_still_work(self):
        p = self.provider("atlas", extra_scopes="user, project/x")
        self.assertEqual(p._read_scopes, ["hermes/atlas", "hermes/atlas/user", "user", "project/x"])

    def test_prefetch_prefers_profile_user_facts_over_shared_fallback(self):
        atlas = self.provider("atlas", db_path="shared", extra_scopes="user")
        birch = self.provider("birch", db_path="shared")
        key = "user.editor"
        older = "Preferred editor is Emacs."
        shared = "Preferred editor is Vim."
        local = "Preferred editor is Neovim."
        fallback = "Preferred terminal is Kitty."
        birch_local = "Preferred shell is Fish."
        with patch.object(atlas._store, "clock", return_value=1_700_000_000):
            atlas._store.remember(older, scope="user", key=key)
        with patch.object(atlas._store, "clock", return_value=1_700_000_001):
            atlas._store.remember(shared, scope="user", key=key)
            atlas._store.remember(fallback, scope="user", key="user.terminal")
        with patch.object(atlas._store, "clock", return_value=1_700_000_002):
            atlas._store.remember(local, scope="hermes/atlas/user", key=key)
        birch._store.remember(birch_local, scope="hermes/birch/user", key="user.shell")

        for query in ("How should I deploy the billing service?", "What is my preferred editor?"):
            with self.subTest(profile="atlas", query=query):
                text = atlas.prefetch(query)
                self.assertIn(local, text)
                self.assertNotIn(shared, text)
                self.assertIn(fallback, text)
                self.assertNotIn(birch_local, text)
            with self.subTest(profile="birch", query=query):
                text = birch.prefetch(query)
                self.assertIn(birch_local, text)
                for preference in (older, shared, local, fallback):
                    self.assertNotIn(preference, text)

        for scope, expected in (("user", [older, shared]), ("hermes/atlas/user", [local])):
            result = json.loads(atlas.handle_tool_call("memory_history", {"scope": scope, "key": key}))
            self.assertEqual([m["content"] for m in result["versions"]], expected)
        denied = json.loads(birch.handle_tool_call("memory_history", {"scope": "hermes/atlas/user", "key": key}))
        self.assertIn("error", denied)

    def test_explicit_tools_require_opt_in_to_legacy_user_scope(self):
        atlas = self.provider("atlas", db_path="shared", share_user_scope=True)
        birch = self.provider("birch", db_path="shared")
        shared = "Preferred editor is Vim."
        memory = atlas._store.remember(shared, scope="user", key="user.editor")
        cases = (
            ("memory_recall", {"scope": "user", "query": "editor"}),
            ("memory_history", {"scope": "user", "key": "user.editor"}),
            ("memory_history", {"id": memory.id}),
            ("memory_remember", {"scope": "user/notes", "content": "Preferred shell is Fish."}),
        )
        for tool, args in cases:
            with self.subTest(tool=tool, args=args):
                self.assertIn("error", json.loads(birch.handle_tool_call(tool, args)))
        enabled = json.loads(atlas.handle_tool_call("memory_history", {"id": memory.id}))
        self.assertEqual([row["content"] for row in enabled["versions"]], [shared])

    def test_prefetch_shared_fallback_requires_an_active_injectable_profile_override(self):
        atlas = self.provider("atlas", db_path="shared", extra_scopes="user, hermes/atlas/user/notes")
        scope = "hermes/atlas/user"
        atlas._store.remember("Preferred terminal is Kitty.", scope="user", key="user.terminal")
        atlas._store.remember("Preferred shell is Fish.", scope="user", key="user.shell")
        atlas._store.remember("Preferred pager is Less.", scope="user", key="user.pager")
        with patch.object(atlas._store, "clock", return_value=1_700_000_000):
            atlas._store.remember("Preferred terminal is WezTerm.", scope=scope, key="user.terminal", ttl_days=1)
        atlas._store.remember("Preferred shell is Zsh.", scope=scope, key="user.shell",
                              meta={"origin": "auto-candidate"})
        atlas._store.remember("Preferred pager is Bat.", scope=f"{scope}/notes", key="user.pager")

        text = atlas.prefetch("How should I deploy the billing service?")
        for value in ("Kitty", "Fish", "Less"):
            self.assertIn(value, text)
        for value in ("WezTerm", "Zsh", "Bat"):
            self.assertNotIn(value, text)

    def test_readable_shared_user_scope_is_never_revised_by_a_profile_write(self):
        # Review blocker 1: with extra_scopes=user, dedup must look only at the write destination.
        seed = MemoryStore(str(self.shared))
        seed.remember("The staging API listens on port 8080 for every service", scope="user", kind="preference")
        seed.close()
        p = self.provider("atlas", db_path=str(self.shared), extra_scopes="user")
        p.on_memory_write("add", "user", "The staging API listens on port 9090 for every service")
        shared_row = p._store.find("The staging API listens on port 8080 for every service", scope="user")
        self.assertIsNotNone(shared_row)
        self.assertIsNotNone(p._store.find("The staging API listens on port 9090 for every service",
                                           scope="hermes/atlas/user"))
        self.assertIsNone(p._store.find("The staging API listens on port 9090 for every service", scope="user"))

    def test_profile_dedup_still_revises_its_own_user_fact(self):
        p = self.provider("atlas")
        p.on_memory_write("add", "user", "The staging API listens on port 8080 for every service")
        p.on_memory_write("add", "user", "The staging API listens on port 9090 for every service")
        self.assertIsNone(p._store.find("The staging API listens on port 8080 for every service",
                                        scope="hermes/atlas/user"))
        self.assertIsNotNone(p._store.find("The staging API listens on port 9090 for every service",
                                           scope="hermes/atlas/user"))

    def test_custom_write_scope_does_not_share_user_facts(self):
        # Review blocker 4: a custom scope must not move USER facts out of the profile namespace.
        a = self.provider("atlas", db_path=str(self.shared), scope="project/alpha")
        self.assertEqual(a._user_scope, "hermes/atlas/user/project%2Falpha")
        a.on_memory_write("add", "user", "Wright keeps a private reading list of mountain novels")
        self.assertIsNone(a._store.find("Wright keeps a private reading list of mountain novels",
                                        scope="project/alpha/user"))
        b = self.provider("birch", db_path=str(self.shared), scope="project/alpha")
        self.assertFalse(any("mountain novels" in c for c in self.recalled(b, "reading list mountain novels")))

    def test_a_shared_hermes_scope_does_not_share_user_facts(self):
        # Two profiles configured with the same hermes/ scope on one file keep USER facts apart.
        a = self.provider("atlas", db_path=str(self.shared), scope="hermes/team")
        a.on_memory_write("add", "user", "Synthetic: atlas keeps a private list of lighthouse maps")
        b = self.provider("birch", db_path=str(self.shared), scope="hermes/team")
        self.assertEqual((a._user_scope, b._user_scope), ("hermes/atlas/user/hermes%2Fteam", "hermes/birch/user/hermes%2Fteam"))
        self.assertFalse(any("lighthouse" in c for c in self.recalled(b, "private list lighthouse maps")))
        self.assertNotIn("lighthouse", b.prefetch("private list of lighthouse maps") or "")

    def test_prefetch_prefers_the_profile_user_fact_with_a_custom_scope(self):
        # The keyed profile USER fact shadows the legacy shared one even when scope is not hermes/.
        seed = MemoryStore(str(self.shared))
        seed.remember("Synthetic: the preferred editor is Nano", scope="user", kind="preference", key="user.editor")
        seed.close()
        p = self.provider("atlas", db_path=str(self.shared), scope="project/alpha", extra_scopes="user")
        p._store.remember("Synthetic: the preferred editor is Helix", scope="hermes/atlas/user/project%2Falpha",
                          kind="preference", key="user.editor")
        text = p.prefetch("Which editor is preferred?") or ""
        self.assertIn("Helix", text)
        self.assertNotIn("Nano", text)

    def test_configuring_another_profiles_scope_does_not_open_its_user_facts(self):
        # Sol round 4: birch with scope hermes/atlas must not read or update atlas's USER facts.
        from teresis.hermes import scope_allowed
        w = self.provider("atlas", db_path=str(self.shared))
        w.on_memory_write("add", "user", "Synthetic: atlas keeps a private list of lighthouse maps")
        row = w._store.find("Synthetic: atlas keeps a private list of lighthouse maps", scope="hermes/atlas/user")
        self.assertIsNotNone(row)
        b = self.provider("birch", db_path=str(self.shared), scope="hermes/atlas")
        self.assertFalse(b._scope_allowed("hermes/atlas/user"))
        self.assertTrue(b._scope_allowed("hermes/birch/user/hermes%2Fatlas"))
        self.assertTrue(b._scope_allowed("hermes/atlas"))
        self.assertNotIn("hermes/atlas/user", b._authorized_read_scopes())
        self.assertFalse(any("lighthouse" in c for c in self.recalled(b, "private list lighthouse maps")))
        got = json.loads(b.handle_tool_call("memory_recall", {"query": "lighthouse maps", "scope": "hermes/atlas/user"}))
        self.assertNotIn("lighthouse", json.dumps(got))
        upd = json.loads(b.handle_tool_call("memory_update", {"id": row.id, "content": "Synthetic: changed by birch"}))
        self.assertIn("error", upd)
        self.assertEqual(w._store.get(row.id).content, row.content)
        # An explicit opt-in still works.
        self.assertTrue(scope_allowed("hermes/atlas/user", ["hermes/birch", "hermes/atlas/user"]))

    def test_promotion_never_supersedes_a_row_in_another_scope(self):
        from teresis import review as _review
        s = MemoryStore(str(self.shared))
        old = s.remember("Synthetic: the preferred shell is zsh", scope="user", kind="preference")
        cand = s.remember("Synthetic: the preferred shell is fish", scope="hermes/work", kind="candidate",
                          meta={"supersedes": old.id if hasattr(old, "id") else old})
        cid = cand.id if hasattr(cand, "id") else cand
        oid = old.id if hasattr(old, "id") else old
        _review.promote(s, cid)
        self.assertIsNone(s.get(oid).superseded_by)
        s.close()

    def test_same_profile_name_in_two_roots_with_distinct_scopes_keeps_user_facts_apart(self):
        # Sol round 5: two Hermes roots, both with a profile named atlas, one shared file.
        a = self.provider("atlas", db_path=str(self.shared), scope="hermes/root-one")
        a.on_memory_write("add", "user", "Synthetic: root one keeps a private list of lighthouse maps")
        b = self.provider("atlas", db_path=str(self.shared), scope="hermes/root-two")
        self.assertNotEqual(a._user_scope, b._user_scope)
        self.assertFalse(any("lighthouse" in c for c in self.recalled(b, "private list lighthouse maps")))

    def test_user_scope_encoding_is_one_to_one_and_grants_are_exact(self):
        # Sol round 6: project/alpha vs project.alpha, and a default USER scope must not open
        # a same-named profile's custom USER scopes by prefix.
        from teresis.hermes import scope_allowed
        a = self.provider("atlas", db_path=str(self.shared), scope="project/alpha")
        a.on_memory_write("add", "user", "Synthetic: alpha root keeps a private list of lighthouse maps")
        b = self.provider("atlas", db_path=str(self.shared), scope="project.alpha")
        self.assertNotEqual(a._user_scope, b._user_scope)
        self.assertFalse(any("lighthouse" in c for c in self.recalled(b, "private list lighthouse maps")))
        c = self.provider("atlas", db_path=str(self.shared))
        self.assertFalse(scope_allowed(a._user_scope, c._read_scopes))
        self.assertFalse(any("lighthouse" in x for x in self.recalled(c, "private list lighthouse maps")))
        self.assertTrue(scope_allowed(a._user_scope, ["hermes/birch", a._user_scope]))

    def test_unread_shared_user_facts_are_announced_not_hidden(self):
        seed = MemoryStore(str(self.shared))
        seed.remember("Synthetic: legacy USER preference for tabs", scope="user", kind="preference")
        seed.close()
        with self.assertLogs("teresis", level="WARNING") as logs:
            self.provider("atlas", db_path=str(self.shared))
        self.assertTrue(any("extra_scopes" in line for line in logs.output))
        with self.assertNoLogs("teresis", level="WARNING"):
            self.provider("birch", db_path=str(self.shared), extra_scopes="user")
        with self.assertNoLogs("teresis", level="WARNING"):  # once per database per process
            self.provider("atlas", db_path=str(self.shared))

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

    def test_user_md_import_with_a_custom_scope_stays_in_the_profile(self):
        # Same rule as the provider: a scope outside hermes/ must not carry USER facts with it.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "profiles" / "work"
            (home / "memories").mkdir(parents=True)
            (home / "memories" / "USER.md").write_text("Prefers short answers\n", encoding="utf-8")
            (home / "config.yaml").write_text("plugins:\n  teresis:\n    scope: project/alpha\n", encoding="utf-8")
            self.assertEqual(hermes_setup.import_memories(home, dry_run=True)["user_scope"],
                             "hermes/work/user/project%2Falpha")
            self.assertEqual(hermes_setup.import_memories(home, scope="hermes/team", dry_run=True)["user_scope"],
                             "hermes/work/user/hermes%2Fteam")

    def test_import_from_a_relative_home_keeps_the_profile_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "profiles" / "work"
            (home / "memories").mkdir(parents=True)
            (home / "memories" / "USER.md").write_text("Prefers short answers\n", encoding="utf-8")
            cwd = os.getcwd()
            os.chdir(home)
            try:
                res = hermes_setup.import_memories(Path("."), dry_run=True)
            finally:
                os.chdir(cwd)
            self.assertEqual(res["user_scope"], "hermes/work/user")


class PacketCliParityTest(unittest.TestCase):
    def test_cli_packet_prefers_the_profile_user_value_like_hermes(self):
        from teresis import cli
        import contextlib, io
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "m.db"
            s = MemoryStore(str(db))
            s.remember("Synthetic: the preferred editor is Nano", scope="user", kind="preference", key="user.editor")
            s.remember("Synthetic: the preferred editor is Helix", scope="hermes/atlas/user",
                       kind="preference", key="user.editor")
            s.close()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(["packet", "--db", str(db), "-s", "project/alpha", "-s", "hermes/atlas/user",
                               "-s", "user", "Which editor is preferred?"])
            self.assertEqual(rc, 0)
            self.assertIn("Helix", out.getvalue())
            self.assertNotIn("Nano", out.getvalue())


if __name__ == "__main__":
    unittest.main()
