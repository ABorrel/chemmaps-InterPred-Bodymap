"""
Project a chemical map the way generateMapFile.R did, and place one submitted
structure the way addonMap.R did.

The two R scripts now live in chemmaps/Rscripts/legacy and are only the parity
check. A projection built here pins each component so its largest loading is
positive. Placing a structure onto an existing file uses that file's loadings
unchanged, so a map R already published does not move.
"""

import csv
from math import trunc
from os import makedirs, path, remove, replace

from numpy import abs as np_abs
from numpy import allclose, argmax, array, corrcoef, dot, errstate, float64, isnan, ix_, linalg, nan

COMPONENTS = 10
CORR_LIMIT = 0.9
_MISSING = ("", "NA", "NaN", "nan")


class ProjectionError(Exception):
    """The map cannot be projected. The message names the cause."""


def project_map(p_1d2d, p_3d, folder):
    """
    Read the two descriptor tables and write the six map files into folder.

    The tables are tab separated, with the InChIKey in the first column. The
    files are the ones addonMap.R and the build both read: scaling, loadings,
    and the first ten scores. Nothing is replaced until the whole projection
    has succeeded.
    """
    makedirs(folder, exist_ok=True)
    ids_2d, names_2d, values_2d = _prepare(p_1d2d, CORR_LIMIT)
    ids_3d, names_3d, values_3d = _prepare(p_3d, CORR_LIMIT)
    ids, values_2d, values_3d = _shared_rows(ids_2d, values_2d, ids_3d, values_3d)
    names_2d, values_2d = _drop_constant(names_2d, values_2d)
    names_3d, values_3d = _drop_constant(names_3d, values_3d)
    _require_width(names_2d, "1D/2D")
    _require_width(names_3d, "3D")

    documents = []
    documents += _one_block(ids, names_2d, values_2d, "1D2D", "DIM")
    documents += _one_block(ids, names_3d, values_3d, "3D", "DIM3-")
    _commit(folder, documents)
    return folder


def place_structure(p_1d2d, p_3d, p_scaling_1d2d, p_scaling_3d, p_cp_1d2d, p_cp_3d):
    """
    Place the chemicals in two descriptor tables onto one stored projection.

    The tables are the tab separated files the site already writes: the first
    column is the row id, and only columns that also appear in the scaling
    file are descriptors. The result maps each row id to [DIM1, DIM2, DIM3-1],
    which is what the site stores for a chemical a visitor submits.
    """
    ids_2d, names_2d, values_2d = _read_table(p_1d2d, "\t")
    ids_3d, names_3d, values_3d = _read_table(p_3d, "\t")
    order_3d = _index(ids_3d, p_3d)
    shared = [ident for ident in ids_2d if ident in order_3d]
    if not shared:
        raise ProjectionError("no submitted structure is in both descriptor files")
    order_2d = _index(ids_2d, p_1d2d)
    values_2d = values_2d[[order_2d[ident] for ident in shared]]
    values_3d = values_3d[[order_3d[ident] for ident in shared]]

    scores_2d = _score(names_2d, values_2d, p_scaling_1d2d, p_cp_1d2d)
    scores_3d = _score(names_3d, values_3d, p_scaling_3d, p_cp_3d)
    return {
        ident: [float(scores_2d[row, 0]), float(scores_2d[row, 1]), float(scores_3d[row, 0])]
        for row, ident in enumerate(shared)
    }


def _prepare(source, corr_limit):
    """One descriptor table, cleaned the way openData and prepMatrixDesc clean it."""
    ids, names, values = _read_table(source, "\t")
    if values.size == 0 or values.shape[1] == 0:
        raise ProjectionError("%s has no descriptors" % source)

    # The id column counts toward the width R used, and it is never missing.
    row_limit = trunc(0.8 * (values.shape[1] + 1))
    keep_rows = isnan(values).sum(axis=1) <= row_limit
    ids, values = _take_rows(ids, values, keep_rows)
    if values.shape[0] == 0:
        raise ProjectionError("%s has no row under the NA cutoff" % source)

    col_limit = trunc(0.8 * values.shape[0])
    keep_cols = isnan(values).sum(axis=0) <= col_limit
    names, values = _take_cols(names, values, keep_cols)
    if len(names) < 2:
        raise ProjectionError("fewer than two descriptors remain in %s" % source)
    keep_rows = ~isnan(values).any(axis=1)
    ids, values = _take_rows(ids, values, keep_rows)
    if len(ids) < 2:
        raise ProjectionError("fewer than two chemicals remain in %s" % source)
    _require_unique(ids, source)
    names, values = _drop_constant(names, values)
    _require_width(names, source)
    kept = _decorrelate(values, corr_limit)
    names = [names[index] for index in kept]
    values = values[:, kept]
    _require_width(names, source)
    return ids, names, values


