"""
Project each map into its own coordinate space, then precompute neighbors.

The projection is django_server.projection, the Python form of the old
generateMapFile.R. A rebuild always recomputes the whole projection, so it
writes fresh scaling and component files for each map; those are what places
a chemical a visitor submits.
"""

from os import makedirs, path
from shutil import copy2

from django_server import toolbox
from django_server.db_config import project_root
from django_server.projection import ProjectionError, project_map

from ..DBrequest import MAP_NAMES

NEIGHBORS = 20
READ_CHUNK = 20000


def _write_descriptors(db, map_name, column, names, p_out):
    """One tab separated matrix per map, InChIKey first, streamed from the DB."""
    written = 0
    with open(p_out, "w") as handle:
        handle.write("inchikey\t%s\n" % "\t".join(names))
        rows = db.iterate(
            "SELECT inchikey, %s FROM %s WHERE map_name = %%s AND %s IS NOT NULL"
            % (column, db.relation("chemical_description"), column),
            [map_name],
            name="coords_%s_%s" % (map_name, column),
            size=READ_CHUNK,
        )
        for inchikey, values in rows:
            handle.write(
                "%s\t%s\n"
                % (inchikey, "\t".join("NA" if v == -9999 else str(v) for v in values))
            )
            written += 1
    return written


def _push_coords(db, map_name, p_1d2d, p_3d):
    # execute_values owns the only placeholder in its statement, so the map has
    # to be inlined. It can only ever be one of the four names in MAP_NAMES.
    if map_name not in MAP_NAMES:
        raise ValueError("unknown map %r" % (map_name,))
    coords_1d2d = toolbox.loadMatrixToDict(p_1d2d, sep=",")
    coords_3d = toolbox.loadMatrixToDict(p_3d, sep=",")

    rows = []
    for inchikey, values in coords_1d2d.items():
        in_3d = coords_3d.get(inchikey)
        if in_3d is None:
            continue
        try:
            dim_1d2d = [values["DIM%d" % index] for index in range(1, 11)]
            dim_3d = [in_3d["DIM3-%d" % index] for index in range(1, 11)]
        except KeyError:
            continue
        rows.append(
            (
                inchikey,
                "{%s}" % ",".join(dim_1d2d),
                "{%s}" % ",".join(dim_3d),
                "{%s,%s,%s}" % (dim_1d2d[0], dim_1d2d[1], dim_3d[0]),
            )
        )

    if rows:
        db.run_many(
            "UPDATE %s AS d SET dim1d2d = v.dim1d2d::numeric[], dim3d = v.dim3d::numeric[], "
            "d3_cube = v.cube::numeric[] "
            "FROM (VALUES %%s) AS v(inchikey, dim1d2d, dim3d, cube) "
            "WHERE d.inchikey = v.inchikey AND d.map_name = %s"
            % (db.relation("chemical_description"), "'%s'" % map_name),
            rows,
        )
    return len(rows)


def _publish_projection(context, map_name, folder):
    """
    Copy the scaling and component files next to the maps the site serves, so a
    visitor's chemical is placed with the same projection the rebuild used.
    """
    target = path.join(project_root(), "static", "chemmaps", "map", map_name, context.run.schema_name)
    makedirs(target, exist_ok=True)
    published = []
    for name in ("1D2Dscaling.csv", "3Dscaling.csv", "CP1D2D.csv", "CP3D.csv"):
        source = path.join(folder, name)
        if path.exists(source):
            copy2(source, path.join(target, name))
            published.append(name)
    return target, published


def coords(context):
    db = context.db
    names_2d = db.names("chem_descriptor_1d2d_name")
    names_3d = db.names("chem_descriptor_3d_name")

    notes = []
    context.step.rows_total = len(MAP_NAMES)
    for position, map_name in enumerate(MAP_NAMES):
        pending = db.count(
            "chemical_description", "map_name = %s AND d3_cube IS NULL", [map_name]
        )
        if not pending:
            # An empty map reads as nothing pending, which is worth saying out
            # loud: it usually means a source file named no chemicals for it.
            total = db.count("chemical_description", "map_name = %s", [map_name])
            notes.append(
                "%s already placed" % map_name if total else "%s has no chemicals" % map_name
            )
            context.progress(position + 1)
            continue

        folder = context.subdir("coords-%s" % map_name)
        p_1d2d = path.join(folder, "1D2D.csv")
        p_3d = path.join(folder, "3D.csv")
        rows_2d = _write_descriptors(db, map_name, "desc_1d2d", names_2d, p_1d2d)
        rows_3d = _write_descriptors(db, map_name, "desc_3d", names_3d, p_3d)
        if not rows_2d or not rows_3d:
            notes.append("%s has no descriptors to project" % map_name)
            context.progress(position + 1)
            continue

        # A build folder is reused across restarts, so last run's coordinates
        # go before this run's, or they would be read back as its output.
        p_coord_1d2d = context.fresh(folder, "coord1D2D.csv")
        p_coord_3d = context.fresh(folder, "coord3D.csv")
        try:
            project_map(p_1d2d, p_3d, folder)
        except ProjectionError as error:
            raise RuntimeError("%s: %s" % (map_name, error)) from error
        if not path.exists(p_coord_1d2d) or not path.exists(p_coord_3d):
            raise RuntimeError("the projection produced no coordinates for %s" % map_name)

        placed = _push_coords(db, map_name, p_coord_1d2d, p_coord_3d)
        target, published = _publish_projection(context, map_name, folder)
        context.log("%s projection files in %s: %s" % (map_name, target, ", ".join(published)))
        notes.append("%s %d placed" % (map_name, placed))
        context.progress(position + 1)

    notes.append(neighbors(context))
    return "; ".join(notes)


def _ensure_cube_index(context):
    """
    Without the GiST index the nearest-neighbor pass degrades into a scan of
    the whole map per chemical. The clone usually brings it across; create it
    when the active schema turns out not to have one.
    """
    db = context.db
    try:
        db.run(
            "CREATE INDEX IF NOT EXISTS dbbuild_chem_desc_cube ON %s USING gist (cube(d3_cube))"
            % db.relation("chemical_description")
        )
    except Exception as error:
        db.connect().rollback()
        context.log("cube index not created: %s" % str(error).strip())


def neighbors(context):
    """
    Precompute the 20 nearest chemicals of each chemical on its own map, with
    the cube distance operator the site uses at request time.
    """
    db = context.db
    _ensure_cube_index(context)
    total = 0
    for map_name in MAP_NAMES:
        relation = db.relation("chemical_description")
        updated = db.run(
            "WITH target AS ("
            "  SELECT inchikey, d3_cube FROM %s"
            "   WHERE map_name = %%s AND d3_cube IS NOT NULL AND neighbors_dim3 IS NULL"
            "), found AS ("
            "  SELECT t.inchikey, ARRAY("
            "      SELECT n.inchikey FROM %s n"
            "       WHERE n.map_name = %%s AND n.d3_cube IS NOT NULL"
            "         AND n.inchikey <> t.inchikey"
            "       ORDER BY cube(n.d3_cube) <-> cube(t.d3_cube)"
            "       LIMIT %%s"
            "  ) AS near FROM target t"
            ") "
            "UPDATE %s AS d SET neighbors_dim3 = found.near FROM found"
            " WHERE d.inchikey = found.inchikey AND d.map_name = %%s"
            % (relation, relation, relation),
            [map_name, map_name, NEIGHBORS, map_name],
        )
        total += updated or 0
    return "%d neighborhoods computed" % total
