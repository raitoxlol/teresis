import importlib.util
import json
import math
from pathlib import Path
import tempfile
import unittest

from bench.memory_evidence import cases, compare, paired
from bench.memory_lifetime import DAYS, evaluate, freeze, history, score, summarize


class LifetimeProtocolTests(unittest.TestCase):
    def test_rank_metrics_are_not_any_hit(self):
        metrics = score([1, 2], [3, 1, 4], {1: 42, 3: 90, 4: 10})
        self.assertEqual(metrics['recall_at_1'], 0)
        self.assertEqual(metrics['recall_at_5'], 0.5)
        self.assertEqual(metrics['all_at_10'], 0)
        self.assertEqual(metrics['mrr_at_10'], 0.5)
        self.assertAlmostEqual(metrics['ndcg_at_10'], 1 / (math.log2(3) + 1))
        self.assertEqual(metrics['evidence_per_128_words'], 0)
        self.assertEqual(score([], [], {}), {'empty_at_10': 1})
        self.assertEqual(score([], [1], {1: 1}), {'empty_at_10': 0})
        with self.assertRaises(ValueError):
            score([1], [1, 1], {1: 12})

    def test_current_labels_follow_updates_even_when_wording_repeats(self):
        heads = {}
        days = set()
        for event in history(1703, 2):
            if 'id' in event:
                if event['key']:
                    heads[event['key']] = event['id']
            else:
                days.add(event['day'])
                self.assertTrue(set(event['gold']) <= set(heads.values()))
        self.assertEqual(days, set(DAYS))

    def test_freeze_and_digest_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digest = freeze(root / 'a', [149], 1)
            self.assertEqual(digest, freeze(root / 'b', [149], 1))
            self.assertNotEqual(digest, freeze(root / 'c', [149], 1, opaque_keys=True))
            with self.assertRaises(FileExistsError):
                freeze(root / 'a', [149], 1)
            with self.assertRaises(ValueError):
                freeze(root / 'd', [1, 1], 1)
            with self.assertRaisesRegex(ValueError, 'digest'):
                evaluate(root / 'c', digest, root, root / 'out')

    def test_intervals_use_independent_groups(self):
        rows = [dict(seed=i, day=1, kind='literal', metrics={'m': 0.5}) for i in range(5)]
        self.assertIsNone(summarize(rows[:1] * 100)[0]['bootstrap95'])
        self.assertEqual(summarize(rows)[0]['bootstrap95'], [0.5, 0.5])
        pairs = [dict(group=i, metrics={'native': {'m': 1}, 'fts5': {'m': 0.5}}) for i in range(5)]
        self.assertEqual(paired(pairs)['m']['paired95'], [0.5, 0.5])


@unittest.skipUnless(importlib.util.find_spec('teresis._mmap_native'), 'native extension required')
class LifetimeReplayTests(unittest.TestCase):
    def test_longmemeval_includes_absent_questions_and_excludes_answer_labels(self):
        sample = dict(question_id='q1', question_type='single-session-user', question='lantern',
                      haystack_session_ids=['s1'], answer_session_ids=['s1'],
                      haystack_sessions=[[dict(role='user', content='green lantern', has_answer=True)]])
        data = [sample, dict(sample, question_id='q2_abs', question='planets')]
        for group, units, questions in cases('longmemeval', data):
            self.assertEqual(units, [('s1', 'user: green lantern')])
            with tempfile.TemporaryDirectory() as tmp:
                row, = compare(Path(tmp), units, questions)
            self.assertEqual(row['gold'], ['s1'] if group == 'q1' else [])
            for rank in row['rankings'].values():
                self.assertEqual(rank, row['gold'])

    def test_reopen_and_resume_full_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            digest = freeze(root / 'plan', [17], 1, opaque_keys=True)
            self.assertEqual(evaluate(root / 'plan', digest, root, root / 'out'), 0)
            report = json.loads((root / 'out').read_text())
            self.assertEqual(len(report['rows']), 512)
            self.assertEqual(report['failed_queries'], 0)
