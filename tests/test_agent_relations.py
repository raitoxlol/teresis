"""Exact, explicitly sourced relationships in the native agent journal."""
from pathlib import Path
import random
import tempfile
import unittest

try:
    from teresis.agent_mcp import AgentServer
    from teresis.agent_store import AgentStore, Entry
except ModuleNotFoundError as exc:
    if exc.name != "teresis._mmap_native":
        raise
    raise unittest.SkipTest("native extension not built") from exc


class RelationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ops.agent"
        self.db = self.open()
        self.query = ("ops", "search", ["owner", "contact"])
        self.owner = Entry.relation("ops", "search", "owner", ["repo", "roster"])
        self.contact = Entry.relation("ops", "design", "contact", ["rotation"])

    def open(self, branch="main"):
        db = AgentStore(self.path, branch=branch)
        self.addCleanup(db.close)
        return db

    def populate(self):
        return self.db.write("seed", [self.owner, Entry("repo", "design"), Entry("roster", "design"),
                                      self.contact, Entry("rotation", "Ari")])

    def test_proof_uses_the_whole_declared_set_or_stops(self):
        db = self.db
        empty = db.resolve(*self.query)
        self.assertEqual((empty.status, empty.value, empty.inputs), ("missing", None, None))
        self.assertEqual(empty.keys, [self.owner.key])
        initial = self.populate()
        got = db.resolve(*self.query)
        self.assertEqual((got.status, got.value, got.revision), ("resolved", "Ari", initial.revision))
        self.assertEqual(got.keys, [self.owner.key, "repo", "roster", self.contact.key, "rotation"])
        self.assertEqual(got.inputs, initial.ids)
        self.assertEqual([(s.subject, s.relation) for s in got.steps],
                         [("search", "owner"), ("design", "contact")])
        self.assertEqual([(r.key, r.id, r.text) for r in got.steps[0].reports],
                         [("repo", initial.ids[1], "design"), ("roster", initial.ids[2], "design")])
        changed = db.write("update", [Entry("roster", "runtime")])
        new = db.resolve(*self.query)
        self.assertEqual((new.status, new.value, new.inputs, len(new.steps)), ("conflict", None, None, 1))
        self.assertEqual([r.id for r in new.steps[0].reports], [initial.ids[1], changed.ids[0]])
        db.write("drop", [Entry("roster", erase=True)])
        absent = db.resolve(*self.query)
        self.assertEqual((absent.status, absent.value, absent.inputs), ("missing", None, None))
        self.assertEqual(absent.steps[0].reports[1].id, 0)
        db.checkpoint()
        self.assertEqual(self.open().resolve(*self.query, at=initial.revision).value, "Ari")
        self.assertEqual(db.resolve(*self.query, at=changed.revision).status, "conflict")

    def test_an_added_authority_invalidates_a_conclusion_and_receipt(self):
        db = self.db
        self.populate()
        preview = db.resolve(*self.query)
        receipt = db.observe("read", "agent", [*preview.keys, "route"], version=preview.revision)
        proof = db.resolve(*self.query, at=receipt.revision)
        saved = db.publish("save", "agent", [Entry("route", proof.value, proof.inputs)], receipt=receipt.revision)
        self.assertEqual(db.get("route").text, "Ari")
        # All original sources still agree. Only the declaration has changed.
        self.open().write("audit", [Entry.relation("ops", "search", "owner", ["repo", "roster", "audit"]),
                                    Entry("audit", "platform")])
        self.assertEqual(db.resolve(*self.query).status, "conflict")
        self.assertEqual(db.get("route").id, 0)
        self.assertEqual(db.get("route", at=saved.revision).text, "Ari")
        pending = db.sync("agent").pending
        self.assertEqual({c.key for c in pending}, {"route", self.owner.key})
        with self.assertRaisesRegex(ValueError, "pending"):
            db.publish("late", "agent", [Entry("route", "stale", proof.inputs)], receipt=saved.revision)
        with self.assertRaisesRegex(ValueError, "stale"):
            db.write("bad", [Entry("route", "stale", proof.inputs)])

    def test_branch_and_compaction(self):
        db = self.db
        self.populate()
        fork = db.fork("fork", "what-if")
        other = self.open("what-if")
        other.write("local", [Entry("rotation", "Jo")])
        self.assertEqual(db.resolve(*self.query).value, "Ari")
        self.assertEqual(other.resolve(*self.query).value, "Jo")
        self.assertEqual(other.resolve(*self.query, at=fork.revision).value, "Ari")
        with self.assertRaises(ValueError):
            other.resolve(*self.query, at=fork.revision-1)
        db.merge("merge", "what-if")
        self.assertEqual(db.resolve(*self.query).value, "Jo")
        db.checkpoint()
        db.compact(keep_revisions=4)
        self.assertEqual(db.resolve(*self.query, at=fork.revision).value, "Ari")
        self.assertEqual(self.open().resolve(*self.query).value, "Jo")
        with self.assertRaises(ValueError):
            db.resolve(*self.query, at=1)

    def test_no_majority_no_inferred_edges_no_cycles_or_key_collisions(self):
        db = self.db
        rules = [Entry.relation("a/b", "街", "x", ["A", "B", "C"]),
                 Entry.relation("a", "b/街", "x", ["C"]),
                 Entry.relation("a%2Fb", "街", "x", ["B"])]
        ids = db.write("all", [*rules, Entry("A", "other"), Entry("B", "other"), Entry("C", "b/街")]).ids
        self.assertEqual(db.resolve("a/b", "街", ["x"]).status, "conflict")
        self.assertEqual(db.resolve("a%2Fb", "街", ["x"]).value, "other")
        loop = db.resolve("a", "b/街", ["x", "x"])
        self.assertEqual((loop.value, loop.inputs), ("b/街", [ids[1], ids[-1]]))
        self.assertEqual(len(loop.steps), 2)
        self.assertEqual(db.resolve("a", "b/街", ["y"]).status, "missing")

    def test_invalid_declarations_and_bounds(self):
        for bad in [[], ["a", "a"], [" "], ["a\nb"], ["k\0"], ["\r"], ["x" * 4097], [self.owner.key],
                    [str(i) for i in range(100)]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Entry.relation("ops", "search", "owner", bad)
        for name in ("", " ", "a\nb", "k\0", "x"*4096):
            with self.assertRaises(ValueError):
                Entry.relation(name, "service", "owner", ["a"])
        for path in ([], [""], ["x"]*51, ["x", ""]):
            with self.assertRaises(ValueError):
                self.db.resolve("ops", "service", path)
        with self.assertRaises(TypeError):
            self.db.resolve("ops", "service", "owner")
        for i, raw in enumerate(["unrelated", self.owner.text + "\nrepo", self.owner.text + "\n"]):
            self.db.write(str(i), [Entry(self.owner.key, raw)])
            with self.assertRaises(ValueError):
                self.db.resolve(*self.query)
        self.db.write("wrong type", [self.owner, Entry("repo", "two\nlines")])
        with self.assertRaises(ValueError):
            self.db.resolve(*self.query)

    def test_mcp_shows_sources_without_a_receipt(self):
        ids = self.populate().ids
        server = AgentServer(self.db, "reader")
        args = dict(scope="ops", subject="search", relations=["owner", "contact"])
        result = server.call_tool("memory_resolve", args)[1]
        self.assertEqual((result["value"], result["inputs"]), ("Ari", ids))
        self.assertEqual(result["keys"], self.db.resolve(*self.query).keys)
        self.assertEqual(result["steps"][0]["reports"][1]["key"], "roster")
        self.assertEqual(self.db.sync("reader").receipt, 0)
        for path in ("owner", [], [42], ["\t"], ["x"]*51):
            with self.assertRaises(ValueError):
                server.call_tool("memory_resolve", {**args, "relations": path})

    def test_conflict_cannot_be_hidden_by_missing_or_overflow(self):
        db = self.db
        keys = ["source/" + str(i) for i in range(99)]
        rule = Entry.relation("ops", "search", "owner", keys)
        db.write("many", [rule] + [Entry(k, "design") for k in keys])
        proof = db.resolve("ops", "search", ["owner"])
        self.assertEqual(len(proof.inputs), 100)
        with self.assertRaisesRegex(ValueError, "100 evidence"):
            db.resolve(*self.query)
        db.write("late", [Entry(keys[-1], "platform"), Entry(keys[1], erase=True)])
        stopped = db.resolve(*self.query)
        self.assertEqual((stopped.status, stopped.value, stopped.inputs), ("conflict", None, None))
        self.assertEqual(len(stopped.steps[0].reports), 99)

    def test_mcp_rejects_indirect_keys_that_cannot_be_read(self):
        db = self.db
        rule = Entry.relation("ops", "api", "owner", ["a"*4001])
        db.write("import", [rule, Entry("a"*4001, "Kai")])
        self.assertEqual(db.resolve("ops", "api", ["owner"]).value, "Kai")
        with self.assertRaises(ValueError):
            AgentServer(db, "a").call_tool("memory_resolve", dict(scope="ops", subject="api", relations=["owner"]))

    def test_random_revision_equivalence(self):
        db = self.db
        rng = random.Random(76124)
        subjects = [str(i) for i in range(14)]
        keys = {s: [s + "/" + k for k in "abc"] for s in subjects}
        db.write("rules", [Entry.relation("graph", s, "edge", keys[s]) for s in subjects])
        states = {}
        records = {}
        for step in range(200):
            subject = rng.choice(subjects)
            value = rng.choice(subjects)
            batch = [Entry(k, value) for k in keys[subject]]
            if rng.randrange(3) == 0:
                batch[1] = Entry(keys[subject][1], erase=True) if step % 2 else Entry(keys[subject][1], rng.choice(subjects))
            result = db.write(f"edit/{step}", batch)
            records.update({e.key: (i, e.text) for e, i in zip(batch, result.ids)})
            states[result.revision] = records.copy()
            for at in (result.revision, rng.choice(list(states))):
                origin = rng.choice(subjects)
                target = origin
                path = ["edge"] * rng.randrange(1, 9)
                status = "resolved"
                evidence = []
                for _ in path:
                    source = [states[at].get(k, (0, "")) for k in keys[target]]
                    evidence.append([i for i, _ in source])
                    if not all(i for i, _ in source):
                        target, status = None, "missing"
                        break
                    if len(set(v for _, v in source)) > 1:
                        target, status = None, "conflict"
                        break
                    target = source[0][1]
                got = db.resolve("graph", origin, path, at=at)
                self.assertEqual((got.value, got.status), (target, status))
                self.assertEqual([[r.id for r in s.reports] for s in got.steps], evidence)

    def test_refresh_reports_evidence_edits_even_when_answers_match(self):
        db = self.db
        absent = db.resolve_many("ops", ["search", "api"], ["owner", "contact"])
        self.assertIsNone(absent.since)
        self.assertEqual(absent.changes, {"search": ("missing", None), "api": ("missing", None)})
        first = self.populate()
        known = db.refresh(absent)
        self.assertEqual((known.since, known.revision, known.changes), (absent.revision, first.revision,
                                                                      {"search": ("resolved", "Ari")}))
        db.write("same", [Entry("roster", "design")])
        same = db.refresh(known)
        self.assertEqual(same.answers, known.answers)
        self.assertEqual(same.changes, known.changes)
        self.assertEqual(db.refresh(same).changes, {})
        db.write("add", [Entry.relation("ops", "search", "owner", ["repo", "roster", "audit"])])
        missing = db.refresh(same)
        self.assertEqual(missing.changes, {"search": ("missing", None)})
        self.open().write("dispute", [Entry("audit", "runtime")])
        conflict = db.refresh(missing)
        self.assertEqual(conflict.changes, {"search": ("conflict", None)})
        db.write("unrelated", [Entry("rotation", "Jo")])
        self.assertEqual(db.refresh(conflict).changes, {})  # Unreached second step.
        db.write("fix", [Entry("audit", "design")])
        new = db.refresh(conflict)
        self.assertEqual(new.changes, {"search": ("resolved", "Jo")})
        self.assertEqual(db.refresh(known, at=new.revision).answers, new.answers)
        self.assertEqual(known.answers["search"], ("resolved", "Ari"))
        with self.assertRaisesRegex(ValueError, "newer"):
            db.refresh(new, at=known.revision)

    def test_batch_invalidated_input_and_expired_handle(self):
        db = self.db
        first = self.populate()
        db.write("derived", [Entry("rotation", "Ari", [first.ids[1]])])
        batch = db.resolve_many("ops", ["design"], ["contact"])
        db.fork("child", "trial")
        db.branch = "trial"
        with self.assertRaisesRegex(ValueError, "another"):
            db.refresh(batch)
        db.branch = "main"
        with self.assertRaisesRegex(ValueError, "another"):
            self.open().refresh(batch)
        child = self.open("trial")
        child.write("edit", [Entry("repo", "runtime")])
        self.assertEqual(db.refresh(batch).changes, {})
        db.merge("accept", "trial")
        self.assertEqual(db.refresh(batch).changes, {"design": ("missing", None)})
        db.checkpoint()
        db.compact(keep_revisions=2)
        with self.assertRaisesRegex(ValueError, "another"):
            db.refresh(batch)
        self.assertEqual(batch.answers["design"], ("resolved", "Ari"))

    def test_batch_rejects_duplicates_and_is_atomic_on_error(self):
        db = self.db
        for subjects in ([], ["a", "a"], ["\n"]):
            with self.assertRaises(ValueError):
                db.resolve_many("ops", subjects, ["owner"])
        for args in (("abc", ["owner"]), (["a"], "owner")):
            with self.assertRaises(TypeError):
                db.resolve_many("ops", *args)
        self.populate()
        before = db.resolve_many("ops", ["search", "other"], ["owner", "contact"])
        db.write("malformed", [Entry("rotation", "two\nlines")])
        with self.assertRaises(ValueError):
            db.refresh(before)
        db.write("retry", [Entry("rotation", "Jo")])
        self.assertEqual(db.refresh(before).changes, {"search": ("resolved", "Jo")})
        self.assertEqual(before.answers["search"], ("resolved", "Ari"))

    def test_every_batch_change_matches_the_comparison_of_individual_proofs(self):
        db = self.db
        subjects = [str(i) for i in range(12)]
        path = ["next"] * 3
        db.write("seed", [Entry.relation("g", name, "next", [name]) for name in subjects] +
                 [Entry(name, str((i+1) % len(subjects))) for i, name in enumerate(subjects)])
        rng = random.Random(72251)
        prior = db.resolve_many("g", subjects, path)

        def single(name, revision):
            x = db.resolve("g", name, path, at=revision)
            return (x.status, x.value), [(s.id, [(r.key, r.id) for r in s.reports]) for s in x.steps]

        expected = {s: single(s, prior.revision) for s in subjects}
        for i in range(150):
            name = rng.choice(subjects)
            if i % 5 == 0:
                keys = [name, "mirror/" + name] if rng.randrange(2) else [name]
                edit = Entry.relation("g", name, "next", keys)
            else:
                key = ("mirror/" if rng.randrange(4) == 0 else "") + name
                edit = Entry(key, erase=True) if rng.randrange(6) == 0 else Entry(key, rng.choice(subjects))
            db.write(str(i), [edit])
            updated = db.refresh(prior)
            now = {s: single(s, updated.revision) for s in subjects}
            self.assertEqual(updated.answers, {s: now[s][0] for s in subjects})
            self.assertEqual(updated.changes, {s: now[s][0] for s in subjects if expected[s] != now[s]})
            self.assertEqual(prior.answers, {s: expected[s][0] for s in subjects})
            prior, expected = updated, now
