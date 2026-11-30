import math
import unittest

import support  # noqa: F401

from chemmaps.templatetags.chemmaps_json import _json_safe


class JsonSafeTest(unittest.TestCase):
    def test_non_finite_numbers_become_na(self):
        self.assertEqual(_json_safe(float("nan")), "NA")
        self.assertEqual(_json_safe(float("inf")), "NA")
        self.assertEqual(_json_safe(math.inf), "NA")

    def test_walks_nested_lists(self):
        self.assertEqual(
            _json_safe({"values": [1, float("nan")], "ok": True}),
            {"values": [1, "NA"], "ok": True},
        )
