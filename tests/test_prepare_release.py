"""Rehearse version changes in disposable copies of the actual release files."""
import tempfile
import unittest
from pathlib import Path

from scripts.prepare_release import FIELDS, ROOT, catalog_fields, pin, prepare


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in FIELDS:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / name).read_bytes())

    def test_bump_all_routes(self):
        prepare(self.root, "99.0.0")
        self.assertEqual(prepare(self.root), "99.0.0")
        for invalid in ("v99.1", "98.9.9", "99.0.0"):
            with self.assertRaises(ValueError):
                prepare(self.root, invalid)

    def test_drift_stops_before_writing(self):
        registry = self.root / "server.json"
        registry.write_text(registry.read_text().replace(prepare(self.root), "98.0.0", 1))
        with self.assertRaises(ValueError):
            prepare(self.root, "99.0.0")
        self.assertEqual((self.root / "pyproject.toml").read_bytes(), (ROOT / "pyproject.toml").read_bytes())

    def test_pin_preserves_disclosure_and_rejects_wrong_plugin(self):
        path = self.root / "teresis.yaml"
        path.write_text("name: teresis\nrepo: https://github.com/raitoxlol/teresis\nsubdir: src/teresis\n"
                        "description: Keep this\nversion: old\nsha: old\ndocs_url: old\n")
        fields = catalog_fields(prepare(self.root), "a" * 40)
        pin(path, fields)
        result = path.read_text()
        self.assertIn("description: Keep this\n", result)
        for key, value in fields.items():
            self.assertIn(f"{key}: {value}\n", result)
        path.write_text(result.replace("name: teresis", "name: other"))
        with self.assertRaises(ValueError):
            pin(path, fields)
