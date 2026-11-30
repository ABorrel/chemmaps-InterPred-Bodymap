import unittest

import support

support.use_repo_root()

from chemmaps.DBrequest import DBrequest


def _names(table):
    rows = DBrequest(verbose=0).extractColoumn(table, "name")
    if rows == "ERROR" or not isinstance(rows, list):
        raise AssertionError("%s could not be read" % table)
    return [row[0] for row in rows]


class DescriptorNameTest(unittest.TestCase):
    def test_opera_and_1d2d_name_tables(self):
        opera = _names("chem_descriptor_opera_name")
        descriptors = _names("chem_descriptor_1d2d_name")
        self.assertIn("MolWeight", opera)
        self.assertIn("LogP_pred", opera)
        self.assertGreater(len(descriptors), 0)
