"""Local workflow contract, including interrupted writes and source withdrawal."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from teresis import MemoryStore, clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server


SCOPE = "project/venue"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.db"
        self.store = MemoryStore(self.path, embedder=None, reranker=None)
        self.addCleanup(self.store.close)
        for name in ("owner", "worker", "verifier", "reader"):
            clients.grant(self.store, name, SCOPE, write=name != "reader")
        self.task = self.memory("Write the short venue report", kind="decision")

    def memory(self, text, **kw):
        return self.store.remember(text, scope=SCOPE, **kw).id

    def call(self, name, operation, client="owner", **kw):
        server = Server(self.store, SCOPE, client=client)
        return server.call_tool("memory_" + name, dict(operation=operation, **kw))[1]

    def record(self, *groups, subject=None):
        return self.call("decision", "record", id=subject or self.task, basis=list(groups))

    def events(self, **kw):
        return self.call("decision", "recheck", client="reader", **kw)["rechecks"]

    def offer(self, text="test report"):
        return self.call("handoff", "offer", id=self.task, expected_sha256=hashlib.sha256(text.encode()).hexdigest())

    def test_wrong_then_right_and_delayed_replay(self):
        self.offer()
        self.call("handoff", "accept", client="worker", id=self.task)
        with self.assertRaises(ValueError):
            self.call("handoff", "accept", client="owner", id=self.task)
        def submit(text):
            return self.call("handoff", "submit", client="worker", id=self.task, content=text)
        def verify(aid):
            return self.call("handoff", "verify", client="verifier", id=self.task, artifact_id=aid)
        wrong = submit("wrong")
        with self.assertRaises(ValueError):
            submit("test report")
        with self.assertRaises(PermissionError):
            self.call("handoff", "verify", client="worker", id=self.task, artifact_id=wrong["artifact_id"])
        self.assertEqual(verify(wrong["artifact_id"])["status"], "failed")
        right = submit("test report")
        self.assertEqual(verify(right["artifact_id"])["status"], "task_verified")
        before = self.store._conn.total_changes
        self.assertEqual(submit("wrong")["artifact_id"], wrong["artifact_id"])
        self.assertEqual(verify(wrong["artifact_id"])["status"], "failed")
        self.call("handoff", "accept", client="worker", id=self.task)
        self.offer()
        self.assertEqual(self.store._conn.total_changes, before)
        self.assertEqual(self.call("handoff", "resume")["artifact_id"], right["artifact_id"])

    def test_competing_process_connections_accept_only_one_worker(self):
        self.offer()
        gate = Barrier(2)
        def claim(name):
            with MemoryStore(self.path, embedder=None) as store:
                server = Server(store, SCOPE, client=name)
                gate.wait(timeout=5)
                try:
                    return server.call_tool("memory_handoff", {"operation": "accept", "id": self.task})[1]["accepted_by"]
                except ValueError:
                    return None
        with ThreadPoolExecutor(2) as pool:
            workers = list(pool.map(claim, ("worker", "verifier")))
        self.assertEqual(workers.count(None), 1)
        self.assertIn(self.call("handoff", "resume")["accepted_by"], workers)

    def test_process_exit_before_commit_and_after_lost_reply(self):
        self.offer()
        self.call("handoff", "accept", client="worker", id=self.task)
        script = """
import os, sys
from teresis import MemoryStore
from teresis.mcp import Server
store = MemoryStore(sys.argv[1], embedder=None)
call = Server(store, sys.argv[2], client='worker').call_tool
args = dict(operation='submit', id=sys.argv[3], content='test report')
if sys.argv[4] == 'uncommitted':
    with store.transaction():
        call('memory_handoff', args)
        os._exit(21)
