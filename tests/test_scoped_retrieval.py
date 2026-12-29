"""Scoped SQLite reads must use the same path as writes, including after reopen."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore, scope_chain


class ScopedRetrieval(unittest.TestCase):
    def test_inherited_reads_preserve_internal_slashes(self):
        scope = "project//atlas"
        peer = "project/atlas"
        self.assertEqual(scope_chain("/project//atlas///web/"),
                         ["project//atlas///web", scope, "project", "global"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.db"
            with MemoryStore(path, embedder=None, reranker=None) as s:
                s.remember("Atlas port 4200", scope=scope, key="port")
                latest = s.remember("Atlas port 6300", scope=scope, key="port")
                other = s.remember("Atlas port 7700", scope=peer, key="port")
                policy = s.remember("Atlas port policy", scope="project", key="policy")
            with MemoryStore(path, embedder=None, reranker=None) as s:
                for query in ("Atlas port", ""):
                    for target in (scope, scope + "/web"):
                        hits = s.recall(query, scope=target, touch=False)
                        self.assertEqual({m.id for m in hits}, {latest.id, policy.id})
                    hits = s.recall(query, scope=peer, touch=False)
                    self.assertEqual({m.id for m in hits}, {other.id, policy.id})
                self.assertEqual([m.id for m in s.keyed_facts(scope, inherit=False)], [latest.id])

    def test_small_project_typo_does_not_probe_sibling_postings(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            s.remember("Atlas DEPLOYMENT", scope="project/atlas")
            s.remember("Atlas deploymant", scope="project/other")
            statements = []
            s._conn.set_trace_callback(statements.append)
            try:
                hits = s.recall("deploymant", scope="project/atlas", touch=False)
            finally:
                s._conn.set_trace_callback(None)
            self.assertEqual([m.content for m in hits], ["Atlas DEPLOYMENT"])
            self.assertFalse(any("memories_tri MATCH" in sql for sql in statements))

    def test_sparse_tag_and_kind_filters_do_not_rescan_project(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            s.import_({"id": str(i), "scope": "project/a", "content": f"Deployment port {i}",
                       "kind": "fact" if i else "decision", "tags": ["green" if i else "violet"],
                       "created_at": i + 1} for i in range(100))
            with patch.object(s, "_short_trigram_docs", side_effect=AssertionError("rescanned project")):
                for filters in (dict(tags=["violet"]), dict(kinds=["decision"]), dict(exclude_kinds=["fact"])):
                    with self.subTest(filters=filters):
                        self.assertEqual(s.recall("zzmissingword", scope="project/a", touch=False, **filters), [])
                        hits = s.recall('"deploymant" "port"', scope="project/a", touch=False, **filters)
                        self.assertEqual([m.id for m in hits], ["0"])

    def test_peer_writes_across_scope_index_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "store.db"
            with MemoryStore(path, embedder=None, reranker=None) as reader, \
                    MemoryStore(path, embedder=None, reranker=None) as writer:
                def hits():
                    return [m.id for m in reader.recall("deploymant", scope="project/a", touch=False)]

                writer.import_({"id": str(i), "scope": "project/a", "content": f"note {i}",
                                "created_at": 1} for i in range(18))
                first = writer.remember("Deployment port 4200", scope="project/a", key="port")
                self.assertEqual(hits(), [first.id])
                writer.remember("Deployment port 9900", scope="project/b", key="port")
                latest = writer.remember("Deployment port 6300", scope="project/a", key="port")
                self.assertEqual(hits(), [latest.id])
                extra = writer.remember("Another note", scope="project/a")
                self.assertEqual(hits(), [latest.id])
                writer.forget(extra.id)
                self.assertEqual(hits(), [latest.id])
                writer.forget(latest.id)
                self.assertEqual(hits(), [])

    def test_small_scope_scores_match_fts_with_mixed_text_and_filters(self):
        with MemoryStore(":memory:", embedder=None, reranker=None, clock=lambda: 1000) as s:
            s.import_({"id": str(i), "scope": "project/a" if i else "project/b",
                       "content": text, "created_at": 1, "expires_at": 20 if i == 5 else None}
                      for i, text in enumerate(("deployment", "Deployment plan", "café deployment",
                                                "deployment schedule", "deploy", "deployment")))

            def hits():
                return [(m.id, m.score, m.why) for m in s.recall(
                    "deploymant", scope="project/a", touch=False, explain=True)]

            # A write transaction bypasses the visible stats and uses FTS5 for every row.
            with s.transaction():
                expected = hits()
            self.assertEqual({mid for mid, _, _ in expected}, {"1", "2", "3", "4"})
            self.assertEqual(hits(), expected)

    def test_long_note_skips_repeat_scans_until_scope_changes(self):
        with MemoryStore(":memory:", embedder=None, reranker=None) as s:
            s.remember("Deployment port 4200", scope="project/a")
            note = s.remember("x" * 15000 + " deployment", scope="project/a")
            with patch.object(s, "_short_trigram_docs", wraps=s._short_trigram_docs) as scan:
                for query in ("missingword", "anothermiss"):
                    self.assertEqual(s.recall(query, scope="project/a", touch=False), [])
                hits = s.recall("deploymant", scope="project/a", touch=False)
                self.assertIn(note.id, [m.id for m in hits])
                self.assertEqual(scan.call_count, 1)
                s.forget(note.id)
                self.assertEqual(s.recall("missingword", scope="project/a", touch=False), [])
                self.assertEqual(scan.call_count, 2)
