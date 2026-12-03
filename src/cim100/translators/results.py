"""Per-phase load flow results and their CIM form (state variables, SV).

In memory a result set is a `LoadFlowResults`: complex per-phase node voltages and per-phase terminal
powers, keyed by mRID. In CIM it is a CGMES-style SV document:

* `SvVoltage` per TopologicalNode **and phase**: ``v`` is the phase-to-ground voltage magnitude in V
  (SI), ``angle`` is in degrees and ``phase`` is a `SinglePhaseKind`. CGMES has neither the
  ``phase`` attribute nor more than one SvVoltage per node; both are CIM100 (as used by CDPSM).
* `SvPowerFlow` per Terminal **and phase**: ``p`` and ``q`` in W and var, flowing from the node
  **into** the equipment (CGMES load sign convention).
* **Per-conductor definition.** The SvPowerFlow of phase k is ``V_k * conj(I_k)``: the
  phase-to-ground voltage of conductor k times the conjugate of the current in conductor k. This holds
  for every connection, delta loads and delta windings included (it is what OpenDSS reports per
  conductor). It is *not* the power of a delta branch (S_ab), which is what some solvers report for
  delta elements. Translators must convert to the per-conductor form.
* **CGMES summary.** Every node with phases A, B and C also gets a phase-less `SvVoltage` with the
  CGMES meaning: ``v`` = positive-sequence line-to-line voltage magnitude (sqrt(3) |V1|), ``angle`` =
  angle of V1. Every terminal with phases A, B and C gets a phase-less `SvPowerFlow` with the
  three-phase total p and q. A CGMES-only consumer can read these and ignore the rest; the
  per-phase readers here skip them.
* Neutral (``N``) conductors are not stored: the benchmark networks have no explicit neutral
  (it is Kron-reduced into the phase matrices, or folded into Z0 of sequence data).
* Terminal currents are not stored. They follow exactly from the stored values:
  I = conj(S / V), with V taken from the SvVoltage of the terminal's node and the same phase (see
  `terminal_currents`). This avoids using any class outside CGMES for currents.

The SV document holds only state variables. Its links to TopologicalNodes and Terminals refer by
mRID into the network document (`write_results` / `read_results`).
"""

from __future__ import annotations

import cmath
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from cim100 import SinglePhaseKind, SvPowerFlow, SvVoltage, Terminal, TopologicalNode
from cim100.serialization import read_cimxml, write_cimxml
from cim100.serialization._common import CimDocument

Key = tuple[str, str]  # (mRID, phase name such as "A")


@dataclass
class LoadFlowResults:
    """Per-phase results of one load flow run.

    ``voltages[(node_mrid, phase)]`` is the complex phase-to-ground voltage (V) of a
    TopologicalNode. ``powers[(terminal_mrid, phase)]`` is the complex power (VA) flowing into the
    equipment at that terminal.
    """

    voltages: dict[Key, complex] = field(default_factory=dict)
    powers: dict[Key, complex] = field(default_factory=dict)
    solver: str = ""
    info: dict[str, str] = field(default_factory=dict)


def terminal_currents(
    results: LoadFlowResults, terminal_nodes: Mapping[str, str]
) -> dict[Key, complex]:
    """Per-phase current (A) flowing into the equipment at each terminal: I = conj(S / V).

    `terminal_nodes` maps a Terminal mRID to its TopologicalNode mRID. Terminals whose node or phase
    voltage is missing, or whose voltage is zero, are left out.
    """
    out: dict[Key, complex] = {}
    for (term, phase), s in results.powers.items():
        if phase == "N":
            continue
        node = terminal_nodes.get(term)
        v = results.voltages.get((node, phase)) if node is not None else None
        if v is None or v == 0:
            continue
        out[(term, phase)] = (s / v).conjugate()
    return out


def _phase(name: str) -> SinglePhaseKind:
    try:
        return SinglePhaseKind(name)
    except ValueError:
        raise ValueError(f"unknown phase {name!r} (expected a SinglePhaseKind value)") from None