call('memory_handoff', args)
os._exit(22)
"""
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        for phase, code, state in (("uncommitted", 21, "planned"), ("committed", 22, "artifact_verified")):
            p = subprocess.run([sys.executable, "-c", script, self.path, SCOPE, self.task, phase],
                               env=env, cwd=self.path.parent, timeout=15)
            self.assertEqual(p.returncode, code)
            self.assertEqual(self.call("handoff", "resume")["status"], state)
        before = self.store._conn.total_changes
        self.call("handoff", "submit", client="worker", id=self.task, content="test report")
        self.assertEqual(self.store._conn.total_changes, before)

    def test_scope_and_read_grants_cover_every_operation(self):
        private = self.store.remember("elsewhere", scope="hermes/foreign").id
        with self.assertRaises(ValueError):
            self.record([{"source_id": private}])
        self.offer()
        for op, args in (("offer", {"expected_sha256": "a" * 64}), ("accept", {}),
                         ("submit", {"content": "x"}), ("verify", {"artifact_id": "fake"})):
            with self.subTest(op=op), self.assertRaises(PermissionError):
                self.call("handoff", op, client="reader", id=self.task, **args)
        with self.assertRaises(PermissionError):
            self.call("decision", "record", client="reader", id=self.task, basis=[])
        for client in (None, "not-registered"):
            with self.assertRaises(PermissionError):
                self.call("decision", "recheck", client=client)
        with self.assertRaises(PermissionError):
            self.call("decision", "recheck", scope="hermes/foreign")
        with self.assertRaises(ValueError):
            self.call("handoff", "offer", id=private, expected_sha256="a"*64)
        with self.assertRaises(ValueError):
            self.call("handoff", "resume", client="reader", agent="owner")

    def test_hard_forget_scrubs_source_and_task_owned_artifact(self):
        artifact = "UNIQUE_OUTPUT_PEACOCK_549"
        self.offer(artifact)
        source = "UNIQUE_SUPPORT_ZIRCON_381"
        fact = self.memory(source)
        self.record([{"source_id": fact, "rule": "same_text"}])
        self.call("handoff", "accept", client="worker", id=self.task)
        self.call("handoff", "submit", client="worker", id=self.task, content=artifact)
        self.store.forget(fact, hard=True)
        self.assertEqual(self.events(changed_id=fact)[0]["previous_id"], fact)
        with self.assertRaisesRegex(ValueError, "recheck"):
            self.call("handoff", "submit", client="worker", id=self.task, content=artifact)
        self.store.forget(self.task, hard=True)
        for table in ("handoffs", "handoff_artifacts", "decision_terms", "decision_impacts"):
            self.assertEqual(self.store._q("SELECT count(*) FROM " + table)[0][0], 0)
        for f in self.path.parent.glob("memory.db*"):
            self.assertNotIn(artifact.encode(), f.read_bytes())
            self.assertNotIn(source.encode(), f.read_bytes())

    def test_readonly_hermes_context_and_revoked_client(self):
        self.offer()
        p = TeresisMemoryProvider(config={"db_path": str(self.path), "client": "worker", "scope": SCOPE})
        p.initialize("session", hermes_home=str(self.path.parent), agent_context="subagent")
        self.addCleanup(p.shutdown)
        def call(op):
            return json.loads(p.handle_tool_call("memory_handoff", {"operation": op, "id": self.task}))
        self.assertEqual(call("resume")["status"], "planned")
        self.assertIn("error", call("accept"))
        clients.revoke(self.store, "worker")
        self.assertIn("error", call("resume"))

    def test_recovery_second_loss_and_strict_number_parsing(self):
        original = self.memory("86", key="seats")
        self.record([{"source_id": original, "rule": "at_least", "minimum": 80}])
        last = original
        for value, supported, flags in [("80 seats", False, 1), ("9223372036854775808", False, 0),
                                         ("84", True, 0), ("-9", False, 1)]:
            new = self.store.update(last, value).id
            self.assertIs(self.call("decision", "inspect", id=self.task)["supported"], supported)
            self.assertEqual(len(self.events(changed_id=new)), flags)
            if flags:
                self.assertEqual(self.events(changed_id=new)[0]["previous_id"], last)
            last = new

    def test_source_in_two_groups_only_emits_one_transition(self):
        a = self.memory("available")
        b = self.memory("spare")
        c = self.memory("86", key="capacity")
        self.record([{"source_id": a}, {"source_id": c}], [{"source_id": b}, {"source_id": c}])
        self.store.forget(a, hard=False)
        self.assertFalse(self.events())
        self.store.forget(c, hard=True)
        self.assertEqual([e["previous_id"] for e in self.events()], [c])
        before = self.store._conn.total_changes
        self.assertFalse(self.events(after=self.events()[0]["seq"]))
        self.assertEqual(self.store._conn.total_changes, before)

    def test_cross_scope_successor_never_appears_in_receipts(self):
        a = self.memory("public approval")
        hidden = self.store.remember("sensitive", scope="hermes/foreign").id
        self.record([{"source_id": a}])
        self.store.supersede(a, hidden)
        self.assertIsNone(self.events()[0]["replacement_id"])
        self.assertFalse(self.events(changed_id=hidden))
        self.assertNotIn(hidden, str(self.call("decision", "inspect", id=self.task)))

    def test_unsupported_or_malformed_basis_rolls_back(self):
        a = self.memory("34")
        for groups in ([], [[]], [[{"source_id": a, "rule": "at_least", "minimum": True}]],
                       [[{"source_id": a, "rule": "at_least", "minimum": 40}]]):
            with self.assertRaises(ValueError):
                self.record(*groups)
        self.record([{"source_id": a}])
        self.assertTrue(self.record([{"source_id": a}])["supported"])
        with self.assertRaises(ValueError):
            self.record([{"source_id": a, "rule": "same_text"}])

    def test_import_forward_edge_uses_completed_replacement_and_exact_ids(self):
        a = self.memory("86", key="seats")
        self.record([{"source_id": a, "rule": "at_least", "minimum": 80}])
        with MemoryStore(":memory:", embedder=None) as peer:
            peer.import_(self.store.export())
            higher = peer.update(a, "90").id
            self.store.import_(sorted(peer.export(), key=lambda row: row["id"] != a))
            self.assertTrue(self.call("decision", "inspect", id=self.task)["supported"])
            self.assertFalse(self.events())
            lower = peer.update(higher, "70").id
            self.store.import_(sorted(peer.export(), key=lambda row: row["id"] != higher))
            self.assertEqual([(e["previous_id"], e["replacement_id"]) for e in self.events()], [(higher, lower)])

    def test_same_id_sync_edit_rechecks_values_and_retires_changed_subject(self):
        from teresis.sync import merge

        a = self.memory("86", key="seats")
        self.record([{"source_id": a, "rule": "at_least", "minimum": 80}])
        records = {r["id"]: r for r in self.store.export()}
        def edit(mid, content):
            row = records[mid]
            merge(self.store, [{**row, "content": content, "updated_at": row["updated_at"] + 100}])
        edit(a, "31")
        self.assertEqual([(e["previous_id"], e["replacement_id"]) for e in self.events()], [(a, a)])
        self.offer()
        edit(self.task, "New task instructions")
        self.assertEqual(self.events(), [])
        self.assertIsNone(self.call("decision", "inspect", id=self.task)["supported"])
        with self.assertRaises(ValueError):
            self.call("handoff", "resume")

    def test_recheck_empty_store_still_validates_cursor_without_installing_schema(self):
        before = self.store._conn.total_changes
        self.assertFalse(self.events())
        with self.assertRaises(ValueError):
            self.events(after=-1)
        self.assertEqual(before, self.store._conn.total_changes)
        self.assertFalse(self.store._q("SELECT name FROM sqlite_master WHERE name='decision_terms'"))

    def test_three_research_histories_return_the_six_new_losses(self):
        # Each pair names a source and an integer floor (None means keep its exact text).
        histories = [
            ({"hall": "86", "annex": "85", "screen": "yes"},
             {"plenary": [[("hall", 80)]], "tutorial": [[("hall", 40)]],
              "large": [[("hall", 80)], [("annex", 80)]], "slides": [[("screen", None)]]},
             [("hall", "60", {"plenary"}), ("hall", "58", set()), ("annex", "70", {"large"})]),
            ({"house": "signed", "client": "signed", "boxes": "12"},
             {"house edition": [[("house", None), ("boxes", 8)]],
              "either edition": [[("house", None)], [("client", None)]],
              "bulk order": [[("boxes", 8)]], "client edition": [[("client", None)]]},
             [("boxes", "6", {"house edition", "bulk order"}), ("house", "withdrawn", set())]),
            ({"socket": "XLR", "converter": "yes", "recorder": "ready"},
             {"interview": [[("recorder", None)]], "studio path": [[("socket", None)], [("converter", None)]],
              "direct lead": [[("socket", None)]], "lend converter": [[("socket", None), ("recorder", None)]]},
             [("socket", "TRS", {"direct lead", "lend converter"})])]
        for facts, decisions, changes in histories:
            ids = {name: self.memory(value, key=name) for name, value in facts.items()}
            subjects = {}
            for label, basis in decisions.items():
                subject = self.memory(label, key=label, kind="decision")
                subjects[subject] = label
                groups = [[{"source_id": ids[name], **({"rule": "same_text"} if n is None else
                                                       {"rule": "at_least", "minimum": n})}
                           for name, n in group] for group in basis]
                self.record(*groups, subject=subject)
            for name, value, expected in changes:
                old = ids[name]
                ids[name] = self.store.update(old, value).id
                flags = self.events(changed_id=ids[name])
                self.assertEqual({subjects[e["id"]] for e in flags}, expected)
                self.assertTrue(all(e["previous_id"] == old and e["replacement_id"] == ids[name] for e in flags))

    def test_batch_reports_only_committed_losses(self):
        a = self.memory("81", key="hall")
        b = self.memory("79", key="annex")
        self.record([{"source_id": a, "rule": "at_least", "minimum": 80}],
                    [{"source_id": b, "rule": "at_least", "minimum": 80}])
        with self.store.transaction():
            self.store.update(a, "70")
            upgraded = self.store.update(b, "95").id
        self.assertFalse(self.events())
        lowered = self.store.update(upgraded, "78").id
        self.assertEqual([(e["previous_id"], e["replacement_id"]) for e in self.events()], [(upgraded, lowered)])

    def test_import_follows_a_whole_preexisting_successor_chain(self):
        a = self.memory("84", key="chairs")
        self.record([{"source_id": a, "rule": "at_least", "minimum": 80}])
        with MemoryStore(":memory:", embedder=None) as peer:
            peer.import_(self.store.export())
            mid = peer.update(a, "72").id
            end = peer.update(mid, "86").id
            self.store.import_(sorted(peer.export(), key=lambda row: row["id"] != a))
        self.assertFalse(self.events())
        self.assertEqual(self.call("decision", "inspect", id=self.task)["terms"][0]["current_id"], end)

    def test_expired_alternative_uses_store_clock_for_transition_and_inspection(self):
        self.store.clock = lambda: 1000.0
        a = self.memory("temporary permit", ttl_days=1)
        b = self.memory("backup permit")
        self.record([{"source_id": a}], [{"source_id": b}])
        self.store.clock = lambda: 100_000.0
        self.store.forget(b, hard=True)
        self.assertEqual([e["previous_id"] for e in self.events()], [b])
        self.assertFalse(self.call("decision", "inspect", id=self.task)["supported"])

    def test_source_transaction_rollback_preserves_support(self):
        a = self.memory("invited")
        self.record([{"source_id": a}])
        with self.assertRaises(ArithmeticError), self.store.transaction():
            self.store.forget(a, hard=True)
            raise ArithmeticError()
        self.assertTrue(self.call("decision", "inspect", id=self.task)["supported"])
        self.assertEqual(self.events(), [])

    def test_tampered_artifact_never_replays_as_verified_and_failed_tamper_recovers(self):
        self.offer("good bytes")
        self.call("handoff", "accept", client="worker", id=self.task)
        first = self.call("handoff", "submit", client="worker", id=self.task, content="good bytes")
        # Tamper before first verification: verify must fail, and clean resubmission must recover.
        with self.store._write() as c:
            c.execute("UPDATE handoff_artifacts SET content='tampered' WHERE artifact_id=?", (first["artifact_id"],))
        self.assertEqual(self.call("handoff", "verify", client="verifier", id=self.task,
                                   artifact_id=first["artifact_id"])["status"], "failed")
        resub = self.call("handoff", "submit", client="worker", id=self.task, content="good bytes")
        self.assertNotEqual(resub["artifact_id"], first["artifact_id"])
        self.assertEqual(self.call("handoff", "verify", client="verifier", id=self.task,
                                   artifact_id=resub["artifact_id"])["status"], "task_verified")
        # Tamper after task_verified: resume and replay verify must both report failed.
        with self.store._write() as c:
            c.execute("UPDATE handoff_artifacts SET content='evil bytes' WHERE artifact_id=?", (resub["artifact_id"],))
        self.assertEqual(self.call("handoff", "resume", id=self.task)["status"], "failed")
        self.assertEqual(self.call("handoff", "verify", client="verifier", id=self.task,
                                   artifact_id=resub["artifact_id"])["status"], "failed")
        # Replacing BOTH content and sha256 together on a verified row must still fail on resume.
        alt = "replacement bytes"
        alt_sha = hashlib.sha256(alt.encode()).hexdigest()
        with self.store._write() as c:
            c.execute("UPDATE handoff_artifacts SET content=?, sha256=?, status='task_verified' WHERE artifact_id=?",
                      (alt, alt_sha, resub["artifact_id"]))
        self.assertEqual(self.call("handoff", "resume", client="reader", id=self.task)["status"], "failed")

    def test_sync_edit_and_revert_keeps_stale_handoff_invalid_and_unambiguous_resume(self):
        from teresis.sync import merge

        src = self.memory("approved")
        self.offer("good bytes")
        self.record([{"source_id": src}])
        self.call("handoff", "accept", client="worker", id=self.task)
        art = self.call("handoff", "submit", client="worker", id=self.task, content="good bytes")
        self.store.forget(src, hard=False)
        with self.assertRaisesRegex(ValueError, "recheck"):
            self.call("handoff", "verify", client="verifier", id=self.task, artifact_id=art["artifact_id"])
        row = next(r for r in self.store.export() if r["id"] == self.task)
        merge(self.store, [{**row, "content": "Edited task text", "updated_at": row["updated_at"] + 100}])
        merge(self.store, [{**row, "content": row["content"], "updated_at": row["updated_at"] + 200}])
        with self.assertRaisesRegex(ValueError, "no current handoff"):
            self.call("handoff", "verify", client="verifier", id=self.task, artifact_id=art["artifact_id"])
        # Stale offer does not block resume discovery for a new valid offer in the same scope.
        fresh = self.memory("Second task", kind="decision")
        self.call("handoff", "offer", id=fresh, expected_sha256=hashlib.sha256(b"ok").hexdigest())
        self.assertEqual(self.call("handoff", "resume")["id"], fresh)

    def test_split_import_recovers_successor_chain_when_tip_arrives_later(self):
        a = self.memory("81", key="seats")
        self.record([{"source_id": a, "rule": "at_least", "minimum": 80}])
        with MemoryStore(":memory:", embedder=None) as peer:
            peer.import_(self.store.export())
            b = peer.update(a, "82").id
            c = peer.update(b, "83").id
            rows = {r["id"]: r for r in peer.export()}
            # Import A and B first (without C).
            self.store.import_([rows[a], rows[b]])
            mid = self.call("decision", "inspect", id=self.task)
            self.assertFalse(mid["supported"])
            self.assertIsNone(mid["terms"][0]["current_id"])
            # Now import C separately; decision must recover support pointing at C.
            self.store.import_([rows[c]])
            final = self.call("decision", "inspect", id=self.task)
            self.assertTrue(final["supported"])
            self.assertEqual(final["terms"][0]["current_id"], c)

    def test_explicit_expires_at_update_emits_recheck_event(self):
        src = self.memory("live permit")
        self.record([{"source_id": src}])
        self.store.update(src, expires_at=self.store.clock() - 1)
        self.assertFalse(self.call("decision", "inspect", id=self.task)["supported"])
        ev = self.events(changed_id=src)
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["id"], self.task)
        self.assertEqual(ev[0]["previous_id"], src)
        self.assertIsNone(ev[0]["replacement_id"])

    def test_upgrade_replaces_legacy_source_trigger_in_the_first_write(self):
        source = self.memory("hall permit")
        self.offer("copy")
        self.record([{"source_id": source}])
        conn = self.store._conn
        conn.execute("DROP TRIGGER decision_change_v2")
        conn.execute("""CREATE TRIGGER decision_change BEFORE UPDATE OF deleted_at ON memories
                        BEGIN SELECT RAISE(ABORT, 'old trigger still installed'); END""")
        self.assertTrue(self.call("decision", "inspect", id=self.task)["supported"])
        self.assertTrue(conn.execute("SELECT 1 FROM sqlite_master WHERE name='decision_change'").fetchone())
        self.store.forget(source)
        self.assertEqual(len(self.events(changed_id=source)), 1)
        self.assertFalse(self.call("decision", "inspect", id=self.task)["supported"])
        self.assertFalse(conn.execute("SELECT 1 FROM sqlite_master WHERE name='decision_change'").fetchone())

    def test_upgrade_installs_missing_workflow_triggers_before_writes(self):
        from teresis.sync import merge

        src = self.memory("live permit")
        self.offer("good bytes")
        self.record([{"source_id": src}])
        self.call("handoff", "accept", client="worker", id=self.task)
        art = self.call("handoff", "submit", client="worker", id=self.task, content="good bytes")
        # Simulate an older workflow database that has decision_terms but lacks the two new triggers.
        self.store._conn.execute("DROP TRIGGER IF EXISTS decision_expire")
        self.store._conn.execute("DROP TRIGGER IF EXISTS handoff_subject_edit")
        # Expiring the source must reinstall triggers before the write and emit a recheck event.
        self.store.update(src, expires_at=self.store.clock() - 1)
        self.assertEqual(len(self.events(changed_id=src)), 1)
        # Sync edit + revert must also keep the stale handoff invalid.
        row = next(r for r in self.store.export() if r["id"] == self.task)
        merge(self.store, [{**row, "content": "Edited text", "updated_at": row["updated_at"] + 100}])
        merge(self.store, [{**row, "content": row["content"], "updated_at": row["updated_at"] + 200}])
        with self.assertRaisesRegex(ValueError, "no current handoff"):
            self.call("handoff", "verify", client="verifier", id=self.task, artifact_id=art["artifact_id"])
