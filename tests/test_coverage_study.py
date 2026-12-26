"""Small ungraded cases for the published evidence metrics."""
import unittest

from bench.coverage_study import Question, choose, expand, grade, normalize, whole_words


class CoverageStudyTests(unittest.TestCase):
    def test_matching_the_header_or_a_different_turn_is_not_strict_evidence(self):
        q = Question("q", "turn", "when", {0}, {0}, normalize("may"), body={0: 5})
        docs = [b"May: month", b"may", b"may"]
        groups = [0, 0, 1]
        header = grade(q, docs, groups, [(0, 0, len(docs[0]))])
        self.assertTrue(header["hit"] and header["intact"])
        self.assertFalse(header["strict"])
        neighbor = grade(q, docs, groups, [(1, 0, 3)])
        self.assertTrue(neighbor["hit"] and neighbor["sources"])
        self.assertFalse(neighbor["strict"] or neighbor["any"])
        self.assertFalse(grade(q, docs, groups, [(2, 0, 3)])["hit"])

    def test_clipped_words_and_unanswerables(self):
        doc = "café Mayflower 2018".encode()
        q = Question("q", "turn", "when", {0}, {0}, normalize("may"), body={0: 0})
        start = doc.index(b"May")
        hit = grade(q, [doc], [0], [(0, start, 3)])
        self.assertTrue(hit["hit"] and hit["all"])
        self.assertFalse(hit["intact"] or hit["strict"] or hit["full"])
        self.assertNotIn(" 18 ", whole_words(doc, len(doc)-2, len(doc)))
        self.assertIn(" mayflower ", whole_words(doc, start, len(doc)))
        q.absent = True
        self.assertEqual(grade(q, [doc], [0], [(0, start, 3)]), {"windows": [(0, start, 3)]})

    def test_all_support_and_interval_bounds(self):
        q = Question("q", "turn", "question", {0, 1}, {0})
        docs = [b"one", b"two", b"three"]
        hits = [(0, 1, 1), (1, 0, 3)]
        result = grade(q, docs, [0, 0, 1], hits)
        self.assertTrue(result["all"])
        self.assertFalse(result["intact"])
        q.intervals = [(0, 0), (2, 2)]
        self.assertFalse(grade(q, docs, [0, 0, 1], hits)["all"])
        self.assertTrue(grade(q, docs, [0, 0, 1], hits + [(2, 0, 1)])["all"])
        for invalid in (hits + hits, [(0, 0, 3)]*2, [(0, 0, 4)], [(-1, 0, 1)], [(3, 0, 1)]):
            with self.assertRaises(ValueError):
                grade(q, docs, [0, 0, 1], invalid)
        with self.assertRaises(ValueError):
            grade(q, docs, [0, 0, 1], hits, budget=3)

    def test_reference_ranking_and_utf8_expansion(self):
        pool = [(0, 1), (1, .95), (2, .9), (3, .8)]
        self.assertEqual(choose(pool, [0, 0, 1, 2], [5000, 4000, 50, 100], 'cost'), [0, 2, 3])
        self.assertEqual(choose(pool, [0, 0, 1, 2], [100]*4, 'cost'), [0, 1, 2])
        doc = "🍵green茶".encode()
        for limit in range(5, len(doc)+1):
            offset, size = expand(doc, 4, 5, limit)
            self.assertLessEqual(size, limit)
            self.assertIn("green", doc[offset:offset+size].decode())
