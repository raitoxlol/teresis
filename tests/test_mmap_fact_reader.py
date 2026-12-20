import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from teresis.fact_reader import FactReader, FactResult, LocalAnswerability, PairTooLong


@unittest.skipUnless(importlib.util.find_spec('teresis._mmap_native'), 'native extension required')
class FactReaderTests(unittest.TestCase):
    def setUp(self):
        from teresis.mmap_store import MmapStore
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / 'facts.teresis'
        self.store = MmapStore(self.path)
        self.addCleanup(self.store.close)
        self.encoder = Mock()
        self.encoder.embed_query.return_value = [[1, 0]]
        self.verifier = Mock()
        self.verifier.supports.return_value = True
        self.reader = FactReader(self.store, encoder=self.encoder, verifier=self.verifier)

    def test_semantic_only_citation_and_no_fallback_on_rejection(self):
        wanted = self.store.add('The auditorium is closed.', [[1, 0]])
        self.store.add('The mailbox is green.', [[0, 1]])
        self.store.checkpoint()
        query = 'Can we use the hall?'
        before = self.path.read_bytes()
        self.assertEqual(self.reader.recall(query), FactResult(wanted, 'candidate'))
        self.verifier.supports.assert_called_once_with(query, 'The auditorium is closed.')
        self.verifier.supports.return_value = False
        self.assertEqual(self.reader.recall(query), FactResult(None, 'insufficient_evidence'))
        self.assertEqual(self.verifier.supports.call_count, 2)
        self.assertEqual(self.path.read_bytes(), before)

    def test_correction_and_stale_dependency_never_reach_verifier(self):
        source = self.store.add('Use the elevator.', [[1, 0]], key='route')
        self.store.derive('Take the lift.', [source], vectors=[[1, 0]])
        self.store.checkpoint()
        head = self.store.add('Use the stairs.', [[0, 1]], key='route')
        for mapped in (False, True):
            if mapped:
                self.store.checkpoint()
            self.verifier.reset_mock()
            result = self.reader.recall('Use the elevator or take the lift?')
            self.assertIn(result.id, (None, head))
            for call in self.verifier.supports.call_args_list:
                self.assertEqual(call.args[1], 'Use the stairs.')
            self.assertEqual(self.store.lookup('route'), head)

    def test_concurrent_revision_discards_verdict(self):
        from teresis.mmap_store import MmapStore
        self.store.add('Gate A', [[1, 0]], key='gate')
        self.store.checkpoint()
        with MmapStore(self.path, read_only=True) as observer:
            reader = FactReader(observer, encoder=self.encoder, verifier=self.verifier)

            def revise(question, text):
                self.store.add('Gate B', [[1, 0]], key='gate')
                self.store.checkpoint()
                return True

            self.verifier.supports.side_effect = revise
            self.assertEqual(reader.recall('Which gate?'), FactResult(None, 'collection_changed'))

    def test_empty_or_invalid_input_never_verifies(self):
        self.assertIsNone(self.reader.recall('  ').id)
        self.encoder.embed_query.assert_not_called()
        self.assertIsNone(self.reader.recall('anything').id)
        for vectors in ([], [[]], [[0, 0]], [[float('nan')]], [[float('inf')]], [[1], [1]]):
            self.encoder.embed_query.return_value = vectors
            with self.assertRaises(ValueError):
                self.reader.recall('anything')
        self.verifier.supports.assert_not_called()

    def test_review_preserves_ranking_and_distinguishes_disagreement(self):
        for i in range(15):
            self.store.add(f'Unit {i}: 50 kg or 50 KG', [[1, 0]])
        self.store.checkpoint()
        ranked = tuple(h.id for h in self.store.hybrid('Unit', [[1, 0]], k=10))
        self.assertEqual(len(ranked), 10)
        for spans, decision, reason in [
            (['50 kg', None, None], 'supported', 'winner'),
            (['50 kg', '50 kg', None], 'supported', 'winner'),
            (['50 kg', '50 KG', None], 'uncertain', 'disagreement'),
            ([None, '50 kg', '50 kg'], 'uncertain', 'alternative_only'),
            ([None, None, None], 'unsupported', 'no_span'),
            (['50 kg', PairTooLong(), None], 'uncertain', 'overlength'),
        ]:
            with self.subTest(reason=reason):
                self.verifier.span.reset_mock()
                self.verifier.span.side_effect = spans
                review = self.reader.review('Unit')
                self.assertEqual(self.verifier.span.call_count, 3)
                self.assertEqual(review.ranked_ids, ranked)
                self.assertEqual((review.decision, review.reason), (decision, reason))
                self.assertEqual(review.citation_id, ranked[0] if decision == 'supported' else None)

    def test_review_invalidates_all_leads_on_concurrent_change(self):
        from teresis.mmap_store import MmapStore
        self.store.add('Gate A', [[1, 0]], key='gate')
        self.store.add('Gate B', [[1, 0]])
        self.store.checkpoint()
        with MmapStore(self.path, read_only=True) as observer:
            reader = FactReader(observer, encoder=self.encoder, verifier=self.verifier)

            def revise(question, passage):
                self.store.add('Gate C', [[1, 0]], key='gate')
                self.store.checkpoint()
                return 'Gate'

            self.verifier.span.side_effect = revise
            result = reader.review('Which gate?')
            self.assertEqual(result.decision, 'collection_changed')
            self.assertEqual(result.ranked_ids, ())
            self.assertIsNone(result.citation_id)
            self.assertEqual(self.verifier.span.call_count, 1)

    def test_review_rejects_invalid_verdict_and_does_not_fall_back(self):
        self.assertEqual(self.reader.review('  ').decision, 'unsupported')
        self.encoder.embed_query.assert_not_called()
        self.assertEqual(self.reader.review('Anything?').ranked_ids, ())
        self.store.add('Gate B', [[1, 0]])
        for invalid in ('A', ' ', True):
            self.verifier.span.return_value = invalid
            with self.assertRaises(ValueError):
                self.reader.review('Which gate?')
        self.verifier.span.side_effect = RuntimeError('offline')
        with self.assertRaisesRegex(RuntimeError, 'offline'):
            self.reader.review('Which gate?')

    def test_review_keeps_stale_and_superseded_ids_out_of_leads(self):
        old = self.store.add('Gate A', [[1, 0]], key='gate')
        stale = self.store.derive('Go to A', [old], vectors=[[1, 0]])
        self.store.checkpoint()
        current = self.store.add('Gate B', [[1, 0]], key='gate')
        self.verifier.span.return_value = 'B'
        review = self.reader.review('Gate A')
        self.assertEqual(review.citation_id, current)
        self.assertFalse({old, stale}.intersection(review.ranked_ids))
        self.verifier.span.assert_called_once_with('Gate A', 'Gate B')

    def test_verification_error_never_returns_unchecked_hit(self):
        self.store.add('Gate A', [[1, 0]])
        self.verifier.supports.return_value = 'no'
        with self.assertRaisesRegex(ValueError, 'boolean'):
            self.reader.recall('Which gate?')
        self.verifier.supports.side_effect = RuntimeError('offline')
        with self.assertRaisesRegex(RuntimeError, 'offline'):
            self.reader.recall('Which gate?')


