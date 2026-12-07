"""
Load the uploaded sources into the build schema, then carry over everything the
active schema already knows about the same structures.
"""

import zipfile

from CompDesc import CompDesc
from django.db.models import Case, Value, When

from ..models import SourceFile
from ..parseSources import (
    DRUGBANK_PROPERTY_NAMES,
    SourceError,
    is_drugbank_xml,
    read_drugbank_sdf,
    read_drugbank_xml,
    read_dsstox_sdf,
    read_dtxsid_list,
    sdf_property_names,
)

CHUNK = 2000

# Orders the uploads of a run: both SDFs before any DTXSID list.
LOAD_ORDER = Case(
    When(kind=SourceFile.DSSTOX_SDF, then=Value(0)),
    When(kind=SourceFile.DRUGBANK_SDF, then=Value(1)),
    default=Value(2),
)


def prepare(smiles, folder):
    """QSAR-ready SMILES and InChIKey, or ("", "") when the structure fails."""
    chem = CompDesc(smiles, folder)
    chem.prepChem()
    if chem.err != 0:
        return "", ""
    chem.generateInchiKey()
    if chem.err != 0:
        return chem.smi, ""
    return chem.smi, chem.inchikey


def _insert_chemicals(db, rows, id_column):
    """
    Upsert on the source identifier. A chemical already carrying the other
    source's id keeps it, so a DrugBank record and a DSSTox record for the same
    structure end up on one row.
    """
    db.run_many(
        "INSERT INTO %s (%s, smiles_origin, smiles_clean, inchikey, casn, name) VALUES %%s "
        "ON CONFLICT (%s) DO UPDATE SET smiles_origin = EXCLUDED.smiles_origin, "
        "smiles_clean = EXCLUDED.smiles_clean, inchikey = EXCLUDED.inchikey, "
        "casn = COALESCE(NULLIF(EXCLUDED.casn, ''), %s.casn), "
        "name = COALESCE(NULLIF(EXCLUDED.name, ''), %s.name)"
        % (db.relation("chemicals"), id_column, id_column, db.relation("chemicals"),
           db.relation("chemicals")),
        rows,
    )


def _insert_membership(db, inchikeys, map_name):
    db.run_many(
        "INSERT INTO %s (inchikey, map_name) VALUES %%s ON CONFLICT (inchikey, map_name) DO NOTHING"
        % (db.relation("chemical_description"),),
        [(inchikey, map_name) for inchikey in inchikeys],
    )


def _load_sdf(context, source, records, id_column, map_name):
    db = context.db
    folder = context.workdir
    rows = []
    keys = []
    loaded = 0
    skipped = 0

    for record in records:
        smiles_clean, inchikey = prepare(record["smiles_origin"], folder)
        if not inchikey:
            skipped += 1
        rows.append(
            (
                record[id_column],
                record["smiles_origin"],
                smiles_clean or None,
                inchikey or None,
                record.get("casn", ""),
                (record.get("name") or "").strip(),
            )
        )
        if inchikey:
            keys.append(inchikey)
        if len(rows) >= CHUNK:
            _insert_chemicals(db, rows, id_column)
            _insert_membership(db, set(keys), map_name)
            loaded += len(rows)
            context.progress(loaded)
            rows = []
            keys = []

    if rows:
        _insert_chemicals(db, rows, id_column)
        _insert_membership(db, set(keys), map_name)
        loaded += len(rows)
        context.progress(loaded)

    source.row_count = loaded
    source.save(update_fields=["row_count"])
    return loaded, skipped


def _insert_properties(db, rows):
    """One array per drug, in the column order of chem_prop_drugbank_name."""
    db.run_many(
        "INSERT INTO %s (source_id, prop_value) VALUES %%s "
        "ON CONFLICT (source_id) DO UPDATE SET prop_value = EXCLUDED.prop_value"
        % db.relation("chem_prop_drugbank_value"),
        rows,
    )
    return len(rows)


def _load_drugbank_properties(context, path):
    """Fill chem_prop_drugbank_name and chem_prop_drugbank_value."""
    db = context.db
    xml = is_drugbank_xml(path)
    names = db.names("chem_prop_drugbank_name")
    if not names:
        names = list(DRUGBANK_PROPERTY_NAMES) if xml else sdf_property_names(path)
        db.run_many(
            "INSERT INTO %s (name) VALUES %%s" % db.relation("chem_prop_drugbank_name"),
            [(name,) for name in names],
        )
    if xml:
        reader = read_drugbank_xml(path)
    else:
        # The name table is carried over from the active schema, so a release that
        # renamed its tags would quietly store NA everywhere. Say how many matched.
        present = len(set(names) & set(sdf_property_names(path)))
        context.log("drugbank properties: %d of %d names found in the SDF" % (present, len(names)))
        reader = read_drugbank_sdf(path, property_names=names)

    rows = []
    written = 0
    found = set()
    for record in reader:
        values = record["properties"]
        stored = [str(values.get(name, "NA") or "NA") for name in names]
        if xml:
            found.update(name for name, value in zip(names, stored) if value != "NA")
        rows.append((record["drugbank_id"], stored))
        if len(rows) >= CHUNK:
            written += _insert_properties(db, rows)
            rows = []
    if rows:
        written += _insert_properties(db, rows)
    if xml:
        context.log(
            "drugbank properties: %d of %d names found in the XML" % (len(found), len(names))
        )
    return written


