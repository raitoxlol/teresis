"""Owner control of other agents' clients: grants, enforcement per entry point, revoke (synthetic data only)."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from teresis import clients as C
from teresis.cli import main as cli_main
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server
from teresis.store import MemoryStore

PRIVATE = "Orchard payroll export lives at /srv/payroll-otter"  # must never reach the restricted client


def mcp(store, client=None, scopes=None, name="frontend-x"):
    srv = Server(store, default_scope=scopes or ["global"], client=client)
    srv.handle({"jsonrpc": "2.0", "id": 0, "method": "initialize",
                "params": {"clientInfo": {"name": name}, "protocolVersion": "2025-06-18"}})
    return srv


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "shared.db"
        self.s = MemoryStore(self.db, embedder=None, reranker=None)
        self.pub = self.s.remember("Kestrel deploys use port 7311", scope="project/kestrel").id
        self.priv = self.s.remember(PRIVATE, scope="project/orchard").id
        self.glob = self.s.remember("Team standup is at 09:30", scope="global").id

    def tearDown(self):
        self.s.close()
        self.tmp.cleanup()

    def assertNoLeak(self, *outs):
        blob = json.dumps(outs, default=str)
        for needle in ("payroll", "otter", "project/orchard"):
            self.assertNotIn(needle, blob)


class McpGrants(Base):
    def test_allow_read_and_write_in_granted_scopes(self):
        C.grant(self.s, "claude-code", "project/kestrel", write=True)
        srv = mcp(self.s, "claude-code", ["project/kestrel"])
        text, data = srv.call_tool("memory_recall", {"query": "kestrel port"})
        self.assertIn("7311", text)
        _, r = srv.call_tool("memory_remember", {"content": "Kestrel staging is on box 4"})
        row = self.s.get(r["id"])
        self.assertEqual((row.scope, row.meta.get("client")), ("project/kestrel", "claude-code"))
        _, r2 = srv.call_tool("memory_remember", {"content": "Kestrel web cache is on", "scope": "project/kestrel/web"})
        self.assertEqual(self.s.get(r2["id"]).scope, "project/kestrel/web")  # children are covered
        self.assertEqual(C.show(self.s, "claude-code")["written"], {"project/kestrel": 1, "project/kestrel/web": 1})
        owner = mcp(self.s, None, ["project/kestrel"])        # the owner edits the client's row
        _, up = owner.call_tool("memory_update", {"id": r["id"], "content": "Kestrel staging is on box 5"})
        self.assertIsNone(self.s.get(up["id"]).meta.get("client"))
        self.assertEqual(C.show(self.s, "claude-code")["written"], {"project/kestrel/web": 1})

    def test_deny_reads_outside_grants_without_leaking(self):
        C.grant(self.s, "claude-code", "project/kestrel")
        srv = mcp(self.s, "claude-code", ["project/kestrel"])
        outs = [srv.call_tool("memory_recall", {"query": "payroll export"}),
                srv.call_tool("memory_recall", {"query": "standup"}),          # global is not granted either
                srv.call_tool("memory_context", {"query": "payroll"}),
                srv.call_tool("memory_get", {"ids": [self.priv]}),
                srv.call_tool("memory_stats", {}),
                srv.call_tool("memory_conflicts", {}),
                srv.call_tool("memory_dream", {}),
                srv.call_tool("memory_blocks", {"action": "list"})]
        self.assertNoLeak(outs)
        self.assertNotIn("09:30", json.dumps(outs, default=str))
        for name, args in [("memory_recall", {"query": "x", "scope": "project/orchard"}),
                           ("memory_history", {"id": self.priv}), ("memory_why", {"id": self.priv}),
                           ("memory_update", {"id": self.priv, "content": "y"}),
                           ("memory_forget", {"id": self.priv}), ("memory_feedback", {"id": self.priv, "helpful": True})]:
            with self.subTest(name=name):
                with self.assertRaises(PermissionError) as cm:
                    srv.call_tool(name, args)
                msg = str(cm.exception)
                self.assertNotIn("payroll", msg)
                if "scope" not in args:   # a by-id refusal never names the row's scope
                    self.assertNoLeak(msg)
        self.assertIsNotNone(self.s.get(self.priv))
        self.assertIsNone(self.s.get(self.priv).deleted_at)

    def test_read_grant_is_not_a_write_grant(self):
        C.grant(self.s, "claude-code", "project/kestrel")
        srv = mcp(self.s, "claude-code", ["project/kestrel"])
        for name, args in [("memory_remember", {"content": "Kestrel x"}),
                           ("memory_remember", {"content": "Orchard x", "scope": "project/orchard"}),
                           ("memory_update", {"id": self.pub, "content": "Kestrel deploys use port 9999"}),
                           ("memory_forget", {"id": self.pub}),
                           ("memory_forget", {"scope": "project/kestrel", "key": "k"}),
                           ("memory_feedback", {"id": self.pub, "helpful": False}),
                           ("memory_blocks", {"action": "set", "name": "notes", "content": "x"})]:
            with self.subTest(name=name, args=args):
                with self.assertRaises(PermissionError):
                    srv.call_tool(name, args)
        with self.assertRaises(PermissionError):
            srv.call_tool("memory_forget", {"query": "kestrel deploys port 7311", "confirm": True})
        self.assertIsNone(self.s.get(self.pub).deleted_at)
        self.assertEqual(self.s.get(self.pub).content, "Kestrel deploys use port 7311")

    def test_revoke_and_remove_apply_to_the_next_call(self):
        C.grant(self.s, "claude-code", "project/kestrel", write=True)
        srv = mcp(self.s, "claude-code", ["project/kestrel"])
        self.assertIn("7311", srv.call_tool("memory_recall", {"query": "kestrel port"})[0])
        other = MemoryStore(self.db, embedder=None, reranker=None)   # the owner's CLI, another connection
        try:
            self.assertEqual(C.revoke(other, "claude-code", "project/kestrel"), 1)
        finally:
            other.close()
        self.assertNotIn("7311", srv.call_tool("memory_recall", {"query": "kestrel port"})[0])
        with self.assertRaises(PermissionError):
            srv.call_tool("memory_remember", {"content": "Kestrel y"})
        C.grant(self.s, "claude-code", "project/kestrel")
        self.assertIn("7311", srv.call_tool("memory_recall", {"query": "kestrel port"})[0])
        C.remove(self.s, "claude-code")
        for name, args in [("memory_recall", {"query": "kestrel port"}), ("memory_stats", {})]:
            with self.assertRaises(PermissionError):
                srv.call_tool(name, args)

    def test_self_reported_names_never_select_grants(self):
        C.grant(self.s, "owner-bot", "project/orchard", write=True)
        C.grant(self.s, "claude-code", "project/kestrel")
        srv = mcp(self.s, "claude-code", ["project/kestrel"], name="owner-bot")
        out = srv.call_tool("memory_recall", {"query": "payroll export", "agent": "owner-bot"})
        self.assertNoLeak(out)
        with self.assertRaises(PermissionError):
            srv.call_tool("memory_remember", {"content": "x", "scope": "project/orchard", "agent": "owner-bot"})
        unnamed = mcp(self.s, None, ["project/kestrel"], name="claude-code")   # no launcher id: no grants apply
        self.assertIsNone(unnamed.client)

    def test_unknown_client_gets_nothing(self):
        srv = mcp(self.s, "never-added", ["project/kestrel"])
        with self.assertRaises(PermissionError):
            srv.call_tool("memory_recall", {"query": "kestrel"})
        C.grant(self.s, "emptied", "project/kestrel")
        C.revoke(self.s, "emptied")
        srv2 = mcp(self.s, "emptied", ["project/kestrel"])
        self.assertNotIn("7311", srv2.call_tool("memory_recall", {"query": "kestrel port"})[0])
        with self.assertRaises(ValueError):
            C.grant(self.s, "Bad Id!", "project/x")

    def test_without_client_behaviour_is_unchanged(self):
        srv = mcp(self.s, None, ["project/kestrel"])
        self.assertIn("payroll", srv.call_tool("memory_recall", {"query": "payroll export", "scope": "project/orchard"})[0])
        _, r = srv.call_tool("memory_remember", {"content": "Orchard fixture is x", "scope": "project/orchard"})
        self.assertNotIn("client", self.s.get(r["id"]).meta)


class HermesGrants(Base):
    def provider(self, profile="alpha", **cfg):
        home = Path(self.tmp.name) / profile
        home.mkdir(exist_ok=True)
        p = TeresisMemoryProvider(config={"db_path": str(self.db), "capture_turns": True, **cfg})
        p.initialize("s1", hermes_home=str(home), agent_identity=profile, platform="cli")
        self.addCleanup(p.shutdown)
        return p

    def test_hermes_profile_held_to_its_grants(self):
        self.s.remember("Alpha profile note: the falcon gate is FG-1", scope="hermes/alpha")
        C.grant(self.s, "hermes-alpha", "hermes/alpha", write=True)
        C.grant(self.s, "hermes-alpha", "project/kestrel")
        p = self.provider(client="hermes-alpha", extra_scopes="project/kestrel,project/orchard")
        self.assertIn("FG-1", p.prefetch("falcon gate"))
        self.assertIn("7311", p.prefetch("kestrel deploys port"))
        self.assertNoLeak(p.prefetch("orchard payroll export"),
                          p.handle_tool_call("memory_recall", {"query": "payroll export"}),
                          p.handle_tool_call("memory_recall", {"query": "payroll", "scope": "project/orchard"}),
                          p.handle_tool_call("memory_get", {"ids": [self.priv]}),
                          p.handle_tool_call("memory_stats", {}),
                          p.handle_tool_call("memory_history", {"id": self.priv}))
        self.assertIn("error", json.loads(p.handle_tool_call(
            "memory_remember", {"content": "Kestrel z", "scope": "project/kestrel"})))
        for t in ("memory_dream", "memory_conflicts"):       # default scopes shrink to the granted ones
            r = json.loads(p.handle_tool_call(t, {}))
            self.assertNotIn("error", r, t)
            self.assertNoLeak(r)
        ok = json.loads(p.handle_tool_call("memory_remember", {"content": "Alpha uses the north runner"}))
        self.assertNotIn("error", ok)
        p.sync_turn("We moved the alpha cache to box 9.", "Noted.")
        rows = self.s._q("SELECT scope, json_extract(meta,'$.client') c FROM memories WHERE kind='episode'")
        self.assertEqual([(r["scope"], r["c"]) for r in rows], [("hermes/alpha", "hermes-alpha")])

    def test_hermes_revoke_applies_next_turn_and_stops_writes(self):
        self.s.remember("Alpha profile note: the falcon gate is FG-1", scope="hermes/alpha")
        C.grant(self.s, "hermes-alpha", "hermes/alpha", write=True)
        p = self.provider(client="hermes-alpha")
        self.assertIn("FG-1", p.prefetch("falcon gate"))
        C.revoke(self.s, "hermes-alpha", "hermes/alpha")
        self.assertEqual(p.prefetch("falcon gate"), "")
        n = self.s._q("SELECT count(*) n FROM memories")[0]["n"]
        p.sync_turn("We moved the alpha cache to box 9.", "Noted.")
        p.on_memory_write("add", "memory", "Alpha prefers short replies")
        self.assertEqual(self.s._q("SELECT count(*) n FROM memories")[0]["n"], n)
        self.assertIn("error", json.loads(p.handle_tool_call("memory_remember", {"content": "x"})))

    def test_hermes_profile_privacy_still_applies_inside_grants(self):
        self.s.remember("Beta secret plan: lantern", scope="hermes/beta")
        C.grant(self.s, "hermes-alpha", "hermes", write=True)   # an over-broad owner grant
        p = self.provider(client="hermes-alpha")
        self.assertNotIn("lantern", p.prefetch("beta secret plan lantern"))
        self.assertIn("error", json.loads(p.handle_tool_call("memory_recall", {"query": "lantern", "scope": "hermes/beta"})))

    def test_hermes_without_client_unchanged(self):
        p = self.provider(extra_scopes="project/orchard")
        self.assertIn("payroll", p.prefetch("orchard payroll export"))
        self.assertNotIn("client", self.s._q("SELECT meta FROM memories WHERE id=?", [self.priv])[0]["meta"] or "")


class Cli(Base):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli_main(["--db", str(self.db), *args])
        return rc, out.getvalue(), err.getvalue()

    def test_owner_cli_inspect_grant_revoke_remove(self):
        self.assertEqual(self.run_cli("clients", "list")[1].strip(), "No clients registered.")
        rc, out, _ = self.run_cli("clients", "grant", "claude-code", "project/kestrel", "--write", "--note", "laptop")
        self.assertEqual(rc, 0)
        self.assertIn("write project/kestrel", out)
        self.run_cli("clients", "grant", "claude-code", "global")
        rc, out, _ = self.run_cli("--json", "clients", "show", "claude-code")
        self.assertEqual(json.loads(out)["grants"], [{"scope": "project/kestrel", "access": "write"},
                                                    {"scope": "global", "access": "read"}])
        self.assertIn("revoked 1 grant", self.run_cli("clients", "revoke", "claude-code", "global")[1])
        self.assertEqual(self.run_cli("clients", "revoke", "claude-code")[0], 1)   # needs a scope or --all
        self.assertIn("revoked 1 grant", self.run_cli("clients", "revoke", "claude-code", "--all")[1])
        self.assertIn("no grants", self.run_cli("clients", "show", "claude-code")[1])
        self.assertIn("removed claude-code", self.run_cli("clients", "remove", "claude-code")[1])
        rc, _, err = self.run_cli("clients", "show", "claude-code")
        self.assertEqual(rc, 1)
        self.assertIn("not registered", err)

    def test_serve_refuses_unregistered_client(self):
        self.s.close()
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        p = subprocess.run([sys.executable, "-m", "teresis", "--db", str(self.db), "serve", "--client", "ghost"],
                           input="", capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 1)
        self.assertIn("not registered", p.stderr)
        self.s = MemoryStore(self.db, embedder=None, reranker=None)


if __name__ == "__main__":
    unittest.main()