@unittest.skipUnless(importlib.util.find_spec('numpy'), 'optional numpy required')
class SpanTests(unittest.TestCase):
    def test_only_document_spans_can_beat_the_null_token(self):
        import numpy as np
        model = LocalAnswerability.__new__(LocalAnswerability)
        model._session = Mock()
        model._tokenizer = Mock()
        model._tokenizer.token_to_id.return_value = 0
        pair = model._tokenizer.encode.return_value
        pair.ids = [0, 1, 2, 3, 4, 5]
        pair.attention_mask = [1] * 6
        pair.sequence_ids = [None, 0, None, 1, 1, None]
        pair.offsets = [(0, 0), (0, 1), (0, 0), (0, 1), (1, 2), (0, 0)]
        for left, right, accepted in [(3, 4, True), (4, 4, True), (4, 3, False), (1, 4, False),
                                      (3, 5, False), (0, 0, False), (3, 0, False)]:
            model._session.run.return_value = [np.eye(6)[[left]], np.eye(6)[[right]]]
            self.assertEqual(model.supports('?', 'ab'), accepted)
        model._session.run.return_value = [np.zeros((1, 6)), np.zeros((1, 6))]
        self.assertFalse(model.supports('?', 'ab'))
        model._session.run.return_value = [np.full((1, 6), np.nan), np.zeros((1, 6))]
        with self.assertRaises(ValueError):
            model.supports('?', 'ab')
        pair.ids = [0] * 513
        model._session.reset_mock()
        self.assertFalse(model.supports('?', 'ab'))
        model._session.run.assert_not_called()
