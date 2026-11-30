import math
import unittest

import support  # noqa: F401

from chemmaps.mapdata import align_array, class_text, clean_value


class MapValueTest(unittest.TestCase):
    def test_align_array_repairs_a_split_quote(self):
        parts = ['"Acute', ' toxic"', "1.5", "0"]
        self.assertEqual(align_array(parts, 3), ["Acute, toxic", "1.5", "0"])

    def test_class_text(self):
        self.assertEqual(class_text("NaN"), "NA")
        self.assertEqual(class_text(1.0), "1")

    def test_clean_value(self):
        self.assertEqual(clean_value(-9999), "NA")
        self.assertEqual(clean_value("-9999"), "NA")
        self.assertEqual(clean_value(float("nan")), "NA")
        self.assertEqual(clean_value(float("inf")), "NA")
        self.assertEqual(clean_value(1.26), 1.3)
        self.assertTrue(math.isclose(clean_value("1.26"), 1.3))
