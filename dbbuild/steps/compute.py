"""
The three expensive steps: RDKit descriptors, OPERA predictions, and the
InterPred models.

Each one selects only rows whose output column is still null, so a rerun picks
up where the last one stopped. Descriptors and OPERA fan out over worker
processes. A finished descriptor is stored immediately, so one slow structure
does not hold the count for the others.
"""

from multiprocessing import get_context
from multiprocessing.connection import wait
from os import listdir, path, remove, system
from time import monotonic

from CompDesc import CompDesc
from numpy import average, std
from rdkit import Chem

from django.conf import settings

from django_server import toolbox
from django_server.opera_batch import predict_opera

# OPERA loads its models once per process, so a chunk wants to be large enough
# to amortise that and small enough to commit often.
DESC_CHUNK = 500
OPERA_CHUNK = 400
# Order-10 connectivity indexes enumerate every path. A dense cluster never
# returns, and the chunk cannot commit until every structure in it does.
DESC_TIMEOUT = 120
NA = ("NA", "NaN", "nan", "", None)


def _array(values):
    """Postgres numeric[] literal, with the -9999 the schema uses for NA."""
    cleaned = ["-9999" if value in NA else str(value) for value in values]
    return "{" + ",".join(cleaned) + "}"


def _predictions(p_out):
    """Read an InterPred output, which is empty when a submodel scores nothing."""
    if not path.exists(p_out):
        return {}
    with open(p_out) as handle:
        if len(handle.readlines()) < 2:
            return {}
    return toolbox.loadMatrixToDict(p_out, sep=",")


def _pending(db, column, extra=""):
    return db.rows(
        "SELECT DISTINCT c.smiles_clean, d.inchikey FROM %s d "
        "JOIN %s c ON c.inchikey = d.inchikey "
        "WHERE d.%s IS NULL AND c.smiles_clean IS NOT NULL %s"
        % (db.relation("chemical_description"), db.relation("chemicals"), column, extra)
    )


def _chunks(rows, size):
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _discard_partial(folder, inchikey):
    for relative in ("2D/%s.csv", "3D/%s.csv", "SDF3D/%s.sdf", "MOLCLEAN/%s.mol"):
        try:
            remove(path.join(folder, relative % inchikey))
        except OSError:
            pass


def _descriptor_worker(payload):
    """Runs in a worker process. Returns (inchikey, 1d2d values, 3d values)."""
    smiles, inchikey, folder, names_2d, names_3d = payload
    chem = CompDesc(smiles, folder)
    chem.smi = smiles
    chem.inchikey = inchikey
    try:
        chem.mol = Chem.MolFromSmiles(smiles)
        chem.computeAll2D()
    except Exception:
        return inchikey, None, None
    if chem.err == 1:
        return inchikey, None, None
    values_2d = [chem.all2D.get(name, "NA") for name in names_2d]

    values_3d = None
    try:
        chem.set3DChemical(psdf3D="")
        if chem.err == 0:
            chem.computeAll3D()
            if chem.err == 0:
                values_3d = [chem.all3D.get(name, "NA") for name in names_3d]
    except Exception:
        values_3d = None
    return inchikey, values_2d, values_3d


def _descriptor_entry(payload, connection):
    try:
        result = _descriptor_worker(payload)
    except Exception:
        result = (payload[1], None, None)
    try:
        connection.send(result)
    except Exception:
        pass
    connection.close()


def _take_result(process, parent_conn, item):
    """Collect one worker. Kill it when the descriptor call is still running."""
    inchikey, folder = item[1], item[2]
    if process.is_alive():
        process.kill()
        process.join()
        parent_conn.close()
        _discard_partial(folder, inchikey)
        return inchikey, None, None
    process.join()
    try:
        result = parent_conn.recv() if parent_conn.poll() else (inchikey, None, None)
    except Exception:
        result = (inchikey, None, None)
    parent_conn.close()
    return result


