"""
Readers for the three admin uploads: a DSSTox SDF, a DrugBank file, and a list
of DTXSIDs that names the map each identifier belongs to.

DrugBank arrives as the full-database XML, usually zipped. An older SDF still
reads. DSSTox is one SDF, or a zip of several. The data-process parseSDF.py
read a whole SDF into memory and split on $$$$. DSSTox is around 900k records,
so these readers stream instead.
"""

import zipfile
from re import fullmatch
from xml.etree.ElementTree import iterparse

from rdkit import Chem, RDLogger

from .DBrequest import MAP_NAMES

RDLogger.DisableLog("rdApp.*")

DTXSID = r"DTXSID\d+"

# Property names differ between releases of the same source file.
DSSTOX_ID_KEYS = ("DSSTOX_SUBSTANCE_ID", "DTXSID", "dsstox_substance_id")
DSSTOX_NAME_KEYS = ("PREFERRED_NAME", "PREFERRED NAME", "Preferred_Name")
DSSTOX_CASRN_KEYS = ("CASRN", "CAS", "CAS_RN", "casrn")
DRUGBANK_ID_KEYS = ("DRUGBANK_ID", "DATABASE_ID", "DRUGBANK ID")
DRUGBANK_NAME_KEYS = ("GENERIC_NAME", "COMMON_NAME", "JCHEM_TRADITIONAL_IUPAC_NAME")
SMILES_KEYS = ("SMILES", "Original_SMILES", "CANONICAL_SMILES", "Canonical_QSARr")


class SourceError(Exception):
    """The uploaded file cannot be read as the kind it was filed under."""


def _first(props, keys):
    for key in keys:
        value = props.get(key)
        if value not in (None, "", "NA", "N/A"):
            return value.strip()
    return ""


def _properties(mol):
    return {name: mol.GetProp(name) for name in mol.GetPropNames()}


def _iter_records(supplier, id_keys, name_keys, id_field, casrn_keys=(), extra_keys=None):
    """
    Yield one record per structure that carries an identifier and a structure.

    Records without an id or without a parsable structure are skipped: a single
    bad block in a 900k record file must not end the build.
    """
    for mol in supplier:
        if mol is None:
            continue
        props = _properties(mol)
        identifier = _first(props, id_keys)
        if not identifier:
            continue
        smiles = _first(props, SMILES_KEYS)
        if not smiles:
            try:
                smiles = Chem.MolToSmiles(mol)
            except Exception:
                smiles = ""
        if not smiles:
            continue
        record = {
            id_field: identifier,
            "smiles_origin": smiles,
            "name": _first(props, name_keys),
            "casn": _first(props, casrn_keys) if casrn_keys else "",
        }
        if extra_keys:
            record["properties"] = {key: props.get(key, "NA") for key in extra_keys}
        yield record


def read_sdf(path, id_keys, name_keys, id_field, casrn_keys=(), extra_keys=None):
    supplier = Chem.ForwardSDMolSupplier(path, sanitize=False, removeHs=False)
    return _iter_records(supplier, id_keys, name_keys, id_field, casrn_keys, extra_keys)


def _sdf_members(archive):
    names = []
    for name in archive.namelist():
        base = name.rsplit("/", 1)[-1]
        if not base or base.startswith("."):
            continue
        if base.lower().endswith(".sdf"):
            names.append(name)
    names.sort()
    return names


def _read_dsstox_zip(path):
    archive = zipfile.ZipFile(path)
    try:
        members = _sdf_members(archive)
        if not members:
            raise SourceError("DSSTox zip has no SDF member")
        for name in members:
            handle = archive.open(name)
            try:
                supplier = Chem.ForwardSDMolSupplier(handle, sanitize=False, removeHs=False)
                for record in _iter_records(
                    supplier, DSSTOX_ID_KEYS, DSSTOX_NAME_KEYS, "dsstox_id", DSSTOX_CASRN_KEYS
                ):
                    yield record
            finally:
                handle.close()
    finally:
        archive.close()


def read_dsstox_sdf(path):
    """One SDF, or every SDF inside a zip, in filename order."""
    if zipfile.is_zipfile(path):
        return _read_dsstox_zip(path)
    return read_sdf(path, DSSTOX_ID_KEYS, DSSTOX_NAME_KEYS, "dsstox_id", DSSTOX_CASRN_KEYS)


def read_drugbank_sdf(path, property_names=None):
    return read_sdf(
        path,
        DRUGBANK_ID_KEYS,
        DRUGBANK_NAME_KEYS,
        "drugbank_id",
        extra_keys=property_names,
    )


