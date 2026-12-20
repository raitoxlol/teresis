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

    def test_stdio_lost_correction_and_idempotence(self):
        import json
        import subprocess
        import sys

        def tool(name, **args):
            msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "memory_" + name, "arguments": args}}
            process = subprocess.run(
                [sys.executable, "-m", "teresis", "agent", "--db", str(self.path), "--session", "worker"],
                input=json.dumps(msg) + "\n", text=True, capture_output=True, check=True)
            return json.loads(process.stdout)["result"]

        self.store.write("seed", [Entry("city", "Oslo")])
        self.assertEqual(tool("find", query="oslo")["structuredContent"]["keys"], ["city"])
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
