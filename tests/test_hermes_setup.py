"""Compatibility tests for the Hermes setup helpers split out of teresis.hermes.

The installer, config.yaml reader and MEMORY.md/USER.md importer moved to teresis.hermes_setup.
These tests pin the behavior callers rely on: the old import paths, the installed plugin layout,
and exactly what an import writes to the store.
"""

import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if "teresis" not in sys.modules:
    sys.path.insert(0, str(ROOT / "src"))

from teresis import hermes, hermes_setup  # noqa: E402
from teresis.store import MemoryStore  # noqa: E402

MOVED = ("PLUGIN_KEY", "_PLUGIN_INIT", "_profile_db_path", "_read_teresis_yaml_config",
         "import_memories", "install", "parse_hermes_memory_file")


def _run(code: str, *, cwd: Path, path: list[str]) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = os.pathsep.join(path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run([sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True,
                          timeout=30)


class OldImportPathsTest(unittest.TestCase):
    def test_hermes_module_reexports_the_same_objects(self):
        for name in MOVED:
            with self.subTest(name=name):
                self.assertIs(getattr(hermes, name), getattr(hermes_setup, name))
        self.assertEqual(hermes.PLUGIN_KEY, "teresis")

    def test_installer_and_cli_paths_do_not_load_the_provider_runtime(self):
        code = ("import sys\n"
                "import teresis.hermes_setup, teresis.hermes_install\n"
                "loaded = sorted(m for m in ('teresis.hermes', 'teresis.mcp', 'teresis.evidence') if m in sys.modules)\n"
                "print(','.join(loaded))\n")
        with tempfile.TemporaryDirectory() as d:
            r = _run(code, cwd=Path(d), path=[str(ROOT / "src")])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "")


class InstallTest(unittest.TestCase):
    def test_copied_plugin_layout_and_wrapper_load(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "hermes"
            dest = hermes.install(home)  # old entry point, same function
            self.assertEqual(dest, home / "plugins" / "teresis")
            self.assertEqual((dest / "__init__.py").read_text(), hermes_setup._PLUGIN_INIT)
            self.assertEqual((dest / "plugin.yaml").read_text(encoding="utf-8"),
                             (ROOT / "src" / "teresis" / "plugin.yaml").read_text(encoding="utf-8"))
            pkg = dest / "teresis"
            self.assertFalse(pkg.is_symlink())
            for name in ("hermes.py", "hermes_setup.py", "hermes_install.py", "store.py"):
                self.assertTrue((pkg / name).is_file(), name)
            self.assertEqual(list(pkg.rglob("__pycache__")), [])

            # Load the copy the way Hermes does: the wrapper package, not the dev source tree.
            code = ("import sys\n"
                    "import teresis as wrapper\n"
                    "from teresis.teresis import hermes_setup\n"
                    "print(wrapper.TeresisMemoryProvider.__module__)\n"
                    "print(hermes_setup.__file__)\n"
                    "print(wrapper.register is sys.modules['teresis.teresis.hermes'].register)\n")
            r = _run(code, cwd=Path(d), path=[str(home / "plugins")])
            self.assertEqual(r.returncode, 0, r.stderr)
            mod, setup_file, same = r.stdout.split()
            self.assertEqual(mod, "teresis.teresis.hermes")
            self.assertEqual(Path(setup_file), pkg / "hermes_setup.py")
            self.assertEqual(same, "True")

    def test_reinstall_switches_between_link_and_copy(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "hermes"
            target = home / "plugins" / "teresis" / "teresis"
            hermes_setup.install(home, link=True)
            self.assertTrue(target.is_symlink())
            self.assertEqual(target.resolve(), Path(hermes_setup.__file__).resolve().parent)
            hermes_setup.install(home)
            self.assertFalse(target.is_symlink())
            self.assertTrue((target / "hermes_setup.py").is_file())
            hermes_setup.install(home, link=True)
            self.assertTrue(target.is_symlink())


class ConfigAndParserTest(unittest.TestCase):
    def test_reads_only_plugins_teresis_scalars(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            self.assertEqual(hermes_setup._read_teresis_yaml_config(home), {})
            (home / "config.yaml").write_text(
                "teresis:\n  db_path: /wrong/top-level.db\n"
                "plugins:\n"
                "  other:\n    db_path: /wrong/other.db\n"
                "  teresis:\n"
                "    # a comment\n"
                "    db_path: '/right/memory.db'\n"
                "\n"
                '    scope: "hermes/work"\n'
                "    empty:\n"
                "  after:\n    scope: wrong\n"
                "memory:\n  provider: teresis\n")
            self.assertEqual(hermes_setup._read_teresis_yaml_config(home),
                             {"db_path": "/right/memory.db", "scope": "hermes/work"})

    def test_profile_db_path_templates(self):
        home = Path("/h/profiles/work")
        for raw in ("$HERMES_HOME/m.db", "${HERMES_HOME}/m.db", "  $HERMES_HOME/m.db  "):
            self.assertEqual(hermes_setup._profile_db_path(raw, home), home / "m.db")
        with unittest.mock.patch.dict(os.environ, {"TERESIS_DB": "/env/default.db"}):
            self.assertEqual(hermes_setup._profile_db_path("  ", home), home / "teresis" / "memory.db")
            self.assertEqual(hermes_setup._profile_db_path("shared", home), Path("/env/default.db"))
            self.assertEqual(hermes_setup._profile_db_path(" SHARED ", home), Path("/env/default.db"))

    def test_parse_memory_file(self):
        parse = hermes_setup.parse_hermes_memory_file
        self.assertEqual(parse(""), [])
        self.assertEqual(parse(None), [])
        self.assertEqual(parse("One\nline two.\n§\n\n  Next  \n§\n"), ["One line two.", "Next"])
        self.assertEqual(parse("First para\nwraps.\n\n\nSecond."), ["First para wraps.", "Second."])
        self.assertEqual(parse("Inline § is not a separator."), ["Inline § is not a separator."])


class ImportMemoriesTest(unittest.TestCase):
    def _profile(self, d: str) -> tuple[Path, Path]:
        home = Path(d) / "profiles" / "work"
        (home / "memories").mkdir(parents=True)
        db = home / "teresis.db"
        (home / "config.yaml").write_text("plugins:\n  teresis:\n    db_path: $HERMES_HOME/teresis.db\n")
        return home, db

    def test_rows_written_match_the_previous_importer(self):
        with tempfile.TemporaryDirectory() as d:
            home, db = self._profile(d)
            (home / "memories" / "MEMORY.md").write_text("Deploys go through staging.\n§\nThe binder is teal.\n")
            (home / "memories" / "USER.md").write_text("Prefers short replies.\n")
            stats = hermes.import_memories(home)
            self.assertEqual(stats, {
                "hermes_home": str(home), "db_path": str(db), "scope": "hermes/work", "user_scope": "hermes/work/user",
                "memory_entries": 2, "user_entries": 1, "created": 3, "duplicates": 0, "redacted": 0,
                "dry_run": False})
            with MemoryStore(db, embedder=None, reranker=None) as s:
                rows = sorted((s.get(r["id"]) for r in s.export()), key=lambda m: m.created_at)
            got = [(m.content, m.scope, m.kind, m.importance, m.source, m.meta) for m in rows]
            mem_file, user_file = str(home / "memories" / "MEMORY.md"), str(home / "memories" / "USER.md")
            self.assertEqual(got, [
                ("Deploys go through staging.", "hermes/work", "fact", 0.7, "hermes:import:MEMORY.md",
                 {"origin": "import", "trust": "import", "source_file": mem_file}),
                ("The binder is teal.", "hermes/work", "fact", 0.7, "hermes:import:MEMORY.md",
                 {"origin": "import", "trust": "import", "source_file": mem_file}),
                ("Prefers short replies.", "hermes/work/user", "preference", 0.7, "hermes:import:USER.md",
                 {"origin": "import", "trust": "import", "source_file": user_file}),
            ])

    def test_user_file_only_custom_scopes_and_rerun(self):
        with tempfile.TemporaryDirectory() as d:
            home, db = self._profile(d)
            (home / "memories" / "USER.md").write_text("Uses Helix.\n\nWorks late.\n")
            first = hermes_setup.import_memories(home, scope="team/x", user_scope="people/me")
            self.assertEqual((first["memory_entries"], first["user_entries"], first["created"], first["scope"]),
                             (0, 2, 2, "team/x"))
            again = hermes_setup.import_memories(home, scope="team/x", user_scope="people/me")
            self.assertEqual((again["created"], again["duplicates"]), (0, 2))
            with MemoryStore(db, embedder=None, reranker=None) as s:
                self.assertEqual({r["scope"] for r in s.export()}, {"people/me"})

    def test_nothing_to_import_creates_no_database(self):
        with tempfile.TemporaryDirectory() as d:
            home, db = self._profile(d)
            stats = hermes_setup.import_memories(home)
            self.assertEqual((stats["memory_entries"], stats["user_entries"], stats["created"]), (0, 0, 0))
            self.assertFalse(db.exists())


if __name__ == "__main__":
    unittest.main()
