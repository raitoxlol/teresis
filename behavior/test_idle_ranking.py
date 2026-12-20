import math

from teresis import MemoryStore, Weights
from teresis.embed import pack

from .helpers import ScenarioCase


class LocalEncoder:
    name = "in-process-test"

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


def stage(s, mid, degrees):
    rad = math.radians(degrees)
    with s.transaction() as c:
        c.execute("INSERT INTO vectors VALUES (?, ?, ?)", (mid, LocalEncoder.name, pack([math.cos(rad), math.sin(rad)])))


class IdleRankingScenario(ScenarioCase):
    def test_nested_branch_publication_composes_hybrid_revision_idle_ranking_and_feedback(self):
        scope = "project/x"
        query = "what port does the Kestrel health check probe"
        now = [1000.]

        class Encoder(LocalEncoder):
            embed_query = LocalEncoder.embed

            def embed(self, texts):
                return [[0.0, 1.0] if text.startswith("Kestrel listens") else
                        [0.8, -0.6] if text.startswith("Night operations") else [1.0, 0.0] for text in texts]

        with MemoryStore(self.db, embedder=Encoder(), reranker=None, adaptive_retrieval=True,
                         consolidated_retrieval=True, clock=lambda: now[0],
                         weights=Weights(graph=0.1, min_cosine=0.9, vector_deadline_ms=500)) as s:
            basis = s.remember("Kestrel listens on port 4400", scope=scope).id
            peer = s.remember("Night operations follow a separate schedule.", scope=scope).id
            self.assertEqual(s.consolidate_batch()["processed"], 2)
            branches = s.branches(scope)
            branches.fork("task")
            dependent = branches.remember("task", "The Kestrel health check probes port 4400 every minute").id
            branches.fork("child", parent="task")
            fix = branches.remember("child", "The runbook now uses a managed service.", replaces=basis).id
            self.assertEqual([m.id for m in branches.recall("child", query)[:2]], [fix, dependent])
            self.assertEqual(s.record_retrieval_feedback(used=branches.recall("child", query)), 0)
            self.assertEqual(branches.merge("child")["target"], "task")
            self.assertEqual(s.consolidate_batch()["processed"], 0)
            args = dict(scope=scope, inherit=False, explain=True, touch=False)
            self.assertEqual([m.id for m in s.recall(query, **args)], [basis])
            self.assertEqual(s.retrieval_multipliers(), {})

            now[0] += 1
            merged = branches.merge("task")
            self.assertEqual(merged["status"], "merged")
            self.assertEqual(s.stats()["vectors"], 4)
            while s.consolidate_batch(limit=1)["more"]:
                pass
            hits = s.recall(query, **args)
            ids = [m.id for m in hits]
            self.assertEqual(set(ids), {fix, dependent, peer})
            self.assertLess(ids.index(fix), ids.index(dependent))
            stale = hits[ids.index(dependent)]
            self.assertEqual(stale.why["revised"]["by"], fix)
            self.assertIn("hybrid", stale.why)
            self.assertIn("consolidation", hits[ids.index(peer)].why)
            self.assertEqual(s.record_retrieval_feedback(corrected=[stale]), 1)
            weights = s.retrieval_multipliers()
            self.assertTrue(weights)

            self.assertEqual(branches.rollback(merged["merge_id"])["status"], "rolled_back")
            self.assertEqual([m.id for m in s.recall(query, **args)], [basis])
            self.assertEqual(s.stats()["vectors"], 2)
            self.assertFalse(s._q("SELECT 1 FROM memory_edges"))
            self.assertFalse(s._q("SELECT 1 FROM consolidation_links"))
            self.assertEqual(s.record_retrieval_feedback(corrected=[stale]), 0)
            self.assertEqual(s.retrieval_multipliers(), weights)

    def test_consolidation_only_processes_branch_writes_after_merge(self):
        scope = "project/x"
        with MemoryStore(self.db, embedder=None, reranker=None, adaptive_retrieval=True) as s:
            main = s.remember("Aardvark investigation", scope=scope).id
            self.assertEqual(s.consolidate_batch()["processed"], 1)
            branches = s.branches(scope)
            branches.fork("task")
            staged = branches.remember("task", "Cymbal rehearsal").id
            branch_hit = next(m for m in branches.recall("task", "cymbal") if m.id == staged)
            self.assertEqual(s.record_retrieval_feedback(used=[branch_hit]), 0)
            self.assertEqual(s.retrieval_multipliers(), {})
            self.assertEqual(s.consolidate_batch()["processed"], 0)
            self.assertEqual([m.id for m in s.recall(scope=scope, touch=False)], [main])
            merged = branches.merge("task")
            self.assertEqual(merged["status"], "merged")
            self.assertEqual(s.consolidate_batch()["processed"], 1)
            self.assertEqual(branches.rollback(merged["merge_id"])["status"], "rolled_back")
            self.assertEqual([m.id for m in s.recall(scope=scope, touch=False)], [main])

    def test_evidence_revision_still_runs_with_consolidation_and_feedback_enabled(self):
        scope = "project/x"
        opts = dict(reranker=None, adaptive_retrieval=True, consolidated_retrieval=True)
        with MemoryStore(self.db, embedder=None, **opts) as s:
            basis = s.remember("Our cloud provider is AWS", scope=scope, key="infra.cloud").id
            dependent = s.remember("We store backups in S3 buckets with weekly lifecycle rules",
                                   scope=scope, meta={"derived_from": [basis]}).id
            replacement = s.remember("Our cloud provider is GCP", scope=scope, key="infra.cloud").id
            stage(s, dependent, 0)
            stage(s, replacement, 10)
            s.consolidate_batch()
        # Open the reader with its encoder so optional NumPy initialization
        # happens at startup, outside the first query's deadline.
        with MemoryStore(self.db, embedder=LocalEncoder(), **opts) as s:
            results = s.recall("where do we store backups", scope=scope, touch=False, explain=True)
            ids = [m.id for m in results]
            self.assertLess(ids.index(replacement), ids.index(dependent))
            old = results[ids.index(dependent)]
            self.assertEqual(old.why["revised"]["by"], replacement)
            self.assertEqual(s.record_retrieval_feedback(corrected=[old]), 1)

    def test_filtered_recall_keeps_incoming_bridge_below_unreadable_peers(self):
        opts = dict(reranker=None, consolidated_retrieval=True, weights=Weights(neighbor=0, entity_hop=0))
        with MemoryStore(self.db, embedder=None, **opts) as s:
            anchor = s.remember("Aardvark investigation", scope="project/x", tags=["visible"]).id
            reachable = s.remember("Cymbal rehearsal", scope="project/x", tags=["visible"]).id
            hidden = [s.remember(f"Extra turn {n}", scope="project/x", kind="episode").id for n in range(6)]
            stage(s, anchor, 0)
            with s.transaction() as c:
                c.executemany("INSERT INTO consolidation_links VALUES (?, ?, 'bridge', ?)",
                              [(peer, anchor, 0.9) for peer in hidden] + [(reachable, anchor, 0.7)])
        with MemoryStore(self.db, embedder=LocalEncoder(), **opts) as s:
            results = s.recall("aardvark", scope="project/x", tags=["visible"], touch=False, explain=True)
            self.assertEqual([m.id for m in results], [anchor, reachable])
            self.assertEqual(results[1].why["consolidation"]["hops"], 1)

    def test_idle_bridges_are_two_hop_scoped_live_and_optional(self):
        opts = dict(embedder=None, reranker=None, consolidated_retrieval=True,
                    weights=Weights(min_cosine=0.85, neighbor=0, entity_hop=0))
        with MemoryStore(self.db, **opts) as s:
            a = s.remember("Aardvark investigation", scope="project/x", tags=["visible"]).id
            b = s.remember("Banyan departure", scope="project/x").id
            c = s.remember("Cymbal rehearsal", scope="project/x", tags=["visible"]).id
            secret = s.remember("Dragonfly meeting", scope="project/y").id
            for mid, angle in [(a, 0), (b, 40), (c, 80), (secret, 40)]:
                stage(s, mid, angle)
            while s.consolidate_batch(limit=1)["more"]:
                pass
        with MemoryStore(self.db, **{**opts, "embedder": LocalEncoder()}) as s:
            query = dict(query="aardvark", scope="project/x", k=5, explain=True, touch=False)
            result = s.recall(**query)
            self.assertEqual([m.id for m in result], [a, b, c])
            self.assertEqual(result[-1].why["consolidation"], {"anchor": a, "hops": 2, "via": b})
            self.assertEqual([m.id for m in s.recall(**query, lexical_only=True)], [a])
            self.assertEqual([m.id for m in s.recall(**query, tags=["visible"])], [a])
            self.assertEqual([m.id for m in s.recall(**query, as_of=s.clock())], [a])
            s.forget(b)
            self.assertEqual([m.id for m in s.recall(**query)], [a])

    def test_feedback_from_agent_recall_reranks_after_reopen_without_affecting_lexical(self):
        opts = dict(embedder=None, reranker=None, adaptive_retrieval=True,
                    weights=Weights(vector=1.0, min_cosine=0.1, neighbor=0, entity_hop=0))
        with MemoryStore(self.db, **opts) as s:
            lexical = s.remember("Cardamom", scope="project").id
            dense = s.remember("The selected seasoning is coriander", scope="project").id
            stage(s, lexical, 90)
            stage(s, dense, 0)
        with MemoryStore(self.db, **{**opts, "embedder": LocalEncoder()}) as s:
            args = dict(query="cardamom", scope="project", touch=False, explain=True)
            before = s.recall(**args)
            self.assertEqual({m.id for m in before}, {lexical, dense})
            by_id = {m.id: m for m in before}
            for _ in range(15):
                self.assertEqual(s.record_retrieval_feedback(used=[by_id[dense]], corrected=[by_id[lexical]]), 2)
            weights = s.retrieval_multipliers()
            self.assertGreater(weights["vector"], 1)
            self.assertLess(weights["fts"], 1)
            fallback = [(m.id, m.score) for m in s.recall(**args, lexical_only=True)]
        with MemoryStore(self.db, **{**opts, "embedder": LocalEncoder()}) as s:
            self.assertEqual(s.retrieval_multipliers(), weights)
            tuned = s.recall(**args)
            self.assertEqual(tuned[0].id, dense)
            self.assertGreater(tuned[0].score, by_id[dense].score)
            s.embedder = None
            self.assertEqual([(m.id, m.score) for m in s.recall(**args)], fallback)
        with MemoryStore(self.tmp / "other.db", **opts) as s:
            self.assertEqual(s.retrieval_multipliers(), {})
