"""The Python map projection against the legacy R scripts."""

import csv
import unittest
from os import makedirs, path
from shutil import which
from subprocess import run
from tempfile import TemporaryDirectory

import support
from numpy import allclose, array
from numpy.random import default_rng

from django_server.projection import (
    COMPONENTS,
    ProjectionError,
    _prepare,
    _read_table,
    _scale,
    place_structure,
    project_map,
    signs_match,
)

LEGACY = path.join(support.ROOT, "chemmaps", "Rscripts", "legacy")
RSCRIPT = which("Rscript")


def _write_table(destination, names, rows):
    with open(destination, "w", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["inchikey"] + list(names))
        for ident, values in rows:
            writer.writerow([ident] + ["NA" if value is None else value for value in values])


def _signals(rows, columns, seed):
    generator = default_rng(seed)
    return generator.normal(size=(rows, columns))


class FilterTest(unittest.TestCase):
    def test_sparse_constant_and_duplicate_columns_are_dropped(self):
        names = ["mostly_na", "constant", "twin_a", "twin_b"] + ["d%d" % i for i in range(10)]
        signal = _signals(12, 10, seed=1)
        rows = []
        for row in range(12):
            mostly_na = None if row < 10 else float(row)
            values = [mostly_na, 1.0, float(row + 1), float(row + 1)] + list(signal[row])
            rows.append(("IK%02d" % row, values))

        with TemporaryDirectory() as folder:
            source = path.join(folder, "desc.csv")
            _write_table(source, names, rows)
            ids, kept, values = _prepare(source, 0.9)

        self.assertEqual(ids, ["IK%02d" % row for row in range(12)])
        self.assertNotIn("mostly_na", kept)
        self.assertNotIn("constant", kept)
        self.assertIn("twin_a", kept)
        self.assertNotIn("twin_b", kept)
        self.assertEqual(len(kept), 11)
        scaled, _center, _spread = _scale(values)
        self.assertTrue(allclose(scaled.mean(axis=0), 0, atol=1e-8))
        self.assertTrue(allclose(scaled.std(axis=0, ddof=1), 1, atol=1e-8))

    def test_a_duplicate_inchikey_stops_the_map(self):
        rows = [("ONE", [1.0, 2.0]), ("ONE", [3.0, 4.0]), ("TWO", [5.0, 6.0])]
        with TemporaryDirectory() as folder:
            source = path.join(folder, "1D2D.csv")
            _write_table(source, ["a", "b"], rows)
            with self.assertRaises(ProjectionError) as caught:
                project_map(source, source, folder)
        self.assertIn("duplicate InChIKey ONE", str(caught.exception))


class RoundTripTest(unittest.TestCase):
    def test_a_training_row_lands_on_its_own_coordinates(self):
        names = ["d%d" % index for index in range(12)]
        width = len(names)
        rows = []
        for row in range(width):
            values = [1.0 if row == column else 0.01 * (row + 1) for column in range(width)]
            rows.append(("IK%02d" % row, values))
        with TemporaryDirectory() as folder:
            source = path.join(folder, "both.csv")
            _write_table(source, names, rows)
            project_map(source, source, folder)
            _ids, _columns, scores = _read_table(path.join(folder, "coord1D2D.csv"), ",")
            _ids3, _columns3, scores3 = _read_table(path.join(folder, "coord3D.csv"), ",")
            placed = place_structure(
                source,
                source,
                path.join(folder, "1D2Dscaling.csv"),
                path.join(folder, "3Dscaling.csv"),
                path.join(folder, "CP1D2D.csv"),
                path.join(folder, "CP3D.csv"),
            )
        for row, ident in enumerate(_ids):
            self.assertAlmostEqual(placed[ident][0], scores[row, 0], places=6)
            self.assertAlmostEqual(placed[ident][1], scores[row, 1], places=6)
            self.assertAlmostEqual(placed[ident][2], scores3[row, 0], places=6)


def _legacy_fixture(folder):
    """A table the R script can project: filters plus twelve well separated columns."""
    names = ["mostly_na", "constant", "twin_a", "twin_b"] + ["d%d" % i for i in range(12)]
    # Column scales grow quickly, so each component has its own eigenvalue
    # and the two eigensolvers return the same axis.
    drawn = _signals(20, 12, seed=2)
    rows = []
    for row in range(20):
        mostly_na = None if row < 18 else float(row)
        signals = [float(drawn[row, column] * (column + 1) ** 2) for column in range(12)]
        values = [mostly_na, 4.0, float(row + 1), float(row + 1)] + signals
        rows.append(("IK%02d" % row, values))
    destination = path.join(folder, "desc.tsv")
    _write_table(destination, names, rows)
    return destination, names, rows


