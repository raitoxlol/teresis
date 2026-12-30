import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from teresis import graph as G
from teresis.ranking import Weights
from teresis.store import MemoryStore


class EvidenceGraphTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.now = [1_700_000_000.0]
        self.store = MemoryStore(Path(self.td.name) / "g.db", embedder=None, reranker=None,
                                 clock=lambda: self.now[0])

    def tearDown(self):
        self.store.close()
        self.td.cleanup()

    def put(self, text, **kw):
        self.now[0] += 60.0
        return self.store.remember(text, scope="s", **kw).id

    def edges(self):
        if not G.has_edges(self.store._q):
            return set()
        return {(r[0], r[1], r[2]) for r in self.store._q("SELECT src, dst, kind FROM memory_edges")}

    def recall(self, query, **kw):
        self.now[0] += 60.0
        return self.store.recall(query, scope="s", k=5, touch=False, explain=True, **kw)

    def test_dependency_test_needs_value_subject_and_more(self):
        self.assertTrue(G.depends_on("Kestrel listens on port 4400", "The Kestrel health check probes port 4400 every minute"))
        self.assertFalse(G.depends_on("Kestrel listens on port 4400", "The Kestrel health check probes port 6600 every minute"))
        self.assertFalse(G.depends_on("Kestrel listens on port 4400", "Kestrel listens on port 4400 now"))
        self.assertFalse(G.depends_on("My editor is vim", "My editor is now helix"))
        self.assertFalse(G.depends_on("Maya lives in Osaka", "The Osaka office opens at nine"))
        self.assertFalse(G.depends_on("The API port is 8080", "The billing service port is 8080 behind the proxy"))

    def test_short_writes_and_revisions_skip_inference_but_keep_named_edges(self):
        basis = self.put("Kestrel is blue", key="color")
        statements = []
        self.store._conn.set_trace_callback(statements.append)
        try:
            first = self.put("Kestrel uses amber", key="setting")
            second = self.put("Kestrel is 4400", key="setting")
            last = self.put("Kestrel blue deployment plan changed today", key="setting",
                            replaces=second, meta={"derived_from": basis})
            self.put("Kestrel blue deployment plan rather than green", key="other")
            self.put("Kestrel blue deployment went from east to west", key="region")
        finally:
            self.store._conn.set_trace_callback(None)
        self.assertFalse(any("bm25(memories_fts)" in sql for sql in statements))
        self.store.close()
        self.store = MemoryStore(Path(self.td.name) / "g.db", embedder=None, reranker=None,
                                 clock=lambda: self.now[0])
        self.assertEqual(self.edges(), {(last, basis, G.DERIVED)})
        self.assertEqual([m.id for m in self.store.history(first)], [first, second, last])

    def test_only_live_fact_skips_inference_but_keeps_its_named_source(self):
        basis = self.put("Kestrel listens on port 4400", key="port")
        self.store.remember("Kestrel listens on port 5500", scope="other", key="port")
        statements = []
        self.store._conn.set_trace_callback(statements.append)
        try:
            latest = self.put("Kestrel listens on port 6600", key="port", meta={"derived_from": basis})
        finally:
            self.store._conn.set_trace_callback(None)
        self.assertFalse(any("bm25(memories_fts)" in sql for sql in statements))
        self.assertEqual(self.edges(), {(latest, basis, G.DERIVED)})
        self.put("Old health check", key="check")
        probe = self.put("The Kestrel health check probes port 6600 every minute", key="check")
        self.assertIn((probe, latest, G.DEPENDS), self.edges())

    def test_shortest_possible_inferred_edges(self):
        numeric = self.put("4400 is 4400", key="port")
        probe = self.put("Kestrel probes 4400", key="probe")
        color = self.put("Kestrel is blue", key="color")
        plan = self.put("Kestrel blue deployment plan", key="plan")
        self.assertEqual(self.edges(), {(probe, numeric, G.DEPENDS), (plan, color, G.DEPENDS)})

    def test_write_links_inferred_and_explicit_edges_without_episodes(self):
        basis = self.put("Kestrel listens on port 4400", key="kestrel.port")
        dep = self.put("The Kestrel health check probes port 4400 every minute")
        named = self.put("Deploys wait for the probe", meta={"derived_from": [dep, "missing"]})
        self.put("Kestrel health check probes port 4400 again", kind="episode")
        self.assertEqual(self.edges(), {(dep, basis, G.DEPENDS), (named, dep, G.DERIVED)})

    def test_superseded_basis_demotes_dependent_below_current_fact(self):
        self.put("My editor is vim", key="user.editor")
        dep = self.put("My editor setup for Python uses vim keybindings and the vim linter")
        new = self.put("My editor is now helix", key="user.editor")
        hits = self.recall("what is my editor setup for python")
        ids = [m.id for m in hits]
        self.assertLess(ids.index(new), ids.index(dep))
        revised = next(m for m in hits if m.id == dep).why["revised"]
        self.assertEqual((revised["hops"], revised["by"]), (1, new))
        self.assertIsNone(revised["basis"])  # the retired basis is not a hit, so its id is not shown

    def test_revision_surfaces_replacement_of_basis(self):
        basis = self.put("Our cloud provider is AWS", key="infra.cloud")
        dep = self.put("We store backups in S3 buckets with weekly lifecycle rules", meta={"derived_from": [basis]})
        new = self.put("Our cloud provider is GCP", key="infra.cloud")
        ids = [m.id for m in self.recall("where do we store backups")]
        self.assertEqual(ids[:2], [new, dep])

    def test_unkeyed_correction_of_basis_demotes_dependent(self):
        self.put("Standup is at 9am")
        dep = self.put("The standup reminder bot fires at 9am on weekdays")
        fix = self.put("Actually standup is at 10am, not 9am")
        ids = [m.id for m in self.recall("when should the standup reminder fire")]
        self.assertLess(ids.index(fix), ids.index(dep))

    def test_two_hop_dependents_are_flagged_with_half_doubt(self):
        a = self.put("Our cloud provider is AWS", key="infra.cloud")
        b = self.put("Backups are stored in S3 buckets", meta={"derived_from": [a]})
        c = self.put("Backup restore drills follow the S3 bucket runbook each quarter", meta={"derived_from": [b]})
        self.put("Our cloud provider is GCP", key="infra.cloud")
        hit = next(m for m in self.recall("how do backup restore drills work") if m.id == c)
        self.assertEqual(hit.why["revised"]["hops"], 2)
        self.assertAlmostEqual(hit.why["revised"]["doubt"], 0.5)

    def test_live_basis_and_as_of_before_revision_leave_rank_alone(self):
        self.put("Kestrel listens on port 4400", key="kestrel.port")
        dep = self.put("The Kestrel health check probes port 4400 every minute")
        before = self.now[0] + 1
        hits = self.recall("what port does the kestrel health check probe")
        self.assertEqual(hits[0].id, dep)
        self.assertNotIn("revised", hits[0].why or {})
        self.now[0] += 600
        self.put("Kestrel listens on port 6600", key="kestrel.port")
        past = self.recall("what port does the kestrel health check probe", as_of=before)
        self.assertEqual(past[0].id, dep)
        self.assertNotIn("revised", past[0].why or {})

    def test_revision_off_and_forget_cascade(self):
        basis = self.put("Kestrel listens on port 4400", key="kestrel.port")
        dep = self.put("The Kestrel health check probes port 4400 every minute")
        self.put("Kestrel listens on port 6600", key="kestrel.port")
        self.store.w = replace(self.store.w, revision=0.0)
        self.assertEqual(self.recall("what port does the kestrel health check probe")[0].id, dep)
        self.store.forget(dep, hard=True)
        self.assertFalse(any(dep in e[:2] or basis == e[1] and e[0] == dep for e in self.edges()))

    def test_propagation_pulls_adjacent_turn_two_hops_away(self):
        ids = [self.store.remember(t, scope="s", kind="episode").id for t in (
            "We talked about the lighthouse trip", "It was windy", "Mel brought a red kite")]
        self.now[0] += 10
        self.store.w = replace(self.store.w, graph=0.5)
        got = {m.id: m for m in self.recall("lighthouse trip")}
        self.assertIn(ids[2], got)
        self.assertIn("graph", got[ids[2]].why)

    def test_public_propagate_and_fallbacks(self):
        a = self.store.remember("Mel likes kites", scope="s", kind="episode").id
        b = self.store.remember("She flew one at the lake", scope="s", kind="episode").id
        self.assertEqual(self.store.propagate({a: 1.0}, scope="s"), {a: 1.0})  # graph off by default
        self.store.w = replace(self.store.w, graph=0.5)
        out = self.store.propagate({a: 1.0}, scope="s")
        self.assertGreater(out[b], 0)
        self.assertEqual(self.store.propagate({a: 1.0}, scope="other"), {a: 1.0})
        self.store.w = replace(self.store.w, graph_ms=-1.0)
        self.assertEqual(self.store.propagate({a: 1.0}, scope="s"), {a: 1.0})

    def test_sqlite_error_returns_ranking_unchanged(self):
        dep = self.put("The Kestrel health check probes port 4400 every minute")

        def broken(*_):
            raise sqlite3.OperationalError("boom")
        self.store.w = replace(self.store.w, graph=0.5)
        self.store._graph_scores = broken
        self.assertEqual(self.recall("kestrel health check")[0].id, dep)
        self.assertEqual(self.store.propagate({dep: 1.0}, scope="s"), {dep: 1.0})


class DownstreamBenchTests(unittest.TestCase):
    def test_downstream_corrections_all_pass_and_fail_without_revision(self):
        from bench.corrections_downstream import CASES, run
        self.assertEqual(len(CASES), 15)
        self.assertEqual(run()["failures"], [])
        before = run({"weights": Weights(revision=0.0)})
        self.assertEqual(before["by_group"]["control"]["passed"], 5)
        self.assertLess(before["passed"], 15)


if __name__ == "__main__":
    unittest.main()
