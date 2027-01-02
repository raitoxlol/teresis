"""A fresh agent can resume an exact project without a transcript or checkpoint."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from teresis import MemoryStore, brief, citation_input, clients
from teresis.mcp import Server
from teresis.project_cli import resume_text

SCOPE = "project/atlas"


class ResumeBriefTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "atlas.db"
        self.now = 1700000000
        self.store = MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        clients.grant(self.store, "writer", SCOPE, write=True)
        clients.grant(self.store, "reader", SCOPE)
        self.project = self.store.project(SCOPE, client="reader")

    def add(self, content, **kwargs):
        self.now += 1
        return self.store.remember(content, scope=SCOPE, **kwargs).id

    def cli(self, *args, stdin=""):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.path.parent),
               "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        proc = subprocess.run([sys.executable, "-m", "teresis", "--db", str(self.path), *args],
                              env=env, text=True, capture_output=True, input=stdin, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def stdio(self, client, *calls):
        requests = [{"method": "initialize", "params": {"protocolVersion": "2025-06-18",
                     "clientInfo": {"name": "untrusted", "version": "1"}, "capabilities": {}}},
                    {"method": "tools/list"}]
        requests.extend({"method": "tools/call", "params": {"name": name, "arguments": args}}
                        for name, args in calls)
        stdin = "".join(json.dumps(dict(request, id=i, jsonrpc="2.0")) + "\n"
                        for i, request in enumerate(requests, 1))
        reply = self.cli("serve", "--client", client, "-s", SCOPE, stdin=stdin)
        results = [json.loads(line)["result"] for line in reply.splitlines()]
        schema = next(tool for tool in results[1]["tools"] if tool["name"] == "memory_resume")
        self.assertTrue(schema["annotations"]["readOnlyHint"])
        self.assertEqual(schema["inputSchema"]["properties"]["brief"]["type"], "boolean")
        for result in results[2:]:
            self.assertFalse(result["isError"], result)
        return results[2:]

    def test_two_stdio_processes_and_cli_share_a_checkable_brief(self):
        self.store.close()

        def save(key, kind, content):
            return "memory_remember", dict(key=key, kind=kind, content=content)

        writes = self.stdio("writer",
                            save("departure", "decision", "Meet Friday at North Pier."),
                            save("tickets", "todo", "Reserve the ferry tickets."),
                            save("departure", "decision", "Meet Saturday at North Pier."),
                            save("tickets", "done", "Two tickets reserved."),
                            save("map", "todo", "Check the offline map on the ferry."))
        old, closed, current, done, todo = [reply["structuredContent"]["id"] for reply in writes]
        report, source = self.stdio("reader", ("memory_resume", {"brief": True}),
                                    ("memory_get", {"ids": [current, old]}))
        data = report["structuredContent"]
        text = report["content"][0]["text"]
        self.assertEqual([r["id"] for r in data["highlights"]], [todo, current, done])
        self.assertEqual(data["highlights"][1]["outdated"]["id"], old)
        self.assertNotIn(closed, json.dumps(report))
        self.assertNotIn("Reserve the ferry", json.dumps(report))
        self.assertIn("memory_get", text)
        self.assertEqual([r["id"] for r in source["structuredContent"]["memories"]], [current, old])
        command = ("resume", "--brief", "--client", "reader", "-s", SCOPE)
        rendered = self.cli(*command)
        self.assertIn(resume_text(data), rendered)
        self.assertIn("Current · departure · Meet Saturday", rendered)
        self.assertIn("Outdated · departure · Meet Friday", rendered)
        self.assertIn("Open · map", rendered)
        self.assertIn("Reported done · tickets", rendered)
        self.assertIn("teresis --client reader get ID", rendered)
        self.assertIn("SUPERSEDED", self.cli("--client", "reader", "get", old))
        for document in (self.cli(*command, "--markdown"), self.cli(*command, "--json")):
            self.assertEqual([item["id"] for item in citation_input.parse(document)], [todo, current, done])
            checked = self.cli("citations", "-s", SCOPE, "--client", "reader", "--json", stdin=document)
            self.assertEqual(json.loads(checked)["counts"]["current"], 3)
        self.cli("--client", "writer", "forget", current)
        reopened, = self.stdio("reader", ("memory_resume", {"brief": True}))
        for private in (old, current, "Friday", "Saturday"):
            self.assertNotIn(private, json.dumps(reopened))

    def test_empty_sparse_read_only_and_strict_inputs(self):
        server = Server(self.store, SCOPE, client="reader")
        self.assertIn("No visible", server.call_tool("memory_resume", {"brief": True})[0])
        mid = self.add("Maybe check the archive tomorrow?")
        before = self.store._conn.total_changes
        text, data = server.call_tool("memory_resume", {"brief": True})
        self.assertIn("No explicit to-do shown", text)
        self.assertIn("No comparable earlier", text)
        self.assertIsNone(data["next"])
        self.assertEqual(data["highlights"][0]["section"], "context")
        self.assertEqual(self.store.get(mid).access_count, 0)
        self.assertEqual(self.store._conn.total_changes, before)
        for args in ({"brief": 1}, {"brief": "false"}, {"brief": True, "since": "mark"},
                     {"brief": True, "limit": 9}, {"brief": True, "client": "writer"}):
            with self.assertRaises(ValueError):
                server.call_tool("memory_resume", args)

    def test_scope_guard_revocation_and_foreign_predecessor(self):
        for scope in ("global", "project", SCOPE + "/child", "project/other", "hermes/private"):
            foreign = self.store.remember("Private choice", scope=scope, key="color", kind="decision").id
            if scope == "project/other":
                other = foreign
        current = self.add("Blue", key="color", kind="decision")
        self.store.supersede(other, current)
        server = Server(self.store, SCOPE, client="reader")
        reply = server.call_tool("memory_resume", {"brief": True})
        self.assertNotIn("Private", json.dumps(reply))
        self.assertNotIn(other, json.dumps(reply))
        self.assertNotIn("outdated", reply[1]["highlights"][0])
        for scope in ("project/other", "hermes/private"):
            with self.assertRaises(PermissionError):
                server.call_tool("memory_resume", {"brief": True, "scope": scope})
        clients.revoke(self.store, "reader")
        with self.assertRaises(PermissionError):
            server.call_tool("memory_resume", {"brief": True})

    def test_forget_and_hidden_history_never_fall_back_to_older_text(self):
        for i, fields in enumerate(({"meta": {"review_only": True}}, {"kind": "candidate"},
                                    {"source": "hermes:pre-compress"}, {"meta": {"capture_id": "x"}},
                                    {"source": "hermes:auto-extract"}, {"kind": "episode"})):
            key = str(i)
            self.add(f"Hidden ancestor {i}", key=key)
            self.add(f"Hidden parent {i}", key=key, **fields)
            self.add(f"Public {i}", key=key, kind="decision")
        previous = self.add("Hidden former date", key="date")
        self.add("New date", key="date")
        self.store.forget(previous)
        gone = self.add("Hidden instruction", key="task", kind="todo")
        self.store.forget(gone, hard=True)
        hidden = self.add("Hidden current choice", kind="todo", meta={"review_only": True})
        report = self.project.resume(brief=True, limit=8)
        self.assertEqual(len(report["highlights"]), 7)
        for value in ("Hidden", previous, gone, hidden, "outdated"):
            self.assertNotIn(value, json.dumps(report) + brief.resume_markdown(report))

    def test_expiry_corrections_and_withdrawn_support_apply_to_both_versions(self):
        writer = Server(self.store, SCOPE, client="writer")
        source = self.add("Valid permit")
        for key in ("venue", "route"):
            mid = self.add("Restricted " + key, kind="decision", key=key)
            writer.call_tool("memory_decision", dict(operation="record", id=mid, basis=[[{"source_id": source}]]))
        self.add("Public venue", kind="decision", key="venue")
        self.store.forget(source)
        self.add("Restricted hours", ttl_days=1, key="hours")
        self.add("Summer hours", ttl_days=4, key="hours")
        fix = self.add("Public correction")
        self.add("Restricted prior", key="pier", meta={"corrected_by": fix})
        self.add("East pier", key="pier")
        self.now += 86400
        report = self.project.resume(brief=True)
        self.assertEqual(report["next"], {"action": "inspect", "kind": "decision", "id": mid})
        self.assertNotIn("Restricted", json.dumps(report))
        self.assertNotIn("outdated", json.dumps(report))

    def test_offers_never_duplicate_or_reopen_as_ordinary_work(self):
        clients.grant(self.store, "peer", SCOPE, write=True)
        owner = Server(self.store, SCOPE, client="writer")
        peer = Server(self.store, SCOPE, client="peer")
        task = self.add("Draft the route", kind="todo", pinned=True)
        owner.call_tool("memory_handoff", dict(operation="offer_review", id=task))
        report = self.project.resume(brief=True)
        self.assertEqual(report["handoffs"]["items"][0]["action"], "read")
        self.assertEqual(report["highlights"], [])
        peer.call_tool("memory_handoff", dict(operation="accept", id=task))
        saved = peer.call_tool("memory_handoff", dict(operation="submit", id=task, content="Take the ferry."))[1]
        owner.call_tool("memory_handoff", dict(operation="approve", id=task, artifact_id=saved["artifact_id"],
                                               sha256=saved["sha256"]))
        for client in ("reader", None):
            self.assertNotIn(task, json.dumps(self.store.project(SCOPE, client=client).resume(brief=True)))

    def test_corrected_offers_and_hidden_blockers_cannot_drive_the_next_action(self):
        owner = Server(self.store, SCOPE, client="writer")
        permit = self.add("Permission")
        blocked = self.add("Obsolete booking", kind="decision")
        owner.call_tool("memory_decision", dict(operation="record", id=blocked, basis=[[{"source_id": permit}]]))
        task = self.add("Obsolete request", kind="todo")
        owner.call_tool("memory_handoff", dict(operation="offer_review", id=task))
        self.store.forget(permit)
        self.store.update(blocked, meta={"review_only": True})
        self.store.update(task, meta={"corrected_by": self.add("Fresh request")})
        report = self.project.resume(brief=True)
        self.assertIsNone(report["next"])
        for private in ("Obsolete", blocked, task):
            self.assertNotIn(private, json.dumps(report))

    def test_ambiguous_parents_and_invisible_current_do_not_show_old_values(self):
        left = self.add("Old east road", key="route")
        right = self.add("Old north road", key="north")
        final = self.add("South road", key="route")
        self.store.supersede(right, final)
        prior = self.add("Old crossing", key="crossing")
        hidden = self.add("Hidden crossing", key="crossing", meta={"review_only": True})
        report = self.project.resume(brief=True)
        self.assertEqual([row["id"] for row in report["highlights"]], [final])
        for private in (left, right, prior, hidden, "Old", "outdated"):
            self.assertNotIn(private, json.dumps(report))

    def test_selection_survives_noise_and_previews_are_bounded(self):
        todo = self.add("Verify the ramp", kind="todo")
        self.add("Exit A", key="exit")
        current = self.add("Exit B", key="exit")
        for index in range(75):
            self.add(f"Note {index} " + "x" * 500, key=f"note-{index}", pinned=True)
        report = self.project.resume(brief=True, limit=3)
        self.assertEqual([r["id"] for r in report["highlights"][:2]], [todo, current])
        self.assertTrue(report["more"])
        self.assertEqual(len(report["highlights"]), 3)
        self.assertLessEqual(len(report["highlights"][-1]["content"]), 240)
        self.assertNotIn("outdated", json.dumps(self.project.resume()))

    def test_overflow_revisions_cannot_take_a_background_slot(self):
        changes = []
        for i in range(10):
            old = self.add(f"Bus {i} leaves at noon", key=str(i))
            current = self.add(f"Bus {i} leaves at two", key=str(i))
            changes.append((current, old))
        report = self.project.resume(brief=True, limit=3)
        self.assertEqual([(r["id"], r["outdated"]["id"]) for r in report["highlights"]], changes[:-4:-1])
        self.assertTrue(report["more"])
