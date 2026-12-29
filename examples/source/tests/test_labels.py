import unittest

from src.labels import normalize_label


class LabelsTest(unittest.TestCase):
    def test_normalizes_whitespace_and_case(self):
        self.assertEqual(normalize_label("  Blue   Paper  "), "blue paper")
