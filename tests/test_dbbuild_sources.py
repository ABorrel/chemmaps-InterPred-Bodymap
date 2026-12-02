"""Readers for the three files the admin uploads."""

import unittest
from os import path
from tempfile import TemporaryDirectory

import support

support.ensure_django()

from dbbuild.parseSources import (  # noqa: E402  Django has to be set up first
    read_drugbank_sdf,
    read_dsstox_sdf,
    read_dtxsid_list,
    sdf_property_names,
)

# One record, written the way DSSTox ships them: a V2000 block, then tagged
# properties. The structure block is deliberately minimal.
RECORD = """
  Mrv  

  1  0  0  0  0  0            999 V2000
    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0
M  END
> <{id_tag}>
{identifier}

> <{name_tag}>
{name}

> <SMILES>
{smiles}

> <CASRN>
{casrn}

$$$$
"""


def write_sdf(folder, records, id_tag="DSSTOX_SUBSTANCE_ID", name_tag="PREFERRED_NAME"):
    target = path.join(folder, "chemicals.sdf")
    with open(target, "w") as handle:
        for identifier, name, smiles, casrn in records:
            handle.write(
                RECORD.format(
                    id_tag=id_tag,
                    name_tag=name_tag,
                    identifier=identifier,
                    name=name,
                    smiles=smiles,
                    casrn=casrn,
                )
            )
    return target


class DSSToxSDFTest(unittest.TestCase):
    def test_reads_identifier_name_and_structure(self):
        with TemporaryDirectory() as folder:
            source = write_sdf(
                folder,
                [
                    ("DTXSID7060837", "Propane, 1,3-diiodo", "ICCCI", "627-31-6"),
                    ("DTXSID5024219", "Nitrite", "[Na+].[O-]N=O", "14797-65-0"),
                ],
            )
            records = list(read_dsstox_sdf(source))

        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["dsstox_id"], "DTXSID7060837")
        self.assertEqual(records[0]["smiles_origin"], "ICCCI")
        self.assertEqual(records[0]["name"], "Propane, 1,3-diiodo")
        self.assertEqual(records[0]["casn"], "627-31-6")
        self.assertEqual(records[1]["dsstox_id"], "DTXSID5024219")

    def test_a_record_without_an_identifier_is_skipped(self):
        with TemporaryDirectory() as folder:
            source = write_sdf(
                folder,
                [
                    ("", "No identifier", "CCO", "64-17-5"),
                    ("DTXSID7060837", "Kept", "ICCCI", "627-31-6"),
                ],
            )
            records = list(read_dsstox_sdf(source))

        self.assertEqual([record["dsstox_id"] for record in records], ["DTXSID7060837"])

    def test_streaming_does_not_need_the_whole_file(self):
        """A reader that only pulls one record must not read the rest."""
        with TemporaryDirectory() as folder:
            source = write_sdf(
                folder,
                [("DTXSID%d" % index, "Chem %d" % index, "CCO", "") for index in range(500)],
            )
            reader = read_dsstox_sdf(source)
            first = next(reader)

        self.assertEqual(first["dsstox_id"], "DTXSID0")


class DrugBankSDFTest(unittest.TestCase):
    def test_reads_drugbank_identifiers_and_properties(self):
        with TemporaryDirectory() as folder:
            source = write_sdf(
                folder,
                [("DB00316", "Acetaminophen", "CC(=O)Nc1ccc(O)cc1", "103-90-2")],
                id_tag="DRUGBANK_ID",
                name_tag="GENERIC_NAME",
            )
            names = sdf_property_names(source)
            records = list(read_drugbank_sdf(source, property_names=names))

        self.assertIn("GENERIC_NAME", names)
        self.assertEqual(records[0]["drugbank_id"], "DB00316")
        self.assertEqual(records[0]["name"], "Acetaminophen")
        self.assertEqual(records[0]["properties"]["GENERIC_NAME"], "Acetaminophen")


class DTXSIDListTest(unittest.TestCase):
    def read(self, text):
        with TemporaryDirectory() as folder:
            source = path.join(folder, "list.txt")
            with open(source, "w") as handle:
                handle.write(text)
            return read_dtxsid_list(source)

    def test_tab_separated_with_a_map_column(self):
        rows, bad = self.read(
            "dtxsid\tmap\nDTXSID7060837\tpfas\nDTXSID5024219\ttox21\n"
        )
        self.assertEqual(bad, [])
        self.assertEqual(
            rows,
            [
                {"dsstox_id": "DTXSID7060837", "map_name": "pfas"},
                {"dsstox_id": "DTXSID5024219", "map_name": "tox21"},
            ],
        )

    def test_comma_separated_without_a_header(self):
        rows, _bad = self.read("DTXSID7060837,PFAS\n")
        self.assertEqual(rows, [{"dsstox_id": "DTXSID7060837", "map_name": "pfas"}])

    def test_a_row_with_no_map_leaves_the_map_empty(self):
        rows, _bad = self.read("DTXSID7060837\n")
        self.assertEqual(rows[0]["map_name"], "")

    def test_rows_that_are_not_identifiers_are_reported(self):
        rows, bad = self.read("DTXSID7060837\tpfas\nnot-an-id\tpfas\n")
        self.assertEqual(len(rows), 1)
        self.assertEqual(bad, ["not-an-id"])
