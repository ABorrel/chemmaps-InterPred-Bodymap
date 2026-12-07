"""Readers for the three files the admin uploads."""

import unittest
import zipfile
from os import path
from tempfile import TemporaryDirectory

import support

support.ensure_django()

from dbbuild.parseSources import (  # noqa: E402  Django has to be set up first
    SourceError,
    read_drugbank_sdf,
    read_drugbank_xml,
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

    def test_a_zip_is_read_one_sdf_after_another(self):
        with TemporaryDirectory() as folder:
            first = write_sdf(folder, [("DTXSID5024219", "Nitrite", "[Na+].[O-]N=O", "14797-65-0")])
            second = path.join(folder, "later.sdf")
            with open(first) as handle:
                body = handle.read()
            with open(second, "w") as handle:
                handle.write(
                    body.replace("DTXSID5024219", "DTXSID7060837").replace("Nitrite", "Propane")
                )
            archive_path = path.join(folder, "dsstox.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.write(second, "b.sdf")
                archive.write(first, "a.sdf")
                archive.writestr("readme.txt", "not a structure")
            records = list(read_dsstox_sdf(archive_path))

        self.assertEqual(
            [record["dsstox_id"] for record in records],
            ["DTXSID5024219", "DTXSID7060837"],
        )

    def test_a_zip_without_an_sdf_is_rejected(self):
        with TemporaryDirectory() as folder:
            archive_path = path.join(folder, "empty.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("readme.txt", "not a structure")
            with self.assertRaises(SourceError):
                list(read_dsstox_sdf(archive_path))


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


DRUGBANK_XML = """<?xml version="1.0" encoding="UTF-8"?>
<drugbank xmlns="http://www.drugbank.ca" version="5.1" exported-on="2020-01-01">
  <drug type="small molecule" created="2000-01-01" updated="2000-01-01">
    <drugbank-id primary="true">DB00316</drugbank-id>
    <drugbank-id>APRD00252</drugbank-id>
    <name>Acetaminophen</name>
    <cas-number>103-90-2</cas-number>
    <groups>
      <group>approved</group>
      <group>investigational</group>
    </groups>
    <synonyms>
      <synonym>Paracetamol</synonym>
    </synonyms>
    <products>
      <product><name>Tylenol, extra</name></product>
    </products>
    <international-brands>
      <international-brand><name>Panadol</name></international-brand>
    </international-brands>
    <salts>
      <salt><name>Acetaminophen sodium</name></salt>
    </salts>
    <experimental-properties>
      <property><kind>pKa</kind><value>9.38</value><source>Test</source></property>
      <property><kind>pKa</kind><value>1.7</value><source>Other</source></property>
    </experimental-properties>
    <calculated-properties>
      <property><kind>SMILES</kind><value>CC(=O)Nc1ccc(O)cc1</value><source>ChemAxon</source></property>
      <property><kind>logP</kind><value>0.31</value><source>ALOGPS</source></property>
      <property><kind>Water Solubility</kind><value>4.15e+00 g/l</value><source>ALOGPS</source></property>
      <property><kind>Molecular Weight</kind><value>151.1626</value><source>ChemAxon</source></property>
      <property><kind>Veber's Rule</kind><value>0</value><source>ChemAxon</source></property>
    </calculated-properties>
  </drug>
  <drug type="biotech" created="2000-01-01" updated="2000-01-01">
    <drugbank-id primary="true">DB00001</drugbank-id>
    <name>Lepirudin</name>
    <cas-number>138068-37-8</cas-number>
    <groups><group>approved</group></groups>
  </drug>
</drugbank>
"""


class DrugBankXMLTest(unittest.TestCase):
    def assert_acetaminophen(self, records):
        self.assertEqual([record["drugbank_id"] for record in records], ["DB00316"])
        record = records[0]
        self.assertEqual(record["name"], "Acetaminophen")
        self.assertEqual(record["casn"], "103-90-2")
        self.assertEqual(record["smiles_origin"], "CC(=O)Nc1ccc(O)cc1")
        properties = record["properties"]
        self.assertEqual(properties["GENERIC_NAME"], "Acetaminophen")
        self.assertEqual(properties["DRUG_GROUPS"], "approved;investigational")
        self.assertEqual(properties["SECONDARY_ACCESSION_NUMBERS"], "APRD00252")
        self.assertEqual(properties["PRODUCTS"], "Tylenol, extra")
        self.assertEqual(properties["SYNONYMS"], "Paracetamol")
        self.assertEqual(properties["INTERNATIONAL_BRANDS"], "Panadol")
        self.assertEqual(properties["SALTS"], "Acetaminophen sodium")
        self.assertEqual(properties["ALOGPS_LOGP"], "0.31")
        self.assertEqual(properties["ALOGPS_SOLUBILITY"], "4.15e+00 g/l")
        self.assertEqual(properties["MOLECULAR_WEIGHT"], "151.1626")
        self.assertEqual(properties["JCHEM_VEBER_RULE"], "0")
        self.assertEqual(properties["JCHEM_PKA"], "9.38;1.7")
        self.assertEqual(properties["JCHEM_FORMAL_CHARGE"], "NA")
        self.assertEqual(properties["ORIGINAL_SOURCE"], "NA")

    def test_reads_a_bare_xml_file(self):
        with TemporaryDirectory() as folder:
            source = path.join(folder, "drugbank.xml")
            with open(source, "w") as handle:
                handle.write(DRUGBANK_XML)
            records = list(read_drugbank_xml(source))
        self.assert_acetaminophen(records)

    def test_reads_the_xml_inside_a_zip(self):
        with TemporaryDirectory() as folder:
            source = path.join(folder, "drugbank.zip")
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("full database.xml", DRUGBANK_XML)
            records = list(read_drugbank_xml(source))
        self.assert_acetaminophen(records)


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
