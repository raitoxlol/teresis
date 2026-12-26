import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from teresis import MemoryStore, Weights, embed
from teresis.cli import main


class OfflineEmbedders(unittest.TestCase):
    def test_fastembed_from_env_loads_local_model_and_distinguishes_queries(self):
        encoder = Mock()
        encoder.passage_embed.return_value = iter([[1, 0]])
        encoder.query_embed.return_value = iter([[0, 1]])
        module = SimpleNamespace(TextEmbedding=Mock(return_value=encoder))
        env = {"TERESIS_EMBED": "fastembed", "TERESIS_EMBED_PATH": "/models/bge", "TERESIS_EMBED_CACHE": "/cache",
               "TERESIS_EMBED_QUERY_PREFIX": "Search: "}
        with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules, {"fastembed": module}):
            model = embed.from_env()
            self.assertEqual(model.embed([]), [])
            self.assertEqual(model.embed_query([]), [])
            module.TextEmbedding.assert_not_called()
            self.assertEqual(model.name, "fastembed:BAAI/bge-small-en-v1.5")
            self.assertEqual(model.embed(["text"]), [[1.0, 0.0]])
            self.assertEqual(model.embed_query(["text"]), [[0.0, 1.0]])
        encoder.passage_embed.assert_called_once_with(["text"])
        encoder.query_embed.assert_called_once_with(["Search: text"])
        module.TextEmbedding.assert_called_once_with(model_name="BAAI/bge-small-en-v1.5", cache_dir="/cache",
                                                      specific_model_path="/models/bge", local_files_only=True,
                                                      threads=2, providers=["CPUExecutionProvider"])

    def test_reranker_accepts_offline_options(self):
        encoder = Mock()
        encoder.rerank.return_value = iter([1])
        module = SimpleNamespace(TextCrossEncoder=Mock(return_value=encoder))
        with patch.dict(sys.modules, {"fastembed.rerank.cross_encoder": module}):
            model = embed.FastEmbedReranker("reranker", local_files_only=True, specific_model_path="/models/ce",
                                           cache_dir="/cache", threads=3, providers=("CPUExecutionProvider",))
        self.assertEqual(model.rerank("query", []), [])
        self.assertEqual(model.rerank("query", ["doc"]), [1.0])
        module.TextCrossEncoder.assert_called_once_with(model_name="reranker", cache_dir="/cache",
                                                         specific_model_path="/models/ce", local_files_only=True,
                                                         threads=3, providers=["CPUExecutionProvider"])


