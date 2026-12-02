"""Shared PostgreSQL settings from database.ini for psycopg2.connect.

The chemistry schema that the site serves lives in public.chemmaps_active_schema.
database.ini still holds the server, the database, and the credentials. Its
schema= line is used only when that table is missing or empty.
"""

import os
import re
from configparser import ConfigParser
from os import path

DEFAULT_SCHEMA = "public"
_SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,61}$")


def project_root():
    """Repository root (parent of the django_server package)."""
    return path.abspath(path.join(path.dirname(__file__), os.pardir))


def database_ini_path():
    """
    Production gunicorn keeps cwd /home/alexb, where database.ini already exists.
    CHEMMAPS_DB_CONFIG selects another file. Otherwise use ./database.ini when
    that file exists, then the copy next to the repository.
    """
    env = os.environ.get("CHEMMAPS_DB_CONFIG")
    if env:
        return path.abspath(env)
    cwd_ini = path.abspath("./database.ini")
    if path.isfile(cwd_ini):
        return cwd_ini
    return path.join(project_root(), "database.ini")


def temp_root():
    """Session upload directory. CHEMMAPS_TEMP overrides the cwd ./temp default."""
    env = os.environ.get("CHEMMAPS_TEMP")
    if env:
        return path.abspath(env)
    return path.abspath("./temp")


def search_path(schema):
    """
    Chemistry schema first, public second. The fallback keeps the django_* and
    auth_* tables reachable while a build schema is active, and resolves the
    cube extension used by the neighbor queries.
    """
    if schema == DEFAULT_SCHEMA:
        return DEFAULT_SCHEMA
    return "%s,%s" % (schema, DEFAULT_SCHEMA)


def accepted_schema(name):
    """A schema name is an identifier, so it has to match before it is interpolated."""
    if isinstance(name, str) and _SCHEMA_NAME.match(name):
        return name
    raise ValueError("schema name rejected: %r" % (name,))


def load_postgresql_settings(config_path):
    """
    Returns (connect_kwargs, schema_name) suitable for psycopg2.connect(**connect_kwargs).
    Maps legacy ``database`` ini key to psycopg2 ``dbname``.
    """
    parser = ConfigParser()
    read_ok = parser.read(config_path)
    if not read_ok:
        raise Exception("Could not read database config file: %s" % config_path)
    if not parser.has_section("postgresql"):
        raise Exception(
            "Section postgresql not found in {0}".format(config_path)
        )

    opts = {k.lower(): v for k, v in parser.items("postgresql")}
    schema = opts.pop("schema", DEFAULT_SCHEMA)
    dbname = opts.pop("dbname", None) or opts.pop("database", None)
    opts.pop("database", None)
    opts.pop("dbname", None)
    if not dbname:
        raise Exception(
            "postgresql.dbname or database must be set in {0}".format(config_path)
        )

    connect = dict(opts)
    connect["dbname"] = dbname
    if "port" in connect:
        connect["port"] = int(str(connect["port"]))
    connect["options"] = "-c search_path=%s" % search_path(schema)
    return connect, schema


def lookup_active_schema(connect_kwargs):
    """
    The row in public.chemmaps_active_schema, or None when that table is missing
    or empty. Connection failures propagate. The lookup itself stays on public
    so it does not depend on the schema it is about to return.
    """
    import psycopg2
    from psycopg2.errors import UndefinedTable

    kwargs = dict(connect_kwargs)
    kwargs["options"] = "-c search_path=%s" % DEFAULT_SCHEMA
    connection = psycopg2.connect(**kwargs)
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            try:
                cursor.execute(
                    "SELECT schema_name FROM public.chemmaps_active_schema LIMIT 1"
                )
            except UndefinedTable:
                return None
            row = cursor.fetchone()
    finally:
        connection.close()
    if not row or row[0] is None or str(row[0]).strip() == "":
        return None
    return accepted_schema(str(row[0]).strip())


def resolve_schema(config_path=None):
    """
    Connection settings for one open. The pointer row wins over schema= in the
    ini. A missing or empty pointer leaves the ini value in place.
    """
    connect, ini_schema = load_postgresql_settings(config_path or database_ini_path())
    pointed = lookup_active_schema(connect)
    schema = accepted_schema(pointed or ini_schema)
    connect = dict(connect)
    connect["options"] = "-c search_path=%s" % search_path(schema)
    return connect, schema


def django_database_settings(config_path=None):
    """
    DATABASES['default'] built from the same ini the raw SQL layer reads, so the
    ORM and psycopg2 never land in different databases.

    The chemistry schema is not stored here. Django loads this dict once, and a
    connection_created handler applies the pointer to each new connection.
    """
    connect, _schema = load_postgresql_settings(config_path or database_ini_path())
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": connect["dbname"],
        "USER": connect.get("user", ""),
        "PASSWORD": connect.get("password", ""),
        "HOST": connect.get("host", ""),
        "PORT": str(connect.get("port", "")),
        "OPTIONS": {"options": "-c search_path=%s" % DEFAULT_SCHEMA},
    }


def _connect_kwargs_from_django(connection):
    settings = connection.settings_dict
    kwargs = {"dbname": settings["NAME"]}
    if settings.get("USER"):
        kwargs["user"] = settings["USER"]
    if settings.get("PASSWORD"):
        kwargs["password"] = settings["PASSWORD"]
    if settings.get("HOST"):
        kwargs["host"] = settings["HOST"]
    if settings.get("PORT"):
        kwargs["port"] = int(settings["PORT"])
    return kwargs


def on_connection_created(sender, connection, **kwargs):
    """Point this Django connection at the schema the database currently serves."""
    del sender, kwargs
    if getattr(connection, "vendor", None) != "postgresql":
        return
    try:
        pointed = lookup_active_schema(_connect_kwargs_from_django(connection))
    except Exception as error:
        import psycopg2

        if not isinstance(error, psycopg2.Error):
            raise
        pointed = None
    if pointed:
        schema = pointed
    else:
        try:
            _connect, schema = load_postgresql_settings(database_ini_path())
            schema = accepted_schema(schema)
        except Exception:
            schema = DEFAULT_SCHEMA
    with connection.cursor() as cursor:
        cursor.execute("SET search_path TO %s" % search_path(schema))


def install_search_path_hook():
    """Register the per-connection search_path update. Safe to call more than once."""
    from django.db.backends.signals import connection_created

    connection_created.connect(
        on_connection_created,
        dispatch_uid="chemmaps-active-schema",
    )