# Column order of chem_prop_drugbank_name on the live drug map. The map looks
# each name up in that table and reads the same position in the value array.
DRUGBANK_PROPERTY_NAMES = (
    "JCHEM_ROTATABLE_BOND_COUNT",
    "JCHEM_POLAR_SURFACE_AREA",
    "MOLECULAR_WEIGHT",
    "JCHEM_PHYSIOLOGICAL_CHARGE",
    "SYNONYMS",
    "JCHEM_RULE_OF_FIVE",
    "JCHEM_VEBER_RULE",
    "FORMULA",
    "JCHEM_GHOSE_FILTER",
    "GENERIC_NAME",
    "JCHEM_TRADITIONAL_IUPAC",
    "ALOGPS_SOLUBILITY",
    "JCHEM_MDDR_LIKE_RULE",
    "SECONDARY_ACCESSION_NUMBERS",
    "DRUG_GROUPS",
    "PRODUCTS",
    "JCHEM_IUPAC",
    "ALOGPS_LOGP",
    "ALOGPS_LOGS",
    "JCHEM_PKA_STRONGEST_BASIC",
    "JCHEM_NUMBER_OF_RINGS",
    "JCHEM_PKA",
    "JCHEM_ACCEPTOR_COUNT",
    "JCHEM_PKA_STRONGEST_ACIDIC",
    "ORIGINAL_SOURCE",
    "EXACT_MASS",
    "JCHEM_DONOR_COUNT",
    "INTERNATIONAL_BRANDS",
    "JCHEM_AVERAGE_POLARIZABILITY",
    "JCHEM_BIOAVAILABILITY",
    "JCHEM_REFRACTIVITY",
    "JCHEM_LOGP",
    "JCHEM_FORMAL_CHARGE",
    "SALTS",
)

_CHEMAXON = {
    "Molecular Formula": "FORMULA",
    "Molecular Weight": "MOLECULAR_WEIGHT",
    "Monoisotopic Weight": "EXACT_MASS",
    "IUPAC Name": "JCHEM_IUPAC",
    "Traditional IUPAC Name": "JCHEM_TRADITIONAL_IUPAC",
    "logP": "JCHEM_LOGP",
    "pKa (strongest acidic)": "JCHEM_PKA_STRONGEST_ACIDIC",
    "pKa (strongest basic)": "JCHEM_PKA_STRONGEST_BASIC",
    "Polar Surface Area (PSA)": "JCHEM_POLAR_SURFACE_AREA",
    "Rotatable Bond Count": "JCHEM_ROTATABLE_BOND_COUNT",
    "Physiological Charge": "JCHEM_PHYSIOLOGICAL_CHARGE",
    "Number of Rings": "JCHEM_NUMBER_OF_RINGS",
    "H Bond Acceptor Count": "JCHEM_ACCEPTOR_COUNT",
    "H Bond Donor Count": "JCHEM_DONOR_COUNT",
    "Polarizability": "JCHEM_AVERAGE_POLARIZABILITY",
    "Refractivity": "JCHEM_REFRACTIVITY",
    "Rule of Five": "JCHEM_RULE_OF_FIVE",
    "Veber's Rule": "JCHEM_VEBER_RULE",
    "Ghose Filter": "JCHEM_GHOSE_FILTER",
    "MDDR-Like Rule": "JCHEM_MDDR_LIKE_RULE",
    "Bioavailability": "JCHEM_BIOAVAILABILITY",
}

_ALOGPS = {
    "logP": "ALOGPS_LOGP",
    "logS": "ALOGPS_LOGS",
    "Water Solubility": "ALOGPS_SOLUBILITY",
}


def is_drugbank_xml(path):
    """True for the full-database zip and for a bare DrugBank XML file."""
    if zipfile.is_zipfile(path):
        return True
    with open(path, "rb") as handle:
        head = handle.read(256).lstrip(b"\xef\xbb\xbf \t\r\n")
    return head.startswith(b"<?xml") or head.startswith(b"<drugbank")


def _local(tag):
    if tag[:1] == "{":
        return tag.rsplit("}", 1)[-1]
    return tag


def _child(elem, name):
    for child in elem:
        if _local(child.tag) == name:
            return child
    return None


def _text(elem, name):
    child = _child(elem, name)
    if child is None or child.text is None:
        return ""
    return child.text.strip()


def _join(values):
    parts = [value.strip() for value in values if value and value.strip()]
    if not parts:
        return "NA"
    return ";".join(parts)


def _open_drugbank_xml(path):
    if zipfile.is_zipfile(path):
        archive = zipfile.ZipFile(path)
        members = [name for name in archive.namelist() if name.lower().endswith(".xml")]
        if not members:
            archive.close()
            raise SourceError("DrugBank zip has no XML member")
        members.sort(key=lambda name: archive.getinfo(name).file_size, reverse=True)
        return archive.open(members[0]), archive
    return open(path, "rb"), None


