import os
import time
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
BUTANE = "CCCC"
NOT_OPERA = {"EPA_category", "LD50_mgkg"}
# One OPERA process is about 50s. Two separate processes are about 100s.
BATCH_LIMIT_SEC = 80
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

    def test_compute_desc_batches_two_structures(self):
        session = {
            "1": {
                "SMI_IN": BUTANOL,
                "SMI_CLEAN": BUTANOL,
                "INCH": "LRHPLDYGYMQRHN-UHFFFAOYSA-N",
            },
            "2": {
                "SMI_IN": BUTANE,
                "SMI_CLEAN": BUTANE,
                "INCH": "IJDNQMDRQITEOD-UHFFFAOYSA-N",
            },
        }
        started = time.perf_counter()
        with patch("interferences.content.downloadDescFromDB", return_value=0), \
                patch("interferences.content.DBrequest.addElement", return_value=None):
            prepared = formatSMILES(session, self.prout)
            prepared.computeDesc()
        elapsed = time.perf_counter() - started

        self.assertEqual(prepared.err, 0)
        self.assertEqual(prepared.ddesc[1]["Descriptor"], "OK")
        self.assertEqual(prepared.ddesc[2]["Descriptor"], "OK")

        batch_path = self.prout + "opera_batch.csv"
        self.assertTrue(path.exists(batch_path))
        with open(batch_path) as handle:
            self.assertEqual(len(handle.readlines()), 3)

        with open(self.prout + "OPERA.csv") as handle:
            header = handle.readline().rstrip("\n").split("\t")
            by_smiles = {}
            for line in handle:
                values = line.rstrip("\n").split("\t")
                row = dict(zip(header, values))
                by_smiles[row["SMILES"]] = row

        self.assertAlmostEqual(float(by_smiles[BUTANOL]["MolWeight"]), 74.1, delta=0.2)
        self.assertAlmostEqual(float(by_smiles[BUTANE]["MolWeight"]), 58.1, delta=0.2)
        self.assertLess(elapsed, BATCH_LIMIT_SEC, "two structures took %.1fs" % elapsed)
