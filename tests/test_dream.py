"""Read-only dream proposals through the CLI, MCP and Hermes."""

import contextlib
import io
import json
import shlex
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis.cli import build_parser, main
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import TOOLS, Server
from teresis.review import add_sighting
from teresis.store import DAY, MemoryStore


class DreamTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "memory test.db"
        self.now = time.time() - 60
        self.store = MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.store.close)

    def seed(self, scope="project/acme"):
        meta = add_sighting(add_sighting({}, "first", self.now - DAY), "second", self.now)
        self.store.import_([
            {"id": "candidate", "scope": scope, "kind": "candidate", "content": "Prefers printed diagrams",
             "meta": meta, "created_at": self.now},
            {"id": "expired", "scope": scope, "kind": "candidate", "content": "Wants a paper calendar",
             "created_at": self.now - 2 * DAY, "expires_at": self.now - DAY},
            {"id": "duplicate-old", "scope": scope, "content": "The nightly database backup runs before dawn.",
             "created_at": self.now - DAY},
            {"id": "duplicate-new", "scope": scope, "content": "Nightly database backups run before dawn!",
             "created_at": self.now},
            {"id": "conflict-old", "scope": scope, "content": "The staging web service runs on port 8000",
             "created_at": self.now - DAY},
            {"id": "conflict-new", "scope": scope, "content": "The staging web service runs on port 9000",
             "created_at": self.now},
        ])
        self.now -= 2 * DAY
        old = self.store.remember("Use SQLite", scope=scope, key="storage").id
        self.now += DAY
        new = self.store.remember("Use PostgreSQL", scope=scope, key="storage").id
        self.now += DAY
        return old, new

    def dump(self):
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            return list(conn.iterdump())

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(["dream", "--db", str(self.path), *args])
        return code, out.getvalue()

    def test_proposals_and_live_wal_are_unchanged(self):
        old, new = self.seed()
        wal = self.path.with_name(self.path.name + "-wal")
        before = self.path.read_bytes(), wal.read_bytes(), self.dump()
        code, output = self.cli("--scope", "project/acme", "--json")
        self.assertEqual(code, 0)
        report = json.loads(output)
        self.assertEqual([item["id"] for item in report["candidates"]], ["candidate"])
        candidate = report["candidates"][0]
        self.assertEqual([s["s"] for s in candidate["sightings"]], ["first", "second"])
        self.assertTrue(candidate["corroborated"])
        self.assertEqual([(p["older"]["id"], p["newer"]["id"]) for p in report["duplicates"]],
                         [("duplicate-old", "duplicate-new")])
        self.assertIn({"conflict-old", "conflict-new"},
                      [{p["older"]["id"], p["newer"]["id"]} for p in report["conflicts"]])
        change, = report["changes"]
        self.assertEqual((change["older"]["id"], change["newer"]["id"]), (old, new))
        self.assertEqual((change["older"]["content"], change["newer"]["content"]),
                         ("Use SQLite", "Use PostgreSQL"))
        for section in ("candidates", "duplicates", "conflicts", "changes"):
            for item in report[section]:
                tokens = shlex.split(item["next_command"])
                self.assertEqual(build_parser().parse_args(tokens[1:]).db, str(self.path))
        _, output = self.cli("--days", "1", "--json")
        self.assertEqual(json.loads(output)["changes"], [])
        _, output = self.cli()
        self.assertIn("2 sightings across 2 sessions and 2 days", output)
        self.assertIn(" · second", output)
        self.assertIn("-> " + new + " Use PostgreSQL", output)
        self.assertEqual((self.path.read_bytes(), wal.read_bytes(), self.dump()), before)

    def test_cli_leaves_journal_mode_and_optional_indexes_alone(self):
        self.seed()
        self.store.close()
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("DROP INDEX ix_mem_superseded")
        before = self.path.read_bytes()
        self.assertEqual(self.cli()[0], 0)
        self.assertEqual(self.path.read_bytes(), before)

    def test_cli_does_not_create_missing_database(self):
        missing = self.path.parent / "uncreated" / "memory.db"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["dream", "--db", str(missing)]), 1)
        self.assertFalse(missing.parent.exists())

    def test_hermes_promotion_command_targets_profile_database(self):
        home = self.path.parent / "alice"
        home.mkdir()
        candidate = {"id": "candidate", "scope": "hermes/alice", "kind": "candidate",
                     "content": "Prefers printed diagrams", "created_at": self.now}
        self.store.import_([candidate])
        default_path = self.path.parent / "default.db"
        with MemoryStore(default_path, embedder=None, reranker=None) as default:
            default.import_([{**candidate, "content": "Prefers handwritten notes"}])
            with patch.dict("os.environ", {"TERESIS_DB": str(default_path)}):
                provider = TeresisMemoryProvider(config={"db_path": str(self.path)})
                provider.initialize("sess-alice", hermes_home=str(home), agent_identity="alice", platform="cli",
                                    agent_context="primary")
                self.addCleanup(provider.shutdown)
                report = json.loads(provider.handle_tool_call("memory_dream", {}))
                proposal, = report["candidates"]
                command = shlex.split(proposal["next_command"])
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(command[1:]), 0)
            self.assertEqual(self.store.get("candidate").kind, "fact")
            self.assertEqual(default.get("candidate").kind, "candidate")

    def test_mcp_and_hermes_scope_authorization(self):
        _, current = self.seed("hermes/alice")
        self.store.remember("Prefers crayons", kind="candidate", scope="user")
        self.store.remember("Prefers ink", kind="candidate", scope="project/other")
        private = self.store.remember("Use a secret store", key="storage", scope="hermes/bob").id
        self.store.remember("Private candidate", kind="candidate", scope="hermes/bob")
        self.assertTrue(self.store.supersede(current, private))

        schema = next(t for t in TOOLS if t["name"] == "memory_dream")
        self.assertTrue(schema["annotations"]["readOnlyHint"])
        server = Server(self.store, default_scope=["hermes/alice", "user"])
        with self.assertRaises(PermissionError):
            server.call_tool("memory_dream", {"scope": "hermes/bob"})
        before = self.dump()
        response = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": "memory_dream"}})["result"]
        self.assertFalse(response["isError"])
        report = response["structuredContent"]
        self.assertEqual({p["scope"] for p in report["candidates"]}, {"hermes/alice", "user", "project/other"})
        self.assertNotIn(private, json.dumps(report))
        _, exact = server.call_tool("memory_dream", {"scope": "hermes/alice", "limit": 1})
        self.assertEqual([p["scope"] for p in exact["candidates"]], ["hermes/alice"])
        self.assertEqual([p["newer"]["id"] for p in exact["changes"]], [current])

        self.store.remember("Prefers pastels", kind="candidate", scope="hermes/alice/user")
        before = self.dump()
        home = self.path.parent / "alice"
        home.mkdir()
        provider = TeresisMemoryProvider(config={"db_path": str(self.path)})
        provider.initialize("sess-alice", hermes_home=str(home), agent_identity="alice", platform="cli",
                            agent_context="primary")
        self.addCleanup(provider.shutdown)
        self.assertIn("memory_dream", {t["name"] for t in provider.get_tool_schemas()})
        report = json.loads(provider.handle_tool_call("memory_dream", {}))
        self.assertEqual({p["scope"] for p in report["candidates"]}, {"hermes/alice", "hermes/alice/user"})
        self.assertNotIn(private, json.dumps(report))
        self.assertIn("error", json.loads(provider.handle_tool_call("memory_dream", {"scope": "hermes/bob"})))
        self.assertEqual(self.dump(), before)


if __name__ == "__main__":
    unittest.main()
