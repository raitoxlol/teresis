import unittest

from teresis.diff import word_diff, word_diff_html


class WordDiffTests(unittest.TestCase):
    def test_word_changes(self):
        for old, new, expected in (
            ("a brown fox", "a red fox", "-brown +red"),
            ("a fox", "a small red fox", "+small +red"),
            ("a fox jumps", "a fox", "-jumps"),
            ("a\nfox", "a fox", ""),
            ("", "a fox", "+a +fox"),
            ("a fox", "", "-a -fox"),
        ):
            with self.subTest(old=old, new=new):
                self.assertEqual(word_diff(old, new), expected)

    def test_repeated_prefix(self):
        prefix = "go " * 190
        self.assertEqual(word_diff(prefix, prefix + "go now"), "+go +now")
        self.assertEqual(word_diff(prefix + "go now", prefix), "-go -now")
        self.assertEqual(word_diff_html(prefix + "<a>", prefix + "&"),
                         prefix + "<del>&lt;a&gt;</del> <ins>&amp;</ins>")
        self.assertEqual(word_diff_html(prefix, prefix), prefix.strip())

    def test_popular_words_keep_sequence_matcher_alignment(self):
        prefix = "go " * 199
        self.assertEqual(word_diff_html(prefix + "stop", prefix + "go"),
                         prefix + "<del>stop</del> <ins>go</ins>")
