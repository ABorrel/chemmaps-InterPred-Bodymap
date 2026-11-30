import os
import unittest
from os import path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import support

support.use_repo_root()

from CompDesc.CompDesc import CompDesc
from chemmaps.JSbuilder import DDESCDSSTOX
from interferences.content import formatSMILES
from interferences.DBrequest import DBrequest


BUTANOL = "CCCCO"
NOT_OPERA = {"EPA_category", "LD50_mgkg"}
SLOW = os.environ.get("CHEMMAPS_SLOW") == "1"


def _opera_cell_ok(raw):
    text = str(raw).strip()
    if text in ("NA", "-9999", "NaN", "nan"):
        return True
    float(text)
    return True


@unittest.skipUnless(SLOW, "set CHEMMAPS_SLOW=1 to run OPERA")
class OperaPropertyTest(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        support.use_repo_root()
        self._tmpdir = TemporaryDirectory()
        self.prout = self._tmpdir.name + "/"

    def tearDown(self):
        self._tmpdir.cleanup()
        os.chdir(self._cwd)

    def test_opera_supplies_map_properties(self):
        chemical = CompDesc(BUTANOL, self.prout)
        chemical.prepChem()
        self.assertEqual(chemical.err, 0)
        chemical.computeOperaDesc()

        self.assertEqual(chemical.err, 0)
        self.assertTrue(path.exists(chemical.pOPERA))
        self.assertGreater(path.getsize(chemical.pOPERA), 0)

        opera_names = [name for name in DDESCDSSTOX if name not in NOT_OPERA]
        missing = [name for name in opera_names if name not in chemical.allOPERA]
        self.assertEqual(missing, [])

        bad = []
        for name in opera_names:
            try:
                float(chemical.allOPERA[name])
            except (TypeError, ValueError):
                bad.append(name)
        self.assertEqual(bad, [])
        self.assertAlmostEqual(float(chemical.allOPERA["MolWeight"]), 74.1, delta=0.2)


@unittest.skipUnless(SLOW, "set CHEMMAPS_SLOW=1 to run OPERA")
class OperaRunTest(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        support.use_repo_root()
        self._tmpdir = TemporaryDirectory()
        self.prout = self._tmpdir.name + "/"

    def tearDown(self):
        self._tmpdir.cleanup()
        os.chdir(self._cwd)

    def test_compute_desc_runs_opera(self):
        names = DBrequest(verbose=0).extractColoumn("chem_descriptor_opera_name", "name")
        self.assertNotEqual(names, "ERROR")
        opera_names = [row[0] for row in names]
        self.assertIn("MolWeight", opera_names)
        self.assertIn("LogP_pred", opera_names)

        session = {
            "1": {
                "SMI_IN": BUTANOL,
                "SMI_CLEAN": BUTANOL,
                "INCH": "LRHPLDYGYMQRHN-UHFFFAOYSA-N",
            }
        }
        with patch("interferences.content.downloadDescFromDB", return_value=0), \
                patch("interferences.content.DBrequest.addElement", return_value=None):
            prepared = formatSMILES(session, self.prout)
            prepared.computeDesc()

        self.assertEqual(prepared.err, 0)
        self.assertEqual(prepared.ddesc[1]["Descriptor"], "OK")

        opera_path = self.prout + "OPERA.csv"
        self.assertTrue(path.exists(opera_path))
        self.assertGreater(path.getsize(opera_path), 0)

        with open(opera_path) as handle:
            header = handle.readline().rstrip("\n").split("\t")
            values = handle.readline().rstrip("\n").split("\t")
        row = dict(zip(header, values))

        missing = [name for name in opera_names if name not in row]
        self.assertEqual(missing, [])
        bad = [name for name in opera_names if not _opera_cell_ok(row[name])]
        self.assertEqual(bad, [])
        self.assertAlmostEqual(float(row["MolWeight"]), 74.1, delta=0.2)
        float(row["LogP_pred"])