def _shared_rows(ids_a, values_a, ids_b, values_b):
    """Rows present in both tables, in the order of the first, as R's intersect."""
    order_b = _index(ids_b, "the 3D descriptors")
    shared = [ident for ident in ids_a if ident in order_b]
    if len(shared) < 2:
        raise ProjectionError("fewer than two chemicals are in both descriptor files")
    order_a = _index(ids_a, "the 1D/2D descriptors")
    rows_a = [order_a[ident] for ident in shared]
    rows_b = [order_b[ident] for ident in shared]
    return shared, values_a[rows_a], values_b[rows_b]


def _one_block(ids, names, values, stem, dim_prefix):
    """Scaling file for every column, then loadings and the first ten scores."""
    scaled, center, spread = _scale(values)
    scale_rows = array([spread, center], dtype=float64)
    kept = _varying(scaled)
    loading_names, scaled = _take_cols(names, scaled, kept)
    if len(loading_names) < COMPONENTS:
        raise ProjectionError(
            "the %s projection kept %d descriptors, and the map files need %d components"
            % (stem, len(loading_names), COMPONENTS)
        )
    loadings, scores = _components(scaled)
    dim_names = ["%s%d" % (dim_prefix, index) for index in range(1, COMPONENTS + 1)]
    return [
        ("%sscaling.csv" % stem, ["scale", "center"], names, scale_rows),
        ("CP%s.csv" % stem, loading_names, loading_names, loadings),
        ("coord%s.csv" % stem, ids, dim_names, scores[:, :COMPONENTS]),
    ]


def _score(names, values, p_scaling, p_loadings):
    """Apply one stored scaling and loading file, including a missing descriptor."""
    _scale_ids, scale_names, scale_rows = _read_square(p_scaling)
    loading_rows, loading_names, loadings = _read_square(p_loadings)
    if scale_rows.shape[0] < 2:
        raise ProjectionError("%s has no center row" % p_scaling)
    have = {name: index for index, name in enumerate(names)}
    row_of = {name: index for index, name in enumerate(loading_rows)}
    column_of = {name: index for index, name in enumerate(loading_names)}
    # intersect() keeps the order of its first argument, which is the scaling file.
    shared = [
        name
        for name in scale_names
        if name in have and name in row_of and name in column_of
    ]
    if len(shared) < COMPONENTS:
        raise ProjectionError(
            "a submitted structure shares %d descriptors with the projection, and placement needs %d"
            % (len(shared), COMPONENTS)
        )
    columns = [have[name] for name in shared]
    scale_at = {name: index for index, name in enumerate(scale_names)}
    spread = scale_rows[0, [scale_at[name] for name in shared]]
    center = scale_rows[1, [scale_at[name] for name in shared]]
    scaled = (values[:, columns] - center) / spread
    # addonMap.R subsets the loading matrix by descriptor name on both axes,
    # so a missing descriptor drops a component rather than a row of a loading.
    chosen_rows = [row_of[name] for name in shared]
    chosen_columns = [column_of[name] for name in shared]
    reduced = loadings[ix_(chosen_rows, chosen_columns)]
    return scaled @ reduced


def _scale(values):
    """R's scale(): column mean and sample standard deviation."""
    center = values.mean(axis=0)
    spread = values.std(axis=0, ddof=1)
    return (values - center) / spread, center, spread


def _components(scaled):
    """
    PCA of a scaled matrix, through its correlation, with a pinned sign.

    Eigenvalues come back ascending from numpy and descending from R. Each
    component is then flipped so the loading with the largest magnitude is
    positive, which makes a rerun land on the same side of every axis.
    """
    with errstate(divide="ignore", invalid="ignore"):
        correlation = corrcoef(scaled, rowvar=False)
    if correlation.ndim == 0:
        correlation = array([[float(correlation)]], dtype=float64)
    values, vectors = linalg.eigh(correlation)
    order = values.argsort()[::-1]
    vectors = vectors[:, order]
    for component in range(vectors.shape[1]):
        pivot = argmax(np_abs(vectors[:, component]))
        if vectors[pivot, component] < 0:
            vectors[:, component] *= -1
    return vectors, scaled @ vectors


