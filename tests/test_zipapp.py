"""``teresis.pyz`` (a zip app) must install the Hermes plugin and wire MCP clients like a source checkout.

Regression: the install copied the package with ``Path(__file__).parent``, which is inside a zip file
when run from ``teresis.pyz``, so ``teresis hermes install`` crashed with NotADirectoryError.
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if "teresis" not in sys.modules:
    sys.path.insert(0, str(SRC))

_spec = importlib.util.spec_from_file_location("build_release", ROOT / "scripts" / "build_release.py")
build_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_release)

from teresis import __version__, hermes_setup  # noqa: E402


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}


class PackageFilesTest(unittest.TestCase):
    def test_release_versions_match_across_install_routes(self):
        self.assertIn(f'version = "{__version__}"', (ROOT / "pyproject.toml").read_text().splitlines())
        self.assertIn(f"version: {__version__}", hermes_setup.package_text("plugin.yaml").splitlines())
        registry = json.loads((ROOT / "server.json").read_text())
        self.assertEqual(registry["version"], __version__)
        package = next(item for item in registry["packages"] if item["identifier"] == "teresis")
        self.assertEqual(package["version"], __version__)

    def test_mcp_registry_launch_configuration(self):
        registry = json.loads((ROOT / "server.json").read_text())
        package, = registry["packages"]
        self.assertEqual(package["registryType"], "pypi")
        self.assertEqual(package["registryBaseUrl"], "https://pypi.org")
        self.assertEqual(package["runtimeHint"], "uvx")
        self.assertEqual(package["transport"], {"type": "stdio"})
        self.assertEqual(package["packageArguments"], [{"type": "positional", "value": "serve"}])
        self.assertIn(f'<!-- mcp-name: {registry["name"]} -->', (ROOT / "README.md").read_text())

    def test_package_tree_matches_the_directory_without_bytecode(self):
        expected = _tree(SRC / "teresis")
        # The wheel also ships its compiled extension. Keep comparing every
        # source file byte for byte and require the extension to be copied.
        spec = importlib.util.find_spec("teresis._mmap_native")
        if spec is not None:
            extension = Path(spec.origin)
            expected[extension.name] = extension.read_bytes()
        self.assertEqual(hermes_setup.package_tree(), expected)
        self.assertIn("plugin.yaml", hermes_setup.package_tree())
        self.assertEqual(hermes_setup.package_text("plugin.yaml"), (SRC / "teresis" / "plugin.yaml").read_text())


class ZipAppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._td.name)
        cls.pyz = build_release.build_pyz(SRC, cls.dir / "teresis.pyz")  # the recipe releases use

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def run_pyz(self, *args, home=None):
        env = {"PATH": str(self.dir / "empty-path"), "HOME": str(home or self.dir / "home"),
               "TMPDIR": str(self.dir), "TERESIS_DB": str(self.dir / "m.db")}
        return subprocess.run([sys.executable, str(self.pyz), *args], env=env, capture_output=True, text=True)

    def test_hermes_install_copies_the_whole_package(self):
        hermes = self.dir / "hermes"
        res = self.run_pyz("hermes", "install", "--home", str(hermes))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(_tree(hermes / "plugins" / "teresis" / "teresis"), _tree(SRC / "teresis"))
        self.assertEqual((hermes / "plugins" / "teresis" / "plugin.yaml").read_text(),
                         (SRC / "teresis" / "plugin.yaml").read_text())
        again = self.run_pyz("hermes", "install", "--home", str(hermes))  # re-install replaces the copy
        self.assertEqual(again.returncode, 0, again.stderr)

    def test_link_install_is_refused_with_a_clear_message(self):
        res = self.run_pyz("hermes", "install", "--home", str(self.dir / "hermes-link"), "--link")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("teresis.pyz", res.stderr + res.stdout)
        self.assertNotIn("Traceback", res.stderr)
        self.assertFalse((self.dir / "hermes-link" / "plugins" / "teresis" / "teresis").exists())

    def test_exit_code_of_a_failing_command_is_kept(self):
        # zipapp's own `main=` stub discards main()'s return value, so every failure would exit 0.
        self.assertEqual(self.run_pyz("--version").returncode, 0)
        res = self.run_pyz("hermes", "install", "--link", "--home", str(self.dir / "h2"))
        self.assertEqual(res.returncode, 1)

    def test_release_builder_smoke_check_passes_and_catches_a_bad_app(self):
        build_release.smoke_pyz(self.pyz, __version__)
        with self.assertRaises(SystemExit):
            build_release.smoke_pyz(self.pyz, "0.0.0-not-this")

    def test_mcp_clients_are_pointed_at_the_zip_app(self):
        code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                "from teresis import doctor; print(doctor.server_command(Path('x.db')))")
        env = {"PATH": str(self.dir / "empty-path"), "HOME": str(self.dir), "TMPDIR": str(self.dir)}
        out = subprocess.run([sys.executable, "-c", code, str(self.pyz)], env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(str(self.pyz), out.stdout)
        self.assertNotIn("'-m'", out.stdout)


if __name__ == "__main__":
    unittest.main()
