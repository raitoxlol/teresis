"""Owner control of other agents' clients: grants, enforcement per entry point, revoke (synthetic data only)."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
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


class GrantCoverage(unittest.TestCase):
    def test_read_matches_original_coverage(self):
        deep = "/x" * 10000
        scopes = (None, False, 0, [], b"global", "", "  /// ", "global/child", "Global",
                  "project", "project/A", "project/a", "project/AB", " /project/A/web/ui/ ",
                  "project/A//web", "project//A", "project/B", "project/B/web", "project/C",
                  "project/A" + deep, "project/AB" + deep)
        for grants in (C.Grants("empty"), C.Grants("reader", read=("project/A",)),
                       C.Grants("mixed", read=("global", "project/A"), write=("project/B",))):
            for scope in scopes:
                with self.subTest(client=grants.client, scope=str(scope)[:40]):
                    expected = isinstance(scope, str) and any(
                        C._covers(g, scope.strip().strip("/") or "global")
                        for g in grants.write + grants.read)
                    self.assertEqual(grants.can_read(scope), expected)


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
        self.assertIn("7311", srv.call_tool("memory_get", {"ids": [self.pub]})[0])
        other = MemoryStore(self.db, embedder=None, reranker=None)   # the owner's CLI, another connection
        try:
            self.assertEqual(C.revoke(other, "claude-code", "project/kestrel"), 1)
        finally:
            other.close()
        self.assertNotIn("7311", srv.call_tool("memory_recall", {"query": "kestrel port"})[0])
        self.assertNotIn("7311", srv.call_tool("memory_get", {"ids": [self.pub]})[0])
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

    def test_hermes_checks_block_revisions_and_reloads_its_grant(self):
        scope = "hermes/alpha"
        C.grant(self.s, "writer", scope, write=True)
        profile = self.provider(client="writer")

        def blocks(action, **fields):
            return json.loads(profile.handle_tool_call("memory_blocks", {"action": action, "name": "notes", **fields}))

        first = blocks("set", content="Travel light.", expect_new=True, max_chars=100)["block"]
        self.assertEqual(first["scope"], scope)
        self.assertEqual(self.s.get(first["id"]).agent, "hermes/alpha")
        changed = blocks("append", content="Book a return.", expected_revision=first["revision"])["block"]
        self.assertEqual(changed["max_chars"], 100)
        self.assertIn("changed", blocks("delete", expected_revision=first["revision"])["error"])
        C.revoke(self.s, "writer", scope)
        self.assertIn("error", blocks("delete", expected_revision=changed["revision"]))
        self.assertEqual(self.s.get_block("notes", scope=scope)["id"], changed["id"])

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
        self.assertEqual([(r["scope"], r["c"]) for r in rows], [("hermes/alpha", "hermes-alpha")] * 2)  # user and assistant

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


class LauncherFixture(unittest.TestCase):
    """A disposable home and store with two registered clients, for setup/doctor tests."""

    def setUp(self):
        from teresis import doctor as D
        self.D = D
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.db = (Path(self.tmp.name) / "shared.db").resolve()
        with MemoryStore(self.db, embedder=None, reranker=None) as s:
            s.remember("Kestrel deploys use port 7311", scope="project/kestrel")
            s.remember(PRIVATE, scope="project/orchard")
            C.grant(s, "claude-code", "project/kestrel", write=True)
            C.grant(s, "cursor-bot", "project/kestrel")
        self.cmd, _, self.env = D.server_command(self.db)
        (self.home / ".cursor").mkdir()
        self.claude = self.home / ".claude.json"
        self.cursor = self.home / ".cursor" / "mcp.json"

    def tearDown(self):
        self.tmp.cleanup()

    def entry(self, args):
        e = {"command": self.cmd, "args": args}
        if self.env:
            e["env"] = dict(self.env)
        return e

    def write(self, path, args, **extra):
        path.write_text(json.dumps({"numStartups": 3, **extra, "mcpServers": {"teresis": self.entry(args)}}))

    def saved(self, path):
        return json.loads(path.read_text())["mcpServers"]["teresis"]

    def check(self, client):
        res = self.D.run_doctor(self.db, home=self.home)
        return next(c for c in res["checks"] if c["name"] == f"client:{client}")

    def serve_recall(self, entry, query, scope=None):
        """Start the saved launcher exactly as the agent would and recall over MCP stdio."""
        env = {**os.environ, **entry.get("env", {})}
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "owner"}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "memory_recall", "arguments": {"query": query, **({"scope": scope} if scope else {})}}}]
        p = subprocess.run([entry["command"], *entry["args"]], input="\n".join(json.dumps(m) for m in msgs) + "\n",
                           capture_output=True, text=True, env=env, timeout=60)
        replies = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        return json.dumps(replies[-1]) if replies else p.stderr


class SetupAndDoctorKeepRestrictions(LauncherFixture):
    """Normal use: an owner writes a named launcher, then runs `teresis setup` and `teresis doctor`."""

    def test_named_launchers_survive_repeat_setup_and_doctor(self):
        prefix = self.D.server_command(self.db)[1][:-5]   # "-m teresis" or nothing, as setup writes it
        self.write(self.claude, [*prefix, "serve", "--scope", "project/kestrel", "--client", "claude-code",
                                 "--db", str(self.db)])
        self.write(self.cursor, [*prefix, "serve", "--client=cursor-bot"])
        for _ in range(2):   # first run pins the Cursor launcher to the DB; the second changes nothing
            rows = {r["client"]: r for r in self.D.setup(self.home, db=self.db, only=["claude-code", "cursor"])}
        self.assertIn("already configured (client claude-code)", rows["claude-code"]["detail"])
        self.assertIn("client cursor-bot", rows["cursor"]["detail"])
        claude, cursor = self.saved(self.claude), self.saved(self.cursor)
        self.assertEqual(claude["args"][-6:], ["--scope", "project/kestrel", "--client", "claude-code",
                                               "--db", str(self.db)])           # the owner's own order is kept
        self.assertEqual(cursor["args"][-5:], ["serve", "--client", "cursor-bot", "--db", str(self.db)])
        self.assertNotIn("global", json.dumps([claude, cursor]))
        self.assertEqual(json.loads(self.claude.read_text())["numStartups"], 3)
        for name in ("claude-code", "cursor"):
            c = self.check(name)
            self.assertTrue(c["ok"], c)
            self.assertIn("as client", c["detail"])
        # the restriction still holds when the saved launcher runs
        self.assertIn("7311", self.serve_recall(claude, "kestrel deploys port"))
        out = self.serve_recall(cursor, "orchard payroll export")
        self.assertNotIn("payroll", out)
        self.assertIn("outside", self.serve_recall(cursor, "payroll", scope="project/orchard"))

    def test_doctor_flags_an_unregistered_client(self):
        self.write(self.claude, [*self.D.server_command(self.db)[1][:-5], "serve", "--client", "ghost",
                                 "--db", str(self.db)])
        c = self.check("claude-code")
        self.assertFalse(c["ok"])
        self.assertIn("not registered", c["detail"])
        row = self.D.setup(self.home, db=self.db, only=["claude-code"])[0]
        self.assertIn("client ghost", row["detail"])          # kept, never widened to an unnamed launch
        self.assertIn("ghost", self.saved(self.claude)["args"])

    def test_ambiguous_or_malformed_client_is_refused_unchanged(self):
        base = [*self.D.server_command(self.db)[1][:-5], "serve"]
        cases = {
            "abbreviated": [*base, "--cli", "claude-code"],
            "repeated": [*base, "--client", "claude-code", "--client", "cursor-bot"],
            "no value": [*base, "--client"],
            "invalid id": [*base, "--client", "Claude Code!"],
            "not canonical": [*base, "--client", "Claude-Code"],
            "unknown option beside it": [*base, "--client", "claude-code", "--all-profiles"],
            "abbreviated scope beside it": [*base, "--client", "claude-code", "--sco", "project/kestrel"],
            "other database": [*base, "--client", "claude-code", "--db", str(Path(self.tmp.name) / "other.db")],
            "before serve": [*base[:-1], "--db", str(self.db), "serve", "--client", "claude-code"],
        }
        for name, args in cases.items():
            with self.subTest(name):
                self.write(self.claude, args)
                before = self.claude.read_bytes()
                row = self.D.setup(self.home, db=self.db, only=["claude-code"])[0]
                self.assertEqual(row["status"], "failed", row)
                self.assertIn("nothing was changed", row["detail"])
                self.assertEqual(self.claude.read_bytes(), before)
                self.assertFalse(self.check("claude-code")["ok"])
        self.claude.write_text(json.dumps({"mcpServers": {"teresis": {"command": self.cmd,
                                                                      "args": "serve --client claude-code"}}}))
        before = self.claude.read_bytes()
        self.assertEqual(self.D.setup(self.home, db=self.db, only=["claude-code"])[0]["status"], "failed")
        self.assertEqual(self.claude.read_bytes(), before)

    def test_unnamed_launcher_keeps_its_default_scope_when_pinned(self):
        prefix = self.D.server_command(self.db)[1][:-5]
        self.write(self.claude, [*prefix, "serve", "--scope", "project/kestrel"])
        row = self.D.setup(self.home, db=self.db, only=["claude-code"])[0]
        self.assertEqual(row["status"], "configured")
        self.assertEqual(self.saved(self.claude)["args"][-4:], ["--scope", "project/kestrel", "--db", str(self.db)])
        self.assertIn("7311", self.serve_recall(self.saved(self.claude), "kestrel deploys port"))
        self.assertIn("payroll", self.serve_recall(self.saved(self.claude), "payroll", scope="project/orchard"))
        self.assertTrue(self.check("claude-code")["ok"])

    @unittest.skipIf(__import__("teresis.doctor", fromlist=["tomllib"]).tomllib is None, "needs a TOML parser")
    def test_codex_named_launcher_is_kept(self):
        (self.home / ".codex").mkdir()
        cfg = self.home / ".codex" / "config.toml"
        args = [*self.D.server_command(self.db)[1][:-5], "serve", "--client", "claude-code", "--db", str(self.db)]
        env = "".join(f"\nenv = {{ {k} = {json.dumps(v)} }}" for k, v in self.env.items())
        cfg.write_text(f'model = "gpt-5"\n\n[mcp_servers.teresis]\ncommand = {json.dumps(self.cmd)}\n'
                       f"args = {json.dumps(args)}{env}\n")
        rows = self.D.setup(self.home, db=self.db, only=["codex"])
        self.assertIn("client claude-code", rows[0]["detail"])
        self.assertIn('"--client", "claude-code"', cfg.read_text())
        self.assertTrue(self.check("codex")["ok"])

    def test_hermes_doctor_reports_the_held_client(self):
        hermes = self.home / ".hermes"
        (hermes / "plugins" / "teresis").mkdir(parents=True)
        from teresis import __version__
        (hermes / "plugins" / "teresis" / "plugin.yaml").write_text(f"name: teresis\nversion: {__version__}\n")
        def cfg(client):
            (hermes / "config.yaml").write_text(f"memory:\n  provider: teresis\nplugins:\n  teresis:\n"
                                                f"    db_path: {self.db}\n    client: {client}\n")
        cfg("claude-code")
        c = self.check("hermes")
        self.assertTrue(c["ok"], c)
        self.assertIn("held to client claude-code", c["detail"])
        cfg("ghost")
        self.assertIn("not registered", self.check("hermes")["detail"])
        cfg("'Bad Id!'")
        self.assertFalse(self.check("hermes")["ok"])


class ClaudeProjectLaunchers(LauncherFixture):
    """Claude Code keeps `claude mcp add` (local scope) launchers per project in ~/.claude.json."""

    def local(self, args, **extra):
        e = {"type": "stdio", **self.entry(args), **extra}
        e.setdefault("env", {})
        return e

    def config(self, top=None, **projects):
        data = {"numStartups": 3, "projects": {p: {"allowedTools": [], "mcpServers": ({"teresis": e} if e else {})}
                                               for p, e in projects.items()}}
        if top is not None:
            data["mcpServers"] = {"teresis": top}
        self.claude.write_text(json.dumps(data, indent=2))
        return self.claude.read_bytes()

    def named(self, client="claude-code", db=True):
        prefix = self.D.server_command(self.db)[1][:-5]
        return [*prefix, "serve", "--client", client, *(["--db", str(self.db)] if db else [])]

    def setup_claude(self):
        return self.D.setup(self.home, db=self.db, only=["claude-code"])[0]

    def test_project_local_named_launcher_is_kept_and_no_unnamed_one_is_added(self):
        before = self.config(**{"/work/alpha": self.local(self.named()), "/work/beta": None})
        for _ in range(2):
            row = self.setup_claude()
            self.assertEqual(row["status"], "failed", row)
            self.assertIn("unnamed user-scope launcher", row["detail"])
            self.assertIn("claude mcp add --scope user", row["detail"])
            self.assertEqual(self.claude.read_bytes(), before)
        c = self.check("claude-code")
        self.assertTrue(c["ok"], c)
        self.assertIn("/work/alpha", c["detail"])
        local = json.loads(before)["projects"]["/work/alpha"]["mcpServers"]["teresis"]
        self.assertIn("7311", self.serve_recall(local, "kestrel deploys port"))
        self.assertNotIn("payroll", self.serve_recall(local, "orchard payroll export"))

    def test_named_user_scope_and_matching_project_launchers_are_kept(self):
        self.config(top=self.local(self.named(db=False)), **{"/work/alpha": self.local(self.named()),
                                                            "/work/beta": None})
        row = self.setup_claude()
        self.assertIn("kept client claude-code", row["detail"])
        data = json.loads(self.claude.read_text())
        self.assertIn("claude-code", data["mcpServers"]["teresis"]["args"])
        self.assertEqual(data["projects"]["/work/alpha"]["mcpServers"]["teresis"]["args"], self.named())
        self.assertEqual(self.setup_claude()["status"], "already")
        self.assertTrue(self.check("claude-code")["ok"])

    def test_scope_conflicts_are_refused_unchanged(self):
        unnamed = self.D._mcp_entry(self.db)
        cases = {
            "unnamed user scope beside a named project": dict(top=unnamed, **{"/work/alpha": self.local(self.named())}),
            "unnamed project beside a named user scope": dict(top=self.local(self.named()),
                                                              **{"/work/alpha": self.local(unnamed["args"])}),
            "different clients": dict(top=self.local(self.named()),
                                      **{"/work/alpha": self.local(self.named("cursor-bot"))}),
            "two projects, two clients": {"/work/alpha": self.local(self.named()),
                                          "/work/beta": self.local(self.named("cursor-bot"))},
            "unclear project launcher": {"/work/alpha": self.local([*self.named(), "--all-profiles"])},
        }
        for name, kw in cases.items():
            with self.subTest(name):
                before = self.config(**kw)
                row = self.setup_claude()
                self.assertEqual(row["status"], "failed", row)
                self.assertIn("nothing was changed", row["detail"])
                self.assertEqual(self.claude.read_bytes(), before)
                self.assertFalse(self.check("claude-code")["ok"])

    def test_project_launcher_on_another_database_is_reported(self):
        self.config(**{"/work/alpha": self.local(self.named(db=False))})   # default DB, not this one
        with unittest.mock.patch.dict(os.environ, {"TERESIS_DB": str(Path(self.tmp.name) / "elsewhere.db")}):
            c = self.check("claude-code")
        self.assertFalse(c["ok"])
        self.assertIn(f"--db {self.db}", c["detail"])

    def test_project_database_override_blocks_setup_and_false_healthy_result(self):
        other = self.home / "private notes.db"
        shared = self.D._mcp_entry(self.db)
        for local in (self.local(self.D._mcp_entry(other)["args"]),
                      self.local(["serve"], env={"TERESIS_DB": str(other)})):
            for top in (None, shared):
                with self.subTest(local=local, existing=bool(top)):
                    before = self.config(top=top, **{"/work/atlas": local})
                    for preview in (True, False):
                        row = self.D.setup(self.home, db=self.db, only=["claude-code"], dry_run=preview)[0]
                        self.assertEqual(row["status"], "failed", row)
                        self.assertIn("/work/atlas", row["detail"])
                        self.assertIn(str(other), row["detail"])
                    check = self.check("claude-code")
                    self.assertFalse(check["ok"], check)
                    self.assertIn("/work/atlas", check["detail"])
                    self.assertIn(f"--db {self.db}", check["detail"])
                    self.assertEqual(self.claude.read_bytes(), before)
                    self.assertFalse(other.exists())

        # An explicit DB wins over a stale environment value when the owner fixes the entry.
        self.config(**{"/work/atlas": self.local(shared["args"], env={"TERESIS_DB": str(other)})})
        self.assertEqual(self.setup_claude()["status"], "configured")
        self.assertEqual(self.setup_claude()["status"], "already")
        self.assertTrue(self.check("claude-code")["ok"])

    def test_unverifiable_local_database_does_not_approve_user_settings(self):
        for entry in ({"args": 42}, self.local(["serve"], env={"TERESIS_DB": "relative.db"}),
                      self.local(["serve"], env={"TERESIS_DB": 42})):
            with self.subTest(entry=entry):
                before = self.config(top=self.D._mcp_entry(self.db), **{"/work/atlas": entry})
                self.assertEqual(self.setup_claude()["status"], "failed")
                self.assertFalse(self.check("claude-code")["ok"])
                self.assertEqual(self.claude.read_bytes(), before)

    def test_unnamed_projects_keep_the_legacy_setup(self):
        unnamed = self.D._mcp_entry(self.db)
        self.config(**{"/work/alpha": self.local(unnamed["args"]), "/work/beta": None})
        row = self.setup_claude()
        self.assertEqual(row["status"], "configured", row)
        self.assertEqual(json.loads(self.claude.read_text())["mcpServers"]["teresis"], unnamed)
        self.assertTrue(self.check("claude-code")["ok"])
