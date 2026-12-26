"""Recovery, duplicate deliveries, cancellation and the spending boundary."""
import json
import os
import subprocess
import sys
from pathlib import Path

from teresis import goal_runner
from teresis.project import Project
from tests.test_goals import GoalCase


class Runner(GoalCase):
    def test_missed_timers_collapse_and_paused_work_waits(self):
        self.now += 4*3600
        self.call("pause", version=1)
        self.assertIsNone(goal_runner.claim(self.owner))
        self.call("activate", version=2)
        catch_up = goal_runner.tick(self.owner)["completed"]
        self.assertEqual(len(catch_up), 1)
        self.assertFalse(goal_runner.tick(self.owner)["completed"])
        self.assertGreater(self.call("show")["next_due"], self.now)
        self.assertEqual(len(self.call("show")["followups"]), 1)
        self.call("close", version=3)
        self.now += 7200
        self.assertIsNone(goal_runner.claim(self.owner))

    def test_crash_restart_and_duplicate_preview(self):
        self.call("manifest", version=1, release="web", items=[
            dict(subject="guide", check="captions", digest="a"*64, width=360)])
        source = self.path.parent / "inbox.json"
        source.write_text(json.dumps([dict(id=self.gid, release="web", origin="preview", event_id="1",
                                           observed_at=self.now, subject="guide", digest="a"*64, width=360,
                                           check="captions", widths=[245, 380])]))
        goal_runner.ingest(self.owner, source)
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        script = """import os,sys
from teresis import MemoryStore, goal_runner
from teresis.project import Project
s=MemoryStore(sys.argv[1],clock=lambda:100000)
work=goal_runner.claim(Project(s,'project/atlas'))
os._exit(24 if work else 1)"""
        self.assertEqual(subprocess.run([sys.executable, "-c", script, str(self.path)], env=env).returncode, 24)
        self.assertIsNone(goal_runner.claim(self.owner))
        self.now += 70
        self.assertEqual(len(goal_runner.tick(self.owner, source=source)["completed"]), 1)
        self.assertFalse(goal_runner.tick(self.owner, source=source)["completed"])
        self.assertEqual(self.call("show")["coverage"]["fail"], 1)
        self.assertEqual(len(self.call("show")["followups"]), 1)

    def test_expired_claim_cannot_replace_newer_result(self):
        self.call("schedule", reason="Check after review", due=self.now, event_id="x")
        first = goal_runner.claim(self.owner)
        self.now += 120
        second = goal_runner.claim(self.owner)
        with self.assertRaises(ValueError):
            goal_runner.finish(self.owner, first)
        self.call("pause", version=1)
        self.assertEqual(goal_runner.finish(self.owner, second)["status"], "cancelled")
        self.assertFalse(self.call("show")["followups"])

    def test_budget_is_reserved_and_settled_once(self):
        self.call("edit", version=1, daily_cap=5)
        for key in ("one", "two"):
            self.call("schedule", reason="Evaluate", due=self.now, event_id=key, max_cost=4)
        self.assertIsNone(goal_runner.claim(self.owner))
        job = goal_runner.claim(self.owner, allow_paid=True)
        self.assertIsNone(goal_runner.claim(self.owner, allow_paid=True))
        with self.assertRaises(ValueError):
            goal_runner.finish(self.owner, job, cost=9)
        done = goal_runner.finish(self.owner, job, cost=1)
        self.assertEqual(goal_runner.finish(self.owner, job, cost=1), done)
        other = goal_runner.claim(self.owner, allow_paid=True)
        self.assertEqual(other["max_cost"], 4)
        self.now += 70
        self.assertIsNone(goal_runner.claim(self.owner, allow_paid=True))
        self.assertIn("unknown", str(self.call("queue")))
        with self.assertRaises(PermissionError):
            goal_runner.tick(Project(self.s, self.scope, "first"))

    def test_paused_outcomes_are_reconciled_once(self):
        self.call("manifest", version=1, release="A", items=[
            dict(subject="guide", digest="a"*64, check="preview", width=360)])
        data = dict(origin="ci", release="A", subject="guide", digest="a"*64, check="preview", width=360)
        self.call("receipt", event_id="one", result="pass", observed_at=self.now, **data)
        self.call("schedule", event_id="recheck", reason="Retest", due=self.now)
        self.call("pause", version=1)
        self.now += 1
        self.call("receipt", event_id="two", result="fail", observed_at=self.now, **data)
        self.assertFalse(goal_runner.tick(self.owner)["completed"])
        self.call("activate", version=2)
        self.assertEqual(self.call("show")["coverage"]["fail"], 1)
        self.assertEqual(len(self.call("show")["followups"]), 1)
        self.assertEqual(len(goal_runner.tick(self.owner)["completed"]), 1)

    def test_broken_or_conflicting_inbox_does_not_stop_queued_work(self):
        self.call("schedule", event_id="keep", reason="Check the current guide", due=self.now)
        source = self.path.parent / "partial.json"
        source.write_text("[")
        result = goal_runner.tick(self.owner, source=source)
        self.assertEqual(len(result["completed"]), 1)
        self.assertEqual(result["failed"][0]["id"], "inbox")
        self.assertEqual(len(self.call("show")["followups"]), 1)

    def test_credentials_never_reach_the_queue_even_when_a_check_would_fail(self):
        marker = "ghp_" + "Az35" * 9
        source = self.path.parent / "checks.json"
        safe = dict(id=self.gid, event_id="safe", origin="ci", observed_at=self.now, subject="guide",
                    check="captions", digest="a"*64, width=360, release="web", result="pass")
        self.call("schedule", event_id="keep", reason="Evaluate tomorrow", due=self.now + 60)
        for extra in ({"subject": marker}, {"event_id": marker}, {"origin": marker},
                      {"trace": [{"details": marker}]}, {"trace": {marker: 1}}):
            with self.subTest(field=next(iter(extra))):
                bad = {**safe, "event_id": "bad", **extra}
                source.write_text(json.dumps([safe, bad]))
                result = goal_runner.tick(self.owner, source=source)
                self.assertEqual([x["id"] for x in result["failed"]], ["inbox"])
                self.assertNotIn(marker, str(result))
                rows = self.s._q("SELECT event_id FROM goal_jobs")
                self.assertEqual([r[0] for r in rows], ["keep"])
        for file in self.path.parent.glob(self.path.name + "*"):
            self.assertNotIn(marker.encode(), file.read_bytes())

    def test_ticket_id_is_checked_before_scheduling(self):
        with self.assertRaisesRegex(ValueError, "content checks"):
            self.call("schedule", event_id="ghp_" + "Az35" * 9, reason="Review the guide", due=self.now)
        self.assertEqual(self.call("queue")["jobs"], [])

    def test_direct_receipts_cannot_store_credentials_in_event_identifiers(self):
        check = dict(subject="guide", check="captions", digest="a"*64, width=360)
        self.call("manifest", version=1, release="web", items=[check])
        receipt = dict(check, release="web", result="pass", observed_at=self.now, event_id="one", origin="ci")
        for field in ("origin", "event_id"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "content checks"):
                self.call("receipt", **{**receipt, field: "ghp_" + "Az35" * 9})
        self.assertEqual(self.call("show")["coverage"]["pass"], 0)
        self.call("receipt", **receipt)
        self.assertEqual(self.call("show")["coverage"]["pass"], 1)

    def test_crash_before_pause_catches_up_once(self):
        self.now += 3601
        claim = goal_runner.claim(self.owner)
        self.call("pause", version=1)
        self.now += 4*3600
        self.assertIsNone(goal_runner.claim(self.owner))
        self.call("activate", version=2)
        completed = goal_runner.tick(self.owner)["completed"]
        self.assertEqual([r["id"] for r in completed], [claim["id"]])

    def test_settlement_must_be_explicit_for_paid_work(self):
        self.call("edit", version=1, daily_cap=4)
        for event in ("one", "two"):
            self.call("schedule", event_id=event, max_cost=4, due=self.now, reason="Review")
        job = goal_runner.claim(self.owner, allow_paid=True)
        with self.assertRaises(ValueError):
            goal_runner.finish(self.owner, job)
        self.assertIsNone(goal_runner.claim(self.owner, allow_paid=True))
        goal_runner.finish(self.owner, job, cost=0)
        self.assertIsNotNone(goal_runner.claim(self.owner, allow_paid=True))

    def test_two_connections_cannot_reserve_the_same_daily_budget(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from teresis import MemoryStore
        self.call("edit", version=1, daily_cap=4)
        for key in ("one", "two"):
            self.call("schedule", event_id=key, max_cost=4, due=self.now, reason="Review")
        barrier = Barrier(2)
        def reserve():
            with MemoryStore(self.path, clock=lambda: self.now, embedder=None) as connection:
                barrier.wait(timeout=10)
                return goal_runner.claim(connection.project(self.scope), allow_paid=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(reserve) for _ in range(2)]
            self.assertEqual(sum(1 for job in jobs if job.result()), 1)
        self.assertEqual(sum(job["reserved"] for job in self.call("queue")["jobs"]), 4)
