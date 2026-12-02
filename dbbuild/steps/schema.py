"""Create the build schema, and build its materialized views at the end."""

from os import environ
from subprocess import PIPE, Popen

from ..DBrequest import MAP_NAMES, REFERENCE_TABLES, quote_schema

# Tables a build fills itself. Everything else named in REFERENCE_TABLES is
# copied across unchanged.
REBUILT_TABLES = ("chemicals", "chemical_description", "chem_prop_drugbank_value")

# Per-user chemicals are left empty: their coordinates come from the previous
# projection, and a rebuild recomputes the projection.
EMPTIED_TABLES = ("chemicals_user", "chemical_description_user")

# Used only where the active schema has no view of that name to copy, which is
# the case on a database the pipeline has never run against.
VIEW_SQL = """
 SELECT chem.{id_column},
    chem.smiles_clean,
    chem.inchikey,
    coo.dim1d2d,
    coo.dim3d,
    coo.neighbors_dim3,
    coo.neighbors_dimn,
    coo.desc_opera AS prop_value,
    toxp.prop_value AS prop_tox,
    coo.d3_cube
   FROM chemical_description coo
   LEFT JOIN chemicals chem ON coo.inchikey = chem.inchikey
   LEFT JOIN {tox_join}
  WHERE coo.map_name = '{map_name}' AND chem.{id_column} IS NOT NULL
        AND coo.d3_cube IS NOT NULL
  GROUP BY chem.{id_column}, chem.smiles_clean, chem.inchikey, coo.dim1d2d, coo.dim3d,
        coo.neighbors_dim3, coo.neighbors_dimn, coo.desc_opera, coo.d3_cube, toxp.prop_value
"""


def _pg_env(context):
    env = dict(environ)
    password = context.db.connect_kwargs.get("password")
    if password:
        env["PGPASSWORD"] = str(password)
    return env


def _pg_args(context):
    kwargs = context.db.connect_kwargs
    args = []
    if kwargs.get("host"):
        args += ["-h", str(kwargs["host"])]
    if kwargs.get("port"):
        args += ["-p", str(kwargs["port"])]
    if kwargs.get("user"):
        args += ["-U", str(kwargs["user"])]
    return args


# Django keeps its own tables in public. Cloning them would put empty copies
# ahead of the real ones on the search path, and nobody could log in.
NOT_CLONED = ("auth_*", "django_*", "dbbuild_*")


def dump_statements(body, source, target):
    """
    Split a pg_dump --schema-only body into statements for the build schema.

    Every statement in a dump carries a three line comment header, so the
    header is stripped rather than used to recognise the chunk. The data
    carrying statements and the materialized views are left out: views are
    rebuilt once the tables are full.
    """
    statements = []
    for chunk in body.split(";\n"):
        text = "\n".join(
            line for line in chunk.splitlines() if not line.strip().startswith("--")
        ).strip()
        if not text:
            continue
        lowered = text.lower()
        if lowered.startswith(("set ", "select pg_catalog", "create schema", "comment on schema")):
            continue
        if "materialized view" in lowered:
            continue
        statements.append(text.replace("%s." % source, "%s." % target))
    return statements


def clone_ddl(context):
    """
    Copy the active schema's table, sequence and index definitions into the
    build schema. Nothing that carries data is copied.
    """
    db = context.db
    source = db.active_schema
    target = db.schema
    dump = [
        "pg_dump",
        "--schema-only",
        "--no-owner",
        "--no-acl",
        "-n",
        source,
    ]
    for pattern in NOT_CLONED:
        dump += ["-T", "%s.%s" % (source, pattern)]
    dump += ["-d", str(db.connect_kwargs["dbname"])] + _pg_args(context)

    process = Popen(dump, stdout=PIPE, stderr=PIPE, env=_pg_env(context), text=True)
    body, errors = process.communicate()
    if process.returncode != 0:
        raise RuntimeError("pg_dump failed: %s" % errors.strip())

    statements = dump_statements(body, source, target)
    conn = db.connect()
    applied = 0
    with conn.cursor() as cur:
        for statement in statements:
            try:
                cur.execute(statement)
            except Exception as error:  # a stale index or comment must not stop a build
                conn.rollback()
                context.log("skipped DDL statement: %s" % str(error).strip())
                continue
            conn.commit()
            applied += 1
    if not applied:
        raise RuntimeError("pg_dump produced no usable definitions for %s" % source)
    return applied


