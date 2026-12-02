"""
Schema-aware database access for the build pipeline.

Carried over from toolchem/DBrequest.py. Two differences: every statement is
parameterised, and every table is written as <schema>.<table> so a build can
populate a new schema while the site keeps serving the active one.
"""

import re

import psycopg2
from psycopg2.extras import execute_values

from django_server.db_config import (
    database_ini_path,
    load_postgresql_settings,
    search_path,
)

_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]{0,61}$")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Tables a build creates or fills. Reference tables are copied verbatim from the
# active schema; chemistry tables are rebuilt from the uploaded sources.
REFERENCE_TABLES = (
    "chem_descriptor_1d2d_name",
    "chem_descriptor_3d_name",
    "chem_descriptor_opera_name",
    "chem_interference_prediction_name",
    "chem_prop_drugbank_name",
    "chem_toxexp_name",
    "chem_toxexp_value",
    "tox21_assays",
    "chts_assays",
    "chts_chemicalqc",
    "chts_invitrodb",
    "ice_tox21",
    "bodymap_genemap",
    "bodymap_assay_mapping_new",
    "bodymap_assay_ac50",
    "bodymap_chemsum",
)

MAP_NAMES = ("dsstox", "drugbank", "pfas", "tox21")


def quote_schema(name):
    """A schema name is an identifier, never a value, so it cannot be bound."""
    if not isinstance(name, str) or not _SCHEMA.match(name):
        raise ValueError("schema name rejected: %r" % (name,))
    return name


def quote_ident(name):
    if not isinstance(name, str) or not _IDENT.match(name):
        raise ValueError("identifier rejected: %r" % (name,))
    return name


class BuildDB:
    """psycopg2 access pinned to one schema."""

    def __init__(self, schema=None, config_path=None):
        self.config_path = config_path or database_ini_path()
        self.connect_kwargs, active_schema = load_postgresql_settings(self.config_path)
        self.active_schema = quote_schema(active_schema)
        self.schema = quote_schema(schema) if schema else self.active_schema
        self.conn = None

    def connect(self):
        if self.conn is None or self.conn.closed:
            kwargs = dict(self.connect_kwargs)
            kwargs["options"] = "-c search_path=%s" % search_path(self.schema)
            self.conn = psycopg2.connect(**kwargs)
        return self.conn

    def close(self):
        if self.conn is not None and not self.conn.closed:
            self.conn.close()
        self.conn = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def relation(self, table, schema=None):
        return "%s.%s" % (quote_schema(schema or self.schema), quote_ident(table))

    def active(self, table):
        return self.relation(table, self.active_schema)

    def rows(self, sql, params=None):
        with self.connect().cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def value(self, sql, params=None):
        rows = self.rows(sql, params)
        if not rows:
            return None
        return rows[0][0]

    def run(self, sql, params=None):
        """Execute and commit. Returns the number of rows the statement touched."""
        conn = self.connect()
        with conn.cursor() as cur:
            cur.execute(sql, params)
            affected = cur.rowcount
        conn.commit()
        return affected

    def run_many(self, sql, argslist, page_size=1000):
        conn = self.connect()
        with conn.cursor() as cur:
            execute_values(cur, sql, argslist, page_size=page_size)
        conn.commit()

    def iterate(self, sql, params=None, name="dbbuild", size=5000):
        """Server-side cursor, so DSSTox-sized reads do not land in memory."""
        conn = self.connect()
        with conn.cursor(name=name) as cur:
            cur.itersize = size
            cur.execute(sql, params)
            for row in cur:
                yield row

    def table_exists(self, table, schema=None):
        return bool(
            self.value(
                "SELECT 1 FROM information_schema.tables "
                "WHERE table_schema = %s AND table_name = %s",
                [quote_schema(schema or self.schema), table],
            )
        )

    def schema_exists(self, schema):
        return bool(
            self.value(
                "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s",
                [quote_schema(schema)],
            )
        )

    def count(self, table, condition="", params=None):
        where = " WHERE " + condition if condition else ""
        return int(self.value("SELECT COUNT(*) FROM %s%s" % (self.relation(table), where), params) or 0)

    def names(self, table):
        """Ordered descriptor or property names from a *_name reference table."""
        rows = self.rows("SELECT name FROM %s ORDER BY id" % (self.relation(table),))
        return [row[0] for row in rows]


def map_counts(db):
    """Chemicals per map in one schema, for the admin dashboard."""
    counts = {}
    for name in MAP_NAMES:
        counts[name] = db.count("chemical_description", "map_name = %s", [name])
    return counts
