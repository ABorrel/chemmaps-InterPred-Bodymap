import unittest

import support  # noqa: F401

from interferences.toolbox import formatModelName


class ModelNameTest(unittest.TestCase):
    def test_autofluorescence_cell_name(self):
        self.assertEqual(
            formatModelName("AUTOFLUORESCENCE_RED_HEK293_CELL"),
            "A-Red HEK293 Cell-based",
        )