def ensure_keys(context):
    """
    Guarantee what the loaders upsert on.

    chemicals.dsstox_id carries a unique constraint in the shipped DDL but
    drugbank_id does not, and chemical_description.id is filled by hand in the
    old code rather than by a sequence.
    """
    db = context.db
    unique = (
        ("chemicals", "dsstox_id", "dbbuild_chemicals_dsstox_id"),
        ("chemicals", "drugbank_id", "dbbuild_chemicals_drugbank_id"),
    )
    for table, column, name in unique:
        db.run(
            "CREATE UNIQUE INDEX IF NOT EXISTS %s ON %s (%s)"
            % (name, db.relation(table), column)
        )
    db.run(
        "CREATE UNIQUE INDEX IF NOT EXISTS dbbuild_chem_in_map ON %s (inchikey, map_name)"
        % db.relation("chemical_description")
    )

    for table in ("chemicals", "chemical_description"):
        has_id = db.value(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s AND column_name = 'id'",
            [db.schema, table],
        )
        exists = db.value(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s AND column_name = 'id'",
            [db.schema, table],
        )
        if exists and not has_id:
            sequence = "%s.%s_id_seq" % (db.schema, table)
            db.run("CREATE SEQUENCE IF NOT EXISTS %s" % sequence)
            db.run(
                "ALTER TABLE %s ALTER COLUMN id SET DEFAULT nextval('%s')"
                % (db.relation(table), sequence)
            )


def create_schema(context):
    db = context.db
    target = quote_schema(db.schema)
    if db.schema == db.active_schema:
        raise RuntimeError("the build schema must differ from the active schema")

    created = False
    if not db.schema_exists(target):
        db.run("CREATE SCHEMA %s" % target)
        created = True
    # Keyed on the tables, not the schema: a clone that died half way leaves
    # the schema behind, and the next start has to finish it.
    if not db.table_exists("chemicals", db.schema):
        count = clone_ddl(context)
        context.log("cloned %d definitions from %s" % (count, db.active_schema))

    ensure_keys(context)

    copied = []
    for table in REFERENCE_TABLES:
        if not db.table_exists(table, db.active_schema):
            continue
        if not db.table_exists(table, db.schema):
            continue
        if db.count(table) > 0:
            continue
        db.run(
            "INSERT INTO %s SELECT * FROM %s" % (db.relation(table), db.active(table))
        )
        copied.append(table)

    for table in EMPTIED_TABLES:
        if db.table_exists(table, db.schema):
            db.run("TRUNCATE %s" % db.relation(table))

    context.step.rows_done = len(copied)
    context.step.rows_total = len(REFERENCE_TABLES)
    return "%s %s, %d reference tables copied" % (
        target,
        "created" if created else "reused",
        len(copied),
    )


def copy_indexes(context, relation):
    """
    Replay the active schema's indexes for one relation.

    pg_dump skips materialized views, so their indexes are copied from
    pg_indexes once the view exists. Index names are schema-wide, so each is
    renamed with the schema as a suffix.
    """
    db = context.db
    rows = db.rows(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = %s",
        [db.active_schema, relation],
    )
    for name, definition in rows:
        statement = definition.replace(
            "%s.%s" % (db.active_schema, relation), "%s.%s" % (db.schema, relation)
        ).replace(" INDEX %s " % name, " INDEX %s_%s " % (name, db.schema))
        try:
            db.run(statement)
        except Exception as error:
            db.connect().rollback()
            context.log("index skipped on %s: %s" % (relation, str(error).strip()))


def live_definitions(db):
    """
    Read the map view bodies from the active schema, unqualified.

    pg_get_viewdef schema-qualifies any name the session's search_path would
    resolve elsewhere, and the build schema shadows every one of these tables.
    Reading with the active schema alone on the path returns bare names, which
    then bind to the build schema when the view is recreated there.
    """
    conn = db.connect()
    definitions = {}
    with conn.cursor() as cur:
        cur.execute("SET LOCAL search_path TO %s" % quote_schema(db.active_schema))
        cur.execute(
            "SELECT matviewname, definition FROM pg_matviews WHERE schemaname = %s",
            [db.active_schema],
        )
        for name, definition in cur.fetchall():
            definitions[name] = definition.rstrip().rstrip(";")
    conn.rollback()  # ends the transaction, and with it the SET LOCAL
    return definitions


def fallback_definition(map_name):
    id_column = "drugbank_id" if map_name == "drugbank" else "dsstox_id"
    if map_name == "drugbank":
        tox_join = "chem_prop_drugbank_value toxp ON toxp.source_id = chem.drugbank_id"
    else:
        tox_join = "chem_toxexp_value toxp ON toxp.dsstox_id = chem.dsstox_id"
    return VIEW_SQL.format(map_name=map_name, id_column=id_column, tox_join=tox_join)


def views(context):
    db = context.db
    definitions = live_definitions(db)
    conn = db.connect()
    made = []
    for map_name in MAP_NAMES:
        view = "mvwchemmap_map%s" % map_name
        body = definitions.get(view) or fallback_definition(map_name)
        with conn.cursor() as cur:
            cur.execute("SET LOCAL search_path TO %s" % quote_schema(db.schema))
            cur.execute("DROP MATERIALIZED VIEW IF EXISTS %s" % db.relation(view))
            cur.execute(
                "CREATE MATERIALIZED VIEW %s AS %s WITH DATA" % (db.relation(view), body)
            )
        conn.commit()
        copy_indexes(context, view)
        made.append("%s: %d" % (map_name, db.count(view)))

    db.run("ANALYZE")
    context.step.rows_done = len(made)
    context.step.rows_total = len(MAP_NAMES)
    return "; ".join(made)
