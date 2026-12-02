"""
Readers for the three admin uploads: a DSSTox SDF, a DrugBank SDF, and a list
of DTXSIDs that names the map each identifier belongs to.

The data-process parseSDF.py read a whole SDF into memory and split on $$$$.
DSSTox is around 900k records, so these readers stream instead.
"""

from re import fullmatch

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


def read_sdf(path, id_keys, name_keys, id_field, casrn_keys=(), extra_keys=None):
    """
    Yield one record per structure that carries an identifier and a structure.

    Records without an id or without a parsable structure are skipped: a single
    bad block in a 900k record file must not end the build.
    """
    supplier = Chem.ForwardSDMolSupplier(path, sanitize=False, removeHs=False)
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


def read_dsstox_sdf(path):
    return read_sdf(path, DSSTOX_ID_KEYS, DSSTOX_NAME_KEYS, "dsstox_id", DSSTOX_CASRN_KEYS)


def read_drugbank_sdf(path, property_names=None):
    return read_sdf(
        path,
        DRUGBANK_ID_KEYS,
        DRUGBANK_NAME_KEYS,
        "drugbank_id",
        extra_keys=property_names,
    )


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
