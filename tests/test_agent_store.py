import multiprocessing
from pathlib import Path
import random
import tempfile
import unittest

try:
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


def increment(path, name):
    with AgentStore(path) as store:
        done = 0
        for attempt in range(1000):
            state = store.sync(name)
            key = f"{name}-{attempt}"
            try:
                if state.pending:
                    store.acknowledge(key, name, version=max(state.head, state.receipt))
                    continue
                read = store.observe(key, name, ["count"], version=max(state.head, state.receipt))
                value = int(store.get("count", at=read.revision).text)
                store.publish(key + "-write", name, [Entry("count", str(value + 1))], receipt=read.revision)
            except ValueError as exc:
                if not any(part in str(exc) for part in ("pending", "changed")):
                    raise
                continue
            done += 1
            if done == 12:
                return
        raise RuntimeError("retry limit")


def crash_writer(path, replies):
    with AgentStore(path) as store:
        for i in range(100):
            result = store.write(str(i), [Entry("x", str(i)), Entry("y", str(i))])
            replies.send((i, result.revision))


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "project.agent"
        self.store = self.open()

    def open(self, branch="main"):
        store = AgentStore(self.path, branch=branch)
        self.addCleanup(store.close)
        return store

    def test_timeline_uses_live_keys_not_search_or_insertion_order(self):
        db = self.store
        seed = db.write("seed", [Entry("deploy/late", "2024-03-01\nRelease"),
                                 Entry("deploy/early", "2024-02-28"),
                                 Entry("deployments/other", "unrelated"),
                                 Entry("deploy/same", "2024-03-01\nRetry")])
        summary = db.timeline("deploy")
        self.assertEqual(summary.revision, seed.revision)
        self.assertEqual((summary.count, summary.days), (3, 2))
        self.assertEqual((summary.first.id, summary.last.id), (seed.ids[1], seed.ids[3]))
        self.assertEqual([x.key for x in summary.events], ["deploy/early", "deploy/late", "deploy/same"])
        feb = db.timeline("deploy", start="2024-02-01", end="2024-03-01")
        self.assertEqual((feb.count, feb.days, feb.first.date), (1, 0, "2024-02-28"))
        none = db.timeline("deploy", end="2024-02-28")
        self.assertEqual((none.count, none.days, none.first, none.last, none.events), (0, None, None, None, []))
        db.fork("fork", "audit")
        db.write("correct", [Entry("deploy/early", "2024-02-29"), Entry("deploy/late", erase=True)])
        self.assertEqual(db.timeline("deploy").days, 1)
        self.assertEqual(db.timeline("deploy", at=seed.revision).days, 2)
        self.assertEqual(self.open("audit").timeline("deploy").days, 2)
        db.checkpoint()
        self.assertEqual(self.open().timeline("deploy").first.date, "2024-02-29")

    def test_interval_preserves_direction_sources_and_branch_visibility(self):
        from teresis.agent_mcp import AgentServer

        db = self.store
        left, right = "review/start", "release/end"
        source = db.write("base", [Entry("input", "confirmed")])
        old = db.write("events", [Entry(left, "2024-02-28\nReady"), Entry(right, "2024-03-01", source.ids)])
        span = db.interval(left, right)
        self.assertEqual((span.revision, span.start.id, span.end.id, span.days), (old.revision, *old.ids, 2))
        self.assertEqual(db.interval(right, left).days, -2)
        self.assertEqual(db.interval(right, right).days, 0)
        db.fork("fork", "release")
        db.write("change", [Entry(left, "2024-03-04")])
        db.checkpoint()
        self.assertEqual(self.open("release").interval(left, right).days, 2)
        server = AgentServer(db, "review")
        args = dict(start_key=left, end_key=right)
        result = server.call_tool("memory_interval", args)[1]
        self.assertEqual(result["days"], -3)
        self.assertEqual(result["end"], dict(id=old.ids[1], key=right, date="2024-03-01"))
        self.assertEqual(db.sync("review").receipt, 0)
        db.write("invalidate", [Entry("input", "unconfirmed")])
        with self.assertRaises(ValueError):
            server.call_tool("memory_interval", args)
        db.compact(keep_revisions=5)
        self.assertEqual(db.interval(left, right, at=old.revision).days, 2)
        for invalid in ("1900-02-29", "2024-01-01 suffix", "2024-06", "2022-09-29T00:00Z"):
            db.write("bad-" + invalid, [Entry(right, invalid)])
            with self.assertRaises(ValueError):
                db.interval(left, right)

    def test_timeline_mcp_is_a_preview(self):
        from teresis.agent_mcp import AgentServer

        db = self.store
        server = AgentServer(db, "review")
        args = {"scope": "run", "start": "2025-01-01"}
        result = db.write("save", [Entry("run/1", "2025-03-22\nDetails")])
        summary = server.call_tool("memory_timeline", args)[1]
        self.assertEqual(summary["events"], [dict(id=result.ids[0], key="run/1", date="2025-03-22")])
        self.assertEqual(summary["days"], 0)
        self.assertEqual(db.sync("review").receipt, 0)
        for key, value in (("start", None), ("start", ""), ("end", "2024-02-30"), ("at", 0), ("k", 2)):
            with self.assertRaises(ValueError):
                server.call_tool("memory_timeline", {**args, key: value})

    def test_timeline_diff_groups_replacements_by_key_and_obeys_date_bounds(self):
        from teresis.agent_mcp import AgentServer

        db = self.store
        db.write("orphan", [Entry("log/a", "2023-12-30")])
        first = db.write("base", [Entry("log/a", "2024-02-29"), Entry("log/b", "2024-02-14"),
                                  Entry("log/c", "2024-02-18"), Entry("log/d", "2024-03-10")])
        db.fork("child", "audit")
        new = db.write("fix", [Entry("log/a", "2024-03-01"), Entry("log/b", "2024-02-14\ncorrected"),
                               Entry("log/c", erase=True), Entry("log/d", "2024-02-25"),
                               Entry("log/e", "2024-03-11"), Entry("logs/a", "other")])
        self.assertIsNone(db.timeline("log").delta)
        self.assertEqual(db.timeline("log", since=new.revision).delta.changes, [])
        delta = db.timeline("log", since=first.revision).delta
        self.assertEqual((delta.added, delta.removed, delta.corrected), (1, 1, 3))
        self.assertEqual(self.open("audit").timeline("log", since=first.revision + 1).delta.changes, [])
        cutoff = db.compact(keep_revisions=3)
        self.assertEqual(cutoff, first.revision)
        args = dict(scope="log", start="2024-02-01", end="2024-03-01", since=first.revision)
        result = db.timeline(**args)
        self.assertEqual(result.count, 2)
        changes = result.delta
        self.assertEqual((changes.added, changes.removed, changes.corrected), (1, 2, 1))
        self.assertEqual([(c.before.id if c.before else 0, c.now.id if c.now else 0) for c in changes.changes],
                         [(first.ids[0], 0), (first.ids[1], new.ids[1]), (first.ids[2], 0), (0, new.ids[3])])
        out = AgentServer(db, "reader").call_tool("memory_timeline", args)[1]
        self.assertEqual(out["delta"]["changes"][1]["now"]["id"], new.ids[1])
        self.assertEqual(out["delta"]["since"], first.revision)
        for invalid in (True, 0, -1, "1", 1, new.revision+1):
            with self.assertRaises(ValueError):
                db.timeline("log", since=invalid)
        with self.assertRaises(ValueError):
            db.timeline("log", at=first.revision, since=new.revision)

    def test_timeline_diff_counts_all_changes_even_when_the_list_cannot_fit(self):
        db = self.store
        old = db.write("seed", [Entry("a", "source")])
        added = db.write("events", [Entry(f"runs/{i}", "2024-05-01", old.ids) for i in range(101)])
        changes = db.timeline("runs", since=old.revision).delta
        self.assertEqual((changes.added, changes.changes), (101, None))
        db.write("correct", [Entry("a", "changed")])
        changes = db.timeline("runs", since=added.revision).delta
        self.assertEqual((changes.removed, changes.corrected, changes.changes), (101, 0, None))
        db.write("invalid", [Entry("runs/x", "missing day")])
        before = db.timeline("other").revision
        db.write("erase", [Entry("runs/x", erase=True)])
        with self.assertRaises(ValueError):
            db.timeline("runs", since=before)

    def test_timeline_matches_python_across_edits_and_ranges(self):
        from datetime import date, timedelta

        rng = random.Random(4871)
        current, snapshots = {}, []
        epoch = date(1980, 1, 1)
        for n in range(150):
            key = f"log/{rng.randrange(45):02d}"
            when = epoch + timedelta(days=rng.randrange(16000))
            remove = rng.random() < .2
            result = self.store.write(str(n), [Entry(key, "" if remove else when.isoformat(), erase=remove)])
            if remove:
                current.pop(key, None)
            else:
                current[key] = (when, key, result.ids[0])
            snapshots.append((result.revision, sorted(current.values())))
        self.store.checkpoint()
        db = self.open()
        rng.shuffle(snapshots)
        for rev, expected in snapshots:
            for _ in range(3):
                start, end = sorted(rng.sample(range(16000), 2))
                lo, hi = (epoch + timedelta(days=d) for d in (start, end))
                events = [e for e in expected if lo <= e[0] < hi]
                earlier, prior = rng.choice(snapshots)
                earlier = min(rev, earlier)
                before = expected if earlier == rev else prior
                result = db.timeline("log", at=rev, start=lo.isoformat(), end=hi.isoformat(), since=earlier)
                self.assertEqual(result.count, len(events))
                self.assertEqual(result.days, (events[-1][0]-events[0][0]).days if events else None)
                if events:
                    self.assertEqual((result.first.id, result.last.id), (events[0][2], events[-1][2]))
                if len(events) <= 20:
                    self.assertEqual([e.id for e in result.events], [e[2] for e in events])
                prior_ids = {k: i for d, k, i in before if lo <= d < hi}
                ids = {k: i for _, k, i in events}
                changes = sorted(k for k in ids.keys() | prior_ids.keys() if ids.get(k) != prior_ids.get(k))
                diff = result.delta
                self.assertEqual(diff.added, len(ids.keys() - prior_ids.keys()))
                self.assertEqual(diff.removed, len(prior_ids.keys() - ids.keys()))
                self.assertEqual(diff.corrected, len(changes) - diff.added - diff.removed)
                if len(changes) <= 20:
                    self.assertEqual([(c.before.id if c.before else None, c.now.id if c.now else None)
                                      for c in diff.changes], [(prior_ids.get(k), ids.get(k)) for k in changes])
                else:
                    self.assertIsNone(diff.changes)

    def test_timeline_refreshes_from_another_writer_and_recovers_from_invalid_input(self):
        db = self.store
        writer = self.open()
        initial = writer.write("seed", [Entry("log/b", "2024-06-05"), Entry("log/c", "2024-06-12")])
        self.assertEqual(db.timeline("log").count, 2)
        writer.write("bad", [Entry("log/a", "pending")])
        with self.assertRaises(ValueError):
            db.timeline("log")
        writer.write("correct", [Entry("log/a", "2024-06-01"), Entry("log/c", erase=True),
                                 Entry("log/d", "2024-06-03"), Entry("log/z", "2024-06-04")])
        result = db.timeline("log", since=initial.revision)
        self.assertEqual([e.key for e in result.events], ["log/a", "log/d", "log/z", "log/b"])
        self.assertEqual((result.delta.added, result.delta.removed), (3, 1))
        self.assertEqual([e.key for e in db.timeline("log", at=initial.revision).events], ["log/b", "log/c"])

    def test_timeline_rejects_invalid_collection_and_intervals(self):
        db = self.store
        for raw in ("2023-02-29", "2024-13-15", "0000-01-01", "2024-01-32", "2024-03-1",
                    "2024/03/20", "2024-03-12Z", "2024-03-12 another date", "no date"):
            db.write("bad" + raw, [Entry("events/a", raw)])
            with self.assertRaises(ValueError):
                db.timeline("events", start="2025-01-01")
            with self.assertRaises(ValueError):
                db.timeline("other", end=raw)
        for scope in ("", " ", "events/", "/scope", "events//scope", "abc\0a"):
            with self.assertRaises(ValueError):
                db.timeline(scope)
        with self.assertRaises(ValueError):
            db.timeline("other", start="2024-01-01", end="2024-01-01")
        with self.assertRaises(ValueError):
            db.timeline("other", start="2024-01-01", end="2023-01-01")
        self.assertEqual(db.timeline("other").count, 0)

    def test_timeline_invalidations_compaction_and_evidence_limits(self):
        db = self.store
        source = db.write("seed", [Entry("upstream", "confirmed")]).ids[0]
        db.write("downstream", [Entry("confirmed/publish", "2025-04-01", [source])])
        old = db.timeline("confirmed")
        self.assertEqual(old.count, 1)
        db.write("edit", [Entry("upstream", "disputed")])
        self.assertEqual(db.timeline("confirmed").count, 0)
        rev = db.write("more", [Entry(f"confirmed/{n}", f"2024-01-{n:02d}") for n in range(1, 25)])
        db.write("last", [Entry("confirmed/10", "2024-03-01")])
        db.compact(keep_revisions=2)
        with self.assertRaises(ValueError):
            db.timeline("confirmed", at=old.revision)
        result = db.timeline("confirmed")
        self.assertEqual((result.count, result.days, result.events), (24, 60, None))
        self.assertEqual(result.last.key, "confirmed/10")
        self.assertEqual(db.timeline("confirmed", at=rev.revision).days, 23)
        self.assertEqual(result.first.id, rev.ids[0])
        self.assertEqual(db.get(result.last.key, at=result.revision).id, result.last.id)

    def test_conversation_uses_same_session_and_snapshot_after_compaction(self):
        db = self.store
        db.write("stale", [Entry("chat/0", "user: obsolete")])
        initial = db.write("setup", [Entry("chat/0", "user: Please use the orange one."),
                                     Entry("other/0", "user: Hidden message."),
                                     Entry("chat/1", "assistant: The sample color is apricot.")])
        db.fork("fork", "child")
        child = self.open("child")
        changed = db.write("changed", [Entry("chat/0", "user: The blue one.")])
        db.checkpoint()
        q = "What is my sample color?"

        def ids(store, **kwargs):
            return [p.id for p in store.conversation(q, speaker_first=True, **kwargs)]

        self.assertEqual([p.id for p in db.passages(q)], [initial.ids[2]])
        self.assertEqual([p.id for p in db.conversation(q)], [initial.ids[2], changed.ids[0]])
        self.assertEqual(ids(child), [initial.ids[0], initial.ids[2]])
        self.assertEqual(ids(db), [changed.ids[0], initial.ids[2]])
        compacted = self.open()
        self.assertEqual(compacted.compact(keep_revisions=4), initial.revision)
        self.assertEqual(ids(compacted, at=initial.revision), [initial.ids[0], initial.ids[2]])
        compacted.write("delete", [Entry("chat/0", erase=True)])
        self.assertEqual(ids(compacted), [initial.ids[2]])

    def test_conversation_is_local_and_keeps_a_bounded_receipt_free_preview(self):
        from teresis.agent_mcp import AgentServer

        class Offline:
            name = "unused"

            def embed(self, _):
                raise AssertionError("no encoder is needed for conversation search")

        note = "2024-02-29 user: I launched the café yesterday."
        self.store.write("seed", [Entry("session/12", note)])
        with AgentStore(self.path, embedder=Offline()) as db:
            server = AgentServer(db, "planner")
            args = dict(query="When did I launch the café?")
            result = server.call_tool("memory_conversation", args)[1]["passages"]
            self.assertEqual(result[0]["text"], note)
            self.assertEqual(db.sync("planner").receipt, 0)
            for invalid in (dict(query=""), dict(query=False), dict(budget=True), dict(speaker_first=1),
                            dict(k=0), dict(k=True), dict(budget=4097), dict(at=1), dict(prefer_complete=True)):
                with self.assertRaises(ValueError):
                    server.call_tool("memory_conversation", {**args, **invalid})
            for budget in range(1, len(note.encode())):
                out = db.conversation(budget=budget, **args)
                self.assertLessEqual(sum(len(p.text.encode()) for p in out), budget)

    def test_conversation_matches_independent_reference_across_edits_and_retained_views(self):
        from bench.reasoning.retrieval import compare

        rng = random.Random(6127)
        db = self.store
        items = list(range(200))
        positions = list(range(len(items)))
        rng.shuffle(positions)
        groups = [i // 10 for i in items]
        roles = ["user" if not i % 2 else "assistant" for i in items]
        keys = [f"project/{groups[i]}/{i % 10}" for i in items]
        indices = {key: i for i, key in enumerate(keys)}

        def entry(i):
            topic = rng.choice(("sprint planning", "incident", "postmortem", "maintenance"))
            return Entry(keys[i], f"2024-04-12 {roles[i]}: {topic} number {i}")

        initial = db.write("seed", [entry(i) for i in positions])
        mutations = [Entry(keys[i], erase=True) if i % 3 else entry(i) for i in positions[:80]]
        changed = db.write("change", mutations)
        db.checkpoint()
        db.compact(keep_revisions=3)
        for at in (initial.revision, changed.revision, initial.revision):
            records = [db.get(key, at=at) for key in keys]
            visible = [role if r.id else "" for role, r in zip(roles, records)]
            for q in ("What did I say about the incident?", "What did you suggest for the sprint?",
                      "maintenance", "What were our plans?", "number", "nonsense"):
                pool = [(indices[h.key], h.score) for h in db.recall(q, k=50, at=at)]
                orders = dict(compare(pool, visible, groups, q))
                for name in ("pair", "both"):
                    for k in (1, 8, 20):
                        results = db.conversation(q, k=k, at=at, speaker_first=name == "both")
                        self.assertEqual([p.id for p in results], [records[i].id for i in orders[name][:k]])

    def test_work_receipts_scope_and_lifecycle(self):
        db = self.store
        start = db.write("initial", [Entry(p, p) for p in ("a/x", "b/y", "a/z", "root")])
        self.assertEqual(db.suggest("a/x"), [])
        for keys in (["a/x", "a/x"], ["absent"], []):
            with self.assertRaises(ValueError):
                db.work("invalid", "reader", keys, version=start.revision)
        with self.assertRaises(ValueError):
            db.work("stale", "reader", ["a/x"], version=0)
        args = ("first", "reader", ["a/x", "b/y"])
        first = db.work(*args, version=start.revision)
        self.assertEqual(self.open().work(*args, version=start.revision).revision, first.revision)
        self.assertEqual(db.suggest("a/x", at=start.revision), [])
        self.assertEqual(db.suggest("a/x", k=0), [])
        next_read = db.work("next", "reader", ["a/z"], version=first.revision)
        db.work("last", "reader", ["root"], version=next_read.revision)
        hits = db.suggest("a/x")
        self.assertEqual([(h.key, h.exact, h.depth) for h in hits],
                         [("b/y", True, 1), ("a/z", False, 1), ("root", False, 0)])
        self.assertEqual(hits[0].support, 1)
        self.assertEqual(db.suggest("a/new")[0].key, "a/z")
        edit = self.open().write("edit", [Entry("b/y", "new")])
        self.assertEqual(db.suggest("a/x")[0].id, edit.ids[0])
        self.assertEqual(db.sync("reader").pending[0].before, first.ids[1])
        with self.assertRaisesRegex(ValueError, "pending"):
            db.work("pending", "reader", ["b/y"], version=edit.revision)
        db.write("drop", [Entry("b/y", erase=True)])
        db.write("recreate", [Entry("b/y", "newer")])
        db.checkpoint()
        db.compact(keep_revisions=7)
        self.assertNotIn("b/y", [h.key for h in db.suggest("a/x")])
        self.assertEqual(db.suggest("a/x", at=first.revision)[0].id, first.ids[1])
        self.assertEqual(db.suggest("a/x", at=edit.revision)[0].id, edit.ids[0])
        db.compact(keep_revisions=1)
        self.assertEqual(db.suggest("a/x"), [])
        with self.assertRaisesRegex(ValueError, "expired"):
            db.suggest("a/x", at=first.revision)

    def test_work_frozen_ancestry_dependencies_and_merge(self):
        db = self.store
        db.write("seed", [Entry(p, p) for p in ("a", "b", "c")])
        db.write("claim", [Entry("derived", "old", [1])])
        db.work("base", "user", ["a", "derived"], version=2)
        fork = db.fork("fork", "child")
        child = self.open("child")
        db.work("later", "user", ["a", "c"], version=3)
        child.work("local", "other", ["a", "b"], version=fork.revision)
        child.fork("nested", "grandchild")
        db.write("revise", [Entry("a", "changed")])
        self.assertEqual([h.key for h in db.suggest("a")], ["c"])
        self.assertEqual([h.key for h in self.open("grandchild").suggest("a")], ["b", "derived"])
        db.merge("merge", "child")
        self.assertEqual([h.key for h in db.suggest("a")], ["c"])
        db.compact(keep_revisions=8)
        self.assertEqual([h.key for h in self.open("grandchild").suggest("a")], ["b", "derived"])
        self.assertEqual([h.key for h in db.suggest("a")], ["c"])

    def test_work_matches_independent_history_scan(self):
        rng = random.Random(139)
        keys = [f"{i%3}/{i%7}/{i}" for i in range(48)]
        db = self.store
        head = db.write("seed", [Entry(k, "x") for k in keys]).revision
        history = []

        def reference(key):
            # Scan the full history independently at each ancestor.
            parts = key.split("/")
            scopes = ["/".join(parts[:i]) + "/" for i in range(len(parts)-1, 0, -1)]
            result = []
            for scope in [None, *scopes, ""]:
                scores, latest = {}, {}
                age = 0
                for rev, group in reversed(history):
                    if not (key in group if scope is None else any(k.startswith(scope) for k in group)):
                        continue
                    age += 1
                    other = set(group) - {key}
                    for k in other:
                        scores[k] = scores.get(k, 0) + 1/(age*len(other))
                        latest.setdefault(k, rev)
                order = sorted(scores, key=lambda k: (-scores[k], -latest[k], keys.index(k)))
                result.extend(k for k in order if k not in result)
            return result

        for i in range(100):
            group = rng.sample(keys, rng.randint(1, 9))
            head = db.work(str(i), "reader", group, version=head).revision
            history.append((head, group))
            key, k = rng.choice(keys+["0/3/new", "cold"]), rng.randrange(20)
            self.assertEqual([h.key for h in db.suggest(key, k=k)], reference(key)[:k])
            if i == 50:
                db.compact(keep_revisions=17)
                history = history[-17:]

    def test_lost_replies_and_corrections(self):
        s = self.store
        first = s.write("start", [Entry("city", "Oslo")])
        receipt = s.observe("look", "reader", ["city", "plan"], version=first.revision).revision
        self.open().write("move", [Entry("city", "Bergen")])
        for _ in range(2):
            s = self.open()
            state = s.sync("reader")
            self.assertEqual(state.pending[0].now.text, "Bergen")
            with self.assertRaisesRegex(ValueError, "pending"):
                s.publish("lost", "reader", [Entry("plan", "Oslo")], receipt=receipt)
        s.write("move2", [Entry("city", "Paris")])
        with self.assertRaisesRegex(ValueError, "changed"):
            s.acknowledge("ack", "reader", version=state.head)
        read = s.acknowledge("ack", "reader", version=s.sync("reader").head)
        with self.assertRaisesRegex(ValueError, "expired"):
            s.publish("lost", "reader", [Entry("plan", "Oslo")], receipt=receipt)
        entry = Entry("plan", "Paris", inputs=[s.get("city").id])
        s.write("unrelated", [Entry("weather", "cloudy")])
        result = s.publish("save", "reader", [entry], receipt=read.revision)
        s.write("later", [Entry("city", "Rome")])
        retry = self.open().publish("save", "reader", [entry], receipt=read.revision)
        self.assertEqual((result.revision, result.ids), (retry.revision, retry.ids))
        self.assertFalse(s.get("plan").id)
        changes = {c.key: c for c in s.sync("reader").pending}
        self.assertEqual(set(changes), {"city", "plan"})
        self.assertEqual(changes["plan"].causes[0].now.text, "Rome")
        with self.assertRaisesRegex(ValueError, "reused"):
            s.write("save", [Entry("plan", "different")])

    def test_absence_and_unseen_writes(self):
        s = self.store
        v = s.observe("look", "a", ["x"], version=0)
        self.assertEqual(v.ids, [0])
        with self.assertRaisesRegex(ValueError, "destination"):
            s.publish("blind", "a", [Entry("y", "yes")], receipt=v.revision)
        s.write("seen", [Entry("x", "new")])
        self.assertEqual(self.open().sync("a").pending[0].before, 0)

    def test_branch_rewind_and_merge(self):
        s = self.store
        base = s.write("base", [Entry("a", "alpha", vector=[0, 1]), Entry("b", "beta")])
        s.fork("fork", "side")
        child = self.open("side")
        c = child.write("work", [Entry("c", "conclusion", [base.ids[0]], [1, 0])])
        self.assertFalse(s.get("c").id)
        self.assertEqual([r.key for r in s.search(vector=[1, 0])], ["a"])
        s.write("other", [Entry("b", "delta")])
        merged = s.merge("merge", "side")
        self.assertEqual(s.get("c").id, c.ids[0])
        self.assertEqual(s.search("conclusion", vector=[1, 0])[0].key, "c")
        s.write("cascade", [Entry("a", erase=True)])
        self.assertFalse(s.search("conclusion", vector=[1, 0]))
        self.assertEqual(self.open().get("c", at=merged.revision).text, "conclusion")
        self.assertEqual(child.get("a").text, "alpha")
        with self.assertRaisesRegex(ValueError, "merged"):
            child.write("again", [Entry("z", "more")])

    def test_conflicting_merge_and_atomic_batch(self):
        s = self.store
        old = s.write("old", [Entry("x", "old")]).ids[0]
        s.fork("fork", "test")
        self.open("test").write("child", [Entry("result", "ok", [old]), Entry("new", "other")])
        s.write("changed", [Entry("x", "current")])
        with self.assertRaisesRegex(ValueError, "dependency"):
            s.merge("merge", "test")
        self.assertFalse(s.get("new").id)
        for bad in (Entry("z", "bad", [old]), Entry("z", "bad", vector=[float("nan")]),
                    Entry("z", "bad", [s.get("x").id])):
            with self.assertRaises(ValueError):
                s.write("bad", [Entry("x", "partial"), bad])
        self.assertEqual(self.open().get("x").text, "current")

    def test_every_torn_final_frame_and_corruption(self):
        s = self.store
        s.write("one", [Entry("a", "A")])
        boundary = self.path.stat().st_size
        s.write("two", [Entry("b", "B"), Entry("a", "C")])
        full = self.path.read_bytes()
        other = self.path.with_name("copy.agent")
        for cut in range(boundary, len(full)):
            other.write_bytes(full[:cut])
            with AgentStore(other) as copy:
                self.assertEqual(copy.get("a").text, "A")
                self.assertFalse(copy.get("b").id)
        with AgentStore(other) as copy:
            copy.write("replace", [Entry("b", "recovered")])
        with AgentStore(other) as copy:
            self.assertEqual(copy.get("b").text, "recovered")
        for i in (0, boundary, boundary+8, boundary+32, len(full)-1):
            damaged = bytearray(full)
            damaged[i] ^= 1
            other.write_bytes(damaged)
            with self.assertRaises(RuntimeError):
                AgentStore(other)
            self.assertEqual(other.read_bytes(), damaged)

    def test_checkpointed_prefix_and_live_tail(self):
        first, second = self.store, self.open()
        versions = []
        for batch in range(5):
            docs = [Entry(str(i), f"v{batch} a{i} item item", vector=[i, 1]) for i in range(137)]
            rev = first.write(str(batch), docs).revision
            versions.append((rev, [(r.id, r.score) for r in second.search("item a1", k=137)]))
            if batch < 4:
                self.assertEqual(second.checkpoint(), 137)
                self.assertEqual(first.checkpoint(), 0)
        reopened = self.open()
        for rev, hits in versions:
            self.assertEqual([(r.id, r.score) for r in reopened.search("item a1", at=rev, k=137)], hits)
        self.assertEqual(reopened.checkpoint(), 137)
        self.assertEqual(first.get("2").id, self.open().get("2").id)

    def test_branch_conflicts_and_multiple_hops(self):
        s = self.store
        a = s.write("a", [Entry("a", "a")]).ids[0]
        b = s.write("b", [Entry("b", "b", [a])]).ids[0]
        s.write("c", [Entry("c", "c", [b])])
        s.fork("fork", "child")
        child = self.open("child")
        child.write("d", [Entry("a", "new")])
        self.assertFalse(child.get("c").id)
        self.assertTrue(s.get("c").id)
        s.write("e", [Entry("a", "other")])
        with self.assertRaisesRegex(ValueError, "conflict"):
            s.merge("merge", "child")

    def test_nested_fork_freezes_ancestors(self):
        s = self.store
        s.write("one", [Entry("a", "alpha"), Entry("b", "original")])
        s.fork("f1", "first")
        first = self.open("first")
        first.write("two", [Entry("b", "child")])
        first.fork("f2", "second")
        s.write("three", [Entry("a", "later")])
        first.write("four", [Entry("b", "later")])
        second = self.open("second")
        self.assertEqual((second.get("a").text, second.get("b").text), ("alpha", "child"))
        second.write("five", [Entry("c", "from second")])
        first.merge("m1", "second")
        s.merge("m2", "first")
        self.assertEqual(s.get("c").text, "from second")
        self.assertEqual(s.get("a").text, "later")
        self.assertEqual(self.open("second").get("a").text, "alpha")

    def test_deep_invalidation_reports_root(self):
        s = self.store
        root = s.write("root", [Entry("a", "alpha")]).ids[0]
        left, right = s.write("both", [Entry("b", "left", [root]), Entry("c", "right", [root])]).ids
        rev = s.write("combined", [Entry("d", "combined", [left, right])]).revision
        s.observe("observe", "agent", ["d"], version=rev)
        s.write("remove", [Entry("a", erase=True)])
        delta = self.open().sync("agent").pending[0]
        self.assertEqual(delta.now.id, 0)
        self.assertEqual([(c.before, c.now.key, c.now.id) for c in delta.causes], [(root, "a", 0)])

    def test_random_history(self):
        rng = random.Random(808)
        s = self.store
        history, current = {}, {}
        for i in range(250):
            key = str(rng.randrange(50))
            erase = rng.randrange(5) == 0
            text = "" if erase else "token " + str(i)
            r = s.write(str(i), [Entry(key, text, erase=erase)])
            if erase:
                current.pop(key, None)
            else:
                current[key] = text
            history[r.revision] = dict(current)
        s = self.open()
        for rev, expected in history.items():
            actual = {r.key: r.text for r in s.search("token", k=100, at=rev)}
            self.assertEqual(actual, expected)

    def test_process_kill_after_acknowledgment(self):
        ctx = multiprocessing.get_context("spawn")
        receiver, sender = ctx.Pipe(duplex=False)
        process = ctx.Process(target=crash_writer, args=(self.path, sender))
        process.start()
        sender.close()
        confirmed = []
        try:
            for _ in range(10):
                self.assertTrue(receiver.poll(15))
                confirmed.append(receiver.recv())
        finally:
            process.kill()
            process.join(15)
            receiver.close()
        self.assertFalse(process.is_alive())
        reopened = self.open()
        for i, rev in confirmed:
            for key in ("x", "y"):
                self.assertEqual(reopened.get(key, at=rev).text, str(i))
        self.assertEqual(reopened.get("x").text, reopened.get("y").text)
        # The next call may have committed before the kill. It must be
        # safe to issue the same request in either case.
        recovered = reopened.write("10", [Entry("x", "10"), Entry("y", "10")])
        self.assertEqual(recovered.revision, 11)

    def test_process_race(self):
        self.store.write("initial", [Entry("count", "0")])
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(4) as pool:
            pool.starmap(increment, [(self.path, str(n)) for n in range(4)])
        self.assertEqual(self.store.get("count").text, "48")

    def stdio_tool(self, name, **args):
        import json
        import subprocess
        import sys

        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "memory_" + name, "arguments": args}}
        process = subprocess.run(
            [sys.executable, "-m", "teresis", "agent", "--db", str(self.path), "--session", "worker"],
            input=json.dumps(msg) + "\n", text=True, capture_output=True, check=True)
        return json.loads(process.stdout)["result"]

    def test_stdio_resolution_from_a_cited_note_survives_restart_and_retires_after_an_edit(self):
        tool = self.stdio_tool
        note, = self.store.write("seed", [Entry("chat/1", "Owner: Ari.")]).ids
        lookup = dict(scope="ops", subject="search", relations=["contact"])
        key, = tool("resolve", **lookup)["structuredContent"]["keys"]
        version = tool("sync")["structuredContent"]["version"]
        read = tool("read", request="read", version=version, keys=[key, "chat/1"])
        quote = dict(key="chat/1", id=note, text="Ari", offset=7)
        args = dict(request="claim", receipt=read["structuredContent"]["receipt"], scope="ops",
                    subject="search", relation="contact", quotes=[quote])
        invented = {**args, "quotes": [{**quote, "text": "Kai"}]}
        self.assertTrue(tool("cite", **invented)["isError"])
        saved = tool("cite", **args)["structuredContent"]
        proof = tool("resolve", **lookup)["structuredContent"]
        self.assertEqual((proof["value"], proof["inputs"]), ("Ari", saved["saved"]+[note]))
        self.assertEqual(proof["steps"][0]["reports"], [quote])
        self.store.write("edit", [Entry("chat/1", "Owner: Kai.")])
        self.assertEqual(tool("cite", **args)["structuredContent"], saved)
        self.assertEqual(tool("resolve", **lookup)["structuredContent"]["status"], "missing")
        self.assertIn(key, {r["now"]["key"] for r in tool("sync")["structuredContent"]["corrections"]})

    def test_stdio_corrected_interval_cannot_be_published_with_an_old_receipt(self):
        tool = self.stdio_tool
        left, right = "rollout/start", "rollout/end"
        old = self.store.write("seed", [Entry(left, "2024-02-28"), Entry(right, "2024-03-01"),
                                        Entry("ops/0", "user: Where are the rollout dates?"),
                                        Entry("ops/1", "assistant: Check the two saved keys.")])
        lead = tool("conversation", query="What did you say about rollout dates?", k=1, speaker_first=True)
        self.assertEqual(lead["structuredContent"]["passages"][0]["key"], "ops/1")
        args = dict(start_key=left, end_key=right)
        preview = tool("interval", **args)["structuredContent"]
        self.assertEqual(preview["days"], 2)
        state = tool("sync")["structuredContent"]
        self.assertEqual(state["receipt"], 0)
        read = tool("read", request="observe", version=state["version"], keys=[left, right, "duration"])
        fixed = self.store.write("correct", [Entry(right, "2024-02-29")])
        save = dict(request="wrong", key="duration", text="2 days", inputs=old.ids[:2],
                    receipt=read["structuredContent"]["receipt"])
        self.assertTrue(tool("publish", **save)["isError"])
        changes = tool("timeline", scope="rollout", since=preview["revision"])["structuredContent"]
        self.assertEqual(changes["delta"]["corrected"], 1)
        self.assertEqual(changes["delta"]["changes"][0]["now"]["id"], fixed.ids[0])
        self.assertEqual(tool("interval", **args)["structuredContent"]["days"], 1)
        sync = tool("sync")["structuredContent"]
        self.assertEqual(sync["corrections"][0]["now"]["id"], fixed.ids[0])
        ack = tool("ack", request="accept", version=sync["version"])["structuredContent"]
        save.update(request="fixed", text="1 day", inputs=[old.ids[0], fixed.ids[0]], receipt=ack["receipt"])
        self.assertFalse(tool("publish", **save)["isError"])
        self.assertEqual(self.store.get("duration").text, "1 day")
        self.store.write("remove", [Entry(left, erase=True)])
        self.assertEqual(self.store.get("duration").id, 0)
        self.assertTrue(tool("interval", **args)["isError"])

    def test_stdio_lost_correction_and_idempotence(self):
        tool = self.stdio_tool
        self.store.write("seed", [Entry("city", "Oslo")])
        self.assertEqual(tool("find", query="oslo")["structuredContent"]["keys"], ["city"])
        preview = tool("passages", query="oslo")["structuredContent"]["passages"]
        self.assertEqual(preview, [dict(key="city", id=1, text="Oslo", offset=0, source_bytes=4)])
        self.assertEqual(tool("passages", query="oslo", prefer_complete=True)["structuredContent"]["passages"],
                         preview)
        self.assertEqual(tool("conversation", query="oslo")["structuredContent"]["passages"], preview)
        self.assertEqual(tool("timeline", scope="events")["structuredContent"]["count"], 0)
        self.assertTrue(tool("passages", query="oslo", prefer_complete="false")["isError"])
        self.assertTrue(tool("find", query="oslo", prefer_complete=True)["isError"])
        self.assertEqual(tool("sync")["structuredContent"]["receipt"], 0)
        first = tool("read", request="observe", version=1, keys=["city", "plan"])["structuredContent"]
        self.store.write("move", [Entry("city", "Bergen")])
        args = dict(request="plan-1", key="plan", text="use Oslo", receipt=first["receipt"], inputs=[])
        self.assertTrue(tool("publish", **args)["isError"])
        sync = tool("sync")["structuredContent"]
        self.assertEqual(sync["corrections"][0]["now"]["text"], "Bergen")
        self.assertEqual(tool("sync")["structuredContent"], sync)
        ack = tool("ack", request="accept", version=sync["version"])["structuredContent"]
        self.assertTrue(tool("publish", **args)["isError"])
        args.update(request="plan-2", text="use Bergen", receipt=ack["receipt"], inputs=[2])
        response = tool("publish", **args)
        self.assertFalse(response["isError"])
        self.assertEqual(response, tool("publish", **args))
        self.assertTrue(tool("publish", **dict(args, session="other"))["isError"])

        version = tool("sync")["structuredContent"]["version"]
        learned = tool("work", request="task", version=version, keys=["city", "plan"])
        self.assertFalse(learned["isError"])
        self.assertEqual(tool("suggest", key="city")["structuredContent"]["suggestions"][0]["key"], "plan")

    def test_native_passages_need_no_model(self):
        class Offline:
            name = "offline"

            def embed(self, _):
                raise AssertionError("unexpected model call")

        text = "No news. " * 50 + "Café Zürich opens on Monday. " + "No news. " * 50
        db = self.store
        old = db.write("seed", [Entry("cafe", text)]).revision
        db.fork("fork", "branch")
        db.write("change", [Entry("cafe", "The cafe is closed.")])
        db.checkpoint()
        with AgentStore(self.path, embedder=Offline()) as other:
            hit = other.passages("cafe zurich", budget=32, at=old)[0]
            self.assertEqual(other.passages("cafe zurich", budget=32, at=old, prefer_complete=True)[0].id,
                             hit.id)
            self.assertEqual(hit.text, "Café Zürich opens on Monday.")
            self.assertEqual(hit.offset, len(("No news. " * 50).encode()))
            self.assertEqual(other.passages("cafe")[0].text, "The cafe is closed.")
        self.assertEqual(self.open("branch").passages("cafe", budget=32)[0].text, hit.text)
        db.compact(keep_revisions=10)
        self.assertEqual(db.passages("cafe", at=old, budget=32)[0].id, hit.id)
        self.assertEqual(db.passages("cafe", budget=0), [])
        self.assertEqual(db.passages("cafe", k=0), [])
        with self.assertRaises(ValueError):
            db.passages("cafe", budget=-1)

    def test_native_passage_limits_and_sources(self):
        rng = random.Random(774)
        words = ["tea", "coffee", "界", "❤️", "São", "café", "🍵", "water.", "coffee?"]
        docs = ["tea " + " ".join(rng.choices(words, k=rng.randrange(5, 95))) for _ in range(25)]
        db = self.store
        db.write("import", [Entry(str(i), text) for i, text in enumerate(docs)])
        for limit in range(0, 600, 3):
            query = "tea " + rng.choice(words)
            hits = db.passages(query, k=8, budget=limit)
            order = [h.key for h in db.recall(query, k=8)]
            keys = [h.key for h in hits]
            self.assertEqual(keys, [k for k in order if k in keys])
            self.assertLessEqual(sum(len(h.text.encode()) for h in hits), limit)
            for h in hits:
                raw = docs[int(h.key)].encode()
                self.assertTrue(h.text and raw.startswith(h.text.encode(), h.offset))
                self.assertEqual(len(raw), h.source_bytes)

    def test_passage_preference_preserves_top_result_and_visibility(self):
        db = self.store
        query = "foo bar baz quux"
        first = db.write("initial", [Entry("anchor", query), Entry("long", "foo bar baz " * 2 + "x" * 1000),
                                     Entry("short", "foo bar baz")]).revision
        db.fork("fork", "other")
        db.write("remove", [Entry("short", erase=True)])
        db.checkpoint()
        db.compact(keep_revisions=10)

        def keys(reader, **options):
            return [h.key for h in reader.passages(query, k=2, **options)]

        self.assertEqual(keys(db, at=first, budget=80), ["anchor", "long"])
        self.assertEqual(keys(db, at=first, budget=80, prefer_complete=True), ["anchor", "short"])
        self.assertEqual(keys(self.open("other"), budget=80, prefer_complete=True), ["anchor", "short"])
        self.assertEqual(keys(db, budget=80, prefer_complete=True), ["anchor", "long"])
        self.assertEqual(keys(db, at=first, budget=4096, prefer_complete=True), ["anchor", "long"])
        # The second slot has an extra rounding byte. A new allocation
        # from scratch would clip the replacement to ten bytes.
        self.assertEqual(keys(db, at=first, budget=20, prefer_complete=True), ["anchor", "long"])
        self.assertEqual(db.passages(query, at=first, k=2, budget=21, prefer_complete=True)[1].text,
                         "foo bar baz")
        db.write("partial", [Entry("short", "foo")])
        self.assertEqual(keys(db, budget=40, prefer_complete=True), ["anchor", "long"])
        with self.assertRaises(ValueError):
            db.passages(query, prefer_complete=1)

    def test_passage_mcp_budget_and_optional_fields(self):
        from teresis.agent_mcp import AgentServer

        self.store.write("initial", [Entry(str(i), "coffee café " * 20) for i in range(25)])
        server = AgentServer(self.store, "reader")
        schema = next(t["inputSchema"] for t in server.tool_schemas() if t["name"] == "memory_passages")
        self.assertEqual(schema["required"], ["query"])
        self.assertFalse(schema["properties"]["prefer_complete"]["default"])

        def preview(**options):
            return server.call_tool("memory_passages", {"query": "coffee", **options})[1]["passages"]

        self.assertEqual(preview(), preview(k=5, budget=4096, prefer_complete=False))
        hits = preview(k=10, budget=960, prefer_complete=True)
        self.assertEqual(len(hits), 10)
        self.assertLessEqual(sum(len(h["text"].encode()) for h in hits), 960)
        for options in (dict(k=21), dict(k=True), dict(k=0), dict(budget=0), dict(budget=4097),
                        dict(budget=1.0), dict(prefer_complete=None), dict(session="other")):
            with self.assertRaises(ValueError):
                preview(**options)
        with self.assertRaises(ValueError):
            server.call_tool("memory_passages", {"k": 2})
        self.assertEqual(self.store.sync("reader").receipt, 0)

    def test_complete_candidates_match_inflections_and_cannot_be_reused(self):
        db = self.store
        query = "build worker restart fix"
        docs = [query, "workers restarted " * 3 + "x" * 1000, "workers restarted " * 2 + "x" * 1200,
                "worker restart", "restart worker", "worker"]
        db.write("initial", [Entry(str(i), text) for i, text in enumerate(docs)])
        db.checkpoint()
        db = self.open()
        self.assertEqual([h.key for h in db.passages(query, k=3, budget=150)], ["0", "1", "2"])
        hits = db.passages(query, k=3, budget=150, prefer_complete=True)
        self.assertEqual([h.key for h in hits], ["0", "4", "3"])
        self.assertTrue(all(h.text == docs[int(h.key)] for h in hits))

    def test_passage_preference_matches_budget_reference(self):
        import math

        rng = random.Random(4361)
        words = ["coffee", "trial", "revert", "context", "garden", "silver", "🍵", "東京"]
        docs = ["coffee " + " ".join(rng.choices(words, k=rng.randrange(1, 150))) for _ in range(90)]
        db = self.store
        db.write("initial", [Entry(str(i), text) for i, text in enumerate(docs + docs)])
        for k in (0, 1, 2, 5, 51, 200):
            for budget in (0, 1, 17, 233, 960, 4096, 250000):
                query = "coffee " + rng.choice(words[:6])
                count = min(k, budget)
                ranked = db.recall(query, k=max(50, count))
                expected = ranked[:count]
                spare, candidates = budget, ranked[count:]
                limits = {}
                for n, hit in enumerate(sorted(expected, key=lambda h: len(h.text.encode()))):
                    limits[hit.id] = min(len(hit.text.encode()), spare // (len(expected) - n))
                    spare -= limits[hit.id]
                # Independent text scan. The ASCII query words here have
                # distinct stems and no alternative spellings in the corpus.
                for i in reversed(range(1, len(expected))):
                    hit = expected[i]
                    limit = limits[hit.id]
                    terms = set(query.split()).intersection(hit.text.split())
                    threshold = hit.score * math.sqrt(limit / len(hit.text.encode()))
                    for candidate in candidates:
                        if (candidate.score > threshold and len(candidate.text.encode()) <= limit and
                                terms and terms.issubset(candidate.text.split())):
                            expected[i] = candidate
                            candidates.remove(candidate)
                            break
                actual = db.passages(query, k=k, budget=budget, prefer_complete=True)
                self.assertEqual([h.id for h in actual], [h.id for h in expected])
                self.assertLessEqual(sum(len(h.text.encode()) for h in actual), budget)
                for hit, source in zip(actual, expected):
                    self.assertTrue(source.text.encode().startswith(hit.text.encode(), hit.offset))
                    if source.id not in limits or len(source.text.encode()) == limits[source.id]:
                        self.assertEqual(hit.text, source.text)

    def test_expansion_equivalence(self):
        from teresis.mmap_store import MmapStore

        rng = random.Random(3324)
        words = "tracking café trial read work context memories fixes compiling versions fix tracker tests".split()
        docs = [" ".join(rng.choices(words, k=rng.randint(1, 20))) for _ in range(140)]
        queries = [" ".join(rng.sample(words, 4)) for _ in range(50)]
        s = self.store
        rev = s.write("original", [Entry(str(i), text) for i, text in enumerate(docs)]).revision
        s.write("future", [Entry("4", "new change"), Entry("5", erase=True)])
        s.checkpoint()
        reopened = self.open()
        with MmapStore(self.path.with_suffix(".teresis")) as ref:
            for text in docs:
                ref.add(text)
            for q in queries:
                expected = [(h.id, h.score) for h in ref.hybrid(q)]
                for db in (s, reopened):
                    self.assertEqual([(h.id, h.score) for h in db.search(q, expanded=True, at=rev)], expected)

    def test_compaction_preserves_views_and_ids(self):
        s = self.store
        rng = random.Random(194)
        original = self.open()
        for cycle in range(4):
            states = []
            for i in range(50):
                item = Entry(str(rng.randrange(8)), f"alpha {i}", vector=[i, 1])
                request = f"{cycle}:{i}"
                r = s.write(request, [item])
                self.assertEqual(r.ids, [cycle * 50 + i + 1])
                states.append((r.revision, [(x.id, x.text, x.score) for x in
                                            s.search("alpha", vector=[1, 1], k=10, expanded=True)]))
            cutoff = s.compact(keep_revisions=10)
            self.assertEqual(cutoff, states[-10][0])
            for rev, hits in states[-10:]:
                actual = [(x.id, x.text, x.score) for x in
                          s.search("alpha", vector=[1, 1], k=10, expanded=True, at=rev)]
                self.assertEqual(hits, actual)
            self.assertEqual(s.write(request, [item]).revision, r.revision)
            with self.assertRaisesRegex(ValueError, "expired"):
                s.get("a", at=cutoff-1)
            with self.assertRaisesRegex(ValueError, "expired"):
                s.write("0:0", [item])
            s.checkpoint()
            s = self.open()
            self.assertEqual(s.write(request, [item]).revision, r.revision)
        with self.assertRaisesRegex(RuntimeError, "reopen"):
            original.write("late", [Entry("x", "late")])

    def test_compaction_preserves_forks_and_pending_evidence(self):
        s = self.store
        a = s.write("init", [Entry("a", "root"), Entry("b", "stable")]).ids[0]
        result = s.write("result", [Entry("c", "child", inputs=[a])])
        s.observe("obs", "worker", ["c"], version=result.revision)
        s.fork("start", "work")
        s.fork("parallel", "unchanged")
        s.write("move", [Entry("a", "moved")])
        s.write("last", [Entry("a", "latest")])
        s.compact(keep_revisions=1)
        self.assertEqual(s.sync("worker").pending[0].causes[0].now.text, "latest")
        side = self.open("work")
        self.assertEqual(side.get("a").id, a)
        side.write("edit", [Entry("a", "branch")])
        with self.assertRaisesRegex(ValueError, "conflict"):
            s.merge("conflict", "work")
        self.open("unchanged").write("stable", [Entry("b", "updated")])
        s.merge("ok", "unchanged")
        self.assertEqual(s.get("b").text, "updated")
        s.compact(keep_revisions=1)
        self.assertEqual(s.sync("worker").pending[0].before, result.ids[0])
        s.acknowledge("ack", "worker", version=s.sync("worker").head)
        self.assertFalse(s.sync("worker").pending)

    def test_compaction_shrinks_and_fails_closed(self):
        s = self.store
        for i in range(40):
            s.write(str(i), [Entry("a", str(i) + " abc" * 1024)])
        size = self.path.stat().st_size
        with self.assertRaises(ValueError):
            s.compact(keep_revisions=0)
        s.compact(keep_revisions=2)
        self.assertLess(self.path.stat().st_size, size // 3)
        full = self.path.read_bytes()
        other = self.path.with_name("broken.agent")
        for cut in (8, 10, 40, len(full)//2, len(full)-1):
            other.write_bytes(full[:cut])
            with self.assertRaises(RuntimeError):
                AgentStore(other)
        self.assertEqual(s.get("a").id, 40)

    def test_mapped_vectors_across_live_tail(self):
        s = self.store
        s.write("x", [Entry("a", "one", vector=[1, 2]), Entry("b", "text only")])
        s.checkpoint()
        reader = self.open()
        for i in range(8):
            s.write(str(i), [Entry(str(i), "two", vector=[3, i])])
            if i % 2 == 0:
                s.checkpoint()
        for rev in (1, 2, 0):
            def dense(db):
                return [(h.id, h.score) for h in db.search(vector=[1, 2], at=rev, k=12)]
            self.assertEqual(dense(s), dense(reader))
            self.assertEqual(dense(s), dense(self.open()))
        with self.assertRaisesRegex(ValueError, "dimension"):
            reader.write("bad", [Entry("a", "three", vector=[1, 2, 3])])

    def test_named_encoder_fusion_retry_and_guard(self):
        class Encoder:
            name = "local:example"
            calls = 0
            offline = False

            def embed(self, texts):
                if self.offline:
                    raise OSError("encoder unavailable")
                self.calls += 1
                return [[1, 0] if "automobile" in t else [0, 1] for t in texts]

            def embed_query(self, texts):
                return [[1, 0] for _ in texts]

        encoder = Encoder()
        with AgentStore(self.path, embedder=encoder) as s:
            entries = [Entry("car", "red automobile"), Entry("manual", "vehicle handbook")]
            result = s.write("seed", entries)
            self.assertEqual(encoder.calls, 1)
            self.assertEqual([h.key for h in s.search("vehicle")], ["manual"])
            self.assertEqual({h.key for h in s.recall("vehicle")}, {"manual", "car"})
            with self.assertRaisesRegex(ValueError, "text entries"):
                s.write("raw", [Entry("bad", "wrong", vector=[1, 1])])
            s.checkpoint()
        with AgentStore(self.path, embedder=encoder) as s:
            self.assertEqual([h.id for h in s.recall("vehicle", k=2)], [2, 1])
            encoder.offline = True
            self.assertEqual(s.write("seed", entries).revision, result.revision)
            with self.assertRaisesRegex(ValueError, "reused"):
                s.write("seed", [Entry("car", "different")])
            with self.assertRaises(OSError):
                s.write("new", [Entry("new", "failed")])
            self.assertFalse(s.get("new").id)
            encoder.offline = False
            read = s.observe("read", "user", ["car", "answer"], version=result.revision)
            answer = [Entry("answer", "red automobile", inputs=[1])]
            saved = s.publish("save", "user", answer, receipt=read.revision)
            s.compact(keep_revisions=2)
            encoder.offline = True
            retry = s.publish("save", "user", answer, receipt=read.revision)
            self.assertEqual(retry.ids, saved.ids)
            self.assertIn("answer", [h.key for h in s.recall("car")])
            encoder.offline = False
            s.write("remove", [Entry("car", erase=True)])
            self.assertNotIn("answer", [h.key for h in s.recall("car")])
        wrong = Encoder()
        wrong.name = "local:different"
        with AgentStore(self.path, embedder=wrong) as s:
            with self.assertRaisesRegex(ValueError, "model mismatch"):
                s.recall("car")
            with self.assertRaisesRegex(ValueError, "model mismatch"):
                s.write("other", entries)
        with self.open() as raw:
            with self.assertRaisesRegex(ValueError, "model mismatch"):
                raw.search(vector=[1, 0])

    def test_named_encoder_malformed_batch_is_atomic(self):
        class Empty:
            name = "test"

            def embed(self, texts):
                return [[]]

        with AgentStore(self.path, embedder=Empty()) as s:
            with self.assertRaisesRegex(ValueError, "incomplete"):
                s.write("put", [Entry("a", "item")])
            with self.assertRaisesRegex(ValueError, "query"):
                s.recall("query")
            self.assertFalse(s.get("a").id)

    def test_retention_cli(self):
        import json
        import subprocess
        import sys

        def compact(path, keep):
            return subprocess.run([sys.executable, "-m", "teresis", "agent-compact",
                                   "--db", str(path), "--keep-revisions", str(keep)],
                                  capture_output=True, text=True)

        other = self.path.with_name("missing.agent")
        self.assertNotEqual(compact(other, 1).returncode, 0)
        self.assertFalse(other.exists())
        for i in range(5):
            self.store.write(str(i), [Entry("key", str(i))])
        self.assertNotEqual(compact(self.path, 0).returncode, 0)
        self.assertEqual(self.store.get("key", at=1).text, "0")
        result = compact(self.path, 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"oldest_revision": 4})
        self.assertEqual(self.open().get("key", at=4).text, "3")

    def test_racing_compaction_never_loses_an_acknowledged_write(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        self.store.write("seed", [Entry("counter", "0")])
        with ThreadPoolExecutor(max_workers=2) as pool:
            for i in range(1, 21):
                gate = Barrier(2)
                with AgentStore(self.path) as writer:
                    def attempt():
                        gate.wait(timeout=10)
                        try:
                            return writer.write(f"edit-{i}", [Entry("counter", str(i))])
                        except RuntimeError as exc:
                            if "reopen" not in str(exc):
                                raise
                            return None

                    future = pool.submit(attempt)
                    gate.wait(timeout=10)
                    self.store.compact(keep_revisions=2)
                    result = future.result(timeout=10)
                    if result is not None:
                        self.assertEqual(self.store.get("counter").text, str(i))
                    replay = self.store.write(f"edit-{i}", [Entry("counter", str(i))])
                    self.assertEqual(replay.revision, i + 1)
                    self.assertEqual(self.store.get("counter").text, str(i))
