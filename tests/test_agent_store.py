import fcntl
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
import random
import tempfile
import time
import unittest

try:
    from teresis._mmap_native import AgentModel
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


def crc32c(data):
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0x82F63B78 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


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
    def test_sparse_pending_ack_uses_final_values_in_key_order(self):
        db = self.store
        seed = db.write("seed", [Entry("z", "old"), Entry("a", "old")])
        keys = ["z", "a", "missing", "temporary"] + [f"k{i}" for i in range(200)]
        db.observe("read", "a", keys, version=seed.revision)
        db.write("change", [Entry("z", "mid"), Entry("temporary", "here")])
        old = db.sync("a")
        db.write("again", [Entry("z", "new"), Entry("temporary", erase=True),
                           Entry("missing", "added"), Entry("a", erase=True)])
        with self.assertRaisesRegex(ValueError, "correction changed"):
            db.acknowledge("late", "a", version=old.head)
        state = db.sync("a")
        self.assertEqual([(c.key, c.now.text) for c in state.pending],
                         [("a", ""), ("missing", "added"), ("z", "new")])
        db.acknowledge("ok", "a", version=state.head)
        db.write("next", [Entry("z", "last"), Entry("temporary", "back")])
        pending = db.sync("a").pending
        self.assertEqual([(c.key, c.before) for c in pending],
                         [("temporary", 0), ("z", state.pending[-1].now.id)])


    def test_compacted_merge_keeps_stale_error_before_conflicts(self):
        s = self.store
        source = s.write("seed", [Entry("source", "old")]).ids[0]
        for name in ("plain", "indexed", "tail"):
            s.fork("fork-" + name, name)
            with self.open(name) as child:
                child.write("derived-" + name, [Entry("a", "derived", [source])] +
                            [Entry(f"z{i}", "child") for i in range(256)])
                child.write("invalidate-" + name, [Entry("source", "new")])
        s.write("parent", [Entry(f"z{i}", "parent") for i in range(256)])
        self.assertTrue(s.compact(keep_revisions=1))
        for name in ("plain", "indexed", "tail"):
            if name == "indexed":
                self.assertTrue(s.index())
            if name == "tail":
                with self.open(name) as child:
                    child.write("extra", [Entry(f"x{i}", "tail") for i in range(256)])
                s.write("late", [Entry(f"x{i}", "parent") for i in range(256)])
            before = self.path.read_bytes()
            for _ in range(2):
                with self.open() as db:
                    with self.assertRaisesRegex(ValueError, "stale branch result"):
                        db.merge("merge-" + name, name)
                    self.assertEqual(db.get("source").id, source)
                    self.assertEqual(db.get("z0").text, "parent")
                    db.verify()
                self.assertEqual(before, self.path.read_bytes())

    def test_merge_conflict_order_and_atomicity(self):
        s = self.store
        source = s.write("seed", [Entry("source", "v1")]).ids[0]
        for name, stale, conflict, reason in (
            ("left", "a", "z", "stale branch result"),
            ("right", "z", "a", "merge conflict"),
        ):
            s.fork(name, name)
            with self.open(name) as child:
                child.write(name + "edit", [Entry(stale, "derived", [source]), Entry(conflict, "child")])
                child.write(name + "invalidate", [Entry("source", "v2")])
            s.write(name + "parent", [Entry(conflict, "parent")])
            with self.assertRaisesRegex(ValueError, reason):
                s.merge(name + "merge", name)
            self.assertTrue(s.index())
            with self.open() as reopened:
                with self.assertRaisesRegex(ValueError, reason):
                    reopened.merge(name + "retry", name)
                self.assertEqual(reopened.get("source").id, source)
                self.assertEqual(reopened.get(conflict).text, "parent")

    def test_merge_independent_index_and_tail_conflict(self):
        s = self.store
        s.fork("fork", "worker")
        self.open("worker").write("initial", [Entry("x", "one"), Entry("y", "two")])
        self.assertTrue(s.index())
        self.open("worker").write("later", [Entry("x", "three"), Entry("z", "four")])
        s.write("other", [Entry("z", "parent")])
        with self.open() as db:
            with self.assertRaisesRegex(ValueError, "merge conflict"):
                db.merge("attempt", "worker")
            self.assertFalse(db.get("x").id)
            self.assertFalse(db.get("y").id)
            self.assertEqual(db.get("z").text, "parent")
        self.assertEqual(self.open("worker").get("x").text, "three")

    def test_live_session_checks_publish_and_indirect_removals(self):
        db = self.store
        source = db.write("seed", [Entry("source", "v1")]).ids[0]
        mid = db.write("mid", [Entry("middle", "v1", [source])]).ids[0]
        leaf = db.write("leaf", [Entry("result", "v1", [mid])])
        keys = ["result", "source"] + [f"missing/{i}" for i in range(100)]
        db.observe("read", "a", keys, version=leaf.revision)
        version = self.open().write("noise", [Entry("other", "ok")]).revision
        with self.assertRaisesRegex(ValueError, "snapshot"):
            db.work("late", "a", ["source"], version=version - 1)
        read = db.work("again", "a", ["source"], version=version)
        edit = db.publish("edit", "a", [Entry("source", "v2")], receipt=read.revision)
        self.assertEqual([c.key for c in db.sync("a").pending], ["result"])
        db.write("noise2", [Entry("other", "again")])
        with self.assertRaisesRegex(ValueError, "pending"):
            db.publish("bad", "a", [Entry("source", "v3")], receipt=edit.revision)
        db.acknowledge("ack", "a", version=db.sync("a").head)
        db.write("appear", [Entry("missing/5", "here")])
        self.assertEqual([c.key for c in db.sync("a").pending], ["missing/5"])

    def test_sparse_exact_tracks_branch_visibility_and_newer_writes(self):
        db = self.store
        prefix = "@hermes/memory/"
        source = db.write("source", [Entry("input", "original")])
        old, newer, derived = db.write("mirror", [
            Entry(prefix+"a", "same"), Entry(prefix+"b", "same"),
            Entry(prefix+"c", "derived", source.ids)]).ids
        padding = [Entry(f"note/{i}", "same") for i in range(4200)]
        db.write("pad", padding)
        db.fork("fork", "snapshot")
        self.assertTrue(db.index())
        reader = self.open()
        def lookup(store, text):
            row = store.find_exact(prefix, text)[1]
            return row.id if row else 0
        self.assertEqual(lookup(reader, "same"), newer)
        self.assertEqual(lookup(reader, "derived"), derived)
        db.write("change", [Entry(prefix+"b", erase=True), Entry("input", "changed")])
        self.assertEqual(lookup(reader, "same"), old)
        self.assertEqual(lookup(reader, "derived"), 0)
        reader.branch = "snapshot"
        self.assertEqual(lookup(reader, "same"), newer)
        self.assertEqual(lookup(reader, "derived"), derived)
        reader.branch = "main"
        head, _ = reader.find_exact(prefix, "missing")
        added = db.write("new", [Entry(prefix+"d", "missing")]).ids[0]
        db.write("bury", padding[:100])
        with self.assertRaisesRegex(ValueError, "record changed"):
            reader.replace(prefix+"e", "missing", expected_id=0, expected_head=head,
                           match=(prefix, "missing", 0))
        self.assertEqual(lookup(reader, "missing"), added)
        for p in ("note/", "absent/", "@hermes/user/", prefix):
            rows, _ = reader.browse(limit=5000)
            expected = next((r.id for r in rows if r.key.startswith(p) and r.text == "same"), 0)
            row = reader.find_exact(p, "same")[1]
            self.assertEqual(row.id if row else 0, expected)

    def test_sparse_exact_recovers_interrupted_append(self):
        db = self.store
        db.write("pad", [Entry(f"note/{i}", "other") for i in range(4200)])
        boundary = self.path.stat().st_size
        db.write("interrupted", [Entry("mirror/a", "lost")])
        copy = self.path.with_name("cut.agent")
        copy.write_bytes(self.path.read_bytes()[:-1])
        self.assertGreater(copy.stat().st_size, boundary)
        with AgentStore(copy) as reader:
            self.assertIsNone(reader.find_exact("mirror/", "lost")[1])
            reader.write("retry", [Entry("mirror/b", "kept")])
            reader.write("pad2", [Entry(f"other/{i}", "other") for i in range(100)])
            self.assertIsNone(reader.find_exact("mirror/", "lost")[1])
            self.assertEqual(reader.find_exact("mirror/", "kept")[1].key, "mirror/b")
            reader.verify()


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

    @patch.dict(os.environ, TERESIS_AGENT_REASONING="1")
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

    @patch.dict(os.environ, TERESIS_AGENT_REASONING="1")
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

    @patch.dict(os.environ, TERESIS_AGENT_REASONING="1")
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

    @patch.dict(os.environ, TERESIS_AGENT_REASONING="1")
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

    def test_scope_ranking_skips_cue_and_exact_companions_across_snapshots(self):
        db = self.store
        names = ["p/" + c for c in "abcdef"]
        db.write("seed", [Entry(k, k) for k in names])
        db.work("older", "a", names[2:], version=1)
        db.work("pair", "b", names[:2], version=2)
        fork = db.fork("fork", "child")
        child = self.open("child")
        child.work("local", "c", names[4:], version=fork.revision)

        def hints(store, key, k=3, at=0):
            return [(h.key, h.id, h.latest, h.support, h.depth, h.exact, h.weight)
                    for h in store.suggest(key, k=k, at=at)]

        self.assertEqual(hints(db, "p/new", 1), [("p/a", 1, 3, 1, 1, False, .5)])
        expected = [("p/b", 2, 3, 1, 1, True, 1.0),
                    ("p/c", 3, 2, 1, 1, False, .125),
                    ("p/d", 4, 2, 1, 1, False, .125)]
        self.assertEqual(hints(db, "p/a"), expected)
        self.assertEqual(hints(db, "p/b")[1:], expected[1:])
        self.assertEqual(hints(child, "p/a")[1][0], "p/e")
        db.branch = "child"
        self.assertEqual(hints(db, "p/a"), hints(child, "p/a"))
        db.branch = "main"
        self.assertEqual(hints(child, "p/a", at=4), expected)
        self.assertEqual(hints(db, "p/a"), expected)
        self.open().write("drop", [Entry("p/c", erase=True)])
        self.assertEqual([h[0] for h in hints(db, "p/a")], ["p/b", "p/d", "p/e"])
        self.assertEqual(hints(db, "p/a", at=5), expected)
        with ThreadPoolExecutor(4) as pool:
            views = [5, 6] * 50
            reads = pool.map(lambda at: hints(db, "p/a", at=at), views)
            for at, rows in zip(views, reads):
                self.assertEqual(rows[1][0], "p/c" if at == 5 else "p/d")
        self.assertTrue(db.index())
        self.assertEqual(hints(self.open(), "p/a", at=5), expected)

    def test_suggestions_during_other_branch_activity(self):
        db = self.store
        db.write("seed", [Entry(k, k) for k in ("p/a", "p/b", "p/c")])
        db.work("pair", "alice", ["p/a", "p/b"], version=1)
        fork = db.fork("fork", "feature")
        child = self.open("feature")
        self.assertEqual([h.key for h in db.suggest("p/new")], ["p/a", "p/b"])
        other = child.work("local", "bob", ["p/c"], version=fork.revision)
        self.assertEqual([h.key for h in db.suggest("p/next")], ["p/a", "p/b"])
        self.assertEqual(child.suggest("p/new")[0].key, "p/c")
        writer = self.open()
        writer.work("main", "carol", ["p/b"], version=2)
        self.assertEqual(db.suggest("p/next")[0].key, "p/b")
        writer.write("drop", [Entry("p/b", erase=True)])
        self.assertEqual([h.key for h in db.suggest("p/new")], ["p/a"])
        self.assertEqual([h.key for h in db.suggest("p/new", at=other.revision)], ["p/a", "p/b"])
        self.assertEqual([h.key for h in db.suggest("p/next")], ["p/a"])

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
            for key in [rng.choice(keys), "0/3/new", "cold", "0/3/another"]:
                k = rng.choice([0, 1, 5, 12, 32, 33, 50])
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

    def test_replay_indirect_removal_of_watched_dependent(self):
        s = self.store
        source = s.write("seed", [Entry("source", "old")]).ids[0]
        derived = s.write("derived", [Entry("plan", "old plan", [source])])
        keys = ["plan"] + [f"missing/{i}" for i in range(64)]
        s.observe("read", "reader", keys, version=derived.revision)
        self.assertTrue(s.index())
        edit = s.write("other", [Entry("other", "unrelated")])
        s.observe("again", "reader", ["plan"], version=edit.revision)
        # Only the dependent is watched. The source edit alone cannot trigger the check.
        change = s.write("edit", [Entry("source", "new")])
        self.assertEqual([c.key for c in s.sync("reader").pending], ["plan"])
        s.acknowledge("accept", "reader", version=change.revision)
        for db in (s, self.open()):
            self.assertFalse(db.sync("reader").pending)
            self.assertFalse(db.get("plan").id)
            db.verify()

    def test_replay_creation_of_watched_missing_key(self):
        s = self.store
        keys = [f"missing/{i}" for i in range(64)]
        s.observe("read", "reader", keys, version=0)
        self.assertTrue(s.index())
        edit = s.write("other", [Entry("other", "unrelated")])
        s.observe("again", "reader", ["missing/0"], version=edit.revision)
        change = s.write("create", [Entry("missing/63", "found")])
        self.assertEqual([c.key for c in s.sync("reader").pending], ["missing/63"])
        s.acknowledge("accept", "reader", version=change.revision)
        for db in (s, self.open()):
            self.assertFalse(db.sync("reader").pending)
            self.assertEqual(db.get("missing/63").text, "found")
            db.verify()

    def test_publish_can_invalidate_observations_at_equal_receipt(self):
        s = self.store
        source = s.write("source", [Entry("a", "old")]).ids[0]
        derived = s.write("derived", [Entry("b", "derived", [source])])
        read = s.observe("read", "reader", ["a", "b"], version=derived.revision)
        self.assertTrue(s.index())
        s = self.open()
        self.assertFalse(s.sync("reader").pending)
        saved = s.publish("replace", "reader", [Entry("a", "new")], receipt=read.revision)
        for db in (s, self.open()):
            state = db.sync("reader")
            self.assertEqual((state.head, state.receipt), (saved.revision, saved.revision))
            self.assertEqual([(c.key, c.before, c.now.id) for c in state.pending],
                             [("b", derived.ids[0], 0)])
            with self.assertRaisesRegex(ValueError, "pending"):
                db.observe("partial", "reader", ["a"], version=state.head)
        ack = s.acknowledge("ack", "reader", version=saved.revision)
        self.assertFalse(s.sync("reader").pending)
        with self.assertRaisesRegex(ValueError, "already acknowledged"):
            s.acknowledge("again", "reader", version=ack.revision)
        s.verify()

    def test_indexed_observations_survive_partial_reads_and_branch_merge(self):
        s = self.store
        first = s.observe("first", "reader", ["missing"], version=0)
        self.assertTrue(s.index())
        s = self.open()
        self.assertEqual(s.sync("reader").receipt, first.revision)
        with self.assertRaisesRegex(ValueError, "snapshot changed"):
            s.observe("stale", "reader", ["other"], version=0)
        with self.assertRaisesRegex(ValueError, "invalid name"):
            s.observe("long", "reader", ["x" * 4097], version=first.revision)
        second = s.observe("second", "reader", ["other"], version=first.revision)
        s.fork("fork", "side")
        child = self.open("side")
        child.write("create", [Entry("missing", "present"), Entry("other", "new")])
        self.assertFalse(s.sync("reader").pending)
        s.merge("merge", "side")
        self.assertEqual(s.observe("second", "reader", ["other"], version=first.revision).revision,
                         second.revision)
        s.compact(keep_revisions=1)
        state = self.open().sync("reader")
        self.assertEqual([c.key for c in state.pending], ["missing", "other"])
        ack = s.acknowledge("accept", "reader", version=state.head)
        self.assertTrue(s.index())
        db = self.open()
        self.assertFalse(db.sync("reader").pending)
        db.write("erase", [Entry("missing", erase=True)])
        self.assertEqual(db.sync("reader").receipt, ack.revision)
        self.assertEqual([c.key for c in db.sync("reader").pending], ["missing"])

    def test_absence_and_unseen_writes(self):
        s = self.store
        v = s.observe("look", "a", ["x"], version=0)
        self.assertEqual(v.ids, [0])
        with self.assertRaisesRegex(ValueError, "destination"):
            s.publish("blind", "a", [Entry("y", "yes")], receipt=v.revision)
        s.write("seen", [Entry("x", "new")])
        self.assertEqual(self.open().sync("a").pending[0].before, 0)

    def test_early_views_match_live_scores_and_membership(self):
        db = self.store

        def snapshot(store, at=0):
            def scores(hits):
                return [(h.id, h.score) for h in hits]
            return (
                [store.get(key, at=at).id for key in ("a", "b", "derived", "c")],
                scores(store.search("apple", at=at)),
                scores(store.recall("apple", at=at)),
                scores(store.search(vector=[1, 2], at=at)),
                [(h.key, h.support, h.weight) for h in store.suggest("a", at=at)],
            )

        seed = db.write("seed", [Entry("a", "apple", vector=[1, 0]), Entry("b", "apples")])
        claim = db.write("claim", [Entry("derived", "apple pie", [seed.ids[1]], [0, 1])])
        expected = {claim.revision: snapshot(db)}
        work = db.work("work", "user", ["a", "b"], version=claim.revision)
        expected[work.revision] = snapshot(db)
        fork = db.fork("fork", "side")
        child = self.open("side")
        inherited = snapshot(child)
        child.write("edit", [Entry("b", erase=True), Entry("c", "apple tart", vector=[1, 1])])
        merged = db.merge("merge", "side")
        expected[merged.revision] = snapshot(db)
        self.assertEqual(db.get("derived").id, 0)
        # Later matches occupy words outside the early view's bitmap.
        db.write("tail", [Entry(str(i), "apple", vector=[1, 2]) for i in range(150)])
        self.assertTrue(db.index())
        for store in (db, self.open()):
            for rev, state in expected.items():
                self.assertEqual(snapshot(store, rev), state)
        self.assertEqual(snapshot(self.open("side"), fork.revision), inherited)
        self.assertEqual(db.compact(keep_revisions=2), merged.revision)
        self.assertEqual(snapshot(self.open(), merged.revision), expected[merged.revision])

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

    def test_single_term_ranking_across_views(self):
        s = self.store
        old = s.write("seed", [Entry("a", "blue sky"), Entry("b", "blue sea"),
                               Entry("c", "blue lake")]).revision
        s.fork("fork", "child")
        s.checkpoint()
        s = self.open()
        s.write("replace", [Entry("a", "green sky"), Entry("d", "blue blue")])
        child = self.open("child")
        child.write("edit", [Entry("b", "red sea")])

        def ranked(db, query="blue", **options):
            return [(h.key, h.score) for h in db.search(query, k=2, **options)]

        # Equal lengths and common terms give a score of 1e-6 for one occurrence.
        expected = [("d", 1.375e-6), ("b", 1e-6)]
        self.assertEqual(ranked(s), expected)
        self.assertEqual(ranked(s, "blue blue red"), expected)
        self.assertEqual(ranked(s, at=old), [("a", 1e-6), ("b", 1e-6)])
        self.assertEqual(ranked(child), [("a", 1e-6), ("c", 1e-6)])
        self.assertEqual(ranked(s, "red"), [])
        self.assertEqual(ranked(s, ""), [])
        self.assertEqual([h.key for h in s.search("blue lake", k=2)], ["c", "d"])

    def test_selective_word_with_common_words(self):
        s = self.store
        old = s.write("seed", [
            Entry(str(i), "database backup " + ("atlas " if i % 50 == 0 else "") +
                  ("backup " * (i % 3))) for i in range(501)
        ]).revision
        s.fork("fork", "child")
        s.checkpoint()
        s.index()
        s = self.open()
        s.write("replace", [Entry("0", "database"), Entry("new", "atlas atlas backup")])
        child = self.open("child")
        child.write("erase", [Entry("50", "", erase=True)])

        for db, at in [(s, old), (s, 0), (child, 0)]:
            for query in ("database atlas backup", "atlas backup atlas", "backup database atlas"):
                # Requesting every result forces exhaustive scoring.
                expected = [(r.id, r.score) for r in db.search(query, k=600, at=at)]
                for k in (1, 5, 11, 12):
                    actual = [(r.id, r.score) for r in db.search(query, k=k, at=at)]
                    self.assertEqual(actual, expected[:k])

    def test_selective_word_can_lose_on_length(self):
        s = self.store
        s.write("seed", [Entry("long", "atlas " + "padding " * 10000)] +
                [Entry(str(i), "backup" if i < 400 else "other") for i in range(1000)])
        # A rare word has higher IDF but its only record is very long.
        self.assertEqual(s.search("atlas backup", k=1)[0].key, "0")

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

    def test_small_checkpoint_after_large_prefix(self):
        writer = self.store
        old = writer.write("seed", [Entry(str(i), f"shared seed{i}", vector=[1, 2])
                                    for i in range(512)]).revision
        self.assertEqual(writer.checkpoint(), 512)
        writer.index()
        stale = self.open()
        writer.write("update", [Entry("0", "shared shared 東京駅", vector=[3, 1]),
                                Entry("new", "東京駅 change", vector=[1, 4])])

        def hits(store):
            return [[(r.id, r.score) for r in store.search(query, at=at, vector=vector)]
                    for query, at, vector in [("seed0", old, []), ("shared", 0, []),
                                              ("東京駅", 0, []), ("", 0, [3, 1])]]

        expected = hits(writer)
        boundary = self.path.stat().st_size
        self.assertEqual(stale.checkpoint(), 2)
        self.assertEqual(writer.checkpoint(), 0)
        frame = self.path.read_bytes()
        # Replay without the side index, including interrupted checkpoint writes.
        other = self.path.with_name("copy.agent")
        for cut in (len(frame), boundary + 1, (boundary + len(frame)) // 2, len(frame) - 1):
            other.write_bytes(frame[:cut])
            with AgentStore(other) as store:
                self.assertEqual(hits(store), expected)
                self.assertEqual(store.checkpoint(), 0 if cut == len(frame) else 2)
                store.verify()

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

    def test_historical_membership_across_fork_and_merge(self):
        s = self.store
        s.write("seed", [Entry("a", "first"), Entry("stable", "unchanged")])
        s.write("derive", [Entry("b", "old", inputs=[s.get("a").id])])
        start = s.fork("fork", "child").revision
        child = self.open("child")
        erased = child.write("erase", [Entry("a", erase=True)]).revision
        child.write("reuse", [Entry("a", "second")])
        child.write("derive-again", [Entry("b", "new", inputs=[child.get("a").id])])
        s.merge("merge", "child")
        s.index()
        for db in (child, self.open("child")):
            self.assertEqual(db.get("stable", at=start).text, "unchanged")
            self.assertEqual(db.get("b", at=start).text, "old")
            self.assertEqual(db.get("a", at=erased).id, 0)
            self.assertEqual(db.get("b", at=erased).id, 0)
            self.assertEqual(db.get("b").text, "new")
        self.assertEqual(s.get("b", at=erased).text, "old")
        self.assertEqual(s.get("b").text, "new")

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
            env={**os.environ, "TERESIS_AGENT_REASONING": "1"},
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
        with patch.dict(os.environ, TERESIS_AGENT_PASSAGES="1"):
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

    def test_compacted_key_history_must_be_its_own(self):
        """A forged base with valid checksums is refused, not followed."""
        number = lambda n, size=8: n.to_bytes(size, "little")
        s = self.store
        s.write("one", [Entry("mine", "A"), Entry("other", "B")])
        s.fork("start", "side")
        side = self.open("side")
        done = side.write("two", [Entry("mine", "C")])
        s.compact(keep_revisions=1)
        data = self.path.read_bytes()
        size = int.from_bytes(data[16:24], "little")
        body, rest = data[40:40 + size], data[40 + size:]
        name = number(4) + b"mine"
        row = name + number(done.revision) + number(done.ids[0], 4) + number(0)
        self.assertEqual(body.count(row), 1)
        copy = self.path.with_name("copy.agent")

        def forged(history):
            changed = body.replace(row, name + history + number(0))
            head = data[8:16] + number(len(changed)) + number(crc32c(changed))
            copy.write_bytes(data[:8] + head + number(crc32c(head)) + changed + rest)
            return copy

        with AgentStore(forged(number(done.revision) + number(done.ids[0], 4)), branch="side") as db:
            self.assertEqual(db.get("mine").text, "C")
        for history in (b"", number(done.revision) + number(2, 4), number(done.revision) + number(99, 4)):
            with self.assertRaisesRegex(RuntimeError, "damaged agent journal"):
                AgentStore(forged(history))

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

    def test_opening_survives_repeated_compactions(self):
        self.store.write("seed", [Entry("fact", "kept")])
        self.store.close()
        content = self.path.read_bytes()
        # Swap the file twice, each time while the opener waits for its lock.
        with ThreadPoolExecutor(1) as pool:
            files = [self.path.open("rb")]
            fcntl.flock(files[0], fcntl.LOCK_EX)
            try:
                opening = pool.submit(self.open)
                for i in range(2):
                    time.sleep(0.3)
                    staged = self.path.with_name(f"staged{i}")
                    staged.write_bytes(content)
                    files.append(staged.open("rb"))
                    if not i:
                        fcntl.flock(files[1], fcntl.LOCK_EX)
                    os.replace(staged, self.path)
                    files[i].close()
            finally:
                for file in files:
                    file.close()
            self.assertEqual(opening.result(timeout=30).get("fact").text, "kept")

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


class Flat:
    """No memory is close to any question in meaning, so recall ranks by words alone."""
    name = "local:flat"

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def embed_query(self, texts):
        return [[0.0, 1.0] for _ in texts]


def ranked(place):
    # One query word each: the shorter the line, the higher it ranks.
    return "zebra" + " pad" * place


class RecallNextLineTests(unittest.TestCase):
    """The line right after a top-3 result moves to place 5, if it is already in the top 20."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stores = 0

    def open(self, path=None, **options):
        if path is None:
            self.stores += 1
            path = self.root / f"{self.stores}.agent"
        options.setdefault("embedder", Flat())
        store = AgentStore(path, **options)
        self.addCleanup(store.close)
        return store

    def layout(self, threads, size=30, **options):
        """Store `size` lines. threads maps a name to the word-ranking places of its consecutive
        lines; every other place is taken by a line that belongs to no thread."""
        rows = [(f"{name}:{n}", place) for name, places in threads.items() for n, place in enumerate(places)]
        taken = {place for _, place in rows}
        rows += [(f"f{place}", place) for place in range(size) if place not in taken]
        db = self.open(**options)
        db.write("seed", [Entry(key, ranked(place)) for key, place in rows])
        order = [key for key, _ in sorted(rows, key=lambda row: row[1])]
        self.assertEqual(self.words(db), order, "fixture: word ranking")
        return db, order

    def words(self, db, query="zebra", **options):
        return [h.key for h in db.search(query, k=100, expanded=True, **options)]

    def keys(self, db, query="zebra", k=30, **options):
        return [h.key for h in db.recall(query, k=k, **options)]

    @staticmethod
    def moved(order, key):
        rest = [other for other in order if other != key]
        return rest[:4] + [key] + rest[4:]

    def test_two_part_question_returns_both_memories(self):
        db = self.open()
        query = "who adopted the puppy and what is its name"
        db.write("seed", [Entry("chat/1:1", "Ana adopted the puppy"),
                          Entry("chat/1:2", "we settled on Biscuit as a name after a very long week of arguing")]
                 + [Entry(f"note{i}", "the puppy name" + " filler" * i) for i in range(8)])
        order = self.words(db, query)
        self.assertLess(order.index("chat/1:1"), 3)
        self.assertGreaterEqual(order.index("chat/1:2"), 5)
        self.assertLess(order.index("chat/1:2"), 20)
        hits = db.recall(query, k=5)
        self.assertEqual([h.key for h in hits], self.moved(order, "chat/1:2")[:5])
        self.assertEqual(hits[4].text, db.get("chat/1:2").text)
        self.assertEqual(hits[4].id, db.get("chat/1:2").id)

    def test_every_k_keeps_the_top_and_scores_in_order(self):
        db, order = self.layout({"chat": [0, 10]})
        expected = self.moved(order, "chat:1")
        self.assertEqual(db.recall("zebra", k=0), [])
        for k in (1, 2, 3, 4):
            self.assertEqual(self.keys(db, k=k), order[:k])
        for k in (5, 6, 10, 11, 19, 20, 21, 30, 100):
            with self.subTest(k=k):
                self.assertEqual(self.keys(db, k=k), expected[:k])
        hits = db.recall("zebra", k=30)
        scores = [h.score for h in hits]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # The moved line takes the score of the line it pushed down.
        self.assertEqual(scores[4], scores[5])
        self.assertEqual(len({h.id for h in hits}), len(hits))

    def test_only_places_five_to_twenty_are_promoted(self):
        for place, moves in ((3, False), (4, False), (5, True), (19, True), (20, False), (25, False)):
            with self.subTest(place=place):
                anchor = 0
                db, order = self.layout({"chat": [anchor, place]})
                expected = self.moved(order, "chat:1") if moves else order
                self.assertEqual(self.keys(db), expected)
                self.assertEqual(self.keys(db, k=5), expected[:5])
                if place == 19:
                    self.assertEqual(self.keys(db, k=5)[4], "chat:1")

    def test_anchors_are_the_top_three_and_only_one_line_moves(self):
        cases = [
            ("third result anchors", {"a": [2, 9]}, "a:1"),
            ("fourth result does not", {"a": [3, 9]}, None),
            ("best anchor wins", {"b": [1, 7], "a": [0, 12]}, "a:1"),
            ("follower already high", {"a": [0, 3], "b": [1, 9]}, "b:1"),
            ("follower too low", {"a": [0, 24], "b": [2, 9]}, "b:1"),
            ("the line before is not promoted", {"a": [9, 0]}, None),
        ]
        for label, threads, key in cases:
            with self.subTest(label):
                db, order = self.layout(threads)
                self.assertEqual(self.keys(db), self.moved(order, key) if key else order)
        db, order = self.layout({"a": [0, 12]})
        self.assertEqual(self.keys(db)[4], "a:1")

    def test_next_line_means_the_next_number_in_the_same_thread(self):
        fillers = [Entry(f"f{i}", ranked(i)) for i in range(1, 20) if i != 10]
        cases = [(f"t{mark}1", f"t{mark}2", True) for mark in ":/#"]
        # Up to seven missing numbers are skipped. Padding is part of the spelling.
        cases += [("t:1", "t:9", True), ("t:1", "t:10", False), ("t:009", "t:010", True)]
        # No final number means no thread, and different prefixes are different threads.
        cases += [("alpha", "alphb", False), ("t:a", "t:b", False), ("a:1", "b:2", False)]
        for head, tail, moves in cases:
            with self.subTest(head=head, tail=tail):
                db = self.open()
                # Stored first and far apart: storage order plays no part.
                db.write("seed", [Entry(tail, ranked(10)), *fillers, Entry(head, ranked(0))])
                order = self.words(db)
                self.assertEqual(order.index(tail), 10)
                self.assertEqual(self.keys(db), self.moved(order, tail) if moves else order)

    def test_erased_and_edited_lines_follow_the_snapshot(self):
        db, order = self.layout({"chat": [0, 10, 15]})
        first = db.get("chat:1")
        start = db.write("noop", [Entry("unrelated", "unrelated")]).revision
        promoted = self.moved(order, "chat:1")
        self.assertEqual(self.keys(db), promoted)
        child = db.fork("fork", "child")
        branch = self.open(self.root / "1.agent", branch="child")

        erased = db.write("erase", [Entry("chat:1", erase=True)]).revision
        # The erased line is gone, so the thread's next live line is the next line.
        now = [key for key in order if key != "chat:1"]
        self.assertEqual(self.words(db), now)
        self.assertEqual(self.keys(db), self.moved(now, "chat:2"))
        self.assertNotIn(first.id, [h.id for h in db.recall("zebra", k=30)])
        self.assertEqual(self.keys(db, at=start), promoted)
        self.assertEqual(self.keys(branch), promoted)
        self.assertEqual(self.keys(db, at=erased), self.moved(now, "chat:2"))

        # An edit that no longer matches the question is not pulled back in.
        branch.write("edit", [Entry("chat:1", "nothing relevant now")])
        self.assertEqual(self.words(branch), now)
        hits = branch.recall("zebra", k=30)
        self.assertNotIn(first.id, [h.id for h in hits])
        self.assertNotIn("chat:1", [h.key for h in hits])
        # It is still the next line, so the one after it does not take its turn.
        self.assertEqual([h.key for h in hits], now)
        old = branch.recall("zebra", k=5, at=child.revision)
        self.assertEqual((old[4].id, old[4].text), (first.id, first.text))

    def test_an_edited_line_is_returned_as_it_reads_now(self):
        db, _ = self.layout({"chat": [0, 10]})
        first = db.get("chat:1")
        db.write("edit", [Entry("chat:1", ranked(10) + " revised")])
        order = self.words(db)
        self.assertGreaterEqual(order.index("chat:1"), 5)
        hit = db.recall("zebra", k=5)[4]
        self.assertEqual((hit.key, hit.text), ("chat:1", ranked(10) + " revised"))
        self.assertNotEqual(hit.id, first.id)

    def test_repeat_calls_and_ties_keep_one_order(self):
        db = self.open()
        db.write("seed", [Entry("chat:1", ranked(0)), Entry("chat:2", ranked(5))]
                 + [Entry(f"f{i}", ranked(2)) for i in range(12)])
        order = self.words(db)
        self.assertGreaterEqual(order.index("chat:2"), 5)
        expected = self.moved(order, "chat:2")
        first = [(h.id, h.score) for h in db.recall("zebra", k=20)]
        self.assertEqual(self.keys(db, k=20), expected)
        for _ in range(5):
            self.assertEqual([(h.id, h.score) for h in db.recall("zebra", k=20)], first)
        db.checkpoint()
        db.index()
        self.assertEqual(self.keys(self.open(self.root / "1.agent"), k=20), expected)
        # Recall leaves plain search as it was.
        self.assertEqual(self.words(db), order)

    def test_long_and_non_ascii_text(self):
        db = self.open()
        db.write("seed", [Entry("caf\u00e9/\u4e2d:1", ranked(0)), Entry("caf\u00e9/\u4e2d:2", ranked(10) + " \u00df\U0001f993")]
                 + [Entry(f"f{i}", ranked(i)) for i in range(1, 20) if i != 10])
        for query in ("zebra", "zebra \u00df\u4e2d\U0001f993 " + "n\u00f6thing " * 5000):
            with self.subTest(length=len(query)):
                hits = db.recall(query, k=5)
                self.assertEqual(len(hits), 5)
                self.assertIn("caf\u00e9/\u4e2d:2", [h.key for h in hits])

    def test_reader_without_vectors(self):
        from test_agent_models import write_model

        model = self.root / "reader"
        write_model(model, scoring=True)
        weights = model / "model.safetensors"
        raw = weights.read_bytes()
        body = 8 + int.from_bytes(raw[:8], "little")
        # All-zero weights score every passage alike, so the reader keeps the word order.
        weights.write_bytes(raw[:body] + bytes(len(raw) - body))
        reader = AgentModel(str(model))
        for place, moves in ((10, True), (19, True), (22, False)):
            with self.subTest(place=place):
                db, order = self.layout({"chat": [0, place]}, embedder=None, reader=reader)
                expected = self.moved(order, "chat:1") if moves else order
                self.assertEqual(db.recall("zebra", k=0), [])
                for k in (1, 4, 5, 20, 30):
                    self.assertEqual(self.keys(db, k=k), expected[:k])
                scores = [h.score for h in db.recall("zebra", k=30)]
                self.assertEqual(scores, sorted(scores, reverse=True))

    def test_context_keeps_the_best_whole_and_then_only_the_users_words(self):
        with tempfile.TemporaryDirectory() as folder, AgentStore(Path(folder, "c.agent")) as store:
            chat = [Entry(f"chat{n}/1", f"user: tomato note {n}\nassistant: long tomato reply {n}") for n in range(30)]
            other = [Entry(f"reply{n}/1", f"assistant: tomato reply part {n}") for n in range(5)]
            fact = [Entry(f"fact{n}", f"tomato fact {n}\nassistant: is not a label here") for n in range(5)]
            store.write("add", chat + other + fact)
            ranked = store.recall("tomato", k=100)
            self.assertEqual(len(ranked), 40)
            got = store.context("tomato", full=3, wide=38)
            want = []
            for rank, r in enumerate(ranked[:38]):
                if rank < 3 or r.key.startswith("fact"):
                    want.append((r.key, r.id, r.text, True))
                elif r.key.startswith("chat"):
                    want.append((r.key, r.id, r.text[:r.text.index("\n")], False))
            self.assertEqual([tuple(e) for e in got], want)
            self.assertEqual([e.text for e in store.context("tomato", full=40, wide=40)], [r.text for r in ranked])
            self.assertEqual(len(store.context("tomato")), sum(
                n < 10 or not r.text.startswith("assistant: ") for n, r in enumerate(ranked)))
            self.assertEqual(store.context("tomato", full=0, wide=0), [])
            size = len(ranked[0].text.encode()) + len(ranked[1].text.encode())
            self.assertEqual(len(store.context("tomato", limit=size)), 2)
            self.assertEqual(len(store.context("tomato", limit=size - 1)), 1)
            self.assertEqual(store.context("tomato", limit=0), [])
            for limit in (-1, 1.5, "9"):
                with self.assertRaises(ValueError):
                    store.context("tomato", limit=limit)
            for full, wide in ((-1, 5), (6, 5), (1.5, 5), (1, "5")):
                with self.assertRaises(ValueError):
                    store.context("tomato", full=full, wide=wide)

    def test_context_reads_an_old_revision_and_never_an_erased_text(self):
        with tempfile.TemporaryDirectory() as folder, AgentStore(Path(folder, "c.agent")) as store:
            old = store.write("one", [Entry("a/1", "user: my port is 4400\nassistant: noted")])
            store.write("two", [Entry("a/1", "user: my port is 5500\nassistant: noted")])
            self.assertEqual([e.text for e in store.context("port", full=0)], ["user: my port is 5500"])
            self.assertEqual([e.text for e in store.context("port", full=0, at=old.revision)], ["user: my port is 4400"])
            store.write("three", [Entry("a/1", erase=True)])
            self.assertEqual(store.context("port"), [])

    def test_without_embedder_or_reader_recall_is_still_search(self):
        db, order = self.layout({"chat": [0, 10]}, embedder=None)
        self.assertEqual(self.keys(db), order)
        with_vectors = self.open(self.root / "1.agent", embedder=None)
        self.assertEqual(self.keys(with_vectors, k=5), order[:5])
        other, order = self.layout({"chat": [0, 10]})
        self.assertEqual(self.keys(other), self.moved(order, "chat:1"))

    def test_random_threads_match_the_written_rule(self):
        def thread(key):
            at = max(key.rfind(c) for c in ":/#")
            return key[:at + 1] if at >= 0 else None

        def spread(hits, live):
            """Each pick costs lines within 16 of it, by text length, up to 0.2."""
            top, rest = hits[:20], [h.id for h in hits[20:]]
            low, high = top[-1].score, top[0].score
            worth = {h.id: (h.score - low) / (high - low) for h in top}
            size = {h.id: len(h.text.encode()) for h in top}
            out = []
            while worth:
                best = max(worth, key=worth.get)
                out.append(best)
                del worth[best]
                home = thread(live[best])
                for n in worth:
                    if home and thread(live[n]) == home:
                        if abs(int(live[n][len(home):]) - int(live[best][len(home):])) <= 16:
                            worth[n] -= 0.2 * min(size[n], 1600) / 1600
            return out + rest

        rng = random.Random(7)
        promoted = 0
        for trial in range(25):
            db = self.open()
            keys = [rng.choice(("a:", "b/", "c#", "n")) + str(i) for i in range(45)]
            written = db.write("seed", [Entry(k, ranked(rng.randrange(40))) for k in keys])
            live = dict(zip(written.ids, keys))
            for i, key in enumerate(rng.sample(keys, 6)):
                db.write(f"erase{i}", [Entry(key, erase=True)])
                live = {n: k for n, k in live.items() if k != key}
            base = db.search("zebra", k=100, expanded=True)
            order = spread(base, live)
            expected = list(order)
            ids = {key: n for n, key in live.items()}
            for anchor in order[:3]:
                home = thread(live[anchor])
                number = int(live[anchor][len(home):]) if home else 0
                after = next((ids[f"{home}{n}"] for n in range(number + 1, number + 9)
                              if home and f"{home}{n}" in ids), None)
                if after in order[4:20]:
                    expected = self.moved(order, after)
                    break
            promoted += expected != order
            for k in (3, 5, 12, 50):
                with self.subTest(trial=trial, k=k):
                    self.assertEqual([h.id for h in db.recall("zebra", k=k)], expected[:k])
        self.assertGreater(promoted, 3, "fixture: the rule should have applied")


class ImageTests(unittest.TestCase):
    """The -index file is derived. It may make opening faster, never different."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.agent"
        self.image = Path(folder.name) / "test.agent-index"

    def populate(self, count=60):
        with AgentStore(self.path) as db:
            for i in range(count):
                db.write(f"w{i}", [Entry(f"area/{i % 40}", f"build number {i} in region {i % 7}", vector=[i + 1, 5])])
            db.fork("fork", "side")
            db.work("work", "planner", ["area/1", "area/2"], version=db.sync("planner").head)
            self.assertTrue(db.index())

    @contextmanager
    def queued(self):
        """Hold the journal while callers pile up, so they must share a flush."""
        with self.path.open("rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield
            time.sleep(0.2)

    def facts(self, db):
        found = db.search("builds region 3", vector=[1, 2], k=20, expanded=True)
        old = db.search("number", vector=[2, 1], k=20, at=30)
        return ([(r.id, r.text, r.score) for r in found], [(r.id, r.text, r.score) for r in old],
                [db.get(f"area/{i}").text for i in range(40)], [(h.key, h.weight) for h in db.suggest("area/1")])

    def test_opening_builds_and_refreshes_an_index(self):
        with AgentStore(self.path) as db:
            for i in range(300):
                db.write(f"w{i}", [Entry(f"k{i}", f"fact {i}")])
            before = [(r.id, r.score) for r in db.search("fact 7", k=50)]
        self.assertFalse(self.image.exists())
        with AgentStore(self.path) as db:
            self.assertTrue(self.image.exists())
            self.assertEqual(self.image.stat().st_mode & 0o777, 0o600)
            self.assertEqual([(r.id, r.score) for r in db.search("fact 7", k=50)], before)
        # Bodies stay in the journal. The index holds keys, words and offsets.
        self.assertNotIn(b"fact 123", self.image.read_bytes())

    def test_bulk_replay_indexes_only_the_uncovered_records(self):
        # Few revisions can still mean a large replay. A tiny tail should
        # neither rewrite the image nor hide a newer version of a record.
        count = 16 * 1024
        with AgentStore(self.path) as db:
            for start in range(0, count - 1, 1024):
                db.write(str(start), [Entry(f"k{i}", f"fact {i}")
                                      for i in range(start, min(start + 1024, count - 1))])
        with AgentStore(self.path) as db:
            self.assertFalse(self.image.exists())
            db.write("boundary", [Entry("last", "final record")])
        with AgentStore(self.path) as db:
            self.assertEqual(self.image.stat().st_mode & 0o777, 0o600)
            self.assertEqual(db.browse(limit=1)[1], count)
            self.assertEqual(db.get("last").text, "final record")
            db.write("correct", [Entry("k0", "updated")])
        with self.image.open("rb") as original, AgentStore(self.path) as db:
            self.assertTrue(os.path.samestat(os.fstat(original.fileno()), self.image.stat()))
            self.assertEqual(db.get("k0").text, "updated")
            self.assertEqual(db.get("k0", at=1).text, "fact 0")
        self.image.write_bytes(b"truncated")
        with AgentStore(self.path) as db:
            self.assertGreater(self.image.stat().st_size, len(b"truncated"))
            self.assertEqual(db.get("k0").text, "updated")
            self.assertEqual(db.browse(limit=1)[1], count)
            db.verify()

    def test_every_damaged_index_is_refused_or_harmless(self):
        self.populate()
        good = self.image.read_bytes()
        with AgentStore(self.path) as db:
            expected = self.facts(db)
        step = max(1, len(good) // 400)
        for at in [*range(0, 4096, 37), *range(4096, len(good), step)]:
            for data in (good[:at] + bytes([good[at] ^ 0x41]) + good[at + 1:], good[:at]):
                self.image.write_bytes(data)
                try:
                    with AgentStore(self.path) as db:
                        self.assertEqual(self.facts(db), expected)
                except RuntimeError as error:
                    self.assertIn("damaged agent index", str(error))
                    # It removes itself, so the next open recovers.
                    with AgentStore(self.path) as db:
                        self.assertEqual(self.facts(db), expected)

    def test_index_from_another_journal_is_ignored(self):
        self.populate()
        foreign = self.image.read_bytes()
        self.path.unlink()
        with AgentStore(self.path) as db:
            for i in range(80):
                db.write(f"other{i}", [Entry(f"area/{i}", f"unrelated {i}", vector=[1, i + 1])])
        self.image.write_bytes(foreign)
        with AgentStore(self.path) as db:
            self.assertEqual(db.get("area/3").text, "unrelated 3")
            self.assertEqual(db.search("region"), [])

    def test_covered_record_damage_fails_closed(self):
        self.populate()
        data = bytearray(self.path.read_bytes())
        data[data.index(b"build number 59")] ^= 1
        self.path.write_bytes(data)
        with AgentStore(self.path) as db:
            self.assertEqual(db.get("area/18").text, "build number 58 in region 2")
            with self.assertRaisesRegex(RuntimeError, "damaged"):
                db.get("area/19")
            with self.assertRaisesRegex(RuntimeError, "damaged"):
                db.verify()

    def test_unwritable_folder_only_costs_speed(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores folder permissions")
        self.populate()
        self.image.unlink()
        os.chmod(self.path.parent, 0o500)
        try:
            with AgentStore(self.path) as db:
                self.assertFalse(db.index())
                db.write("more", [Entry("late", "still writes")])
                self.assertEqual(db.get("late").text, "still writes")
        finally:
            os.chmod(self.path.parent, 0o700)

    def test_compaction_removes_retired_words(self):
        with AgentStore(self.path) as db:
            db.write("old", [Entry("retired-key", "zanzibar")])
            db.write("gone", [Entry("retired-key", erase=True)])
            for i in range(5):
                db.write(f"w{i}", [Entry("k", f"value {i}")])
            db.index()
            self.assertIn(b"zanzibar", self.image.read_bytes())
            db.compact(keep_revisions=1)
        self.assertFalse(self.image.exists())
        with AgentStore(self.path) as db:
            db.index()
        self.assertNotIn(b"zanzibar", self.image.read_bytes())

    def test_group_commit_keeps_each_result_and_error(self):
        def write(i):
            for j in range(10):
                if i % 5 == 0:
                    with self.assertRaises(ValueError):
                        self.db.write(f"bad{i}-{j}", [Entry("k", "x", inputs=[9999999])])
                    continue
                first = self.db.write(f"{i}-{j}", [Entry(f"agent{i}", f"step {j}")])
                self.assertEqual(self.db.get(f"agent{i}").text, f"step {j}")
                self.assertEqual(self.db.get(f"agent{i}", at=first.revision).id, first.ids[0])
                again = self.db.write(f"{i}-{j}", [Entry(f"agent{i}", f"step {j}")])
                self.assertEqual((again.revision, again.ids), (first.revision, first.ids))
                revisions.append(first.revision)

        revisions = []
        with AgentStore(self.path) as self.db, ThreadPoolExecutor(20) as pool:
            with self.queued():
                jobs = [pool.submit(write, i) for i in range(20)]
            for job in jobs:
                job.result()
            head = self.db.sync("x").head
        self.assertEqual(sorted(revisions), list(range(1, 161)))
        self.assertIn(b"GRUP0001", self.path.read_bytes())
        with AgentStore(self.path) as db:
            self.assertEqual(db.sync("x").head, head)
            self.assertEqual({db.get(f"agent{i}").text for i in range(20) if i % 5}, {"step 9"})
            again = db.write("7-3", [Entry("agent7", "step 3")])
            self.assertIn(again.revision, revisions)

    def test_torn_group_is_all_or_nothing(self):
        with AgentStore(self.path) as db:
            db.write("base", [Entry("base", "kept")])
            start = self.path.stat().st_size
            with ThreadPoolExecutor(8) as pool:
                with self.queued():
                    for i in range(8):
                        pool.submit(db.write, f"w{i}", [Entry(f"g{i}", "grouped")])
            data = self.path.read_bytes()
        at = data.index(b"GRUP0001", start)
        frame = at - 32
        length = int.from_bytes(data[frame + 8:frame + 16], "little")
        end = at + length + 8
        first = int.from_bytes(data[frame:frame + 8], "little")
        for cut in range(frame, end):
            self.path.write_bytes(data[:cut])
            with AgentStore(self.path) as db:
                self.assertEqual(db.sync("x").head, first - 1)
                self.assertEqual(db.get("base").text, "kept")
        self.path.write_bytes(data[:end])
        with AgentStore(self.path) as db:
            self.assertGreater(db.sync("x").head, first)
        for at in range(frame, end, 5):
            self.path.write_bytes(data[:at] + bytes([data[at] ^ 1]) + data[at + 1:end])
            with self.assertRaises(RuntimeError):
                AgentStore(self.path)