def _descriptor_map(payload, jobs, timeout, on_item=None):
    """
    Keep `jobs` workers busy. A finished structure is handed back immediately,
    so one call stuck in RDKit does not hold the counts for the others.
    """
    ctx = get_context("fork")
    width = max(jobs, 1)
    results = [None] * len(payload)
    running = []
    next_index = 0

    def launch():
        nonlocal next_index
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        process = ctx.Process(
            target=_descriptor_entry, args=(payload[next_index], child_conn)
        )
        process.start()
        child_conn.close()
        running.append((next_index, process, parent_conn, payload[next_index], monotonic()))
        next_index += 1

    while next_index < len(payload) or running:
        while len(running) < width and next_index < len(payload):
            launch()
        if not running:
            break
        remaining = min(timeout - (monotonic() - started) for _i, _p, _c, _item, started in running)
        wait([process.sentinel for _i, process, _c, _item, _s in running], timeout=max(0, remaining))
        now = monotonic()
        still = []
        finished = []
        for record in running:
            _index, process, _conn, _item, started = record
            if process.is_alive() and (now - started) < timeout:
                still.append(record)
            else:
                finished.append(record)
        running = still
        for item_index, process, parent_conn, item, started in finished:
            result = _take_result(process, parent_conn, item)
            results[item_index] = result
            if on_item is not None:
                on_item(result)
    return results


def descriptors(context):
    db = context.db
    names_2d = db.names("chem_descriptor_1d2d_name")
    names_3d = db.names("chem_descriptor_3d_name")
    if not names_2d:
        raise RuntimeError("chem_descriptor_1d2d_name is empty in %s" % db.schema)

    already = db.count("chemical_description", "desc_1d2d IS NOT NULL")
    total = db.count("chemical_description")
    pending = _pending(db, "desc_1d2d")
    context.step.rows_total = total
    context.progress(already)
    if not pending:
        return "every structure already has descriptors"

    done = 0
    failed = 0
    folder = context.subdir("desc")

    def _store(result):
        nonlocal done, failed
        inchikey, values_2d, values_3d = result
        if values_2d is None:
            failed += 1
            return
        db.run_many(
            "UPDATE %s AS d SET desc_1d2d = v.value::numeric[] "
            "FROM (VALUES %%s) AS v(inchikey, value) WHERE d.inchikey = v.inchikey"
            % db.relation("chemical_description"),
            [(inchikey, _array(values_2d))],
        )
        if values_3d is not None:
            db.run_many(
                "UPDATE %s AS d SET desc_3d = v.value::numeric[] "
                "FROM (VALUES %%s) AS v(inchikey, value) WHERE d.inchikey = v.inchikey"
                % db.relation("chemical_description"),
                [(inchikey, _array(values_3d))],
            )
        done += 1
        context.progress(already + done)

    for chunk in _chunks(pending, DESC_CHUNK):
        payload = [
            (smiles, inchikey, folder, names_2d, names_3d) for smiles, inchikey in chunk
        ]
        _descriptor_map(payload, context.jobs, DESC_TIMEOUT, on_item=_store)

    return "%d structures described, %d failed, %d of %d have descriptors" % (
        done, failed, already + done, total,
    )


def _opera_worker(payload):
    structures, folder = payload
    rows = predict_opera(structures, folder)
    return {key: dict(value) for key, value in rows.items()}


def opera(context):
    """
    OPERA is the long pole of a rebuild: one process spends about 50 seconds
    loading MATLAB Runtime before it predicts anything. Structures are batched
    so that cost is paid once per chunk rather than once per chemical.
    """
    db = context.db
    names = db.names("chem_descriptor_opera_name")
    if not names:
        raise RuntimeError("chem_descriptor_opera_name is empty in %s" % db.schema)

    pending = _pending(db, "desc_opera")
    context.step.rows_total = len(pending)
    context.progress(0)
    if not pending:
        return "every structure already has OPERA predictions"

    done = 0
    missing = 0
    chunks = list(_chunks(pending, OPERA_CHUNK))
    for group in _chunks(chunks, max(context.jobs, 1)):
        payload = []
        for index, chunk in enumerate(group):
            folder = context.subdir("opera-%d" % index)
            payload.append(([(smiles, inchikey) for smiles, inchikey in chunk], folder))
        results = context.map(_opera_worker, payload, workers=len(payload))

        rows = []
        for chunk, predictions in zip(group, results):
            for _smiles, inchikey in chunk:
                values = predictions.get(inchikey)
                if values is None:
                    missing += 1
                    continue
                rows.append((inchikey, _array([values.get(name, "NA") for name in names])))
        if rows:
            db.run_many(
                "UPDATE %s AS d SET desc_opera = v.value::numeric[] "
                "FROM (VALUES %%s) AS v(inchikey, value) WHERE d.inchikey = v.inchikey"
                % db.relation("chemical_description"),
                rows,
            )
            done += len(rows)
        context.progress(done)

    return "%d structures predicted, %d returned nothing" % (done, missing)


