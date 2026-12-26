"""Learning requires independent, current evidence and owner approval."""
from tests.test_goals import GoalCase
from teresis import goal_runner, clients
from teresis.project import Project


class Learning(GoalCase):
    def setUp(self):
        super().setUp()
        self.call("edit", version=1, learning=True)

    def choice(self, key, **kw):
        name = "draft-" + key
        source = self.s.remember(f"Layout review {key}", scope=self.scope, key=name).id
        data = dict(task=key, family="public guide", facet="layout", selected="single column",
                    alternative="card grid", source=source, event_id=key,
                    exception="dashboard", example="The Atlas guide uses a reading column.")
        return self.call("choice", **dict(data, **kw))

    def approve(self):
        self.choice("one")
        self.choice("two")
        goal_runner.tick(self.owner)
        proposed = self.call("review")["proposals"][0]
        self.assertEqual(proposed["status"], "tested")
        self.call("approve", proposal=proposed["id"])
        return proposed

    def context(self, **kw):
        return self.call("context", "next", **dict(dict(family="public guide"), **kw))

    def test_qualification_abstention_correction_and_deletion(self):
        proposal = self.approve()
        self.assertIn("single column", self.context()["text"])
        self.assertFalse(self.context(family="dashboard")["text"])
        self.assertFalse(self.context(budget=4)["text"])
        with self.assertRaises(PermissionError):
            self.call("approve", "next", proposal=proposal["id"])
        self.assertFalse(self.s.recall("single column", scope=self.scope))
        self.choice("three", selected="card grid", alternative="single column")
        self.assertFalse(self.context()["text"])
        source = proposal["sources"][0]["id"]
        self.s.forget(source, hard=True)
        self.assertNotIn(proposal["id"], str(self.call("review")))

    def test_one_task_is_one_vote_and_a_rejection_stays_rejected(self):
        first = self.choice("one")
        self.choice("two", task="one")
        self.call("learn")
        self.assertFalse(self.call("review")["proposals"])
        self.choice("three")
        self.call("learn")
        p = self.call("review")["proposals"][0]
        self.assertEqual(p["tasks"], 2)
        self.call("reject", proposal=p["id"])
        self.call("learn")
        self.assertFalse(self.context()["text"])
        self.assertEqual([r["status"] for r in self.call("review")["proposals"]], ["rejected"])
        self.call("exclude", sample=first["sample"])

    def test_no_use_after_source_change_or_revoke(self):
        p = self.approve()
        source = p["sources"][0]["id"]
        self.s.remember("Replacement preference", key=self.s.get(source).key, scope=self.scope)
        self.assertFalse(self.context()["text"])
        clients.revoke(self.s, "next", self.scope)
        with self.assertRaises(PermissionError):
            self.context()

    def test_paired_policy_is_exact_and_can_be_rolled_back(self):
        p = self.approve()
        configuration = dict(model="local@2026-10-12", host="hermes-v2", budget=300,
                             family="public guide", variant="contrast", proposals=[p["id"]])
        def trial(i):
            return dict(task="history"+str(i), baseline=i % 3 == 0, candidate=True, violations=0)
        roots = [trial(i)["task"] for i in range(30)]
        batch = self.call("freeze", **configuration, development=["preview"], tasks=roots)
        with self.assertRaisesRegex(ValueError, "frozen"):
            self.call("compare", policy=batch["id"], cases=[trial(i) for i in range(1, 31)])
        report = self.call("compare", policy=batch["id"], cases=[trial(i) for i in range(30)])
        self.assertTrue(report["qualified"])
        self.assertEqual(self.context(budget=300)["variant"], "standard")
        self.call("publish", policy=report["id"])
        host = Project(self.s, self.scope, "next")
        rendered = host.goal_context(self.gid, family="public guide", model=configuration["model"],
                                     host=configuration["host"], budget=300)
        self.assertEqual(rendered["variant"], "contrast")
        self.assertIn("card grid", rendered["text"])
        new_model = host.goal_context(self.gid, family="public guide", model="local@v4",
                                      host="hermes-v2", budget=300)
        self.assertEqual(new_model["variant"], "standard")
        with self.assertRaises(ValueError):
            self.call("compare", policy=batch["id"], cases=[trial(i) for i in range(30)])
        with self.assertRaises(ValueError):
            self.call("freeze", **configuration, development=["other"], tasks=roots)
        self.call("revert", policy=report["id"])
        self.assertEqual(host.goal_context(self.gid, family="public guide", model=configuration["model"],
                                         host="hermes-v2", budget=300)["variant"], "standard")

    def test_violations_small_batches_and_aliases_never_activate(self):
        p = self.approve()
        config = dict(model="local@rev1", host="hermes-v2", budget=300, family="public guide",
                      variant="contrast", proposals=[p["id"]])
        for override in (dict(model="local@latest"), dict(host="moving"), dict(budget=5)):
            with self.assertRaises(ValueError):
                self.call("freeze", **dict(config, **override), development=["d"], tasks=["a"])
        for count in (29, 30):
            cases = [dict(task=f"case-{count}-{i}", baseline=False, candidate=True,
                          violations=int(count == 30 and i == 4)) for i in range(count)]
            frozen = self.call("freeze", **config, development=["d"], tasks=[r["task"] for r in cases])
            result = self.call("compare", policy=frozen["id"], cases=cases)
            self.assertFalse(result["qualified"])
            with self.assertRaises(ValueError):
                self.call("publish", policy=frozen["id"])
        self.assertEqual(self.context()["variant"], "standard")

    def test_failed_attempts_need_actual_check_and_lesson_evaluation(self):
        self.call("manifest", version=2, release="r1", items=[
            dict(subject="chapter", digest="a"*64, check="captions", width=360)])
        for i, value in enumerate(("fail","pass")):
            self.now += 1
            self.call("receipt", release="r1", subject="chapter", digest="a"*64, check="captions",
                      width=360, observed_at=self.now, result=value, event_id=str(i), origin="preview")
        pair = [x["id"] for x in self.call("history")["events"] if x["kind"] == "receipt"]
        self.call("attempt", event_id="proof", family="public guide", task="chapter", failed=pair[0],
                  passed=pair[1], when="Editing a public guide", exception="Print edition",
                  how=["Check caption overflow at 360 pixels"], source=self.s.remember(
                      "Reviewed caption fix", scope=self.scope).id)
        self.call("learn")
        p = self.call("review")["proposals"][0]
        self.call("approve", proposal=p["id"])
        self.assertNotIn("Check caption overflow", self.context()["text"])
        denied = self.call("evaluate", "next", proposal=p["id"], observed="Editing a public guide")
        self.assertEqual(denied["status"], "not_applicable")
        result = self.call("evaluate", "next", proposal=p["id"], observed="Editing a public guide",
                           exception_present=False)
        self.assertEqual(result["status"], "apply")
        self.call("revoke", proposal=p["id"])
        self.assertFalse(self.context()["text"])

    def test_neither_withdraws_prior_vote(self):
        self.approve()
        self.choice("edit", task="one", vote="neither")
        self.assertFalse(self.context()["text"])
        self.call("learn")
        self.assertFalse(self.context()["text"])

    def test_choice_checks_linked_tasks_without_scanning_goal_history(self):
        self.approve()
        source = self.s.remember("Another layout review", scope=self.scope).id
        with self.s._write() as c:
            c.executemany(
                "INSERT INTO learn_samples(id,goal,revision,event,fingerprint,kind,task,family,facet,"
                "source,source_revision,payload,created) "
                "SELECT ?,goal,revision,?,fingerprint,kind,?,family,facet,source,source_revision,payload,created "
                "FROM learn_samples WHERE goal=? AND event='one'",
                ((str(i), str(i), str(i), self.gid) for i in range(5000)))

        def withdraw(event, facet, task):
            self.call("choice", task=task, family="public guide", facet=facet, vote="neither",
                      selected="single column", alternative="card grid", source=source, event_id=event)

        c.set_progress_handler(lambda: 1, 20_000)
        try:
            withdraw("unlinked", "layout", "4999")
            withdraw("other-facet", "spacing", "one")
        finally:
            c.set_progress_handler(None, 0)
        self.assertTrue(self.context()["text"])
        withdraw("linked", "layout", "one")
        self.assertFalse(self.context()["text"])

    def test_old_revision_and_stale_source_are_rejected_on_capture(self):
        self.call("edit", version=2, outcome="Print")
        with self.assertRaisesRegex(ValueError, "revision"):
            self.choice("old", revision=1)
        with self.assertRaisesRegex(ValueError, "source"):
            self.choice("changed", source_revision="not-the-current-source")
        self.assertFalse(self.call("review")["samples"])

    def test_a_single_source_cannot_be_counted_as_independent_choices(self):
        source = self.s.remember("One review repeated", scope=self.scope).id
        self.choice("one", source=source)
        self.choice("two", source=source)
        self.assertFalse(self.call("learn")["created"])

    def test_worker_proposes_a_replayed_check_from_measured_releases(self):
        import json
        src = self.s.remember("The phone guide uses a 360px viewport", scope=self.scope).id
        bind = dict(source=src, family="public guide", when="Preparing the web guide", exception="Print")
        file = self.path.parent / "checks"
        for release, width in (("a", 420), ("b", 351)):
            self.now += 10
            check = dict(subject="guide A", check="captions", width=360, digest=release*64)
            self.call("manifest", version=2, release=release, items=[dict(check, learn=bind)])
            file.write_text(json.dumps([dict(check, id=self.gid, release=release, origin="local",
                                             event_id=release, observed_at=self.now, widths=[175, width])]))
            result = goal_runner.tick(self.owner, source=file)
            self.assertFalse(result["failed"])
        self.assertEqual(len(result["proposals"]), 1)
        p = self.call("review")["proposals"][0]
        self.assertEqual(p["payload"]["replay"]["widths"], [420, 351])
        self.assertFalse(self.context()["text"])
        self.call("approve", proposal=p["id"])
        self.assertIn("captions", self.context()["text"])
        self.assertIn("360", str(self.call("evaluate", "next", proposal=p["id"],
                                          observed=bind["when"], exception_present=False)["how"]))
        self.now += 3
        self.call("receipt", release="b", origin="local", event_id="regress", observed_at=self.now,
                  result="fail", **check)
        self.assertFalse(self.context()["text"])
        self.now += 3
        self.call("receipt", release="b", origin="local", event_id="fixed", observed_at=self.now,
                  result="pass", **check)
        self.assertFalse(self.context()["text"])
        self.s.forget(src, hard=True)
        self.assertFalse(self.call("review")["proposals"])

    def test_dream_owner_only_and_backup_delivery_stopped(self):
        import contextlib
        import io
        from teresis import MemoryStore, cli, dream
        self.choice("one")
        self.choice("two")
        self.call("learn")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["dream", "--db", str(self.path), "--scope", self.scope]), 0)
        self.assertIn("public guide", out.getvalue())
        self.assertNotIn("public guide", str(dream.digest(self.s, scope=self.scope)))
        self.call("approve", proposal=self.call("review")["proposals"][0]["id"])
        backup = str(self.path) + ".copy"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["backup", "--db", str(self.path), "--out", backup]), 0)
        with MemoryStore(backup, embedder=None) as copied:
            self.assertFalse(copied.project(self.scope).goal("context", id=self.gid, family="public guide")["text"])
        self.assertIn("single column", self.context()["text"])

    def test_task_bound_context_stops_after_only_that_brief_changes(self):
        self.approve()
        a, b = self.offer("Guide A"), self.offer("Guide B")
        self.assertIn("single column", self.context(task=b)["text"])
        self.call("steer", task=b, version=1, brief="Print edition")
        self.assertFalse(self.context(task=b)["text"])
        self.assertIn("single column", self.context(task=a)["text"])
        self.assertFalse(self.context(task="missing")["text"])

    def test_named_hermes_feedback_changes_only_that_clients_guidance(self):
        from teresis.hermes import TeresisMemoryProvider
        p = self.approve()
        client = TeresisMemoryProvider({"db_path": str(self.path), "scope": self.scope, "client": "first",
                                        "goal_id": self.gid, "goal_family": "public guide"})
        client.initialize("one", hermes_home=str(self.path.parent))
        self.addCleanup(client.shutdown)
        self.assertIn("single column", client.prefetch("continue"))
        self.assertIn(p["id"], client.handle_tool_call("memory_why", {}))
        client.handle_tool_call("memory_feedback", {"outcome": "wrong_here", "id": p["sources"][0]["id"]})
        self.assertNotIn("single column", client.prefetch("continue"))
        self.assertIn("single column", self.context()["text"])
        clients.revoke(self.s, "first", self.scope)
        self.assertNotIn(self.gid, client.handle_tool_call("memory_why", {}))

    def test_opted_out_arrival_cannot_be_backfilled_after_capture_resumes(self):
        import json
        src = self.s.remember("Phone guides", scope=self.scope).id
        definition = dict(source=src, family="public guide", when="Mobile preview")
        key = dict(subject="introduction", check="captions", width=360)
        self.call("manifest", version=2, release="a", items=[dict(key, digest="a"*64, learn=definition)])
        self.call("edit", version=2, learning=False)
        path = self.path.parent / "batch"
        path.write_text(json.dumps([dict(key, id=self.gid, digest="a"*64, release="a", event_id="a",
                                         observed_at=self.now, origin="ci", widths=[430])]))
        goal_runner.ingest(self.owner, path)
        self.call("edit", version=3, learning=True)
        goal_runner.tick(self.owner)
        self.now += 1
        self.call("manifest", version=4, release="b", items=[dict(key, digest="b"*64, learn=definition)])
        self.call("receipt", **key, release="b", digest="b"*64, result="pass", event_id="b",
                  observed_at=self.now, origin="ci", measured=340)
        self.assertFalse(self.call("learn")["created"])
        self.assertFalse(self.call("review")["samples"])

    def test_preview_all_formats_only_for_owner_and_current_brief(self):
        p = self.approve()
        previews = self.call("preview", family="public guide", budget=300)
        self.assertEqual(previews["proposals"], [p["id"]])
        self.assertEqual(set(previews["variants"]), {"standard", "compact", "example", "contrast"})
        self.assertIn("card grid", previews["variants"]["contrast"]["text"])
        self.assertNotIn("card grid", previews["variants"]["standard"]["text"])
        self.assertIn("dashboard", previews["variants"]["compact"]["text"])
        self.assertEqual(previews["variants"]["standard"]["text"], self.context()["text"])
        with self.assertRaises(PermissionError):
            self.call("preview", "first", family="public guide")
        self.assertEqual(self.context()["variant"], "standard")
        self.assertEqual(self.call("preview", family="print")["proposals"], [])

    def test_ambiguous_comparison_has_one_dismissible_question(self):
        self.choice("a")
        self.choice("b", selected="card grid", alternative="single column")
        self.call("learn")
        proposal = self.call("review")
        self.assertFalse(proposal["proposals"])
        self.assertEqual(len(proposal["questions"]), 1)
        self.call("dismiss", question=proposal["questions"][0]["id"])
        self.assertFalse(self.call("review")["questions"])
        self.assertFalse(self.context()["text"])

    def test_uncertainty_and_sources_are_bounded_after_replay(self):
        for i in range(13):
            self.choice(str(i))
        self.call("learn")
        p = self.call("review")["proposals"][0]
        self.assertIn("interval", p["payload"])
        self.assertEqual(p["payload"]["replayed"], p["tasks"])
        self.call("approve", proposal=p["id"])
        self.assertLessEqual(len(self.context()["references"][0]["sources"]), 8)

    def test_project_switches_pause_computation_capture_and_delivery_independently(self):
        self.approve()
        self.owner.goal("settings", compute=False, capture=False)
        self.assertTrue(self.context()["text"])
        with self.assertRaises(ValueError):
            self.choice("ignored")
        self.owner.goal("settings", capture=True)
        self.choice("again")
        self.assertFalse(goal_runner.tick(self.owner)["proposals"])
        self.owner.goal("settings", compute=True, delivery=False)
        self.assertTrue(goal_runner.tick(self.owner)["proposals"])
        self.assertFalse(self.context()["text"])
        with self.assertRaises(PermissionError):
            self.call("settings", "next", delivery=True)
        self.owner.goal("settings", delivery=True)
        self.assertTrue(self.context()["text"])
        self.assertNotIn("ignored", str(self.call("review")["samples"]))

    def test_concurrent_learner_and_changed_evidence_discard_old_result(self):
        from unittest.mock import patch
        from teresis import MemoryStore
        from teresis.learning import evidence
        self.choice("one")
        self.choice("two")
        original = evidence.draft
        peer = MemoryStore(self.path, clock=lambda: self.now, embedder=None)
        self.addCleanup(peer.close)
        other = peer.project(self.scope)
        def during_review(project, goal):
            result = original(project, goal)
            self.assertFalse(other.goal("learn", id=self.gid)["created"])
            other.goal("edit", id=self.gid, version=2, outcome="New responsibility")
            return result
        with patch.object(evidence, "draft", side_effect=during_review):
            self.assertTrue(self.call("learn")["stale"])
        self.assertFalse(self.call("review")["proposals"])
        self.assertFalse(self.call("learn")["created"])

    def test_named_resume_packs_the_bound_family_without_claiming_work(self):
        from teresis.mcp import Server
        self.approve()
        task = self.s.remember("Draft guide B", scope=self.scope).id
        self.handoff("offer_review", "editor", task)
        self.call("link", task=task, family="public guide")
        peer = Server(self.s, self.scope, client="next")
        text, info = peer.call_tool("memory_resume", {})
        self.assertIn("single column", text)
        self.assertEqual(info["next"]["action"], "accept")
        self.assertIsNone(info["goals"][0]["tasks"][0]["owner"])
        self.call("steer", task=task, version=1, brief="Print")
        self.assertNotIn("single column", peer.call_tool("memory_resume", {})[0])

    def test_owner_bound_family_overrides_an_obsolete_host_hint(self):
        self.approve()
        task = self.s.remember("Arrange dashboard panels", scope=self.scope).id
        self.handoff("offer_review", "editor", task)
        self.call("link", task=task, family="dashboard")
        self.assertFalse(self.context(task=task)["text"])
