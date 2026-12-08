"""Every manifest that states the release version must agree with the package.

Regression: ``server.json`` (the MCP Registry entry) stayed at 0.5.1 while the package moved on.
"""

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from teresis import __version__


def _stated(path: str, pattern: str) -> str:
    return re.search(pattern, (ROOT / path).read_text(encoding="utf-8"), re.M)[1]


class ReleaseVersionTest(unittest.TestCase):
    def test_every_manifest_states_the_package_version(self):
        server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        stated = {
            "pyproject.toml": _stated("pyproject.toml", r'^version = "([^"]+)"'),
            "src/teresis/plugin.yaml": _stated("src/teresis/plugin.yaml", r"^version: (\S+)"),
            "server.json": server["version"],
            **{f"server.json packages[{i}]": p["version"] for i, p in enumerate(server.get("packages", ()))},
        }
        self.assertEqual(stated, dict.fromkeys(stated, __version__))


if __name__ == "__main__":
    unittest.main()
