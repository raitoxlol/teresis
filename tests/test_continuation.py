"""The first action after a switch must follow the current evidence."""
import json

from teresis import clients
from teresis.hermes import TeresisMemoryProvider
from teresis.mcp import Server
from tests.test_goals import GoalCase


class Continuation(GoalCase):
    def setUp(self):
        super().setUp()
        self.task = self.offer("Fix guide B")
        self.handoff("accept", "first", self.task)
        self.call("progress", "first", task=self.task, event_id="draft", version=1,
                  done="Rewrote guide B", next_check="Run the old preview")
        self.check = dict(subject="Guide B", width=360, check="captions", digest="a"*64)
        self.server = Server(self.s, self.scope, client="next")

    def register(self, *others, release="v1", **fields):
        self.call("manifest", version=1, release=release,
                  items=[dict(self.check, task=self.task, **fields), *others])

    def observe(self, measured=396, **data):
        fields = dict(self.check, release="v1", origin="ci", event_id=str(measured),
                      observed_at=self.now, measured=measured, result="fail" if measured > 360 else "pass")
        return self.call("receipt", **{**fields, **data})

    def transfer(self):
        self.call("transfer", task=self.task, version=2, to="next")

    def resume(self, **args):
        return self.server.call_tool("memory_resume", args)

    def hermes(self, **config):
        provider = TeresisMemoryProvider(dict(db_path=str(self.path), scope=self.scope, client="next", **config))
        provider.initialize("next", hermes_home=str(self.path.parent))
        self.addCleanup(provider.shutdown)
        return provider

    def test_action_uses_measurement_and_citation_even_beyond_both_pages(self):
        self.register()
        self.observe()
        self.assertEqual(self.call("show")["followups"][0]["task"], self.task)
        self.assertIsNone(self.resume()[1]["next"])
        self.transfer()
        self.now += 1
        self.offer("Unrelated task")
        self.now += 1
        self.owner.goal("create", outcome="Newer goal", metric="Count")
        text, report = self.resume(limit=1)
        self.assertEqual(report["next"]["action"], "repair")
        self.assertEqual(report["next"]["id"], self.task)
        self.assertIn("36 px over", text.splitlines()[2])
        self.assertIn("396 px", text)
        self.assertIn("Rewrote guide B", text)
        self.assertNotIn("Run the old preview", text)
        self.assertNotIn("submit", text)
        row = report["goals"][0]["tasks"][0]
        self.assertEqual(row["id"], self.task)
        check = row["evidence"]
        self.assertEqual(check["observed_at"], self.now-2)
        self.assertEqual(check["digest"], self.check["digest"])
        self.assertIn(check["receipt"], text)
        self.assertIn(check["receipt"], [e["id"] for e in self.call("history", "next")["events"]])
        self.assertEqual(self.handoff("resume", "next", self.task)["evidence"], check)
        page = self.server.call_tool("memory_handoff", dict(operation="list"))[1]
        self.assertEqual(page["next"]["action"], "repair")
        self.assertNotIn(self.check["digest"], str(page))

    def test_pending_then_failed_then_passed_and_late_replay(self):
        self.register()
        self.transfer()
        self.assertEqual(self.resume()[1]["next"]["action"], "check")
        self.observe()
        self.now += 5
        self.observe(351)
        self.assertEqual(self.observe(400, observed_at=self.now - 1)["status"], "historical")
        text, report = self.resume()
        self.assertEqual(report["next"]["action"], "submit")
        self.assertIn("351 px", text)
        self.assertNotIn("396 px", text)
        self.assertNotIn("Run the old preview", text)
        self.assertFalse(report["goals"][0]["followups"])
        self.register(release="v2", digest="b"*64)
        text, report = self.resume()
        self.assertNotIn("351 px", text)
        self.assertEqual(report["next"]["action"], "check")
        self.assertEqual(self.call("show")["tasks"][0]["evidence"]["digest"], "b"*64)

    def test_manual_followup_uses_result_but_still_stops_after_resolution(self):
        self.call("manifest", version=1, release="v1", items=[self.check])
        self.observe()
        self.transfer()
        self.assertEqual(self.resume()[1]["next"]["action"], "submit")
        self.call("link", task=self.task, followup=self.call("show")["followups"][0]["id"])
        self.assertEqual(self.resume()[1]["next"]["action"], "repair")
        self.now += 1
        self.observe(352)
        self.assertIsNone(self.resume()[1]["next"])

    def test_bindings_require_exact_live_task_and_roll_back_together(self):
        other = self.s.remember("Similar guide B", scope=self.scope).id
        with self.assertRaises(ValueError):
            self.register(dict(self.check, width=480, task=other))
        self.assertIsNone(self.call("show")["release"])
        self.register()
        self.observe()
        self.offer("Unrelated task")
        followup = self.call("show")["followups"][0]
        with self.assertRaises(ValueError):
            self.call("link", task=self.offer("Wrong task"), followup=followup["id"])

    def test_steer_with_two_tasks_on_same_subject_withdraws_only_bound_checks(self):
        a = self.offer("Desktop guide")
        self.register(dict(self.check, width=720, task=a))
        self.call("steer", task=self.task, version=2, brief="Print instead")
        self.assertEqual(self.observe()["status"], "historical")
        self.assertEqual(self.observe(700, width=720, result="pass")["status"], "current")
        self.assertEqual(self.call("metrics")["releases"][0]["counts"], {"withdrawn": 1, "pass": 1})
        self.assertNotIn("396 px", self.resume()[0])
        self.assertNotIn("Run the old preview", self.resume()[0])

    def test_wait_and_paused_results_do_not_direct_work(self):
        self.register()
        self.transfer()
        self.call("pause", version=1)
        self.observe()
        self.assertNotIn("396 px", self.resume()[0])
        self.call("activate", version=2)
        self.assertEqual(self.resume()[1]["next"]["action"], "repair")
        self.call("progress", "next", task=self.task, version=3, event_id="hold", waiting="Which font?")
        text, report = self.resume()
        self.assertIn("Which font?", text)
        self.assertIsNone(report["next"])
        self.assertNotIn("Fix the overflow", text)
        self.assertNotIn("Run the old preview", text)

    def test_hermes_resolves_exact_assignment_and_rechecks_last_explanation(self):
        self.register()
        self.observe()
        self.transfer()
        p = self.hermes(prefetch_budget_tokens=120)
        self.assertNotIn("396 px", p.prefetch("continue with another project"))
        report = p.prefetch("continue")
        self.assertLessEqual(len(report), 480)
        self.assertIn("36 px over", report)
        self.assertNotIn("Run the old preview", report)
        why = json.loads(p.handle_tool_call("memory_why", {}))
        self.assertEqual(why["task"], self.task)
        self.assertIn(why["receipt"], report)
        self.now += 1
        self.observe(330)
        self.assertNotIn(why["receipt"], p.handle_tool_call("memory_why", {}))
        self.assertIn("330 px", p.prefetch("resume"))
        self.call("transfer", task=self.task, version=3, to="first")
        self.assertNotIn(self.task, p.handle_tool_call("memory_why", {}))
        self.assertNotIn("330 px", p.prefetch("continue"))

    def test_hermes_ambiguous_work_never_mixes_tasks_and_honors_grants(self):
        self.register()
        self.observe()
        self.transfer()
        a = self.offer("Separate guide")
        self.handoff("accept", "next", a)
        p = self.hermes()
        result = p.prefetch("continue")
        self.assertIn("Choose", result)
        self.assertIn(a, result)
        self.assertIn(self.task, result)
        self.assertNotIn("396 px", result)
        self.assertIn("396 px", self.hermes(goal_id=self.gid, goal_task=self.task).prefetch("continue"))
        clients.revoke(self.s, "next", self.scope)
        self.assertNotIn(self.task, p.prefetch("continue"))
        self.assertNotIn(self.task, p.handle_tool_call("memory_why", {}))

    def test_review_matches_exact_submitted_bytes_and_never_quotes_artifact_text(self):
        from teresis.handoff import digest
        self.check["digest"] = digest("Old private draft")
        self.register()
        self.observe(320)
        self.transfer()
        reviewer = Server(self.s, self.scope, client="editor")
        draft = self.handoff("submit", "next", self.task, content="New private draft")
        text, report = reviewer.call_tool("memory_resume", {})
        self.assertEqual(report["next"]["action"], "check")
        self.assertEqual(report["goals"][0]["tasks"][0]["evidence"]["artifact"], "different")
        self.assertIn("different revision", text)
        self.assertNotIn("New private draft", text)
        self.assertNotIn(draft["sha256"], text)
        self.assertNotIn("Run the old preview", text)
        self.register(release="v2", digest=draft["sha256"])
        self.now += 1
        self.observe(321, release="v2", digest=draft["sha256"])
        text, report = reviewer.call_tool("memory_resume", {})
        self.assertEqual(report["next"]["action"], "review")
        self.assertEqual(report["goals"][0]["tasks"][0]["evidence"]["artifact"], "matches")
        self.assertIn("321 px", text)
        self.assertNotIn("different revision", text)
        self.assertNotIn("320 px", text)
        self.assertNotIn("New private draft", text)

    def test_later_regression_after_approval_is_a_new_unassigned_issue(self):
        from teresis.handoff import digest
        self.check["digest"] = digest("Draft")
        self.register()
        draft = self.handoff("submit", "first", self.task, content="Draft")
        self.handoff("approve", "editor", self.task, artifact_id=draft["artifact_id"], sha256=draft["sha256"])
        self.observe()
        issue, = self.call("show")["followups"]
        self.assertIsNone(issue["task"])
        fresh = self.offer("Repair regression in B")
        self.call("link", task=fresh, followup=issue["id"])
        self.assertEqual(self.call("show", task=fresh)["tasks"][0]["evidence"]["measured"], 396)

    def test_continuation_uses_the_failure_across_multiple_checks(self):
        self.register(dict(self.check, width=720, task=self.task), dict(self.check, width=480, task=self.task))
        self.observe()
        self.transfer()
        self.now += 1
        self.observe(620, width=720, result="pass")
        self.assertEqual(self.resume()[1]["next"]["action"], "repair")
        self.now += 1
        self.observe(339)
        self.assertEqual(self.resume()[1]["next"]["action"], "check")
        self.assertEqual(self.call("show")["tasks"][0]["evidence"]["width"], 480)

    def test_readonly_and_anonymous_surfaces_do_not_direct_a_repair(self):
        self.register()
        self.observe()
        self.transfer()
        readonly = Server(self.s, self.scope, client="next")
        readonly.workflow_writes = False
        text, report = readonly.call_tool("memory_resume", {})
        self.assertIsNone(report["next"])
        self.assertNotIn("Fix the overflow", text)
        self.assertNotIn("396 px", Server(self.s, self.scope).call_tool("memory_resume", {})[0])
        self.assertFalse(self.hermes(prefetch_budget_tokens=0).prefetch("continue"))
        self.assertFalse(self.hermes(prefetch_k=0).prefetch("continue"))

    def test_warm_resume_rereads_support_eligibility_and_current_metadata(self):
        self.register()
        self.observe()
        self.transfer()
        self.assertEqual(self.resume()[1]["next"]["action"], "repair")
        with self.s.transaction():
            self.s._conn.execute("UPDATE memories SET meta=? WHERE id=?",
                                 (json.dumps({"capture_id": "private"}), self.task))
        text, report = self.resume()
        self.assertNotIn("396 px", text)
        self.assertNotIn("Rewrote guide B", text)
        self.assertIsNone(report["next"])
        self.assertIsNone(report["goals"][0]["followups"][0]["task"])

    def test_steer_with_a_mix_of_results_retires_all_registered_checks(self):
        self.register(dict(self.check, width=720, task=self.task), dict(self.check, width=480, task=self.task))
        self.observe()
        self.observe(600, width=720, result="pass")
        self.call("steer", task=self.task, version=2, brief="Print edition")
        self.assertEqual(self.call("show")["coverage"]["withdrawn"], 3)
        self.assertEqual(self.call("metrics")["releases"][0]["counts"], {"withdrawn": 3})
        self.assertEqual(self.observe(333, width=480)["status"], "historical")

    def test_one_cited_change_survives_repeated_measurements_and_release_rotation(self):
        self.register()
        self.transfer()
        self.observe(310)
        passed = self.call("show")["tasks"][0]["evidence"]["receipt"]
        self.register(release="v2", digest="b"*64)
        self.now += 1
        self.observe(400, release="v2", digest="b"*64)
        self.now += 1
        self.observe(397, release="v2", digest="b"*64)
        text, report = self.resume()
        current = report["goals"][0]["tasks"][0]["evidence"]
        self.assertEqual(current["change"], "regression")
        self.assertEqual(current["previous_receipt"], passed)
        self.assertIn("Regression", text)
        self.assertIn(passed, text)
        self.assertNotIn("400 px", text)
        self.now += 1
        self.observe(340, release="v2", digest="b"*64)
        text, report = self.resume()
        self.assertEqual(report["goals"][0]["tasks"][0]["evidence"]["change"], "recovered")
        self.assertIn(current["receipt"], text)
        self.assertNotIn("397 px", text)
        self.assertEqual(report["next"]["action"], "submit")

    def test_transfer_keeps_a_newer_next_check_and_labels_it_as_reported(self):
        self.register()
        self.observe()
        self.call("progress", "first", task=self.task, version=2, event_id="fix",
                  done="Reduced caption length", next_check="Check revised layout at both breakpoints")
        self.call("transfer", task=self.task, version=3, to="next")
        text, report = self.resume()
        self.assertIn("Check revised layout at both breakpoints", text)
        self.assertIn("396 px", text)
        self.assertEqual(report["next"]["action"], "check")
        self.assertIn("reported", text.lower())
        self.now += 1
        self.observe(412)
        text, report = self.resume()
        self.assertEqual(report["next"]["action"], "repair")
        self.assertNotIn("Check revised layout at both breakpoints", text)

    def test_status_message_alone_does_not_advance_the_old_reminder(self):
        self.register()
        self.observe()
        self.transfer()
        self.call("progress", "next", task=self.task, version=3, event_id="only-report", done="Started reading")
        text, report = self.resume()
        self.assertNotIn("Run the old preview", text)
        self.assertEqual(report["next"]["action"], "repair")

    def test_long_side_projects_cannot_crowd_out_the_live_check(self):
        from teresis.mcp import MAX_TOOL_OUTPUT_CHARS
        self.register()
        self.observe()
        self.transfer()
        for i in range(6):
            self.now += 1
            gid = self.owner.goal("create", outcome="Background work " + str(i))["id"]
            for j in range(3):
                t = self.s.remember(f"Another assignment {i} {j}", scope=self.scope, key=f"job.{i}.{j}").id
                self.handoff("offer_review", "editor", t)
                self.owner.goal("link", id=gid, task=t)
                self.owner.goal("progress", id=gid, task=t, event_id=t, version=1,
                                done="Earlier work " * 22, failed="An approach " * 24, next_check="Next " * 58)
        text, report = self.resume(limit=8)
        self.assertIn("36 px over", text)
        self.assertTrue(report["more_goals"])
        self.assertEqual(report["next"]["id"], self.task)
        self.assertLessEqual(len(json.dumps(report, ensure_ascii=False)), MAX_TOOL_OUTPUT_CHARS)

    def test_reassigned_issue_does_not_return_to_a_reactivated_task(self):
        self.register()
        self.observe()
        self.transfer()
        with self.s.transaction():
            self.s._conn.execute("UPDATE memories SET meta=? WHERE id=?",
                                 (json.dumps({"capture_id": "private"}), self.task))
        issue = self.call("show")["followups"][0]
        replacement = self.offer("Recheck new copy")
        self.call("link", task=replacement, followup=issue["id"])
        with self.s.transaction():
            self.s._conn.execute("UPDATE memories SET meta='{}' WHERE id=?", (self.task,))
        self.assertNotIn("evidence", self.call("show", task=self.task)["tasks"][0])
        self.assertEqual(self.call("show", task=replacement)["tasks"][0]["evidence"]["measured"], 396)
        self.call("steer", task=self.task, version=3, brief="Retire original")
        self.assertEqual(self.call("show")["coverage"]["fail"], 1)
