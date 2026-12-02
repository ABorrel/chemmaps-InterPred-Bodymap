import os
import unittest
from os import path
from tempfile import TemporaryDirectory

import support

from django_server.db_config import (
    database_ini_path,
    django_database_settings,
    load_postgresql_settings,
    lookup_active_schema,
    resolve_schema,
    search_path,
)


class DatabaseConfigTest(unittest.TestCase):
    def test_legacy_database_key_maps_to_dbname(self):
        with TemporaryDirectory() as folder:
            config = path.join(folder, "database.ini")
            with open(config, "w") as handle:
                handle.write(
                    "[postgresql]\n"
                    "host=127.0.0.1\n"
                    "database=chemmaps_dev\n"
                    "user=postgres\n"
                    "password=postgres\n"
                    "port=5432\n"
                    "schema=public\n"
                )
            connect, schema = load_postgresql_settings(config)
        self.assertEqual(connect["dbname"], "chemmaps_dev")
        self.assertEqual(connect["port"], 5432)
        self.assertEqual(schema, "public")
        self.assertIn("search_path=public", connect["options"])
        self.assertNotIn("database", connect)

    def test_build_schema_keeps_public_as_fallback(self):
        with TemporaryDirectory() as folder:
            config = path.join(folder, "database.ini")
            with open(config, "w") as handle:
                handle.write(
                    "[postgresql]\n"
                    "host=127.0.0.1\n"
                    "database=chemmaps_dev\n"
                    "user=postgres\n"
                    "schema=chem_20261201\n"
                )
            connect, schema = load_postgresql_settings(config)
        self.assertEqual(schema, "chem_20261201")
        self.assertIn("search_path=chem_20261201,public", connect["options"])

    def test_missing_file_raises(self):
        with self.assertRaises(Exception):
            load_postgresql_settings("/tmp/chemmaps-missing-database.ini")

    def test_missing_section_raises(self):
        with TemporaryDirectory() as folder:
            config = path.join(folder, "database.ini")
            with open(config, "w") as handle:
                handle.write("[other]\nkey=value\n")
            with self.assertRaises(Exception):
                load_postgresql_settings(config)

    def test_django_settings_do_not_bake_the_chemistry_schema(self):
        with TemporaryDirectory() as folder:
            config = path.join(folder, "database.ini")
            with open(config, "w") as handle:
                handle.write(
                    "[postgresql]\n"
                    "host=127.0.0.1\n"
                    "database=chemmaps_dev\n"
                    "user=postgres\n"
                    "schema=chem_20261201\n"
                )
            settings = django_database_settings(config)
        self.assertEqual(settings["OPTIONS"]["options"], "-c search_path=public")
        self.assertEqual(settings["NAME"], "chemmaps_dev")

    def _ini(self, folder, database, schema):
        config = path.join(folder, "database.ini")
        with open(config, "w") as handle:
            handle.write(
                "[postgresql]\n"
                "host=127.0.0.1\n"
                "database=%s\n"
                "user=postgres\n"
                "password=postgres\n"
                "port=5432\n"
                "schema=%s\n" % (database, schema)
            )
        return config

    def test_missing_pointer_falls_back_to_ini(self):
        with TemporaryDirectory() as folder:
            config = self._ini(folder, "postgres", "chem_from_ini")
            connect, schema = resolve_schema(config)
        self.assertEqual(schema, "chem_from_ini")
        self.assertIn("search_path=%s" % search_path("chem_from_ini"), connect["options"])

    def test_pointer_wins_over_ini(self):
        with TemporaryDirectory() as folder:
            config = self._ini(folder, "chemmaps_dev", "public")
            connect_kwargs, _ini_schema = load_postgresql_settings(config)
            pointed = lookup_active_schema(connect_kwargs)
            self.assertTrue(pointed)
            _connect, schema = resolve_schema(config)
        self.assertEqual(schema, pointed)
        self.assertNotEqual(schema, "public")

    def test_env_selects_config_file(self):
        previous = os.environ.get("CHEMMAPS_DB_CONFIG")
        with TemporaryDirectory() as folder:
            config = path.join(folder, "chosen.ini")
            with open(config, "w") as handle:
                handle.write("[postgresql]\ndatabase=picked\n")
            os.environ["CHEMMAPS_DB_CONFIG"] = config
            try:
                self.assertEqual(database_ini_path(), path.abspath(config))
            finally:
                if previous is None:
                    os.environ.pop("CHEMMAPS_DB_CONFIG", None)
                else:
                    os.environ["CHEMMAPS_DB_CONFIG"] = previous