def load_chemicals(context):
    db = context.db
    notes = []

    # Structures first: a DTXSID list only names chemicals, so it can place
    # nothing until the SDFs have been read. Loading is an upsert on the source
    # identifier, so a run that died part way through reads the files again.
    for source in context.run.sources.order_by(LOAD_ORDER):
        path = source.upload.path
        if source.kind == SourceFile.DSSTOX_SDF:
            context.start_source("DSSTox zip" if zipfile.is_zipfile(path) else "DSSTox SDF")
            loaded, skipped = _load_sdf(
                context, source, read_dsstox_sdf(path), "dsstox_id", "dsstox"
            )
            notes.append("dsstox %d loaded, %d without a QSAR-ready structure" % (loaded, skipped))
        elif source.kind == SourceFile.DRUGBANK_SDF:
            xml = is_drugbank_xml(path)
            context.start_source("DrugBank XML" if xml else "DrugBank SDF")
            reader = read_drugbank_xml(path) if xml else read_drugbank_sdf(path)
            loaded, skipped = _load_sdf(
                context, source, reader, "drugbank_id", "drugbank"
            )
            written = _load_drugbank_properties(context, path)
            notes.append(
                "drugbank %d loaded, %d without a QSAR-ready structure, %d property rows"
                % (loaded, skipped, written)
            )
        elif source.kind == SourceFile.DTXSID_LIST:
            context.start_source("DTXSID list")
            notes.append(_load_dtxsid_list(context, source))
        else:
            raise SourceError("unknown source kind %s" % source.kind)

    total = db.count("chemicals")
    context.step.rows_done = total
    context.step.rows_total = total
    return "; ".join(notes) if notes else "no sources uploaded"


def _load_dtxsid_list(context, source):
    """
    Put existing chemicals on the PFAS and Tox21 maps.

    The list only names identifiers. The structures come from the DSSTox SDF,
    so an identifier that the SDF did not carry is reported, not invented.
    """
    db = context.db
    rows, bad = read_dtxsid_list(source.upload.path)
    source.row_count = len(rows)
    source.save(update_fields=["row_count"])
    if not rows:
        return "dtxsid list empty"

    db.run("DROP TABLE IF EXISTS pg_temp.dtxsid_in")
    db.run("CREATE TEMP TABLE dtxsid_in (dsstox_id text, map_name text)")
    db.run_many(
        "INSERT INTO dtxsid_in (dsstox_id, map_name) VALUES %s",
        [(row["dsstox_id"], row["map_name"] or source.map_name) for row in rows],
    )
    db.run(
        "INSERT INTO %s (inchikey, map_name) "
        "SELECT DISTINCT c.inchikey, i.map_name FROM dtxsid_in i "
        "JOIN %s c ON c.dsstox_id = i.dsstox_id "
        "WHERE c.inchikey IS NOT NULL AND i.map_name <> '' "
        "ON CONFLICT (inchikey, map_name) DO NOTHING"
        % (db.relation("chemical_description"), db.relation("chemicals"))
    )
    missing = db.value(
        "SELECT COUNT(*) FROM dtxsid_in i LEFT JOIN %s c ON c.dsstox_id = i.dsstox_id "
        "WHERE c.dsstox_id IS NULL" % db.relation("chemicals")
    )
    unmapped = db.value("SELECT COUNT(*) FROM dtxsid_in WHERE map_name = ''")
    note = "dtxsid list %d rows, %d not in the structures" % (len(rows), missing or 0)
    if unmapped:
        note += ", %d with no map" % unmapped
    if bad:
        note += ", %d unreadable identifiers" % len(bad)
    return note


def carry_over(context):
    """
    Copy descriptors, OPERA values and interference predictions across from the
    active schema by InChIKey, so only genuinely new structures reach the
    expensive steps. Map membership is not copied: the build defines it.
    """
    db = context.db
    if db.active_schema == db.schema:
        return "nothing to carry over"

    copied = db.run(
        "WITH source AS ("
        "  SELECT DISTINCT ON (inchikey) inchikey, desc_1d2d, desc_3d, desc_opera,"
        "         interference_prediction"
        "    FROM %s"
        "   WHERE inchikey IS NOT NULL"
        "     AND (desc_1d2d IS NOT NULL OR desc_opera IS NOT NULL)"
        "   ORDER BY inchikey, desc_1d2d NULLS LAST, desc_opera NULLS LAST"
        ") "
        "UPDATE %s AS target SET"
        "  desc_1d2d = COALESCE(target.desc_1d2d, source.desc_1d2d),"
        "  desc_3d = COALESCE(target.desc_3d, source.desc_3d),"
        "  desc_opera = COALESCE(target.desc_opera, source.desc_opera),"
        "  interference_prediction = COALESCE(target.interference_prediction,"
        "                                     source.interference_prediction)"
        " FROM source WHERE target.inchikey = source.inchikey"
        "   AND (target.desc_1d2d IS NULL OR target.desc_opera IS NULL)"
        % (db.active("chemical_description"), db.relation("chemical_description"))
    )
    done = db.count("chemical_description", "desc_1d2d IS NOT NULL")
    total = db.count("chemical_description")
    context.step.rows_done = done
    context.step.rows_total = total
    return "%d rows reused, %d of %d now have descriptors" % (copied or 0, done, total)
