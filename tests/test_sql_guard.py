import unittest

import support  # noqa: F401

from chemmaps.DBrequest import (
    check_condition,
    quote_columns,
    quote_ident,
    quote_table,
)


class SqlGuardTest(unittest.TestCase):
    def test_accepts_real_names(self):
        self.assertEqual(quote_ident("inchikey"), "inchikey")
        self.assertEqual(quote_table("mvwchemmap_mapdsstox"), "mvwchemmap_mapdsstox")
        self.assertEqual(
            quote_columns(["dim1d2d[1]", "smiles_clean"]),
            "dim1d2d[1], smiles_clean",
        )
        self.assertEqual(check_condition("WHERE inchikey = %s"), "WHERE inchikey = %s")
        self.assertEqual(check_condition(""), "")

    def test_rejects_names_outside_the_allow_list(self):
        with self.assertRaises(ValueError):
            quote_ident("inchikey;drop")
        with self.assertRaises(ValueError):
            quote_table("users")
        with self.assertRaises(ValueError):
            quote_columns("inchikey; drop table chemicals")
        with self.assertRaises(ValueError):
            check_condition("WHERE name = 'x'")
