"""Exercise a native install with both Python SQLite modules unavailable."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

BLOCK_SQLITE = """
import sys
class Block:
    def find_spec(self, fullname, *args):
        if fullname in ("sqlite3", "_sqlite3", "teresis.store", "teresis.mcp"):
            raise AssertionError("native runtime imported " + fullname)
sys.meta_path.insert(0, Block())
from teresis.__main__ import main
raise SystemExit(main())
"""


@unittest.skipUnless(find_spec("teresis._mmap_native"), "native extension required")
class StandaloneTests(unittest.TestCase):
    def test_reopen_search_correct_serve_and_resume_without_sqlite(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "native.teresis"
            unused = Path(folder) / "unused.db"
            env = dict(os.environ, TERESIS_DB=str(unused), TERESIS_EMBED="")

            def run(action, *args, messages=()):
                request = "".join(json.dumps(m) + "\n" for m in messages)
                result = subprocess.run([sys.executable, "-c", BLOCK_SQLITE, "mmap", action, "--db", str(db),
                                         "--json", *args], env=env, input=request, capture_output=True,
                                        text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                return [json.loads(line) for line in result.stdout.splitlines()]

            run("remember", "Atlas ticket ABCD12345678", "--key", "ticket")
            run("derive", "Follow up on Atlas", "--input", "1")
            run("checkpoint")
            self.assertEqual(run("recall", "abcd1x345678", "--typos")[0][0]["id"], 1)
            run("remember", "Atlas ticket WXYZ12345678", "--key", "ticket")
            self.assertEqual(run("stats")[0]["records"], 3)
            self.assertEqual(run("resume", "--goal", "2")[0]["steps"][-1]["state"], "ready")
            replies = run("serve", messages=[
                {"id": 1, "jsonrpc": "2.0", "method": "initialize"},
                {"id": 2, "jsonrpc": "2.0", "method": "tools/call", "params": {
                    "name": "memory_look", "arguments": {"key": "ticket"}}},
            ])
            self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "teresis")
            self.assertIn("WXYZ12345678", replies[1]["result"]["content"][0]["text"])
            run("remember", "Kestrel listens on port 4400", "--infer")
            run("remember", "Kestrel listens on port 6600", "--infer")
            hits = run("recall", "what port does kestrel listen on", "--typos")[0]
            self.assertEqual([m["content"] for m in hits], ["Kestrel listens on port 6600"])
            self.assertFalse(unused.exists())