def _run_r(script, arguments):
    completed = run(
        ["Rscript", path.join(LEGACY, script)] + arguments,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AssertionError(completed.stderr[-2000:])
    return completed


def _align(reference, candidate):
    """Flip each column of candidate onto reference and return the difference."""
    if reference.shape != candidate.shape:
        raise AssertionError("shapes %s and %s" % (reference.shape, candidate.shape))
    flipped = array(candidate, copy=True)
    for component in range(min(COMPONENTS, flipped.shape[1])):
        if (reference[:, component] * flipped[:, component]).sum() < 0:
            flipped[:, component] *= -1
    return abs(reference[:, :COMPONENTS] - flipped[:, :COMPONENTS]).max()


@unittest.skipUnless(RSCRIPT, "Rscript is not installed")
class LegacyParityTest(unittest.TestCase):
    def test_the_projection_matches_the_r_script(self):
        with TemporaryDirectory() as folder:
            source, _names, _rows = _legacy_fixture(folder)
            python_dir = path.join(folder, "python")
            r_dir = path.join(folder, "r")
            makedirs(r_dir)
            project_map(source, source, python_dir)
            _run_r("generateMapFile.R", [source, source, r_dir + "/"])

            py_scale_ids, py_names, _py_scale = _read_table(
                path.join(python_dir, "1D2Dscaling.csv"), ","
            )
            r_scale_ids, r_names, _r_scale = _read_table(
                path.join(r_dir, "1D2Dscaling.csv"), ","
            )
            self.assertEqual(py_scale_ids, ["scale", "center"])
            self.assertEqual(r_scale_ids, ["scale", "center"])
            self.assertEqual(py_names, r_names)

            _py_rows, py_loading_names, py_loadings = _read_table(
                path.join(python_dir, "CP1D2D.csv"), ","
            )
            _r_rows, r_loading_names, r_loadings = _read_table(
                path.join(r_dir, "CP1D2D.csv"), ","
            )
            self.assertEqual(py_loading_names, r_loading_names)
            self.assertTrue(signs_match(r_loadings[:, :COMPONENTS], py_loadings[:, :COMPONENTS]))

            py_ids, _py_dims, py_scores = _read_table(path.join(python_dir, "coord1D2D.csv"), ",")
            r_ids, _r_dims, r_scores = _read_table(path.join(r_dir, "coord1D2D.csv"), ",")
            self.assertEqual(py_ids, r_ids)
            self.assertLess(_align(r_scores, py_scores), 1e-6)

            self._placed_row_matches_r(folder, r_dir, r_names, source)

    def _placed_row_matches_r(self, folder, r_dir, scaling_names, training):
        """One submitted structure, missing a descriptor, against the R projection files."""
        _ids, train_names, train_values = _read_table(training, "\t")
        train = {name: train_values[0, index] for index, name in enumerate(train_names)}
        missing = scaling_names[3]
        kept = [name for name in scaling_names if name != missing]
        visitor = path.join(folder, "visitor.tsv")
        _write_table(visitor, kept, [("visitor", [train[name] for name in kept])])
        placed = place_structure(
            visitor,
            visitor,
            path.join(r_dir, "1D2Dscaling.csv"),
            path.join(r_dir, "3Dscaling.csv"),
            path.join(r_dir, "CP1D2D.csv"),
            path.join(r_dir, "CP3D.csv"),
        )
        out = path.join(folder, "rplace")
        makedirs(out)
        _run_r(
            "addonMap.R",
            [
                visitor,
                visitor,
                path.join(r_dir, "1D2Dscaling.csv"),
                path.join(r_dir, "3Dscaling.csv"),
                path.join(r_dir, "CP1D2D.csv"),
                path.join(r_dir, "CP3D.csv"),
                out + "/",
            ],
        )
        with open(path.join(out, "coord1D2D.csv")) as handle:
            handle.readline()
            dim_1d2d = next(csv.reader(handle))
        with open(path.join(out, "coord3D.csv")) as handle:
            handle.readline()
            dim_3d = next(csv.reader(handle))
        got = placed["visitor"]
        self.assertAlmostEqual(got[0], float(dim_1d2d[1]), places=6)
        self.assertAlmostEqual(got[1], float(dim_1d2d[2]), places=6)
        self.assertAlmostEqual(got[2], float(dim_3d[1]), places=6)
