import unittest
from os import path
from tempfile import TemporaryDirectory

import support  # noqa: F401

from bodymap import toolbox as body_table
from chemmaps import toolbox as chem_table
from django_server import toolbox as server_table
from interferences import toolbox as interference_table


LOADERS = (
    chem_table,
    interference_table,
    body_table,
    server_table,
)

QUOTED = '"","Name","Value"\n"1","hello, world",10\n'
R_ROW = "Name,Value\n1,chem,10\n"


class MatrixReaderTest(unittest.TestCase):
    def test_quoted_comma_stays_one_cell(self):
        for module in LOADERS:
            with self.subTest(module=module.__name__):
                with TemporaryDirectory() as folder:
                    source = path.join(folder, "table.csv")
                    with open(source, "w") as handle:
                        handle.write(QUOTED)
                    loaded = module.loadMatrixToDict(source, sep=",")
                self.assertEqual(loaded["1"]["Name"], "hello  world")
                self.assertEqual(loaded["1"]["Value"], "10")

    def test_r_extra_column_is_kept(self):
        for module in LOADERS:
            with self.subTest(module=module.__name__):
                with TemporaryDirectory() as folder:
                    source = path.join(folder, "r.csv")
                    with open(source, "w") as handle:
                        handle.write(R_ROW)
                    loaded = module.loadMatrixToDict(source, sep=",")
                self.assertIn("1", loaded)
                self.assertEqual(loaded["1"]["Name"], "1")
                self.assertEqual(loaded["1"]["Value"], "chem")
                self.assertEqual(loaded["1"]["val"], "10")


class ServerToolboxTest(unittest.TestCase):
    def test_binary_search(self):
        self.assertEqual(server_table.binary_search(["a", "b", "c"], "b"), 1)
        self.assertEqual(server_table.binary_search(["a", "b", "c"], "z"), -1)

    def test_round_trip_descriptor_dict(self):
        with TemporaryDirectory() as folder:
            destination = path.join(folder, "desc.tsv")
            written = server_table.writeDescFromDict(
                {"row": {"MolWeight": 74.1, "LogP_pred": 0.9}},
                destination,
            )
            self.assertEqual(written, destination)
            rows = server_table.loadToList(destination)
        self.assertEqual(rows, [{"ID": "row", "MolWeight": "74.1", "LogP_pred": "0.9"}])


class SmilesTest(unittest.TestCase):
    def test_butanol_inchikey(self):
        self.assertEqual(
            chem_table.convertSMILEStoINCHIKEY("CCCCO"),
            "LRHPLDYGYMQRHN-UHFFFAOYSA-N",
        )
