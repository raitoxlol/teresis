import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path


class MmapCliTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.db = self.root / "memory.db"
        self.path = self.root / "memory.teresis"

    def cli(self, *args, mmap_db=None, stdout=subprocess.PIPE):
        env = dict(os.environ, TERESIS_DB=str(self.db))
        env.pop("TERESIS_MMAP_DB", None)
        if mmap_db is not None:
            env["TERESIS_MMAP_DB"] = str(mmap_db)
        return subprocess.run([sys.executable, "-m", "teresis", *args], env=env,
                              stdout=stdout, stderr=subprocess.PIPE, text=True, timeout=30)

    def test_sqlite_is_default_even_with_mmap_configured(self):
        result = self.cli("stats", "--json", mmap_db=self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.db.read_bytes().startswith(b"SQLite format 3\x00"))
        self.assertFalse(self.path.exists())

    @unittest.skipIf(find_spec("teresis._mmap_native"), "requires a pure-Python install")
    def test_explicit_mmap_request_explains_missing_extension(self):
        result = self.cli("mmap", "--db", str(self.path), "remember", "example")
        self.assertEqual(result.returncode, 1)
        self.assertIn("optional C++ mmap extension is not installed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.db.exists())
        self.assertFalse(self.path.exists())

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
    def test_explicit_mmap_v1_store_survives_checkpoint_and_reopen(self):
        other = self.root / "other.teresis"
        for day in ("Monday", "Thursday"):
            result = self.cli("mmap", "remember", f"Atlas audit moved to {day}", "--key", "audit",
                              "--db", str(self.path), mmap_db=other)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("mmap", "checkpoint", mmap_db=self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("mmap", "recall", "Atlas audit", "--json", mmap_db=self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        hits = json.loads(result.stdout)
        self.assertEqual([(h["id"], h["content"]) for h in hits], [(2, "Atlas audit moved to Thursday")])
        result = self.cli("mmap", "stats", "--json", mmap_db=self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"records": 2, "quarantined_bytes": 0})
        self.assertFalse(other.exists())
        self.assertFalse(self.db.exists())
        self.assertEqual(self.path.read_bytes()[:8], b"TERESIS2")

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
    def test_agent_can_resume_and_repair_across_processes(self):
        def run(*args):
            result = self.cli("mmap", *args, "--json", mmap_db=self.path)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        run("remember", "west", "--key", "region")
        run("derive", "retired runbook", "--key", "procedure", "--input", "1")
        run("remember", "east", "--key", "region")
        plan = run("resume", "--query", "runbook")
        self.assertEqual(plan["steps"][0]["content"], "east")
        self.assertEqual(plan["steps"][1], dict(id=2, key="procedure", state="ready",
                                               inputs=[[1, 3]], conflicts=[]))
        result = self.cli("mmap", "derive", "bad", "--repair", "2", "--input", "1", mmap_db=self.path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("inputs changed", result.stderr)
        self.assertEqual(run("derive", "replacement", "--repair", "2", "--input", "3"), {"id": 4})
        self.assertEqual(run("resume", "--pending")["steps"], [])
        result = self.cli("mmap", "remember", "north", "--key", "region", "--contradicts", "3",
                          mmap_db=self.path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot replace and dispute", result.stderr)
        self.assertEqual(run("remember", "north", "--key", "alternative", "--contradicts", "3"), {"id": 5})
        plan = run("resume", "--goal", "2")
        self.assertEqual(plan["goals"], [[2, 4]])
        self.assertEqual(plan["steps"][0]["conflicts"], [5])
        self.assertEqual(plan["steps"][1]["state"], "blocked")
        self.assertFalse(self.db.exists())

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
    def test_checkpoint_refuses_a_quarantined_store(self):
        from teresis.mmap_store import MmapStore

        with MmapStore(self.path) as store:
            store.add("kept")
            start = self.path.stat().st_size
            store.add("damaged")
            store.add("intact successor")
        blob = bytearray(self.path.read_bytes())
        blob[start] ^= 0xff
        blob[start + 4] ^= 0xff
        self.path.write_bytes(blob)

        result = self.cli("mmap", "checkpoint", "--json", mmap_db=self.path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("read-only after quarantine", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.path.read_bytes(), blob)
        self.assertEqual(self.path.with_suffix(".teresis.recovery").read_bytes(), blob[start:])

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
    def test_recall_exits_quietly_when_stdout_pipe_closes(self):
        from teresis.mmap_store import MmapStore

        with MmapStore(self.path) as store:
            store.add("Atlas report")
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, "wb") as sink:
            result = self.cli("mmap", "recall", "Atlas", mmap_db=self.path, stdout=sink)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")

    @unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
    def test_mmap_does_not_use_sqlite_config_or_create_a_file_on_recall(self):
        result = self.cli("mmap", "remember", "example")
        self.assertEqual(result.returncode, 1)
        self.assertIn("specify a .teresis file", result.stderr)
        result = self.cli("mmap", "recall", "example", mmap_db=self.path)
        self.assertEqual(result.returncode, 1)
        self.assertIn("file does not exist", result.stderr)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.db.exists())
