"""Cross-agent: concurrent writers, live visibility, scope isolation, tool annotations."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import unittest

from teresis.mcp import Server

from .helpers import ScenarioCase, clean_env

WRITER = textwrap.dedent("""
    import sys
    from teresis.store import MemoryStore
    db, tag = sys.argv[1], sys.argv[2]
    s = MemoryStore(db, embedder=None, reranker=None)
    try:
        for i in range(30):
            s.remember(f"Writer {tag} recorded observation number {i} about crate {tag}{i}x", scope="project/shared")
    finally:
        s.close()
    print("done")
""")


class CrossAgentScenarios(ScenarioCase):

    def test_two_processes_writing_concurrently_keep_all_sixty_memories(self):
        """Given two separate OS processes each writing 30 distinct memories to the same DB at the same time,
        when both finish,
        then both exit cleanly and all 60 memories are present."""
        self.open_store().close()  # create the schema once so both writers start from the same file
        procs = [subprocess.Popen([sys.executable, "-c", WRITER, self.db, tag], env=clean_env(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for tag in ("alpha", "omega")]
        results = [p.communicate(timeout=45) for p in procs]
        for p, (out, err) in zip(procs, results):
            self.assertEqual(p.returncode, 0, err)
            self.assertIn("done", out)
        contents = self.active_contents()
        self.assertEqual(len([c for c in contents if c.startswith("Writer ")]), 60)
        for tag in ("alpha", "omega"):
            for i in range(30):
                self.assertIn(f"Writer {tag} recorded observation number {i} about crate {tag}{i}x", contents)

    def test_write_in_one_server_is_visible_to_a_second_server_without_restart(self):
        """Given two MCP servers (two agents) open on the same DB, the second having already recalled once,
        when the first saves a new memory,
        then the second's next recall finds it without being restarted."""
        a = self.server(client="claude-code")
        b = self.server(client="codex")
        _, before = self.recall(b, "which port does the metrics exporter use")
        self.assertFalse([m for m in before if "9464" in m["content"]])
        mid = self.remember(a, "The metrics exporter listens on port 9464")
        _, after = self.recall(b, "which port does the metrics exporter use")
        self.assertIn(mid, [m["id"] for m in after])

    def test_second_agent_sees_which_agent_wrote_a_shared_memory(self):
        """Given codex saved a project fact through its own MCP server,
        when claude-code recalls it through a different server on the same DB,
        then the hit is attributed to codex in recall text and data."""
        a = self.server(client="codex", scope="project/atlas")
        b = self.server(client="claude-code", scope="project/atlas")
        mid = self.remember(a, "Atlas uses pnpm workspaces for the monorepo")
        text, mems = self.recall(b, "what does Atlas use for the monorepo")
        hit = next(m for m in mems if m["id"] == mid)
        self.assertEqual(hit.get("agent"), "codex")
        line = next(ln for ln in text.splitlines() if "pnpm" in ln)
        self.assertIn("codex", line)

    def test_memory_in_one_project_scope_is_invisible_from_a_sibling_project(self):
        """Given a memory saved in scope project/a,
        when an agent recalls scoped to project/b (and to project/a),
        then project/b sees nothing and project/a finds it."""
        srv = self.server()
        mid = self.remember(srv, "Project A deploys with Kamal to a single VPS", scope="project/a")
        _, in_b = self.recall(srv, "how does the project deploy Kamal VPS", scope="project/b")
        self.assertNotIn(mid, [m["id"] for m in in_b])
        self.assertFalse([m for m in in_b if "Kamal" in m["content"]])
        _, in_a = self.recall(srv, "how does the project deploy Kamal VPS", scope="project/a")
        self.assertIn(mid, [m["id"] for m in in_a])
        ctx, _ = self.call(srv, "memory_context", {"scope": "project/b", "query": "deploy Kamal"})
        self.assertNotIn("Kamal", ctx)

    def test_tool_list_declares_read_only_and_destructive_annotations(self):
        """Given an MCP client listing tools,
        when it reads the annotations,
        then recall/context/history/why/stats/conflicts are readOnlyHint=true and memory_forget is destructiveHint=true."""
        srv = Server(self.open_store())
        self.initialize(srv, "inspector")
        resp = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = {t["name"]: t for t in resp["result"]["tools"]}
        for name in ("memory_recall", "memory_context", "memory_history", "memory_why",
                     "memory_stats", "memory_conflicts"):
            self.assertIn(name, tools)
            self.assertIs(tools[name].get("annotations", {}).get("readOnlyHint"), True, name)
        self.assertIs(tools["memory_forget"].get("annotations", {}).get("destructiveHint"), True)
        self.assertIs(tools["memory_remember"].get("annotations", {}).get("readOnlyHint"), False)

    def test_remember_and_forget_schemas_advertise_the_new_arguments(self):
        """Given an MCP client listing tools,
        when it inspects input schemas,
        then memory_remember accepts `agent`, memory_update/memory_forget accept `expected_revision`,
        and memory_forget accepts `query` and `confirm`."""
        srv = Server(self.open_store())
        resp = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}})
        props = {t["name"]: t["inputSchema"].get("properties", {}) for t in resp["result"]["tools"]}
        self.assertIn("agent", props["memory_remember"])
        self.assertIn("expected_revision", props["memory_update"])
        self.assertIn("expected_revision", props["memory_forget"])
        self.assertIn("query", props["memory_forget"])
        self.assertIn("confirm", props["memory_forget"])


if __name__ == "__main__":
    unittest.main()
