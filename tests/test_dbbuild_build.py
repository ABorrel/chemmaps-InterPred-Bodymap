"""Schema naming, step resumption, and the value conversion the steps share."""

import unittest
from datetime import datetime

import support

support.ensure_django()

from dbbuild.DBrequest import quote_schema  # noqa: E402
from dbbuild.models import BuildStep, default_schema_name  # noqa: E402
from dbbuild.runner import steps_to_run  # noqa: E402
from dbbuild.steps import STEP_NAMES  # noqa: E402
from dbbuild.steps.compute import _array  # noqa: E402


class SchemaNameTest(unittest.TestCase):
    def test_a_plain_name_passes(self):
        self.assertEqual(quote_schema("chem_20261201"), "chem_20261201")

    def test_names_that_could_carry_sql_are_rejected(self):
        for name in ("chem; DROP SCHEMA public", "Chem2026", "", "chem-2026", None, "1chem"):
            with self.assertRaises(ValueError):
                quote_schema(name)

    def test_the_default_name_is_dated(self):
        when = datetime(2026, 12, 1)
        self.assertEqual(default_schema_name(when, taken=[]), "chem_20261201")

    def test_a_second_build_the_same_day_gets_a_counter(self):
        when = datetime(2026, 12, 1)
        self.assertEqual(
            default_schema_name(when, taken=["chem_20261201"]), "chem_20261201_2"
        )
        self.assertEqual(
            default_schema_name(when, taken=["chem_20261201", "chem_20261201_2"]),
            "chem_20261201_3",
        )


class StepOrderTest(unittest.TestCase):
    def test_a_fresh_run_walks_every_step_in_order(self):
        self.assertEqual(steps_to_run({}), list(STEP_NAMES))

    def test_finished_steps_are_skipped_so_a_rerun_resumes(self):
        status = {
            "create_schema": BuildStep.DONE,
            "load_chemicals": BuildStep.DONE,
            "carry_over": BuildStep.DONE,
            "descriptors": BuildStep.FAILED,
        }
        self.assertEqual(
            steps_to_run(status),
            ["descriptors", "opera", "interferences", "coords", "views"],
        )

    def test_only_narrows_the_walk_without_reordering_it(self):
        self.assertEqual(steps_to_run({}, only=["views", "opera"]), ["opera", "views"])

    def test_only_still_skips_what_is_done(self):
        self.assertEqual(
            steps_to_run({"opera": BuildStep.DONE}, only=["views", "opera"]), ["views"]
        )


class ArrayTest(unittest.TestCase):
    def test_numbers_become_a_postgres_array(self):
        self.assertEqual(_array([1, 2.5, "3"]), "{1,2.5,3}")

    def test_missing_values_become_the_sentinel_the_schema_uses(self):
        self.assertEqual(_array(["NA", "NaN", None, ""]), "{-9999,-9999,-9999,-9999}")
