"""Predict OPERA properties for many structures in one process.

OPERA 2.9.6 spends about 50 seconds starting MATLAB Runtime and loading
models. Extra structures in the same process add about half a second each.
"""

from os import path, remove

from CompDesc.functionToolbox import runOPERAFromStruct
from interferences.toolbox import loadMatrixToDict


def predict_opera(structures, prout):
    """Return OPERA rows keyed by InChIKey.

    structures is a sequence of (smiles, inchikey). prout is the output
    directory. Structures that OPERA omits are absent from the result.
    """
    structures = list(structures)
    if not structures:
        return {}

    folder = prout if prout.endswith(path.sep) else prout + path.sep
    psmi = folder + "opera_batch.smi"
    pfilout = folder + "opera_batch.csv"
    if path.exists(pfilout):
        remove(pfilout)

    with open(psmi, "w") as handle:
        for smiles, inchikey in structures:
            handle.write("%s\t%s\n" % (smiles, inchikey))

    runOPERAFromStruct(psmi, pfilout)
    if not path.exists(pfilout) or path.getsize(pfilout) == 0:
        return {}
    with open(pfilout) as handle:
        if len(handle.readlines()) < 2:
            return {}
    return loadMatrixToDict(pfilout, ",")
