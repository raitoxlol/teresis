import math
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from teresis import MemoryStore, consolidation


class IdleConsolidationTests(unittest.TestCase):
    def test_expand_preserves_anchor_ids_visibility_and_tie_order(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            anchor = "a\0visible"
            for mid in (anchor, "a", "z", "b", "hidden-peer"):
                s.remember(f"Record {mid!r}", _capture_id=mid, kind="episode" if mid == "a" else "fact")
            with s.transaction() as c:
                c.executemany("INSERT INTO consolidation_links VALUES (?, ?, 'bridge', 1)",
                              [(anchor, "b"), (anchor, "z"), ("a", "hidden-peer")])
            head = [s.get(anchor), s.get("a")]
            for mem in head:
                mem.score = 1.0
            result = consolidation.expand(s, head, "m.kind=?", ["fact"], True)
            # Filtered seeds stay in the input ranking but cannot expand.
            self.assertEqual([m.id for m in result], [anchor, "a", "z", "b"])
            self.assertEqual(result[2].why["consolidation"]["anchor"], anchor)

    def test_qualified_exception_is_not_flagged_in_either_order(self):
        general = "We use Postgres for analytics."
        exception = "We do not use Postgres for analytics on staging."
        for claims in ((general, exception), (exception, general)):
            with self.subTest(claims=claims), MemoryStore(":memory:", embedder=None, reranker=None) as s:
                for i, text in enumerate(claims):
                    s.remember(text, key=f"claim.{i}", scope="x")
                s.consolidate_batch()
                self.assertEqual(s.consolidation_conflicts("x"), [])

    def test_conflict_order_and_visibility_with_few_or_many_links(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            a, b, c = sorted(s.remember(f"Visible claim {i}", scope="x").id for i in range(3))
            hidden = [s.remember(f"Other claim {i}", scope="y").id for i in range(14)]
            with s.transaction() as db:
                db.executemany("INSERT INTO consolidation_links VALUES (?, ?, 'conflict', 1)",
                               [(c, b), (c, a), (b, a), (a, b), (a, hidden[0]), (hidden[1], hidden[0])])
            for dense in (False, True):
                if dense:
                    with s.transaction() as db:
                        db.executemany("INSERT INTO consolidation_links VALUES (?, ?, 'bridge', 1)",
                                       ((i, j) for i in hidden for j in hidden if i != j))
                with self.subTest(dense=dense):
                    self.assertEqual(s.consolidation_conflicts("x", limit=2), [(a, b), (a, c)])
                    self.assertEqual(s.consolidation_conflicts(["x", "y"]),
                                     sorted([(a, b), (a, c), (b, c), tuple(sorted(hidden[:2]))]))

    def test_entity_upserts_accept_an_already_queued_memory(self):
        for operation in ("remember", "link"):
            with self.subTest(operation=operation), MemoryStore(":memory:", embedder=None, reranker=None) as s:
                self.assertEqual(s.consolidate_batch()["processed"], 0)
                content = "The endpoint serves [[Falcon API]]."
                mid = s.remember(content).id
                self.assertTrue(s.entities_for(mid))
                if operation == "remember":
                    self.assertEqual(s.remember(content).id, mid)
                else:
                    s.link(mid, "Falcon")
                    s.link(mid, "Falcon", weight=0.9)
                self.assertEqual(s.consolidate_batch()["processed"], 1)

    def test_resumes_and_updates_conflicts_without_rewriting_claims(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "memory.db"
            with MemoryStore(db, embedder=None, reranker=None) as s:
                first = s.remember("Falcon API supports cursor pagination.", key="one", scope="x").id
                second = s.remember("Falcon API does not support cursor pagination.", key="two", scope="x").id
                s.remember("Falcon API does not support cursor pagination.", key="two", scope="y")
                s.embedder = Mock()
                before = s.get(first).revision, s.get(second).revision
                self.assertTrue(s.consolidate_batch(limit=1)["more"])
                s.embedder.embed.assert_not_called()
            with MemoryStore(db, embedder=None, reranker=None) as s:
                self.assertEqual(s.consolidate_batch(limit=1)["processed"], 1)
                self.assertFalse(s.consolidate_batch(limit=1)["more"])
                self.assertEqual(s.consolidate_batch()["processed"], 0)
                self.assertEqual(s.consolidation_conflicts("x"), [tuple(sorted((first, second)))])
                self.assertEqual(s.consolidation_conflicts("y"), [])
                self.assertEqual((s.get(first).revision, s.get(second).revision), before)
                s.update(second, "The team uses Python for plotting.")
                self.assertEqual(s.consolidation_conflicts("x"), [])
                self.assertEqual(s.consolidate_batch()["processed"], 2)
                s.forget(first, hard=True)
                self.assertEqual(s.consolidation_conflicts("x"), [])

    def test_idle_loop_leaves_work_untouched_while_busy(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            s.remember("One pending fact")
            stop = threading.Event()
            calls = []

            def idle():
                calls.append(True)
                if len(calls) == 1:
                    return False
                self.assertFalse(s._q("SELECT * FROM consolidation_state"))
                stop.set()
                return True

            s.run_idle_consolidation(stop, idle, poll_s=0.001)
            self.assertEqual(s.consolidate_batch()["processed"], 0)

    def test_expand_filters_peers_and_orders_tied_bridges_by_rowid(self):
        from teresis import consolidation

        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            for mid in ("seed", "z", "b", "hidden", "other", "second"):
                s.remember(f"Record {mid}", _capture_id=mid,
                           scope="project/other" if mid == "other" else "project/test",
                           kind="episode" if mid == "hidden" else "fact")
            with s.transaction() as c:
                c.executemany("INSERT INTO consolidation_links VALUES (?, ?, 'bridge', ?)", [
                    ("seed", "b", 1), ("seed", "z", 0.5), ("z", "seed", 1),
                    ("seed", "hidden", 1), ("other", "seed", 1), ("b", "second", 1),
                ])
            seed = s.get("seed")
            seed.score = 1.0
            result = consolidation.expand(s, [seed], "m.kind=?", ["fact"], True)
            self.assertEqual([(m.id, m.score) for m in result],
                             [("seed", 1.0), ("z", 0.52), ("b", 0.52), ("second", 0.39)])
            self.assertEqual(result[-1].why["consolidation"], {"anchor": "seed", "hops": 2, "via": "b"})

    def test_feedback_is_bounded_and_zero_signal_decays(self):
        with MemoryStore(":memory:", embedder=None, reranker=None, adaptive_retrieval=True) as s:
            mem = s.get(s.remember("Test memory for explicit feedback").id)
            mem.why = {"adaptive_channels": ("fts", "vector"), "channels": {"vector": 1.0}}
            for _ in range(80):
                self.assertEqual(s.record_retrieval_feedback(used=[mem]), 1)
            self.assertAlmostEqual(s.retrieval_multipliers()["vector"], math.exp(0.4))
            self.assertAlmostEqual(s.retrieval_multipliers()["fts"], math.exp(-0.4))
            mem.why["channels"] = {"vector": 1.0, "fts": 1.0}
            s.record_retrieval_feedback(used=[mem])
            self.assertLess(s.retrieval_multipliers()["vector"], math.exp(0.4))
            s.update(mem.id, "New current content")
            self.assertEqual(s.record_retrieval_feedback(corrected=[mem]), 0)
