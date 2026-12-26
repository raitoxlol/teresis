import os
import signal
import subprocess
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path

if find_spec("teresis._mmap_native"):
    from teresis.mmap_store import Evidence, MmapStore, Relation, StepState


@unittest.skipUnless(find_spec("teresis._mmap_native"), "optional C++ extension is not built")
class MmapStoreTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "memory.teresis"

    def test_pending_across_checkpoint_replay_repair_and_rewind(self):
        with MmapStore(self.path) as store:
            basis = store.add("Paris", key="city")
            route = store.derive("Paris route", [basis])
            self.assertEqual(store.pending(limit=0).goals, [])
            store.checkpoint()
            latest = store.add("Rome", key="city")

        with MmapStore(self.path) as store:
            # Replaying the new city must invalidate the checkpointed route.
            self.assertEqual(store.pending(limit=2).goals, [(route, route)])
            for limit in (0, 1):
                with self.assertRaisesRegex(ValueError, "limit"):
                    store.pending(limit=limit)
            store.checkpoint()

        with MmapStore(self.path) as store:
            self.assertEqual(store.pending().goals, [(route, route)])
            store.derive("Rome route", [latest], repair=route)
            self.assertEqual(store.pending(limit=0).steps, [])

        with MmapStore(self.path) as store:
            self.assertEqual(store.pending(limit=0).goals, [])
            with store.rewind(latest) as past:
                self.assertEqual(past.pending().goals, [(route, route)])
            with store.rewind(route) as past:
                self.assertEqual(past.pending(limit=0).steps, [])
            late = store.add("Old itinerary", evidence=[Evidence(basis, Relation.DERIVES)])
            self.assertEqual(store.pending().goals, [(late, late)])

    def test_goal_repairs_follow_revisions_not_retired_prerequisites(self):
        with MmapStore(self.path) as store:
            basis = store.add("Pinecone", key="provider")
            independent = store.add("west")
            draft = store.derive("redwood", [basis, independent], key="draft")
            deploy = store.derive("deploy", [draft])
            store.add("spruce", key="provider")
            latest = store.add("oak", key="provider")
            store.checkpoint()

        with MmapStore(self.path) as store:
            plan = store.focus("redwood")
            self.assertEqual(plan.goals, [(draft, draft)])
            self.assertEqual(plan.steps[-1].inputs, [(basis, latest), (independent, independent)])
            self.assertEqual([s.state for s in store.resume([deploy]).steps], [
                StepState.CURRENT, StepState.CURRENT, StepState.READY, StepState.WAITING,
            ])
            self.assertEqual(store.pending().goals, [(draft, draft), (deploy, deploy)])
            with self.assertRaisesRegex(ValueError, "limit"):
                store.resume([deploy], limit=3)
            with self.assertRaisesRegex(ValueError, "not ready"):
                store.derive("too soon", [draft], repair=deploy)
            for wrong in ([basis, independent], [latest], [independent, latest], [latest, latest]):
                with self.assertRaises(ValueError):
                    store.derive("wrong", wrong, repair=draft)
            with self.assertRaisesRegex(ValueError, "superseded"):
                store.derive("lost race", [basis])
            with self.assertRaisesRegex(ValueError, "new key"):
                store.derive("overwrite", [latest], key="draft")
            self.assertEqual(len(store), 6)
            fixed = store.derive("rewritten", [latest, independent], repair=draft)
            self.assertEqual(store.lookup("draft"), fixed)
            self.assertEqual(store.focus("redwood").goals, [(draft, fixed)])
            self.assertEqual(store.hybrid("redwood"), [])
            self.assertEqual(store.focus("nonexistent").goals, [])
            self.assertEqual(store.resume([deploy]).steps[-1].state, StepState.READY)
            replacement = store.add("fresh decision", replaces=fixed)
            self.assertEqual(store.lookup("draft"), 0)
            plan = store.resume([draft, deploy])
            self.assertEqual([s.id for s in plan.steps], [replacement, deploy])
            self.assertEqual(plan.steps[-1].inputs, [(draft, replacement)])

    def test_reactive_diamond_resumes_on_budget_and_reuses_unaffected_branch(self):
        calls = []

        def join(rows):
            calls.append([r.id for r in rows])
            return "/".join(r.content for r in rows)

        with MmapStore(self.path) as store:
            a = store.add("Paris", key="city")
            b = store.add("paperless")
            shared = store.compute("route", [a], join)
            left = store.compute("left", [shared, b], join)
            right = store.compute("right", [shared], join)
            stable = store.compute("stable", [b], join)
            goal = store.compute("ticket", [right, left, stable], join)
            self.assertEqual(store.compute("ticket", [right, left, stable], join), goal)
            with self.assertRaisesRegex(ValueError, "differ"):
                store.compute("ticket", [left, right, stable], join)
            self.assertEqual(len(calls), 5)
            new = store.add("Rome", key="city")
            calls.clear()
            tools = dict.fromkeys(["route", "left", "right", "stable", "ticket"], join)
            with self.assertRaisesRegex(ValueError, "limit"):
                store.refresh([goal], tools, budget=1, limit=6)
            store.refresh([goal], tools, budget=0)
            store.refresh([goal], {"ticket": join}, budget=20)
            self.assertFalse(calls)
            store.refresh([goal], tools, budget=1, limit=7)
            self.assertEqual(calls, [[new]])
            store.checkpoint()

        with MmapStore(self.path) as store:
            plan = store.refresh([goal], tools, budget=20)
            self.assertTrue(all(s.state == StepState.CURRENT for s in plan.steps))
            result = store.get(plan.goals[0][1])
            self.assertEqual(result.content, "Rome/Rome/paperless/paperless")
            self.assertEqual(store.lookup("stable"), stable)
            self.assertEqual(store.lookup("ticket"), result.id)
            self.assertEqual(store.pending().steps, [])
            store.refresh([goal], tools, budget=20)
            self.assertEqual(len(calls), 4)
            self.assertEqual(store.compute("route", [new], join), store.lookup("route"))
            changed = store.add("Lima", key="city")
            self.assertEqual(store.get(store.compute("route", [changed], join)).content, "Lima")

    def test_compute_validation_before_and_after_checkpoint(self):
        with MmapStore(self.path) as store, MmapStore(self.path) as other:
            a = store.add("a")
            b = store.add("b")
            goal = store.add("result", key="goal", evidence=[
                Evidence(b, Relation.DERIVES), Evidence(a, Relation.SUPPORTS),
                Evidence(a, Relation.DERIVES),
            ])
            for checkpoint in (False, True):
                if checkpoint:
                    store.checkpoint()
                self.assertEqual(store.compute("goal", [b, a], self.fail), goal)
                for inputs in ([], [b], [a, b], [b, a, b]):
                    with self.assertRaisesRegex(ValueError, "inputs differ"):
                        store.compute("goal", inputs, self.fail)
                dispute = other.add("dispute", evidence=[Evidence(a, Relation.CONTRADICTS)])
                if checkpoint:
                    other.checkpoint()
                self.assertEqual(store.resume([goal]).steps[-1].state, StepState.BLOCKED)
                with self.assertRaisesRegex(ValueError, "blocked"):
                    store.compute("goal", [b, a], self.fail)
                with self.assertRaisesRegex(ValueError, "blocked"):
                    store.compute("next", [goal], self.fail)
                other.add("withdrawn", replaces=dispute)

    def test_derive_rejects_stale_and_superseded_inputs_before_tool(self):
        with MmapStore(self.path) as store:
            root = store.add("old")
            child = store.derive("child", [root])
            goal = store.derive("goal", [child])
            store.add("new", replaces=root)
            with self.assertRaisesRegex(ValueError, "stale"):
                store.compute("next", [goal], self.fail)
            with self.assertRaisesRegex(ValueError, "superseded"):
                store.derive("next", [goal, root])
            with self.assertRaisesRegex(IndexError, "unknown node"):
                store.derive("next", [root, 99])

    def test_conflicting_basis_blocks_both_directions_and_transitive_use(self):
        with MmapStore(self.path) as store:
            a = store.add("one")
            b = store.derive("two", [a], key="b")
            c = store.derive("three", [b], key="c")
            dispute = store.add("dispute", evidence=[Evidence(a, Relation.CONTRADICTS)])
            self.assertEqual(store.resume([dispute]).steps[0].conflicts, [a])
            plan = store.resume([c])
            self.assertEqual(plan.steps[0].conflicts, [dispute])
            self.assertTrue(all(s.state == StepState.BLOCKED for s in plan.steps))
            with self.assertRaisesRegex(ValueError, "blocked"):
                store.derive("not checked", [c])
            with self.assertRaisesRegex(ValueError, "blocked"):
                store.compute("c", [b], self.fail)
            store.add("withdrawn", replaces=dispute)
            self.assertEqual(store.resume([c]).steps[-1].state, StepState.CURRENT)
            store.add("new", replaces=a)
            store.add("disputed result", evidence=[Evidence(b, Relation.CONTRADICTS)])
            plan = store.refresh([c], {"b": self.fail, "c": self.fail}, budget=2)
            self.assertEqual(plan.steps[-1].state, StepState.BLOCKED)

    def test_rebinding_cycle_and_dependents_are_never_scheduled(self):
        with MmapStore(self.path) as store:
            old = store.add("version 1")
            use = store.derive("use", [old], key="use")
            goal = store.derive("goal", [use], key="goal")
            store.add("version 2", replaces=old, evidence=[Evidence(use, Relation.DERIVES)])
            plan = store.refresh([goal], {"use": self.fail, "goal": self.fail}, budget=2)
            self.assertEqual(len(plan.steps), 3)
            self.assertTrue(all(s.state == StepState.UNRESOLVED for s in plan.steps))
            with self.assertRaisesRegex(ValueError, "not ready"):
                store.derive("wrong", [use], repair=goal)

    def test_failed_tool_leaves_durable_prefix_and_rejects_reentrant_writes(self):
        with MmapStore(self.path) as store:
            x = store.add("input")
            a = store.derive("A", [x], key="a")
            b = store.derive("B", [a], key="b")
            store.add("new", replaces=x)
            with self.assertRaisesRegex(RuntimeError, "callback"):
                store.refresh([b], {"a": lambda _: "AA", "b": lambda _: store.add("bad")}, budget=2)
            self.assertEqual(len(store), 5)
        with MmapStore(self.path) as store:
            self.assertEqual(store.get(store.lookup("a")).content, "AA")
            self.assertEqual(store.pending().goals, [(b, b)])
            plan = store.refresh([b], {"a": self.fail, "b": lambda _: "BB"}, budget=2)
            self.assertEqual(plan.goals, [(b, 6)])

    def test_maxsim_and_revision_replay(self):
        with MmapStore(self.path) as store:
            old = store.add("old", [[1, 0]], key="state")
            derived = store.add("derived", [[0, 1]], evidence=[Evidence(old, Relation.DERIVES)])
            independent = store.add("independent", [[1, 1]], evidence=[Evidence(old, Relation.CONTRADICTS)])
            replacement = store.add("new", [[1, 0], [0, 1]], key="state")
            late = store.add("late", [[0, 1]], evidence=[Evidence(derived, Relation.DERIVES)])
            self.assertEqual(store.get(late).stale_hops, 2)
            with MmapStore(self.path, read_only=True) as reader:
                self.assertEqual(reader.get(late).stale_hops, 2)
                self.assertEqual(reader.lookup("state"), replacement)

        with MmapStore(self.path) as store:
            hits = store.search([[1, 0], [0, 1]], k=5)
            self.assertEqual([h.id for h in hits], [replacement, independent])
            self.assertAlmostEqual(hits[0].score, 2.0)
            self.assertEqual(len(store.search([[0, 1]], include_stale=True)), 4)
            self.assertEqual(store.get(old).superseded_by, replacement)
            self.assertEqual(store.get(independent).stale_hops, 0)
            self.assertEqual(store.get(late).stale_hops, 2)
            self.assertEqual(
                [(e.source, e.target, e.relation) for e in store.walk(late, 2, incoming=True)],
                [(derived, late, Relation.DERIVES), (old, derived, Relation.DERIVES)],
            )
            self.assertEqual(
                [(e.target, e.relation) for e in store.walk(old) if e.relation == Relation.SUPERSEDES],
                [(replacement, Relation.SUPERSEDES)],
            )
            for vector in ([0, 0], [1], [float("nan"), 0]):
                with self.assertRaises(ValueError):
                    store.add("invalid", [vector])
            self.assertEqual(len(store), 5)

    def test_repeated_broad_search_tracks_writes_and_replaced_files(self):
        with MmapStore(self.path) as store:
            for i in range(75):
                store.add("deployment", key=f"ticket{i}")
            with MmapStore(self.path, read_only=True) as reader:
                for handle in (store, reader):
                    self.assertEqual(len(handle.hybrid("deployment", k=50)), 50)
                store.add("retired", key="ticket0")
                for handle in (store, reader):
                    self.assertNotIn(1, [h.id for h in handle.hybrid("deployment", k=50)])
                store.add("retired", key="ticket1")
                store.checkpoint()
                self.assertNotIn(2, [h.id for h in reader.hybrid("deployment", k=50)])

    def test_repeated_broad_search_reranks_for_each_request(self):
        with MmapStore(self.path) as store:
            source = store.add("original", key="source")
            store.derive("deployment deployment deployment", [source])
            store.add("replacement", key="source")
            for i in range(75):
                store.add("deployment", [[i % 2, 1 - i % 2]])

            def results(handle, vectors, k, stale):
                return [(h.id, h.score) for h in handle.hybrid("deployment", vectors, k, include_stale=stale)]

            for args in [((), 5, True), ((), 50, False), ([[1, 0]], 10, False),
                         ([[0, 1]], 20, False), ((), 60, False), ((), 50, True)]:
                with MmapStore(self.path, read_only=True) as fresh:
                    self.assertEqual(results(store, *args), results(fresh, *args))

    def test_native_lexical_and_hybrid_after_replay(self):
        with MmapStore(self.path) as store:
            exact = store.add("The cafés are connecting", [[0, 1]], key="wire")
            dense = store.add("Unrelated result", [[1, 0], [0, 1]])
            stale = store.add("Connection cache", [[1, 0]], evidence=[Evidence(exact, Relation.DERIVES)])
            replacement = store.add("Café connection guide", [[-1, 0]], key="wire")
        with MmapStore(self.path) as store:
            self.assertEqual([h.id for h in store.hybrid("cafes connected")], [replacement])
            hits = store.hybrid("cafes connected", [[1, 0], [0, 1]])
            self.assertEqual([h.id for h in hits], [replacement, dense])
            self.assertIn(stale, [h.id for h in store.hybrid("connection", include_stale=True)])

    def test_session_context_and_neighbor_boost_after_replay(self):
        with MmapStore(self.path) as store:
            anchor = store.add("telescope", [[1, 0]], session="first")
            other = store.add("isolated", [[1, 0]], session="other")
            neighbor = store.add("eyepiece", [[1, 0]], session="first")
            last = store.add("observatory", [[1, 0]], session="first")
        with MmapStore(self.path) as store:
            self.assertEqual(store.context("sky", "first"), "eyepiece\nobservatory\nsky")
            self.assertEqual(store.context("sky", "first", replaces=last), "telescope\neyepiece\nsky")
            ids = [h.id for h in store.hybrid("telescope", [[1, 0]])]
            self.assertEqual(ids[0], anchor)
            self.assertLess(ids.index(neighbor), ids.index(other))

    def test_hybrid_subtracts_background_from_outside_dense_pool(self):
        with MmapStore(self.path) as store:
            lexical = store.add("antenna", [[0, 1]])
            dense = store.add("dish", [[1, 0]])
            for _ in range(49):
                store.add("fixture", [[1, 1]])
            store.add("negative cosine", [[-1, 0]])
            hits = store.hybrid("antenna", [[1, 0]])
            self.assertEqual([h.id for h in hits[:2]], [lexical, dense])
            self.assertAlmostEqual(hits[0].score, 0.6)
            floor = 49 / (52 * (2 ** 0.5))
            self.assertAlmostEqual(hits[2].score, 0.4 * (2 ** -0.5 - floor) / (1 - floor), places=5)

    def test_lexical_matches_fullwidth_document_and_key(self):
        with MmapStore(self.path) as store:
            target = store.add("Ｗｉｄｅ＿Ｃａｆｅ", key="Ｐｏｒｔ／８０")
            store.add("unrelated")
        with MmapStore(self.path) as store:
            for query in ("Ｗｉｄｅ", "wide", "ｃａｆｅ", "port", "８０"):
                with self.subTest(query=query):
                    self.assertEqual([hit.id for hit in store.hybrid(query)], [target])

    def test_first_text_reads_after_replay_match_live_scores(self):
        from concurrent.futures import ThreadPoolExecutor

        def scores(store):
            return [[(h.id, h.score) for h in store.hybrid("worker route", include_stale=stale)]
                    for stale in (False, True)]

        with MmapStore(self.path) as writer:
            writer.add("worker worker primary", key="host")
            writer.add("worker backup")
            writer.checkpoint()
            source = writer.add("worker route backup", [[1, 0]], key="host")
            goal = writer.derive("route " * 90, [source])
            with MmapStore(self.path, read_only=True) as reader:
                self.assertEqual(reader.search([[1, 0]])[0].id, source)
                latest = writer.add("worker route final", key="host")
                self.assertEqual(reader.lookup("host"), latest)
                self.assertEqual(reader.pending().goals, [(goal, goal)])
                expected = scores(writer)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    self.assertEqual(list(pool.map(scores, [reader] * 8)), [expected] * 8)
                writer.add("worker route extra")
                self.assertEqual(scores(reader), scores(writer))
            expected = scores(writer)
            goals = writer.focus("primary").goals
        with MmapStore(self.path, read_only=True) as reader:
            self.assertEqual(reader.focus("primary").goals, goals)
        with MmapStore(self.path) as writer:
            writer.checkpoint()
        with MmapStore(self.path, read_only=True) as reader:
            self.assertEqual(scores(reader), expected)

    def test_reject_corrupt_committed_payload(self):
        with MmapStore(self.path) as store:
            store.add("replace this byte")
        blob = self.path.read_bytes()
        self.path.write_bytes(blob.replace(b"replace", b"Replace"))
        with self.assertRaisesRegex(RuntimeError, "invalid committed"):
            MmapStore(self.path, read_only=True)
        with self.assertRaisesRegex(RuntimeError, "invalid committed"):
            MmapStore(self.path)

    def test_infer_correction_and_downstream_revision_without_a_model(self):
        with MmapStore(self.path) as store:
            old = store.add("The invoice worker listens on port 4400", infer=True)
            other = store.add("The image worker listens on port 4400", infer=True)
            dependent = store.add("The invoice worker readiness probe checks port 4400 every hour", infer=True)
            new = store.add("The invoice worker listens on port 6600", infer=True)
        with MmapStore(self.path) as store:
            self.assertEqual(store.get(old).superseded_by, new)
            self.assertEqual(store.get(other).superseded_by, 0)
            self.assertEqual(store.get(dependent).stale_hops, 1)
            self.assertIn((old, Relation.DERIVES), [(e.source, e.relation)
                                                    for e in store.walk(dependent, incoming=True)])

    def test_include_stale_promotes_current_basis_even_without_a_lexical_match(self):
        with MmapStore(self.path) as store:
            old = store.add("The nightly sync is at 8pm", key="sync")
            dependent = store.add("Archive delivery alert", evidence=[Evidence(old, Relation.DERIVES)])
            newer = store.add("The nightly sync is at 9pm", key="sync")
            latest = store.add("The nightly sync is at 10pm", replaces=newer)
            self.assertEqual(store.hybrid("delivery alert"), [])
            self.assertEqual([h.id for h in store.hybrid("delivery alert", include_stale=True)],
                             [latest, dependent])

    def test_inferred_port_update_keeps_affirmed_staging_value(self):
        with MmapStore(self.path) as store:
            staging = store.add("The API listens on port 4400 in staging")
            dependent = store.add("Staging readiness probe", evidence=[Evidence(staging, Relation.DERIVES)])
            store.add("Update: the API listens on port 5500 in production, not 4400; "
                      "the API listens on port 4400 in staging.", infer=True)
            self.assertEqual(store.get(staging).superseded_by, 0)
            self.assertEqual(store.get(dependent).stale_hops, 0)

    def test_stale_vector_search_does_not_return_unembedded_replacement(self):
        def check(store):
            hits = store.search([[1, 0]], include_stale=True)
            self.assertEqual([h.id for h in hits], [dependent])
            self.assertAlmostEqual(hits[0].score, 0.4)

        with MmapStore(self.path) as store:
            old = store.add("old basis", [[1, 0]], key="basis")
            dependent = store.add("dependent", [[1, 0]], evidence=[Evidence(old, Relation.DERIVES)])
            store.add("unembedded replacement", key="basis")
            check(store)
            store.checkpoint()
        with MmapStore(self.path) as store:
            check(store)

    def test_stale_vector_chain_tracks_checkpoint_tail_and_rewind(self):
        def search(store, query, k=5):
            return [(h.id, h.score) for h in store.search(query, k, include_stale=True)]

        with MmapStore(self.path) as writer:
            source = writer.add("basis", key="basis")
            first = writer.derive("first", [source], vectors=[[1, 0]])
            middle = writer.add("middle", key="basis")
            second = writer.derive("second", [middle], vectors=[[1, 0], [0, -1]])
            for _ in range(20):
                writer.add("another", key="basis")
            head = writer.add("head", [[0, 1]], key="basis")
            writer.checkpoint()
            with MmapStore(self.path, read_only=True) as reader, writer.rewind(head) as past:
                expected = [(head, 0.0), (second, 0.0), (first, 0.0)]
                self.assertEqual(search(reader, [[1, 0]]), expected)
                new = writer.add("new", [[-1, 0]], key="basis")
                self.assertEqual(search(reader, [[1, 0]], 1), [(new, -1.0)])
                self.assertEqual([h.id for h in reader.search([[1, 0]])], [new])
                self.assertEqual(search(reader, [[1, 0], [1, 0]], 2)[1][0], second)
                writer.add("no embedding", key="basis")
                self.assertEqual([i for i, _ in search(reader, [[1, 0]])], [second, first])
                self.assertEqual(search(past, [[1, 0]]), expected)

    def test_unmatched_stale_replacement_gets_its_own_hop_penalty(self):
        def check(store):
            self.assertEqual(store.get(replacement).stale_hops, 1)
            hits = store.hybrid("delivery", include_stale=True)
            self.assertEqual([h.id for h in hits], [replacement, dependent])
            self.assertAlmostEqual(hits[0].score, 0.95 * 0.4)

        with MmapStore(self.path) as store:
            policy = store.add("policy", key="policy")
            basis = store.add("basis", key="basis")
            dependent = store.add("delivery", evidence=[Evidence(basis, Relation.DERIVES)])
            replacement = store.add("replacement", key="basis", evidence=[Evidence(policy, Relation.DERIVES)])
            store.add("new policy", key="policy")
            check(store)
            store.checkpoint()
        with MmapStore(self.path) as store:
            check(store)

    def test_lexical_question_surfaces_same_session_reply(self):
        with MmapStore(self.path) as store:
            question = store.add("Where is the telescope?", session="one")
            store.add("Behind the loading dock.", session="two")
            reply = store.add("In the shed.", session="one")
            self.assertEqual([h.id for h in store.hybrid("telescope")], [question, reply])

    def test_checkpoint_restores_metadata_then_replays_tail(self):
        with MmapStore(self.path) as store:
            old = store.add("telescope", [[1, 0], [0, 1]], key="equipment", session="work")
            dependent = store.add("eyepiece", evidence=[Evidence(old, Relation.DERIVES)], session="work")
            store.checkpoint()
            replacement = store.add("binoculars", [[1, 1]], key="equipment", session="work")
        with MmapStore(self.path) as store:
            self.assertEqual(store.context("pack", "work"), "eyepiece\nbinoculars\npack")
            self.assertEqual(store.get(old).superseded_by, replacement)
            self.assertEqual(store.get(dependent).stale_hops, 1)
            self.assertEqual([h.id for h in store.hybrid("binoculars", [[1, 0]])], [replacement])
            self.assertEqual([edge.source for edge in store.walk(dependent, incoming=True)], [old])
            store.checkpoint()
            size = self.path.stat().st_size
            store.checkpoint()
            self.assertEqual(self.path.stat().st_size, size)
        with MmapStore(self.path) as store:
            self.assertEqual(len(store), 3)
            self.assertEqual(store.get(old).key, "equipment")
            self.assertEqual(store.get(old).superseded_by, replacement)
            self.assertEqual(store.get(dependent).stale_hops, 1)
            self.assertEqual(store.search([[1, 0]])[0].id, replacement)

    def test_get_many_preserves_order_and_revisions_across_checkpoint(self):
        def fields(node):
            return node.id, node.content, node.key, node.superseded_by, node.stale_hops

        with MmapStore(self.path) as store:
            old = store.add("first", key="version")
            store.checkpoint()
            new = store.add("second", key="version")
            ids = [new, old, old, new]
            expected = [fields(store.get(i)) for i in ids]
            self.assertEqual(store.get_many([]), [])
            with self.assertRaises(IndexError):
                store.get_many([old, 0, new])
            self.assertEqual(list(map(fields, store.get_many(ids))), expected)
            store.checkpoint()
        with MmapStore(self.path, read_only=True) as reader:
            self.assertEqual(list(map(fields, reader.get_many(ids))), expected)

    def test_stem_rules_keep_longest_suffix_and_step_order(self):
        # Each pair matched before suffix indexing. In particular, -ational
        # overlaps -tional and -ement overlaps both -ment and -ent.
        pairs = [
            ("relational", "relate"), ("conditional", "condition"),
            ("triplicate", "triplic"), ("formalize", "formal"),
            ("electrical", "electric"), ("hopeful", "hope"),
            ("goodness", "good"), ("replacement", "replace"),
            ("adoption", "adopt"), ("rationalization", "rational"),
        ]
        with MmapStore(self.path) as store:
            for word, _ in pairs:
                store.add(word)
            for mapped in (False, True):
                if mapped:
                    store.checkpoint()
                for expected, (_, query) in enumerate(pairs, 1):
                    with self.subTest(query=query, mapped=mapped):
                        self.assertEqual([hit.id for hit in store.hybrid(query)], [expected])

    def test_checkpoint_preserves_unaligned_prefix_and_delta_bytes(self):
        with MmapStore(self.path) as store:
            text = "conditional rationalization café 都市 " * 2049
            store.add(text, key="current")
            prefix = self.path.read_bytes()
            for i in range(3):
                store.checkpoint()
                self.assertEqual(self.path.read_bytes()[:len(prefix)], prefix)
                start = self.path.stat().st_size
                store.add(f"replacement {i}", key="current")
                prefix += self.path.read_bytes()[start:]
            store.checkpoint()
            self.assertEqual(self.path.read_bytes()[:len(prefix)], prefix)
        with MmapStore(self.path, read_only=True) as reader:
            self.assertEqual(reader.get(1).content, text)
            self.assertEqual(reader.lookup("current"), 4)
            self.assertEqual(reader.get(4).content, "replacement 2")

    def test_large_checkpoint_verifies_both_checksum_regions(self):
        text = " ".join(f"token{i}" for i in range(35000))
        with MmapStore(self.path) as store:
            store.add(text)
            start = self.path.stat().st_size
            store.checkpoint()
            self.assertGreater(self.path.stat().st_size - start, 1024 * 1024)
            store.add("tail")
        data = bytearray(self.path.read_bytes())
        data[start + 32] ^= 1
        self.path.write_bytes(data)
        with MmapStore(self.path) as store:
            self.assertEqual(store.get(2).content, "tail")
            self.assertEqual(store.get(1).content, text)
        data[start + 32] ^= 1
        data[data.index(b"token1234 ")] ^= 1
        self.path.write_bytes(data)
        with self.assertRaises(RuntimeError):
            MmapStore(self.path)

    def test_checkpoint_corrupt_body_falls_back_to_log_and_preserves_tail(self):
        with MmapStore(self.path) as store:
            store.add("telescope", [[1, 0]], key="equipment")
            start = self.path.stat().st_size
            store.checkpoint()
            store.add("tail", [[0, 1]])
        blob = bytearray(self.path.read_bytes())
        blob[start + 32] ^= 0xff
        self.path.write_bytes(blob)
        with MmapStore(self.path) as store:
            self.assertEqual([h.id for h in store.hybrid("equipment", [[1, 0]])], [1, 2])
            self.assertEqual(store.get(2).content, "tail")
            self.assertEqual(store.quarantined_bytes, 0)
        self.assertEqual(self.path.read_bytes(), blob)

    def test_checkpoint_recall_matches_live_index(self):
        query = [[1, 0], [0, 1]]

        def recall(store):
            return [
                store.hybrid("delivery schedule", include_stale=True),
                store.hybrid("telescope"),
                store.hybrid("telescope", query),
                store.search(query, include_stale=True),
                store.search(query),
            ]

        with MmapStore(self.path) as store:
            old = store.add("nightly sync", [[1, 0]], key="sync")
            store.add("delivery schedule", [[0, 1]], evidence=[Evidence(old, Relation.DERIVES)])
            replacement = store.add("morning sync", [[1, 1]], key="sync")
            question = store.add("Where is the telescope?", [[1, 0]], session="work")
            store.add("Unrelated turn", session="personal")
            reply = store.add("In the shed.", [[0, 1]], session="work")
            expected = recall(store)
            self.assertEqual(expected[0][0].id, replacement)
            self.assertEqual([hit.id for hit in expected[1]], [question, reply])
            store.checkpoint()
        with MmapStore(self.path) as store:
            actual = recall(store)
            self.assertEqual([[(hit.id, hit.score) for hit in hits] for hits in actual],
                             [[(hit.id, hit.score) for hit in hits] for hits in expected])
            self.assertEqual(store.add("after mapped recall"), reply + 1)

    def test_checkpoint_cannot_mask_corruption_in_committed_log(self):
        with MmapStore(self.path) as store:
            store.add("telescope", [[1, 0]])
            store.checkpoint()
        blob = self.path.read_bytes().replace(b"telescope", b"Telescope", 1)
        self.path.write_bytes(blob)
        with self.assertRaisesRegex(RuntimeError, "invalid committed"):
            MmapStore(self.path)
        self.assertEqual(self.path.read_bytes(), blob)

    def test_damaged_checkpoint_footer_cannot_hide_committed_successor(self):
        with MmapStore(self.path) as store:
            store.add("before checkpoint")
            store.checkpoint()
            end = self.path.stat().st_size
            store.add("acknowledged after checkpoint")
        blob = bytearray(self.path.read_bytes())
        blob[end - 1] ^= 1
        self.path.write_bytes(blob)
        with self.assertRaisesRegex(RuntimeError, "invalid committed"):
            MmapStore(self.path)
        self.assertEqual(self.path.read_bytes(), blob)
        self.assertFalse(self.path.with_suffix(".teresis.recovery").exists())

    def test_incomplete_checkpoint_discards_only_its_tail(self):
        with MmapStore(self.path) as store:
            store.add("telescope")
            prefix = self.path.read_bytes()
            store.checkpoint()
        self.path.write_bytes(self.path.read_bytes()[:-3])
        with MmapStore(self.path) as store:
            self.assertEqual(self.path.read_bytes(), prefix)
            self.assertEqual([h.id for h in store.hybrid("telescope")], [1])
            self.assertEqual(store.add("next"), 2)

    def test_reject_inherited_handle_after_fork(self):
        with MmapStore(self.path) as store:
            self.assertEqual(store.add("initial"), 1)
            child = os.fork()
            if child == 0:
                status = 1
                try:
                    store.add("child!")
                except RuntimeError as exc:
                    status = int("after fork" not in str(exc))
                finally:
                    os._exit(status)
            _, status = os.waitpid(child, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            self.assertEqual(store.add("parent"), 2)
        with MmapStore(self.path) as store:
            self.assertEqual(len(store), 2)
            self.assertEqual(store.get(2).content, "parent")

    def test_reject_damaged_middle_frame_without_truncating(self):
        for field in ("length", "commit marker"):
            with self.subTest(field=field):
                path = self.path.with_name(f"{field}.teresis")
                with MmapStore(path) as store:
                    store.add("first")
                    start = path.stat().st_size
                    store.add("second")
                    end = path.stat().st_size
                    store.add("third")
                blob = bytearray(path.read_bytes())
                blob[start if field == "length" else end - 1] ^= 0xff
                path.write_bytes(blob)
                with self.assertRaisesRegex(RuntimeError, "invalid committed"):
                    MmapStore(path)
                self.assertEqual(path.read_bytes(), blob)

    def test_recover_interrupted_append_containing_serialized_frame(self):
        embedded = self.path.with_name("embedded.teresis")
        with MmapStore(embedded) as store:
            store.add("embedded record")
        with MmapStore(self.path) as store:
            store.add("kept")
            prefix = self.path.read_bytes()
            store.add(embedded.read_bytes()[8:])
        self.path.write_bytes(self.path.read_bytes()[:-8])
        with MmapStore(self.path) as store:
            self.assertEqual(store.get(1).content, "kept")
            self.assertEqual(self.path.read_bytes(), prefix)
            self.assertEqual(store.add("after recovery"), 2)
        self.assertFalse(self.path.with_suffix(".teresis.recovery").exists())

    def test_corrupt_consistent_lengths_do_not_discard_committed_successors(self):
        with MmapStore(self.path) as store:
            store.add("kept")
            start = self.path.stat().st_size
            store.add("damaged")
            store.add("intact successor")
        blob = bytearray(self.path.read_bytes())
        for offset in (start, start + 12):
            size = int.from_bytes(blob[offset:offset + 4], "little") + len(blob)
            blob[offset:offset + 4] = size.to_bytes(4, "little")
        self.path.write_bytes(blob)
        with MmapStore(self.path) as store:
            self.assertEqual(store.get(1).content, "kept")
            self.assertEqual(store.quarantined_bytes, len(blob) - start)
            with self.assertRaisesRegex(RuntimeError, "read-only after quarantine"):
                store.add("must not reuse a committed ID")
        self.assertEqual(self.path.read_bytes(), blob)

    def test_preserve_suffix_when_frame_extent_cannot_be_verified(self):
        with MmapStore(self.path) as store:
            store.add("kept")
            start = self.path.stat().st_size
            store.add("damaged")
            store.add("intact successor")
        blob = bytearray(self.path.read_bytes())
        blob[start] ^= 0xff
        blob[start + 4] ^= 0xff
        self.path.write_bytes(blob)
        recovery = self.path.with_suffix(".teresis.recovery")
        for _ in range(2):
            with MmapStore(self.path) as store:
                self.assertEqual(store.get(1).content, "kept")
                self.assertEqual(store.quarantined_bytes, len(blob) - start)
                with self.assertRaisesRegex(RuntimeError, "read-only after quarantine"):
                    store.add("must not reuse an acknowledged id")
                self.assertEqual(self.path.read_bytes(), blob)
            self.assertEqual(recovery.read_bytes(), blob[start:])

    def test_recovery_with_no_capacity_to_copy_a_suffix(self):
        script = """
import resource
import signal
import sys
from teresis.mmap_store import MmapStore

signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (64, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))
try:
    with MmapStore(sys.argv[1]) as store:
        assert store.get(1).content == "kept"
        assert store.quarantined_bytes == 0
except RuntimeError as exc:
    assert sys.argv[2] == "ambiguous" and "File too large" in str(exc), exc
else:
    assert sys.argv[2] == "partial"
"""
        for mode in ("partial", "ambiguous"):
            with self.subTest(mode=mode):
                path = self.path.with_name(f"{mode}.teresis")
                with MmapStore(path) as store:
                    store.add("kept")
                    prefix = path.read_bytes()
                    store.add("x" * 512)
                if mode == "partial":
                    on_disk = path.read_bytes()[:len(prefix) + 128]
                else:
                    on_disk = bytearray(path.read_bytes())
                    on_disk[len(prefix)] ^= 0xff
                    on_disk[len(prefix) + 4] ^= 0xff
                path.write_bytes(on_disk)
                subprocess.run([sys.executable, "-c", script, str(path), mode], check=True, timeout=5)
                self.assertEqual(path.read_bytes(), prefix if mode == "partial" else on_disk)
                self.assertEqual(list(path.parent.glob(f"{path.name}.recovery*")), [])

    def test_sigkill_after_body_before_commit(self):
        with MmapStore(self.path) as store:
            old = store.add("kept", [[1, 0]], key="state")
        prefix_size = self.path.stat().st_size
        script = """
import os
import resource
import signal
import sys
from teresis.mmap_store import MmapStore

path = sys.argv[1]
with MmapStore(path) as store:
    # Stop when the commit-marker write first crosses the file limit.
    body_size = 12 + 28 + len("interrupted") + len("state") + 2
    _, hard_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (os.stat(path).st_size + body_size, hard_limit))
    signal.signal(signal.SIGXFSZ, lambda *_: os.kill(os.getpid(), signal.SIGSTOP))
    store.add("interrupted", [[0, 1]], key="state")
"""
        with subprocess.Popen([sys.executable, "-c", script, str(self.path)]) as child:
            try:
                _, status = os.waitpid(child.pid, os.WUNTRACED)
                self.assertTrue(os.WIFSTOPPED(status))
                self.assertEqual(os.WSTOPSIG(status), signal.SIGSTOP)
                self.assertGreater(self.path.stat().st_size, prefix_size)
            finally:
                child.kill()
                child.wait(timeout=5)
            self.assertEqual(child.returncode, -signal.SIGKILL)
        with MmapStore(self.path) as store:
            self.assertEqual(self.path.stat().st_size, prefix_size)
            self.assertEqual(len(store), 1)
            self.assertEqual(store.get(old).superseded_by, 0)
            self.assertEqual(store.search([[1, 0]])[0].id, old)
            replacement = store.add("new", [[0, 1]], key="state")
            self.assertEqual(replacement, old + 1)
            self.assertEqual(store.get(old).superseded_by, replacement)

    def test_zero_copy_buffer_protocol_vectors(self):
        from array import array
        with MmapStore(self.path) as store:
            buf_f32 = memoryview(array("f", [1.0, 0.0, 0.0, 1.0])).cast("B").cast("f", shape=(2, 2))
            buf_f64 = memoryview(array("d", [0.0, 1.0])).cast("B").cast("d", shape=(1, 2))
            a = store.add("alpha vector doc", buf_f32, key="a", session="s1")
            b = store.add("beta vector doc", buf_f64, key="b", session="s1")
            c = store.add("gamma list array", [array("f", [0.8, 0.6])], key="c", session="s1")
            q_f32 = memoryview(array("f", [1.0, 0.0])).cast("B").cast("f", shape=(1, 2))
            hits_buf = [(h.id, round(h.score, 4)) for h in store.search(q_f32, k=3)]
            hits_lst = [(h.id, round(h.score, 4)) for h in store.search([[1.0, 0.0]], k=3)]
            self.assertEqual(hits_buf, hits_lst)
            self.assertEqual(hits_buf[0][0], a)
            hyb_buf = [(h.id, round(h.score, 4)) for h in store.hybrid("alpha vector", q_f32, k=3)]
            hyb_lst = [(h.id, round(h.score, 4)) for h in store.hybrid("alpha vector", [[1.0, 0.0]], k=3)]
            self.assertEqual(hyb_buf, hyb_lst)
            self.assertEqual(store.lookup("b"), b)
            self.assertEqual(store.lookup("c"), c)
            with self.assertRaises(TypeError):
                store.add("bad vectors", "not-vectors")
            with self.assertRaises(ValueError):
                store.add("ragged", [[1.0, 0.0], [1.0]])
            with self.assertRaises(ValueError):
                store.add("empty vec", [[]])