def interferences(context):
    """
    The InterPred models are R, one directory of submodels per endpoint. Each
    run scores every pending chemical, and the database column holds the mean
    and the standard deviation across the submodels of an endpoint.
    """
    db = context.db
    static = settings.STATICFILES_DIRS[0]
    model_root = path.join(static, "interferences", "models") + "/"
    script = path.join(static, "interferences", "predictfromModel.R")
    if not path.isdir(model_root):
        return "no InterPred models installed"

    names_2d = db.names("chem_descriptor_1d2d_name")
    names_opera = db.names("chem_descriptor_opera_name")
    outputs = db.names("chem_interference_prediction_name")
    if not outputs:
        return "chem_interference_prediction_name is empty"

    pending = db.rows(
        "SELECT inchikey, desc_1d2d, desc_opera FROM %s "
        "WHERE interference_prediction IS NULL AND desc_1d2d IS NOT NULL "
        "AND desc_opera IS NOT NULL" % db.relation("chemical_description")
    )
    context.step.rows_total = len(pending)
    context.progress(0)
    if not pending:
        return "every structure already has interference predictions"

    done = 0
    for chunk in _chunks(pending, DESC_CHUNK * 4):
        folder = context.subdir("interpred")
        p_1d2d = path.join(folder, "desc1d2d.csv")
        p_opera = path.join(folder, "opera.csv")
        with open(p_1d2d, "w") as handle:
            handle.write("inchikey\t%s\n" % "\t".join(names_2d))
            for inchikey, values_2d, _values_opera in chunk:
                handle.write("%s\t%s\n" % (inchikey, "\t".join(str(v) for v in values_2d)))
        with open(p_opera, "w") as handle:
            handle.write("inchikey\t%s\n" % "\t".join(names_opera))
            for inchikey, _values_2d, values_opera in chunk:
                handle.write("%s\t%s\n" % (inchikey, "\t".join(str(v) for v in values_opera)))

        scores = {}
        for endpoint in sorted(listdir(model_root)):
            model_dir = path.join(model_root, endpoint)
            if not path.isdir(model_dir):
                continue
            for index, submodel in enumerate(sorted(listdir(model_dir))):
                p_out = context.fresh(folder, "pred_%s_%d.csv" % (endpoint, index))
                system(
                    "Rscript %s %s %s %s %s"
                    % (script, p_1d2d, p_opera, path.join(model_dir, submodel), p_out)
                )
                for inchikey, row in _predictions(p_out).items():
                    if row.get("pred") in NA:
                        continue
                    scores.setdefault(inchikey, {}).setdefault(endpoint, []).append(
                        float(row["pred"])
                    )

        rows = []
        for inchikey, by_endpoint in scores.items():
            values = []
            for output in outputs:
                prefix, _, endpoint = output.partition("_")
                series = by_endpoint.get(endpoint, [])
                if not series:
                    values.append("NA")
                elif prefix == "SD":
                    values.append(std(series))
                else:
                    values.append(average(series))
            rows.append((inchikey, _array(values)))

        if rows:
            db.run_many(
                "UPDATE %s AS d SET interference_prediction = v.value::numeric[] "
                "FROM (VALUES %%s) AS v(inchikey, value) WHERE d.inchikey = v.inchikey"
                % db.relation("chemical_description"),
                rows,
            )
            done += len(rows)
        context.progress(done)

    return "%d structures scored with the InterPred models" % done