def to_sv_objects(
    results: LoadFlowResults,
    nodes: Mapping[str, TopologicalNode],
    terminals: Mapping[str, Terminal],
    *,
    cgmes_summary: bool = True,
) -> list[SvVoltage | SvPowerFlow]:
    """SvVoltage and SvPowerFlow objects for `results`, linked to the given network objects.

    Order is deterministic (by mRID, then phase; phase-less summaries last). Raises `KeyError` for
    an mRID that is not in `nodes` / `terminals`. `cgmes_summary` adds the phase-less
    positive-sequence voltages and three-phase total powers (see the module docstring).
    """
    out: list[SvVoltage | SvPowerFlow] = []
    for node, phase in sorted(results.voltages):
        v = results.voltages[(node, phase)]
        out.append(
            SvVoltage(
                v=abs(v),
                angle=math.degrees(cmath.phase(v)),
                phase=_phase(phase),
                topological_node=nodes[node],
            )
        )
    for term, phase in sorted(results.powers):
        s = results.powers[(term, phase)]
        out.append(SvPowerFlow(p=s.real, q=s.imag, phase=_phase(phase), terminal=terminals[term]))
    if cgmes_summary:
        a = cmath.rect(1.0, 2 * math.pi / 3)
        for node in sorted({n for n, _ in results.voltages}):
            va, vb, vc = (results.voltages.get((node, ph)) for ph in "ABC")
            if va is None or vb is None or vc is None:
                continue
            v1 = (va + a * vb + a * a * vc) / 3
            out.append(SvVoltage(v=math.sqrt(3) * abs(v1), angle=math.degrees(cmath.phase(v1)),
                                 topological_node=nodes[node]))  # fmt: skip
        for term in sorted({t for t, _ in results.powers}):
            parts = [results.powers.get((term, ph)) for ph in "ABC"]
            if any(x is None for x in parts):
                continue
            s = sum(parts)
            out.append(SvPowerFlow(p=s.real, q=s.imag, terminal=terminals[term]))
    return out


def from_sv_objects(objects: Iterable[Any], solver: str = "") -> LoadFlowResults:
    """`LoadFlowResults` from SvVoltage / SvPowerFlow objects (other objects are ignored).

    State variables without a phase, link or any of their values (v and angle; p and q) are
    incomplete and skipped, so they count as missing when compared. A phase-less (balanced)
    SvVoltage is not a per-phase result and is skipped too. Two values for the same (mRID, phase)
    raise `ValueError`.
    """
    res = LoadFlowResults(solver=solver)
    for obj in objects:
        if isinstance(obj, SvVoltage):
            tn = obj.topological_node
            if tn is None or obj.phase is None or obj.v is None or obj.angle is None:
                continue
            key = (tn.mrid, obj.phase.value)
            if key in res.voltages:
                raise ValueError(f"two SvVoltage values for {key}")
            res.voltages[key] = cmath.rect(obj.v, math.radians(obj.angle))
        elif isinstance(obj, SvPowerFlow):
            t = obj.terminal
            if t is None or obj.phase is None or obj.p is None or obj.q is None:
                continue
            key = (t.mrid, obj.phase.value)
            if key in res.powers:
                raise ValueError(f"two SvPowerFlow values for {key}")
            res.powers[key] = complex(obj.p, obj.q)
    return res


def _detach(svs: Iterable[Any]) -> None:
    for sv in svs:
        if isinstance(sv, SvVoltage):
            sv.topological_node = None
        elif isinstance(sv, SvPowerFlow):
            sv.terminal = None


def _index(network: Iterable[Any] | CimDocument) -> tuple[dict[str, Any], dict[str, Any]]:
    objs = network.objects if isinstance(network, CimDocument) else network
    nodes: dict[str, Any] = {}
    terms: dict[str, Any] = {}
    for o in objs:
        if isinstance(o, TopologicalNode):
            nodes[o.mrid] = o
        elif isinstance(o, Terminal):
            terms[o.mrid] = o
    return nodes, terms


def write_results(
    results: LoadFlowResults,
    network: Iterable[Any] | CimDocument,
    path: Any,
    *,
    header: dict[str, Any] | None = None,
) -> None:
    """Write `results` as an SV CIMXML document that refers into `network` by mRID.

    The network objects are left unchanged (the temporary state variables are detached again; do
    not use the same network objects from another thread meanwhile).
    `header` adds or overrides ``md:FullModel`` items; the default records the solver.
    """
    nodes, terms = _index(network)
    svs = to_sv_objects(results, nodes, terms)
    # No CGMES profile URI: per-phase SV is not CGMES-conformant (see the module docstring).
    # Solver details go in the standard Model.description as "; key=value" items.
    desc = "Per-phase load flow results; solver=" + (results.solver or "unknown")
    for k, v in sorted(results.info.items()):
        desc += f"; {k}={v}"
    items: dict[str, Any] = {"description": desc}
    items.update(header or {})
    try:
        write_cimxml(svs, path, include_reachable=False, external_references=True, header=items)
    finally:
        _detach(svs)


def read_results(path: Any, network: Iterable[Any] | CimDocument) -> LoadFlowResults:
    """Read an SV CIMXML document written by `write_results` (or any per-phase SV document).

    References are resolved against `network`; dangling ones raise `ValueError`. The network
    objects are left unchanged.
    """
    doc = read_cimxml(path, context=network)
    try:
        if doc.dangling:
            _, prop, ref = doc.dangling[0]
            raise ValueError(
                f"{len(doc.dangling)} reference(s) not found in the network, e.g. {prop} -> {ref}"
            )
        desc = str((doc.header or {}).get("description", ""))
        info = dict(item.split("=", 1) for item in desc.split("; ")[1:] if "=" in item)
        res = from_sv_objects(doc.objects, solver=info.pop("solver", ""))
        res.info = info
        return res
    finally:
        _detach(doc.objects)
