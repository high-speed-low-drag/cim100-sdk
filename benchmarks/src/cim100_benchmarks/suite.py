"""Benchmark files on disk and the steps that produce and check them.

Layout per feeder (committed): ``feeders/<id>/network.xml`` (CIMXML network with topology) and
``feeders/<id>/reference.xml`` (per-phase SV results from OpenDSS, referring into network.xml).
The reference is always computed from the network *as read back from network.xml*, so it depends
only on the CIM file.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from pathlib import Path

from cim100.serialization import read_cimxml, write_cimxml
from cim100.serialization._common import CimDocument
from cim100.translators import NonNativeTranslation, opendss
from cim100.translators.compare import Comparison, Tolerances, compare
from cim100.translators.network import build_view
from cim100.translators.results import LoadFlowResults, read_results, write_results
from cim100.translators.topology import index_network

from cim100_benchmarks.feeders import FEEDERS

ROOT = Path(__file__).resolve().parents[2] / "feeders"
RESULTS = Path(__file__).resolve().parents[2] / "results"
CREATED = "2026-12-04T00:00:00Z"  # fixed so committed files are reproducible


def feeder_dir(fid: str, root: Path = ROOT) -> Path:
    return root / fid


def write_network(fid: str, root: Path = ROOT) -> Path:
    mod = FEEDERS[fid]
    path = feeder_dir(fid, root) / "network.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_cimxml(
        mod.build(),
        path,
        header={
            "about": f"urn:uuid:{_model_id(fid, 'network')}",
            "created": CREATED,
            "description": f"{mod.TITLE}. cim100-sdk load flow benchmark network.",
            "modelingAuthoritySet": "https://github.com/high-speed-low-drag/cim100-sdk/benchmarks",
        },
    )
    return path


def _model_id(fid: str, kind: str) -> str:
    import uuid

    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"cim100-sdk/benchmarks/{fid}/{kind}"))


def read_network(fid: str, root: Path = ROOT) -> CimDocument:
    doc = read_cimxml(feeder_dir(fid, root) / "network.xml")
    if doc.warnings or doc.dangling:
        raise ValueError(f"{fid}/network.xml: {doc.warnings} {doc.dangling[:3]}")
    return doc


def solve_opendss(net: CimDocument, fid: str) -> LoadFlowResults:
    return opendss.solve(build_view(net, fid))


def write_reference(fid: str, root: Path = ROOT) -> Path:
    net = read_network(fid, root)
    res = solve_opendss(net, fid)
    path = feeder_dir(fid, root) / "reference.xml"
    write_results(
        res,
        net,
        path,
        header={
            "about": f"urn:uuid:{_model_id(fid, 'reference')}",
            "created": CREATED,
            "DependentOn": f"urn:uuid:{_model_id(fid, 'network')}",
        },
    )
    return path


def read_reference(fid: str, net: CimDocument, root: Path = ROOT) -> LoadFlowResults:
    return read_results(feeder_dir(fid, root) / "reference.xml", net)


def check(
    fid: str,
    candidate: LoadFlowResults,
    net: CimDocument,
    root: Path = ROOT,
    tol: Tolerances | None = None,
) -> Comparison:
    return compare(read_reference(fid, net, root), candidate, index_network(net), tol)


def _solvers() -> dict:
    from cim100.translators import pandapower as pp_tr
    from cim100.translators import pgm

    return {"opendss": opendss.solve, "pandapower": pp_tr.solve, "pgm": pgm.solve}


SOLVERS = ("opendss", "pandapower", "pgm")


@dataclass
class Outcome:
    feeder: str
    solver: str
    status: str  # "pass", "fail", "unsupported" or "error"
    detail: str = ""
    comparison: Comparison | None = None
    notes: list[str] = field(default_factory=list)  # NonNativeTranslation messages
    candidate: LoadFlowResults | None = None
    reference: LoadFlowResults | None = None


def _solve_noting(fn, view) -> tuple[LoadFlowResults, list[str]]:
    """Run `fn(view)`, collect its NonNativeTranslation warnings and re-emit them."""
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always", NonNativeTranslation)
        try:
            res = fn(view)
        finally:
            notes = [str(w.message) for w in rec if issubclass(w.category, NonNativeTranslation)]
            others = [w for w in rec if not issubclass(w.category, NonNativeTranslation)]
    for n in notes:
        warnings.warn(n, NonNativeTranslation, stacklevel=2)
    for w in others:
        warnings.warn_explicit(w.message, w.category, w.filename, w.lineno)
    return res, notes


def run_solver(fid: str, solver: str, root: Path = ROOT, results: Path = RESULTS) -> Outcome:
    """Solve feeder `fid` with `solver` from network.xml, write its results as CIM
    (``results/<solver>/<fid>.xml``) and compare them with the reference."""
    from cim100.translators import Unsupported

    net = read_network(fid, root)
    path = results / solver / f"{fid}.xml"
    notes: list[str] = []
    try:
        res, notes = _solve_noting(_solvers()[solver], build_view(net, fid))
    except Unsupported as e:
        path.unlink(missing_ok=True)  # no stale results from an earlier run
        return Outcome(fid, solver, "unsupported", str(e))
    except Exception as e:  # solver crash or non-convergence: report, don't abort the suite
        path.unlink(missing_ok=True)
        return Outcome(fid, solver, "error", f"{type(e).__name__}: {e}")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_results(
        res, net, path,
        header={"created": CREATED, "DependentOn": f"urn:uuid:{_model_id(fid, 'network')}"},
    )  # fmt: skip
    # Compare what was written, i.e. the CIM results, not the in-memory ones.
    c = check(fid, read_results(path, net), net, root)
    return Outcome(fid, solver, "pass" if c.passed else "fail", "", c, notes)


APPROX_SOLVERS = ("pandapower", "pgm")


def run_approx(fid: str, solver: str, root: Path = ROOT, results: Path = RESULTS) -> Outcome:
    """Like `run_solver`, but through the three-phase equivalent of `cim100.translators.approx`,
    so feeders with single-/two-phase parts run too. Results go to
    ``results/<solver>-approx/<fid>.xml``; the outcome's solver is ``<solver>-approx``."""
    from cim100.translators import Unsupported, approx

    net = read_network(fid, root)
    name = f"{solver}-approx"
    path = results / name / f"{fid}.xml"
    try:
        res, notes = _solve_noting(lambda v: approx.solve(v, solver), build_view(net, fid))
    except Unsupported as e:
        path.unlink(missing_ok=True)
        return Outcome(fid, name, "unsupported", str(e))
    except Exception as e:
        path.unlink(missing_ok=True)
        return Outcome(fid, name, "error", f"{type(e).__name__}: {e}")
    path.parent.mkdir(parents=True, exist_ok=True)
    write_results(
        res, net, path,
        header={"created": CREATED, "DependentOn": f"urn:uuid:{_model_id(fid, 'network')}"},
    )  # fmt: skip
    cand = read_results(path, net)
    ref = read_reference(fid, net, root)
    c = compare(ref, cand, index_network(net))
    return Outcome(fid, name, "pass" if c.passed else "fail", "", c, notes, cand, ref)