def _decorrelate(values, limit):
    """
    The elimcor_sansY loop.

    A column joins a group when its absolute correlation with the group's seed
    exceeds the limit, and the group keeps its lowest index. Singleton columns
    stay in front of those kept indexes. That order is the column order of the
    scaling and loading files, so it has to follow the R loop rather than the
    original table.
    """
    position = list(range(values.shape[1]))
    current = values
    while True:
        with errstate(divide="ignore", invalid="ignore"):
            correlation = corrcoef(current, rowvar=False)
        if correlation.ndim == 0:
            correlation = array([[float(correlation)]], dtype=float64)
        width = correlation.shape[0]
        groups = []
        for seed in range(width):
            members = [seed]
            for other in range(width):
                if other != seed and np_abs(correlation[seed, other]) > limit:
                    members.append(other)
            groups.append(members)
        if not any(len(group) > 1 for group in groups):
            return position
        singletons = [index for index, group in enumerate(groups) if len(group) == 1]
        chosen = []
        for group in groups:
            if len(group) == 1:
                continue
            keep = min(group)
            if keep not in chosen:
                chosen.append(keep)
        order = singletons + chosen
        position = [position[index] for index in order]
        current = current[:, order]


def _drop_constant(names, values):
    if values.shape[0] < 2:
        raise ProjectionError("fewer than two chemicals remain")
    keep = _varying(values)
    if not keep.any():
        raise ProjectionError("every descriptor has zero variance")
    return _take_cols(names, values, keep)


def _varying(values):
    """Columns whose sample standard deviation is not zero. A missing sd is kept."""
    spread = values.std(axis=0, ddof=1)
    return (spread != 0) | isnan(spread)


def _require_width(names, label):
    if len(names) < 2:
        raise ProjectionError("fewer than two descriptors remain in %s" % label)


def _require_unique(ids, label):
    seen = set()
    for ident in ids:
        if ident in seen:
            raise ProjectionError("duplicate InChIKey %s in %s" % (ident, label))
        seen.add(ident)


def _index(ids, label):
    order = {}
    for index, ident in enumerate(ids):
        if ident in order:
            raise ProjectionError("duplicate InChIKey %s in %s" % (ident, label))
        order[ident] = index
    return order


def _take_rows(ids, values, keep):
    return [ident for ident, flag in zip(ids, keep) if flag], values[keep]


def _take_cols(names, values, keep):
    return [name for name, flag in zip(names, keep) if flag], values[:, keep]


def _read_table(source, separator):
    """
    A table whose first column is the row id and whose remaining cells are numbers.

    The build writes the InChIKey in that column. A visitor's file uses it as
    the row name, which is how addonMap.R reads it. Anything that is not a
    number is missing, so a SMILES column simply never matches a descriptor.
    """
    with open(source, "r", encoding="utf-8", errors="replace", newline="") as handle:
        rows = list(csv.reader(handle, delimiter=separator))
    if not rows:
        raise ProjectionError("%s is empty" % source)
    header = rows[0]
    body = [row for row in rows[1:] if any(cell.strip() for cell in row)]
    names = header[1:]
    ids = [row[0].strip() for row in body]
    cells = [row[1:] for row in body]
    width = len(names)
    parsed = []
    for row in cells:
        values = [_number(cell) for cell in row]
        if len(values) < width:
            values.extend([nan] * (width - len(values)))
        parsed.append(values[:width])
    if not parsed:
        raise ProjectionError("%s has no rows" % source)
    return ids, names, array(parsed, dtype=float64)


def _read_square(source):
    """A scaling or loading file written with a row-name column."""
    return _read_table(source, ",")


def _number(cell):
    text = cell.strip()
    if text in _MISSING:
        return nan
    try:
        return float(text)
    except ValueError:
        return nan


def _commit(folder, documents):
    """Write every file beside its destination, then move them into place together."""
    temporary = []
    try:
        for name, row_names, col_names, values in documents:
            destination = path.join(folder, name)
            holding = destination + ".tmp"
            _write_csv(holding, row_names, col_names, values)
            temporary.append((holding, destination))
        for holding, destination in temporary:
            replace(holding, destination)
    except Exception:
        for holding, _destination in temporary:
            if path.exists(holding):
                remove(holding)
        raise


def _write_csv(destination, row_names, col_names, values):
    with open(destination, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow([""] + list(col_names))
        for ident, row in zip(row_names, values):
            writer.writerow([ident] + [_format(value) for value in row])


def _format(value):
    return format(float(value), ".16g")


def signs_match(reference, candidate):
    """True when two loading matrices agree after flipping each column's sign."""
    if reference.shape != candidate.shape:
        return False
    flipped = candidate.copy()
    for component in range(flipped.shape[1]):
        if dot(reference[:, component], flipped[:, component]) < 0:
            flipped[:, component] *= -1
    return allclose(reference, flipped, atol=1e-6, rtol=0)