def _drug_ids(elem):
    primary = ""
    secondary = []
    for child in elem:
        if _local(child.tag) != "drugbank-id":
            continue
        value = (child.text or "").strip()
        if not value:
            continue
        if child.attrib.get("primary") == "true" and not primary:
            primary = value
        else:
            secondary.append(value)
    if not primary and secondary:
        primary = secondary.pop(0)
    return primary, secondary


def _list_texts(elem, section, item, field=None):
    parent = _child(elem, section)
    if parent is None:
        return []
    values = []
    for child in parent:
        if _local(child.tag) != item:
            continue
        if field:
            values.append(_text(child, field))
        else:
            values.append((child.text or "").strip())
    return values


def _calculated(elem):
    """ChemAxon SMILES plus the calculated properties the drug map displays."""
    smiles = ""
    found = {}
    parent = _child(elem, "calculated-properties")
    if parent is None:
        return smiles, found
    for prop in parent:
        if _local(prop.tag) != "property":
            continue
        kind = _text(prop, "kind")
        value = _text(prop, "value")
        source = _text(prop, "source")
        if not value:
            continue
        if kind == "SMILES" and source == "ChemAxon" and not smiles:
            smiles = value
        if source == "ChemAxon":
            column = _CHEMAXON.get(kind)
        elif source == "ALOGPS":
            column = _ALOGPS.get(kind)
        else:
            column = None
        if column and column not in found:
            found[column] = value
    return smiles, found


def _experimental_pka(elem):
    parent = _child(elem, "experimental-properties")
    if parent is None:
        return "NA"
    values = []
    for prop in parent:
        if _local(prop.tag) != "property" or _text(prop, "kind") != "pKa":
            continue
        value = _text(prop, "value")
        if value:
            values.append(value)
    return _join(values)


def _drug_record(elem):
    identifier, secondary = _drug_ids(elem)
    smiles, calculated = _calculated(elem)
    if not identifier or not smiles:
        return None
    name = _text(elem, "name")
    properties = {column: "NA" for column in DRUGBANK_PROPERTY_NAMES}
    properties.update(calculated)
    properties["GENERIC_NAME"] = name or "NA"
    properties["DRUG_GROUPS"] = _join(_list_texts(elem, "groups", "group"))
    properties["SYNONYMS"] = _join(_list_texts(elem, "synonyms", "synonym"))
    properties["PRODUCTS"] = _join(_list_texts(elem, "products", "product", "name"))
    properties["INTERNATIONAL_BRANDS"] = _join(
        _list_texts(elem, "international-brands", "international-brand", "name")
    )
    properties["SALTS"] = _join(_list_texts(elem, "salts", "salt", "name"))
    properties["SECONDARY_ACCESSION_NUMBERS"] = _join(secondary)
    properties["JCHEM_PKA"] = _experimental_pka(elem)
    return {
        "drugbank_id": identifier,
        "smiles_origin": smiles,
        "name": name,
        "casn": _text(elem, "cas-number"),
        "properties": properties,
    }


def read_drugbank_xml(path):
    """
    Yield one record per drug that has a primary id and a ChemAxon SMILES.

    The full database is about 1.6 GB, so each drug is dropped from the tree
    once its record has been built.
    """
    handle, archive = _open_drugbank_xml(path)
    try:
        context = iterparse(handle, events=("start", "end"))
        try:
            _event, root = next(context)
        except StopIteration:
            raise SourceError("DrugBank XML is empty")
        for event, elem in context:
            if event != "end" or _local(elem.tag) != "drug":
                continue
            record = _drug_record(elem)
            root.clear()
            if record is not None:
                yield record
    finally:
        handle.close()
        if archive is not None:
            archive.close()


def sdf_property_names(path, limit=200):
    """Property names seen in the first records, for chem_prop_drugbank_name."""
    names = []
    supplier = Chem.ForwardSDMolSupplier(path, sanitize=False, removeHs=False)
    for index, mol in enumerate(supplier):
        if index >= limit:
            break
        if mol is None:
            continue
        for name in mol.GetPropNames():
            if name not in names:
                names.append(name)
    return names


def read_dtxsid_list(path):
    """
    Read the DTXSID list. One identifier per row, with an optional map column.

    Accepted as tab or comma separated, with or without a header. A row with no
    map column falls back to the map chosen on the upload.
    """
    rows = []
    bad = []
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, start=1):
            # Only the line ending comes off: stripping whitespace would drop
            # an empty first column and read the map name as the identifier.
            line = line.strip("\r\n")
            if not line.strip():
                continue
            fields = [part.strip().strip('"') for part in line.replace("\t", ",").split(",")]
            identifier = fields[0]
            if not fullmatch(DTXSID, identifier):
                if number == 1:
                    continue  # header
                bad.append(identifier)
                continue
            map_name = ""
            for field in fields[1:]:
                candidate = field.lower()
                if candidate in MAP_NAMES:
                    map_name = candidate
                    break
            rows.append({"dsstox_id": identifier, "map_name": map_name})
    return rows, bad
