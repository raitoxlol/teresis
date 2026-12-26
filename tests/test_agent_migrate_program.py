"""Read and update an imported journal from the standalone agent programs."""
import json
import os
import subprocess
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

from teresis import MemoryStore


CPP = os.environ.get("TERESIS_AGENT_PROGRAM")
BLOOD = os.environ.get("TERESIS_BLOOD_PROGRAM")


@unittest.skipUnless(find_spec("teresis._mmap_native"), "native migration extension required")
class MigratedProgramTests(unittest.TestCase):
    def setUp(self):
        from teresis.agent_migrate import migrate_agent

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = Path(folder.name) / "source.db"
        self.journal = Path(folder.name) / "atlas.agent"
        scope = "project/atlas"
        with MemoryStore(source, embedder=None, reranker=None) as store:
            store.remember("Osaka", key="office", scope=scope)
            store.remember("東京", key="office", scope=scope)
            store.remember("Kyoto", key="office", scope="project/other")
        report = migrate_agent(source, self.journal, scope, with_history=True)
        self.assertEqual((report["facts"], report["historical"]), (1, 1))
        # Only the journal travels to the standalone program.
        source.rename(source.with_suffix(".offline"))

    def call(self, program, session, name, **arguments):
        # Start a new process on every call to exercise durable read receipts.
        packet = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": name, "arguments": arguments}}
        done = subprocess.run([program, "--db", self.journal, "--session", session],
                              input=json.dumps(packet) + "\n", capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr)
        reply = json.loads(done.stdout)
        self.assertIn("result", reply)
        self.assertFalse(reply["result"].get("isError"), reply)
        return reply["result"]["structuredContent"]

    def read(self, program, session, expected):
        version = self.call(program, session, "memory_sync")["version"]
        result = self.call(program, session, "memory_read", request=session + "-read",
                           version=version, keys=["office"])
        record, = result["records"]
        self.assertEqual((record["key"], record["text"]), ("office", expected))
        self.assertGreater(record["id"], 0)
        return result["receipt"]

    @unittest.skipUnless(CPP, "set TERESIS_AGENT_PROGRAM")
    def test_cpp_reads_the_corrected_fact(self):
        self.read(CPP, "cpp", "東京")

    @unittest.skipUnless(BLOOD, "set TERESIS_BLOOD_PROGRAM")
    def test_blood_reads_the_corrected_fact(self):
        self.read(BLOOD, "blood", "東京")

    @unittest.skipUnless(CPP and BLOOD, "both standalone programs required")
    def test_publish_across_engines(self):
        receipt = self.read(CPP, "first", "東京")
        self.call(CPP, "first", "memory_publish", request="first-write", receipt=receipt,
                  key="office", text="Nagoya", inputs=[])
        receipt = self.read(BLOOD, "second", "Nagoya")
        self.call(BLOOD, "second", "memory_publish", request="second-write", receipt=receipt,
                  key="office", text="Sapporo", inputs=[])
        self.read(CPP, "third", "Sapporo")
