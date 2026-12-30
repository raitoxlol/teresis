"""Interleave real SQLite commits without relying on thread scheduling."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from teresis import MemoryStore

SCOPE = "project/kestrel"
OTHER = "project/other"
KEY = "api.port"


def fact(port):
    return f"Kestrel listens on port {port}"


class CorrectionOverlapTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "memory.db"
        self.now = 100.0
        with self.connect() as store:
            store.remember(fact(5500), scope=OTHER, key=KEY)
            store.remember(fact(4400), scope=SCOPE, key=KEY, ttl_days=1)

    def connect(self):
        return MemoryStore(self.path, clock=lambda: self.now, embedder=None, reranker=None, busy_timeout=1)

    def recall(self, reader, query="Kestrel port", scope=SCOPE, **window):
        return [m.content for m in reader.recall(query, scope=scope, touch=False, **window)]

    def check_delayed_correction(self, key):
        expiry = self.now + 86400
        with self.connect() as writer, self.connect() as peer:
            self.now = expiry - 1
            begin = writer._begin

            def delayed_begin(statement):
                if statement == "BEGIN IMMEDIATE":
                    # The original expires while we wait. A peer fills the now empty slot.
                    self.now = expiry + 1
                    peer.remember(fact(6600), scope=SCOPE, key=KEY)
                    self.now = expiry + 2
                    self.assertEqual(self.recall(peer), [fact(6600)])
                    self.now = expiry + 3
                begin(statement)

            with patch.object(writer, "_begin", delayed_begin):
                latest = writer.remember(fact(8800), scope=SCOPE, key=key)

        with self.connect() as reader:
            self.assertEqual(self.recall(reader), [fact(8800)])
            self.assertEqual(reader.resolve_uri(f"memory://{SCOPE}/{KEY}"), reader.get(latest.id))
            self.assertIsNone(reader.get(latest.id).expires_at)
            self.assertEqual(self.recall(reader, as_of=expiry + 2), [fact(6600)])
            self.assertEqual(self.recall(reader, since=expiry + 2), [fact(8800)])
            self.assertEqual(self.recall(reader, scope=OTHER), [fact(5500)])

    def test_keyed_correction_waiting_across_expiry(self):
        self.check_delayed_correction(KEY)

    def test_automatic_correction_waiting_across_expiry(self):
        self.check_delayed_correction(None)

    def test_compound_query_sees_one_version_across_ranking_passes(self):
        query = "Compare Kestrel and port?"
        with self.connect() as reader, self.connect() as peer:
            rank = reader._rank_once
            passes = []

            def rank_then_correct(*args, **kwargs):
                result = rank(*args, **kwargs)
                passes.append(args[0])
                if len(passes) == 1:
                    self.now += 1
                    peer.remember(fact(6600), scope=SCOPE, key=KEY)
                return result

            with patch.object(reader, "_rank_once", rank_then_correct):
                self.assertEqual(self.recall(reader, query), [fact(4400)])
            self.assertGreater(len(passes), 1)
            self.assertEqual(self.recall(reader, query), [fact(6600)])
        with self.connect() as reader:
            self.assertEqual(self.recall(reader, query), [fact(6600)])
            self.assertEqual(self.recall(reader, query, OTHER), [fact(5500)])