class HybridRetrieval(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.encoder = SimpleNamespace(name="local", embed=Mock(side_effect=lambda texts: [[1, 0] for _ in texts]),
                                       embed_query=Mock(return_value=[[1, 0]]))
        self.store = MemoryStore(":memory:", embedder=self.encoder, reranker=None, clock=lambda: self.now,
                                 weights=Weights(neighbor=0, entity_hop=0, vector_deadline_ms=500))
        self.addCleanup(self.store.close)

    def put(self, mid, content, vec=None, *, at=1000, scope="team", session=None, **fields):
        meta = {} if session is None else {"session_id": session}
        self.store.import_([dict(id=mid, content=content, scope=scope, created_at=at, kind="episode", meta=meta,
                                 **fields)])
        if vec is not None:
            self.store._conn.execute("INSERT INTO vectors VALUES (?, ?, ?)", [mid, self.encoder.name, embed.pack(vec)])

    def recall(self, **kwargs):
        return self.store.recall("woodland", scope="team", inherit=False, touch=False, explain=True, **kwargs)

    def test_branch_merge_indexes_semantic_only_hits_and_rollback_removes_them(self):
        scope = "project/woodland"
        branches = self.store.branches(scope)
        branches.fork("task")
        staged = branches.remember("task", "The grove contains birch trees").id
        query = dict(scope=scope, inherit=False, touch=False, explain=True)
        self.assertEqual(branches.recall("task", "woodland"), [])
        self.assertEqual(self.store.recall("woodland", **query), [])
        self.encoder.embed.assert_not_called()

        merge = branches.merge("task")
        self.assertEqual(merge["status"], "merged")
        self.encoder.embed.assert_called_once_with(["The grove contains birch trees"])
        self.assertEqual(self.store.recall("woodland", lexical_only=True, **query), [])
        hits = self.store.recall("woodland", **query)
        self.assertEqual([m.id for m in hits], [staged])
        self.assertEqual(hits[0].why["hybrid"], {"lexical": 0.0, "dense": 1.0})
        self.assertEqual(branches.rollback(merge["merge_id"])["status"], "rolled_back")
        self.assertEqual(self.store.recall("woodland", **query), [])
        self.assertEqual(self.store.stats()["vectors"], 0)

    def test_branch_merge_keeps_lexical_publication_if_encoder_fails(self):
        scope = "project/woodland"
        branches = self.store.branches(scope)
        branches.fork("empty")
        self.assertEqual(branches.merge("empty")["changed"], 0)
        self.encoder.embed.assert_not_called()

        branches.fork("task")
        staged = branches.remember("task", "The grove contains birch trees").id
        self.encoder.embed.side_effect = RuntimeError("model unavailable")
        with self.assertLogs("teresis", "WARNING") as logs:
            self.assertEqual(branches.merge("task")["status"], "merged")
        self.assertIn("embedding failed, storing without vector: model unavailable", logs.output[0])
        self.assertEqual([m.id for m in self.store.recall("birch", scope=scope, touch=False)], [staged])
        self.assertEqual(self.store.stats()["vectors"], 0)

    def test_branch_merge_returns_rollback_id_if_vector_insert_fails(self):
        scope = "project/woodland"
        branches = self.store.branches(scope)
        branches.fork("task")
        staged = branches.remember("task", "The grove contains birch trees").id
        with self.store.transaction() as c:
            c.execute("CREATE TRIGGER reject_vector BEFORE INSERT ON vectors "
                      "BEGIN SELECT RAISE(ABORT, 'injected vector failure'); END")

        with self.assertLogs("teresis", "WARNING") as logs:
            merged = branches.merge("task")
        self.assertEqual(merged["status"], "merged")
        self.assertIn("injected vector failure", logs.output[0])
        self.assertEqual([m.id for m in self.store.recall("birch", scope=scope, touch=False)], [staged])
        self.assertEqual(self.store.stats()["vectors"], 0)
        self.assertEqual(branches.rollback(merged["merge_id"])["status"], "rolled_back")
        self.assertIsNone(self.store.get(staged))

    def test_cli_branch_merge_loads_the_configured_encoder(self):
        scope = "project/woodland"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "branch.db"
            with MemoryStore(path, embedder=None, reranker=None) as store:
                branches = store.branches(scope)
                branches.fork("task")
                staged = branches.remember("task", "The grove contains birch trees").id
            with patch("teresis.embed.from_env", return_value=self.encoder), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["branch", "merge", "task", "--scope", scope, "--db", str(path)]), 0)
            with MemoryStore(path, embedder=self.encoder, reranker=None) as store:
                self.assertEqual([m.id for m in store.recall("woodland", scope=scope, touch=False)], [staged])

    def test_successor_invalidation_rechecks_vectors_with_embedder_disabled(self):
        self.store.embedder = None
        args = dict(kind="episode", meta={"session_id": "walk"})
        original = self.store.remember("The trail starts near the bridge", **args).id
        self.now += 1
        successor = self.store.remember("The group stopped near a river", **args).id
        with self.store.transaction() as c:
            ids = iter([original])
            self.store._invalidate_episode_successors(c, ids)
            self.assertEqual(next(ids, None), original)

            c.execute("INSERT INTO vectors(memory_id, model, vec) VALUES (?,?,?)",
                      [successor, "offline", embed.pack([1.0, 0.0])])
            self.store._invalidate_episode_successors(c, iter([original]))
            self.assertIsNone(c.execute("SELECT 1 FROM vectors").fetchone())

    def test_branch_merge_invalidates_vectors_for_successors_of_a_retired_turn(self):
        scope = "project/woodland"
        args = dict(scope=scope, kind="episode", meta={"session_id": "walk"})
        original = self.store.remember("The trail starts near the bridge", **args).id
        self.now += 1
        successor = self.store.remember("The group stopped near a river", **args).id
        self.now += 1
        other = self.store.remember("They took notes", **{**args, "meta": {"session_id": "other"}}).id
        branches = self.store.branches(scope)
        branches.fork("task")
        replacement = branches.remember("task", "The guide prefers the northern path", replaces=original).id
        self.assertEqual(self.store.stats()["vectors"], 3)
        self.assertEqual(branches.merge("task")["status"], "merged")
        indexed = {r[0] for r in self.store._q("SELECT memory_id FROM vectors")}
        self.assertEqual(indexed, {original, other, replacement})
        self.assertNotIn(successor, indexed)

    def test_branch_merge_does_not_hold_writer_during_encoding_or_index_a_forgotten_row(self):
        scope = "project/woodland"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.db"
            with MemoryStore(path, embedder=self.encoder, reranker=None) as store, \
                    MemoryStore(path, embedder=None, reranker=None) as peer:
                branches = store.branches(scope)
                branches.fork("task")
                staged = branches.remember("task", "The grove contains birch trees").id
                forgotten = []

                def encode(texts):
                    forgotten.append(peer.forget(staged, hard=True))
                    return [[1, 0]]

                self.encoder.embed.side_effect = encode
                self.assertEqual(branches.merge("task")["status"], "merged")
                self.assertEqual(forgotten, [1])
                self.assertIsNone(store.get(staged))
                self.assertEqual(store.stats()["vectors"], 0)

    def test_contextual_embedding_uses_only_two_prior_visible_turns(self):
        self.put("older", "Older turn", at=993, session="same")
        self.put("earlier", "Earlier turn", at=995, session="same")
        self.put("tied", "Same instant, inserted earlier", session="same")
        self.put("foreign", "Other scope", scope="other", session="same")
        self.put("other", "Other session", session="other")
        self.put("future", "Future turn", at=1001, session="same")
        self.put("expired", "Expired turn", session="same", expires_at=1000)
        self.put("deleted", "Deleted turn", session="same", deleted_at=1000)
        self.put("obsolete", "Superseded turn", session="same")
        self.store.supersede("obsolete", "tied")
        result = self.store.remember("New turn", scope="team", kind="episode", meta={"session_id": "same"})
        self.encoder.embed.assert_called_once_with(["Earlier turn\nSame instant, inserted earlier\nNew turn"])
        self.assertEqual(self.store.get(result.id).content, "New turn")

    def test_retiring_an_episode_discards_its_context_vectors_only(self):
        for action in ("soft", "hard", "supersede", "replace"):
            with self.subTest(action=action), MemoryStore(":memory:", embedder=self.encoder, reranker=None,
                                                        clock=lambda: self.now) as store:
                def remember(content, session="a", scope="team", **fields):
                    self.now += 1
                    return store.remember(content, scope=scope, kind="episode", meta={"session_id": session}, **fields).id

                old = remember("Original episode", key="original")
                first = remember("Follow-up car")
                other = remember("Unrelated horse", session="b")
                foreign = remember("Foreign boat", scope="other")
                second = remember("Follow-up bike")
                third = remember("Following train")
                store.recall("sea", scope="team", touch=False)
                if action == "supersede":
                    store.supersede(old, third)
                elif action == "replace":
                    remember("Updated original episode", key="original")
                else:
                    store.forget(old, hard=action == "hard")
                remaining = {r[0] for r in store._q("SELECT memory_id FROM vectors")}
                self.assertTrue({first, second}.isdisjoint(remaining))
                self.assertTrue({other, foreign, third} <= remaining)
                self.assertFalse(store._vector_index_cache)

    def test_expired_intervening_turn_cannot_leave_a_forgotten_vector(self):
        def remember(content, **fields):
            self.now += 1
            return self.store.remember(content, scope="team", kind="episode", meta={"session_id": "a"}, **fields).id

        old = remember("Original episode")
        expired = remember("First follow-up", ttl_days=0.5 / 86400)
        first = remember("Another follow-up")
        second = remember("Last affected follow-up")
        third = remember("Unrelated to the original")
        self.store.forget(old, hard=True)
        remaining = {r[0] for r in self.store._q("SELECT memory_id FROM vectors")}
        self.assertTrue({expired, first, second}.isdisjoint(remaining))
        self.assertIn(third, remaining)

    def test_episode_embedding_does_not_hold_the_writer_or_store_stale_context(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.db"
            with MemoryStore(path, embedder=self.encoder, clock=lambda: self.now) as store, \
                    MemoryStore(path, embedder=None, clock=lambda: self.now) as peer:
                old = peer.remember("Original episode", kind="episode", meta={"session_id": "a"}).id

                def encode(texts):
                    self.assertEqual(texts, ["Original episode\nNew episode"])
                    self.assertEqual(peer.forget(old, hard=True), 1)
                    return [[1, 0]]

                self.encoder.embed.side_effect = encode
                self.now += 1
                new = store.remember("New episode", kind="episode", meta={"session_id": "a"}).id
                self.assertIsNone(store.get(old))
                self.assertEqual(store.get(new).content, "New episode")
                self.assertFalse(store._q("SELECT 1 FROM vectors WHERE memory_id=?", [new]))

    def test_fusion_preserves_lexical_authority_and_supports_pure_dense_matches(self):
        self.put("lex", "woodland grove")
        self.put("dense", "underwater cave", [1, 0])
        hits = self.recall()
        self.assertEqual([m.id for m in hits], ["lex", "dense"])
        self.assertAlmostEqual(hits[0].score, 0.6)
        self.assertAlmostEqual(hits[1].score, 0.4)
        self.assertEqual(hits[1].why["hybrid"], {"lexical": 0.0, "dense": 1.0})
        pure = self.store.recall("unmatched", scope="team", touch=False)
        self.assertEqual([(m.id, m.score) for m in pure], [("dense", 1.0)])

    def test_dense_shortlist_rechecks_visibility_and_preserves_vector_ties(self):
        self.put("a", "First inserted")
        self.put("東京🌲", "Second inserted")
        self.put("a\x00b", "Distinct from its prefix")
        self.put("hidden", "Outside the requested scope", scope="other")
        self.put("expired", "Past its deadline", expires_at=self.now - 1)
        # Simulate a shortlist containing stale hits in a different order from insertion.
        ids = ["東京🌲", "hidden", "a\x00b", "expired", "a"]
        with patch.object(self.store, "_vector_hits", return_value=([(mid, 1.0) for mid in ids], 0.0)):
            self.assertEqual([m.id for m in self.recall()], ["東京🌲", "a\x00b", "a"])

    def test_common_dense_similarity_does_not_masquerade_as_hybrid_evidence(self):
        self.store.w.hybrid_pool = 3
        self.put("lex", "woodland grove")
        self.put("strong", "underwater cave", [1, 0])
        self.put("ordinary", "mountain summit", [0.8, 0.6])
        for i in range(15):
            self.put(f"background-{i}", f"unrelated {i}", [0.75, 0.661437828])
        self.put("foreign", "another scope", [-1, 0], scope="other")
        for _ in range(2):
            hits = {m.id: m for m in self.recall(k=5)}
            self.assertAlmostEqual(hits["strong"].why["hybrid"]["dense"], 1.0)
            self.assertLess(hits["ordinary"].why["hybrid"]["dense"], 0.2)
        pure = self.store.recall("unmatched", scope="team", touch=False, explain=True)
        self.assertAlmostEqual(pure[1].why["hybrid"]["dense"], 0.8)

    def test_lexical_hit_can_get_dense_evidence_outside_the_dense_shortlist(self):
        self.store.w.hybrid_pool = 2
        self.put("lexical", "woodland creek")
        self.put("supported", "woodland grove", [0.6, 0.8])
        self.put("first", "underwater cave", [1, 0])
        self.put("second", "mountain summit", [0.8, 0.6])
        for i in range(5):
            self.put(f"background-{i}", f"unrelated {i}", [0, 1])

        hits = self.recall(k=2)
        self.assertEqual([m.id for m in hits], ["supported", "lexical"])
        self.assertAlmostEqual(hits[0].why["hybrid"]["dense"], (0.6 - 2.4 / 8) / (1 - 2.4 / 8))
        self.assertEqual(hits[1].why["hybrid"]["dense"], 0.0)
        self.assertEqual(self.store.recall("unmatched", scope="team", k=5, touch=False)[-1].id, "second")

    def test_zero_contrast_correction_keeps_the_last_recall_slot(self):
        self.store.w.hybrid_pool = 2
        self.put("lex", "woodland grove")
        self.put("stale", "underwater cave", [0.95, 0.3122499])
        self.put("fix", "mountain summit", [0.6, 0.8])
        self.store.update("stale", meta={"corrected_by": "fix"})
        for i in range(8):
            self.put(f"background-{i}", f"unrelated {i}", [0.59, 0.807403])
        self.assertEqual([m.id for m in self.recall(k=2)], ["lex", "fix"])

    def test_background_is_independent_of_requested_result_count(self):
        self.store.w.hybrid_pool = 2
        self.put("lex", "woodland grove")
        self.put("strong", "underwater cave", [1, 0])
        self.put("ordinary", "mountain summit", [0.8, 0.6])
        for i in range(8):
            self.put(f"background-{i}", f"unrelated {i}", [0.75, 0.661437828])
        for k in (5, 2, 5):
            hits = {m.id: m for m in self.recall(k=k, budget_tokens=100, defer_budget=True)}
            self.assertAlmostEqual(hits["ordinary"].why["hybrid"]["dense"], 1 / 11, places=6)

    def test_hybrid_neighbors_are_bounded_by_visible_version_scope_session_and_position(self):
        self.store.w.hybrid_pool = 1
        self.put("far", "Far back", [0.8, 0.6], at=993, session="same", tags=["allowed"])
        self.put("second", "Second back", [0.8, 0.6], at=994, session="same", tags=["allowed"])
        self.put("first", "First back", [0.8, 0.6], at=995, session="same", tags=["allowed"])
        self.put("excluded", "Hidden neighbor", [1, 0], at=996, session="same")
        self.put("foreign", "Other scope", [1, 0], at=996, scope="other", session="same", tags=["allowed"])
        self.put("other", "Other session", [0.8, 0.6], at=997, session="other", tags=["allowed"])
        self.put("retired", "Old version", [0.8, 0.6], at=997, session="same", tags=["allowed"])
        self.now = 998
        self.store.supersede("retired", "anchor")
        self.put("anchor", "woodland grove", [1, 0], at=998, session="same", tags=["allowed"])
        self.put("forward", "Forward turn", [0.8, 0.6], at=999, session="same", tags=["allowed"])
        self.put("future", "Future turn", [1, 0], at=1000, session="same", tags=["allowed"])
        self.now = 1000
        hits = self.recall(as_of=999, tags=["allowed"], k=8)
        self.assertEqual({m.id for m in hits}, {"anchor", "first", "second", "forward"})
        neighbors = {m.id: m.why["hybrid"]["neighbors"]["anchor"] for m in hits[1:]}
        self.assertAlmostEqual(neighbors["first"], 0.12)
        self.assertAlmostEqual(neighbors["second"], 0.06)
        self.assertAlmostEqual(neighbors["forward"], 0.12)

    def test_empty_error_and_no_index_keep_lexical_results_unmodified(self):
        self.put("lex", "woodland walks")
        self.put("second", "woodland and oceans")
        expected = self.recall(lexical_only=True)
        self.assertEqual(self.recall(), expected)
        self.put("dense", "underwater cave", [1, 0])
        expected = self.recall(lexical_only=True)
        self.encoder.embed_query.return_value = []
        self.assertEqual(self.recall(), expected)
        self.encoder.embed_query.side_effect = RuntimeError("model unavailable")
        self.assertEqual(self.recall(), expected)
        self.encoder.embed_query.side_effect = None
        self.encoder.embed_query.return_value = [[1, 0]]
        with patch.object(self.store, "_vector_hits", side_effect=TimeoutError):
            self.assertEqual(self.recall(), expected)

    def test_worker_timeout_and_busy_worker_do_not_change_lexical_ranking(self):
        self.store.w.vector_deadline_ms = 20
        self.put("lex", "woodland grove")
        self.put("dense", "underwater cave", [1, 0])
        expected = self.recall(lexical_only=True)
        started, release = Event(), Event()

        def slow(_):
            started.set()
            release.wait(2)
            return [[1, 0]]

        self.encoder.embed_query.side_effect = slow
        try:
            self.assertEqual(self.recall(), expected)
            self.assertTrue(started.wait(1))
            future = self.store._vector_future
            with patch.object(future, "result", wraps=future.result) as result:
                self.assertEqual(self.recall(), expected)
                result.assert_not_called()
            self.encoder.embed_query.assert_called_once()
        finally:
            release.set()

    def test_reranker_can_promote_dense_only_candidate(self):
        self.put("lex", "woodland grove")
        self.put("dense", "underwater cave", [1, 0])
        self.store.reranker = SimpleNamespace(rerank=Mock(return_value=[0.0, 1.0]))
        self.assertEqual([m.id for m in self.recall()], ["dense", "lex"])
        self.store.reranker.rerank.assert_called_once_with("woodland", ["woodland grove", "underwater cave"])

    def test_reranker_runs_on_lexical_fallback_but_not_lexical_only(self):
        self.put("lex", "woodland grove")
        self.put("second", "woodland walks in the tall hills")
        rerank = Mock(return_value=[0.0, 1.0])
        self.store.reranker = SimpleNamespace(rerank=rerank)
        control = self.recall(lexical_only=True)
        self.assertEqual(len(control), 2)
        rerank.assert_not_called()
        hits = self.recall()
        rerank.assert_called_once_with("woodland", [m.content for m in control])
        self.assertEqual({m.id for m in hits}, {m.id for m in control})
        self.assertTrue(all("rerank" in m.why and "hybrid" not in m.why for m in hits))

    def test_comparison_matches_each_semantic_clause_in_one_batch(self):
        query = "Compare woodland with roadside"
        self.store.w.min_cosine = 0.1
        self.put("forest", "Pine grove", [1, 0, 0], tags=["visible"])
        self.put("road", "Tarmac shoulder", [0, 1, 0], tags=["visible"])
        self.put("hidden", "Not permitted", [0, 1, 0])
        self.encoder.embed_query.return_value = [[0, 0, 1], [1, 0, 0], [0, 1, 0]]
        hits = self.store.recall(query, scope="team", tags=["visible"], explain=True, touch=False)
        self.encoder.embed_query.assert_called_once_with([query, "woodland", "roadside"])
        self.assertEqual({m.id: m.why["sub_query"] for m in hits}, {"forest": "woodland", "road": "roadside"})

        self.encoder.embed_query.return_value = [[0, 0, 1], [], []]
        self.assertEqual(self.store.recall(query, scope="team", tags=["visible"], touch=False), [])
        self.encoder.embed_query.return_value = [[0, 0, 1], [1, 0, 0], [0, 1, 0]]
        with patch.object(self.store, "_vector_hits", side_effect=[([], 0.0), ([("forest", 1.0)], 0.0), TimeoutError]):
            self.assertEqual(self.store.recall(query, scope="team", tags=["visible"], touch=False), [])

    def test_revision_filters_replacements_for_dense_only_hits(self):
        basis = self.store.remember("Backups use AWS", scope="team", key="backup.cloud").id
        dependent = self.store.remember("Recovery reads S3", scope="team", tags=["allowed"],
                                        meta={"derived_from": [basis]}).id
        self.now += 1
        current = self.store.remember("Backups use GCP", scope="team", key="backup.cloud").id
        self.store._conn.execute("DELETE FROM vectors WHERE memory_id=?", [current])

        self.assertEqual(self.recall(lexical_only=True), [])
        hits = self.recall()
        self.assertEqual([m.id for m in hits], [current, dependent])
        self.assertIn("hybrid", hits[1].why)
        self.assertEqual(hits[1].why["revised"]["by"], current)
        filtered = self.recall(tags=["allowed"])
        self.assertEqual([m.id for m in filtered], [dependent])
        self.assertIsNone(filtered[0].why["revised"]["by"])
