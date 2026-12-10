import unittest

from teresis.diff import word_diff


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
