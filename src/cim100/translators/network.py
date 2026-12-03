"""Solver-neutral view of a CIM network for load flow translators.

`build_view` reads a CIM object graph (with TopologicalNodes) and returns a `NetworkView`: buses,
sources, lines, transformers, loads and shunts in SI units, with phase names ``"A"``, ``"B"``,
``"C"``. Each solver translator maps the view to its own data model, so the CIM interpretation lives
in one place. Anything the view cannot represent raises `Unsupported` with the reason. CIM data
that would change the load flow is never silently ignored.

Conventions:

* Buses are TopologicalNodes. A closed switch must have both terminals in one TopologicalNode, as
  the TP profile does (checked). Open switches disconnect. Switches get no results.
* Every bus must be connected to the source through lines and transformers (checked).
* Neutral conductors are Kron-reduced into the phase impedances. ``N`` in a terminal's phases is
  dropped.
* Line impedance is always given as a phase matrix (``z``, ``y``; totals for the whole segment).
  For lines defined by sequence values, the sequence data is kept as well (``seq``) for solvers that
  take sequence data. Missing zero-sequence values are an error (no implicit Z0 = Z1); a missing
  ``b0ch``/``g0ch`` is taken as equal to ``bch``/``gch``.
* Delta-connected parts of a load or shunt name the phase pair they connect, e.g. ``("A", "B")``.
  Per-phase delta data (``EnergyConsumerPhase.phase``) follows CDPSM: A = AB, B = BC, C = CA.
* Transformers: two-winding PowerTransformers with PowerTransformerEnds. A three-phase end uses
  ``connectionKind`` D / Y / Yn. A single-phase end uses ``connectionKind`` I with a terminal of
  one phase (winding from phase to ground) or two phases (winding between phases). ``ratedU`` is
  then the winding's own voltage. Fixed taps come from ``RatioTapChanger.step`` (SSH), with
  ratio = 1 + (step - neutralStep) * stepVoltageIncrement / 100 on that end. Tap control must be
  disabled. No magnetising branch, and zero-sequence impedance equal to positive-sequence
  impedance (both checked).
* Loads: constant power, constant current or constant impedance (`Load.model` ``"PQ"``, ``"I"``,
  ``"Z"``), from a LoadResponseCharacteristic with exactly one of the three equal to 1. Values are
  at nominal voltage. ``p``/``q`` (SSH) win over ``pfixed``/``qfixed`` when either is set.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from cim100 import (
    ACLineSegment,
    BaseFrequency,
    ConductingEquipment,
    EnergyConsumer,
    EnergySource,
    LinearShuntCompensator,
    PerLengthPhaseImpedance,
    PerLengthSequenceImpedance,
    PowerTransformer,
    Switch,
    Terminal,
    TopologicalNode,
)
from cim100.serialization._common import CimDocument
from cim100.translators import Unsupported

PHASES = ("A", "B", "C")
_DELTA_PAIR = {"A": ("A", "B"), "B": ("B", "C"), "C": ("C", "A")}

Matrix = list[list[complex]]


@dataclass
class Bus:
    id: str
    name: str
    phases: tuple[str, ...]
    v_nom: float  # line-to-line nominal voltage, V


@dataclass
class Source:
    """Slack source behind an impedance (EnergySource)."""

    id: str
    name: str
    bus: str
    terminal: str
    phases: tuple[str, ...]
    v_nom: float  # V line-to-line
    v_mag: float  # V line-to-line
    angle_deg: float
    z1: complex  # ohm
    z0: complex  # ohm


@dataclass
class SequenceData:
    z1: complex  # ohm, whole segment
    z0: complex
    y1: complex  # S, whole segment (g + jb)
    y0: complex


@dataclass
class Line:
    id: str
    name: str
    bus1: str
    bus2: str
    terminal1: str
    terminal2: str
    phases: tuple[str, ...]
    z: Matrix  # ohm, whole segment, order of `phases`
    y: Matrix  # S, whole segment shunt admittance (half at each end in a pi model)
    length: float | None = None  # m
    seq: SequenceData | None = None  # set when the CIM data is sequence values


@dataclass
class Winding:
    terminal: str
    bus: str
    phases: tuple[str, ...]
    rated_u: float  # V: line-to-line (3-phase) or the winding's own voltage (connection "I")
    rated_s: float  # VA
    r: float  # ohm, referred to this winding
    x: float  # ohm
    connection: str  # "D", "Y", "Yn" (3-phase) or "I" (single-phase)
    clock: int  # phase angle clock number (x 30 deg lag relative to winding 1)
    tap: float = 1.0  # off-nominal ratio of this winding (voltage = tap x rated_u)


@dataclass
class Transformer:
    id: str
    name: str
    windings: list[Winding]
    vector_group: str = ""

    @property
    def single_phase(self) -> bool:
        return self.windings[0].connection == "I"

    def z_pu(self) -> complex:
        """Short-circuit impedance between windings 1 and 2 in pu on winding 1's rated S."""
        w1, w2 = self.windings
        z = complex(w1.r, w1.x) / (w1.rated_u**2 / w1.rated_s)
        z += complex(w2.r, w2.x) / (w2.rated_u**2 / w1.rated_s)
        return z


@dataclass
class LoadPart:
    phases: tuple[str, ...]  # Y: ("A",) or ("A","B","C") balanced; D: ("A","B") or ("A","B","C")
    s: complex  # VA at nominal voltage, total for this part


@dataclass
class Load:
    id: str
    name: str
    bus: str
    terminal: str
    phases: tuple[str, ...]
    connection: str  # "Y" or "D"
    parts: list[LoadPart]
    v_nom: float  # V line-to-line
    model: str = "PQ"  # "PQ" constant power, "I" constant current, "Z" constant impedance


@dataclass
class Shunt:
    """Shunt capacitor or reactor (LinearShuntCompensator) as admittance per part, at nominal V."""

    id: str
    name: str
    bus: str
    terminal: str
    phases: tuple[str, ...]
    connection: str  # "Y" or "D"
    # (phases, admittance in S). A single-phase or delta-pair part holds the admittance of that
    # one branch. A balanced three-phase part holds the per-phase (positive-sequence) admittance,
    # as CIM's bPerSection does: Q = b * V_LL^2 in total.
    parts: list[tuple[tuple[str, ...], complex]]
    v_nom: float


@dataclass
class NetworkView:
    name: str
    frequency: float
    buses: dict[str, Bus] = field(default_factory=dict)
    sources: list[Source] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    transformers: list[Transformer] = field(default_factory=list)
    loads: list[Load] = field(default_factory=list)
    shunts: list[Shunt] = field(default_factory=list)

    def terminal_ids(self) -> set[str]:
        """Terminals whose results a translator reports."""
        out = {s.terminal for s in self.sources}
        for ln in self.lines:
            out |= {ln.terminal1, ln.terminal2}
        for t in self.transformers:
            out |= {w.terminal for w in t.windings}
        out |= {ld.terminal for ld in self.loads} | {sh.terminal for sh in self.shunts}
        return out


# ------------------------------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------------------------------


def _phases(t: Terminal) -> tuple[str, ...]:
    if t.phases is None:
        return PHASES
    ph = tuple(c for c in t.phases.value if c in PHASES)
    if not ph or any(c not in "ABCN" for c in t.phases.value):
        raise Unsupported(f"terminal {t.mrid!r}: phases {t.phases.value!r} not supported")
    return ph


def _terminals(eq: Any, n: int) -> list[Terminal]:
    ts = sorted(eq.terminals, key=lambda t: (t.sequence_number or 0, t.mrid))
    if len(ts) != n:
        raise Unsupported(
            f"{type(eq).__name__} {eq.mrid!r}: expected {n} terminal(s), found {len(ts)}"
        )
    for t in ts:
        if t.topological_node is None:
            raise Unsupported(f"terminal {t.mrid!r} has no TopologicalNode")
        if t.connected is False:
            raise Unsupported(f"terminal {t.mrid!r} is disconnected (connected=false)")
    return ts


def _nominal(eq: Any, tn: TopologicalNode | None = None) -> float:
    for bv in (getattr(eq, "base_voltage", None), tn.base_voltage if tn is not None else None):
        if bv is not None and bv.nominal_voltage:
            return float(bv.nominal_voltage)
    raise Unsupported(f"{type(eq).__name__} {eq.mrid!r}: no nominal voltage")


def _f(v: float | None) -> float:
    return float(v) if v is not None else 0.0


def _req(v: float | None, what: str) -> float:
    if v is None:
        raise Unsupported(f"{what} is missing")
    return float(v)


def seq_to_phase(z1: complex, z0: complex, n: int = 3) -> Matrix:
    """Phase matrix of a transposed n-phase element from sequence values (n = 3, 2 or 1)."""
    zs, zm = (2 * z1 + z0) / 3, (z0 - z1) / 3
    return [[zs if i == j else zm for j in range(n)] for i in range(n)]


def _phase_matrix(
    line: ACLineSegment, pli: PerLengthPhaseImpedance, phases: tuple[str, ...]
) -> tuple[Matrix, Matrix]:
    label = f"ACLineSegment {line.mrid!r}"
    length = _req(line.length, f"{label}: length")
    n = len(phases)
    size = pli.conductor_count
    data: dict[tuple[int, int], tuple[complex, complex]] = {}
    for d in pli.phase_impedance_data:
        if d.row is None or d.column is None:
            raise Unsupported(f"{label}: PhaseImpedanceData without row/column")
        v = (complex(_f(d.r), _f(d.x)), complex(_f(d.g), _f(d.b)))
        for key in ((d.row, d.column), (d.column, d.row)):
            if key in data and data[key] != v:
                raise Unsupported(f"{label}: conflicting PhaseImpedanceData at {key}")
            data[key] = v
    size = size or max((max(k) for k in data), default=0)
    if size != n:
        raise Unsupported(
            f"{label}: {size}-conductor impedance for {n} phases "
            "(explicit neutrals are not supported; Kron-reduce them)"
        )
    for i in range(1, n + 1):
        if (i, i) not in data:
            raise Unsupported(f"{label}: PhaseImpedanceData diagonal entry ({i}, {i}) missing")
    seg_phases = list(line.ac_line_segment_phases)
    if seg_phases:
        seqno: dict[str, int] = {}
        for p in seg_phases:
            if p.phase is None or p.phase.value not in PHASES:
                raise Unsupported(f"{label}: ACLineSegmentPhase phase {p.phase} not supported")
            if not isinstance(p.sequence_number, int) or not 1 <= p.sequence_number <= n:
                raise Unsupported(
                    f"{label}: ACLineSegmentPhase {p.phase.value} sequenceNumber "
                    f"{p.sequence_number!r} not in 1..{n}"
                )
            seqno[p.phase.value] = p.sequence_number
        if set(seqno) != set(phases) or len(set(seqno.values())) != n:
            raise Unsupported(
                f"{label}: ACLineSegmentPhases {sorted(seqno)} do not match terminal phases {phases}"
            )
        idx = [seqno[p] for p in phases]
    else:
        idx = list(range(1, n + 1))
    z = [[data.get((i, j), (0j, 0j))[0] * length for j in idx] for i in idx]
    y = [[data.get((i, j), (0j, 0j))[1] * length for j in idx] for i in idx]
    return z, y


def _line_matrices(
    line: ACLineSegment, phases: tuple[str, ...]
) -> tuple[Matrix, Matrix, SequenceData | None]:
    label = f"ACLineSegment {line.mrid!r}"
    pli = line.per_length_impedance
    if isinstance(pli, PerLengthPhaseImpedance):
        z, y = _phase_matrix(line, pli, phases)
        return z, y, None
    if isinstance(pli, PerLengthSequenceImpedance):
        src: Any = pli
        k = _req(line.length, f"{label}: length")
    elif pli is None:
        src, k = line, 1.0
    else:
        raise Unsupported(f"{label}: {type(pli).__name__} not supported")
    z1 = complex(_req(src.r, f"{label}: r"), _req(src.x, f"{label}: x")) * k
    z0 = complex(_req(src.r0, f"{label}: r0"), _req(src.x0, f"{label}: x0")) * k
    y1 = complex(_f(src.gch), _f(src.bch)) * k
    y0 = (
        complex(
            _f(src.g0ch if src.g0ch is not None else src.gch),
            _f(src.b0ch if src.b0ch is not None else src.bch),
        )
        * k
    )
    if len(phases) != 3:
        raise Unsupported(
            f"{label}: sequence impedance on a {len(phases)}-phase line (use PerLengthPhaseImpedance)"
        )
    return seq_to_phase(z1, z0), seq_to_phase(y1, y0), SequenceData(z1, z0, y1, y0)


def _load_model(ec: EnergyConsumer) -> str:
    lrc = ec.load_response
    if lrc is None:
        return "PQ"
    label = f"EnergyConsumer {ec.mrid!r}"
    if lrc.exponent_model is True:
        raise Unsupported(f"{label}: exponential load model not supported")
    for model, p, q in (
        ("PQ", lrc.p_constant_power, lrc.q_constant_power),
        ("I", lrc.p_constant_current, lrc.q_constant_current),
        ("Z", lrc.p_constant_impedance, lrc.q_constant_impedance),
    ):
        if (p or 0) == 1 and (q or 0) == 1:
            others = [
                v
                for m, a, b in (
                    ("PQ", lrc.p_constant_power, lrc.q_constant_power),
                    ("I", lrc.p_constant_current, lrc.q_constant_current),
                    ("Z", lrc.p_constant_impedance, lrc.q_constant_impedance),
                )
                if m != model
                for v in (a, b)
            ]
            if any(v for v in others):
                break
            return model
    raise Unsupported(f"{label}: only pure constant P, I or Z loads are supported (no ZIP mix)")


def _pq(obj: Any) -> complex:
    if obj.p is not None or obj.q is not None:
        return complex(_f(obj.p), _f(obj.q))
    if obj.pfixed is None and obj.qfixed is None:
        raise Unsupported(f"{type(obj).__name__} {obj.mrid!r}: no p/q or pfixed/qfixed")
    return complex(_f(obj.pfixed), _f(obj.qfixed))


def _sections(obj: Any, label: str) -> float:
    """In-service sections (SSH ``sections``, else EQ ``normalSections``); neither is an error."""
    if obj.sections is not None:
        return float(obj.sections)
    if obj.normal_sections is not None:
        return float(obj.normal_sections)
    raise Unsupported(f"{label}: no sections or normalSections")


def _load_parts(ec: EnergyConsumer, phases: tuple[str, ...], conn: str) -> list[LoadPart]:
    label = f"EnergyConsumer {ec.mrid!r}"
    ecp = list(ec.energy_consumer_phase)
    if ecp:
        parts, seen = [], set()
        for p in sorted(ecp, key=lambda p: p.phase.value if p.phase else ""):
            if p.phase is None or p.phase.value not in PHASES:
                raise Unsupported(f"EnergyConsumerPhase {p.mrid!r}: phase {p.phase} not supported")
            if p.phase.value in seen:
                raise Unsupported(f"{label}: two EnergyConsumerPhases for {p.phase.value}")
            seen.add(p.phase.value)
            ph = _DELTA_PAIR[p.phase.value] if conn == "D" else (p.phase.value,)
            if any(c not in phases for c in ph):
                raise Unsupported(f"EnergyConsumerPhase {p.mrid!r}: phase not on the terminal")
            parts.append(LoadPart(ph, _pq(p)))
        return parts
    if conn == "D" and len(phases) == 1:
        raise Unsupported(f"{label}: delta on one phase")
    if len(phases) == 2:
        raise Unsupported(f"{label}: two-phase load without EnergyConsumerPhase")
    return [LoadPart(phases, _pq(ec))]


def _shunt_connection(kind: Any, grounded: bool | None, what: str, n_phases: int) -> str:
    v = kind.value if kind is not None else "Y"
    if v in ("Y", "Yn", "G"):
        if grounded is False and n_phases > 1:
            raise Unsupported(f"{what}: ungrounded wye connection not supported")
        return "Y"
    if v == "D":
        return "D"
    raise Unsupported(f"{what}: connection {v!r} not supported")


def _tap_ratio(end: Any, label: str) -> float:
    if end.phase_tap_changer is not None:
        raise Unsupported(f"{label}: PhaseTapChanger not supported")
    tc = end.ratio_tap_changer
    if tc is None:
        return 1.0
    if tc.control_enabled:
        raise Unsupported(f"{label}: tap control enabled (benchmark taps must be fixed)")
    step = tc.step if tc.step is not None else tc.normal_step
    if step is None or tc.neutral_step is None:
        raise Unsupported(f"{label}: RatioTapChanger without step/neutralStep")
    if step == tc.neutral_step:
        return 1.0
    inc = _req(tc.step_voltage_increment, f"{label}: stepVoltageIncrement")
    return 1.0 + (float(step) - float(tc.neutral_step)) * inc / 100.0


def _transformer(eq: PowerTransformer, bus_of: Any) -> Transformer:
    label = f"PowerTransformer {eq.mrid!r}"
    if list(eq.transformer_tanks):
        raise Unsupported(f"{label}: TransformerTank modelling not supported")
    ends = sorted(eq.power_transformer_end, key=lambda e: e.end_number or 0)
    if len(ends) != 2:
        raise Unsupported(f"{label}: {len(ends)} windings (only 2-winding supported)")
    ws = []
    for e in ends:
        elabel = f"{label} end {e.end_number}"
        t = e.terminal
        if t is None or t.topological_node is None:
            raise Unsupported(f"{elabel}: no connected terminal")
        if t.connected is False:
            raise Unsupported(f"{elabel}: terminal disconnected")
        ph = _phases(t)
        if e.rated_u is None or e.rated_s is None:
            raise Unsupported(f"{elabel}: no ratedU/ratedS")
        if any(v for v in (e.g, e.b, e.g0, e.b0)):
            raise Unsupported(f"{elabel}: magnetising branch (g/b) not supported")
        if e.core_admittance is not None:
            raise Unsupported(f"{elabel}: TransformerCoreAdmittance not supported")
        for v0, v1 in ((e.r0, e.r), (e.x0, e.x)):
            if v0 is not None and not math.isclose(v0, _f(v1), rel_tol=1e-9, abs_tol=1e-12):
                raise Unsupported(f"{elabel}: zero-sequence impedance differs from positive")
        conn = e.connection_kind.value if e.connection_kind is not None else "Y"
        if conn in ("D", "Y", "Yn"):
            if ph != PHASES:
                raise Unsupported(f"{elabel}: connection {conn} needs a three-phase terminal")
            if conn == "Yn" and e.grounded is False:
                raise Unsupported(f"{elabel}: Yn with grounded=false")
            if (e.rground or 0) != 0 or (e.xground or 0) != 0:
                raise Unsupported(f"{elabel}: neutral grounding impedance not supported")
        elif conn == "I":
            if len(ph) not in (1, 2):
                raise Unsupported(f"{elabel}: single-phase winding on {len(ph)} phases")
        else:
            raise Unsupported(f"{elabel}: winding connection {conn!r} not supported")
        ws.append(
            Winding(
                t.mrid, bus_of(t, ph), ph, float(e.rated_u), float(e.rated_s),
                _f(e.r), _f(e.x), conn, int(e.phase_angle_clock or 0), _tap_ratio(e, elabel),
            )
        )  # fmt: skip
    if ws[0].clock != 0:
        raise Unsupported(f"{label}: winding 1 must have phaseAngleClock 0")
    if (ws[0].connection == "I") != (ws[1].connection == "I"):
        raise Unsupported(f"{label}: mixed single-phase and three-phase windings")
    if ws[0].connection == "I" and ws[1].clock != 0:
        raise Unsupported(f"{label}: single-phase transformer with phaseAngleClock != 0")
    return Transformer(eq.mrid, eq.name or eq.mrid, ws, eq.vector_group or "")


def _frequency(objs: list[Any], frequency: float | None) -> float:
    if frequency is not None:
        return frequency
    freqs = {float(o.frequency) for o in objs if isinstance(o, BaseFrequency) and o.frequency}
    if len(freqs) > 1:
        raise Unsupported(f"several BaseFrequency values: {sorted(freqs)}")
    return freqs.pop() if freqs else 50.0


def _check_connected(view: NetworkView) -> None:
    adj: dict[str, set[str]] = {b: set() for b in view.buses}
    for ln in view.lines:
        adj[ln.bus1].add(ln.bus2)
        adj[ln.bus2].add(ln.bus1)
    for tx in view.transformers:
        a, b = (w.bus for w in tx.windings)
        adj[a].add(b)
        adj[b].add(a)
    seen = {view.sources[0].bus}
    stack = [view.sources[0].bus]
    while stack:
        for nb in adj[stack.pop()]:
            if nb not in seen:
                seen.add(nb)
                stack.append(nb)
    islands = sorted(view.buses[b].name for b in set(view.buses) - seen)
    if islands:
        raise Unsupported(f"buses not connected to the source: {islands[:10]}")


# ------------------------------------------------------------------------------------------
# build
# ------------------------------------------------------------------------------------------


def build_view(
    network: Iterable[Any] | CimDocument, name: str = "network", frequency: float | None = None
) -> NetworkView:
    """Read `network` into a `NetworkView`. Raises `Unsupported` for anything it cannot represent.

    The frequency comes from the network's BaseFrequency (default 50 Hz) unless given. Equipment
    with ``inService`` (or, if unset, ``normallyInService``) false is ignored. Classes with no
    load flow meaning (containers, base voltages, ...) are skipped. Conducting equipment of any
    other class raises `Unsupported`.
    """
    objs = list(network.objects if isinstance(network, CimDocument) else network)
    view = NetworkView(name=name, frequency=_frequency(objs, frequency))
    bus_phases: dict[str, set[str]] = {}

    def bus_of(t: Terminal, phases: tuple[str, ...]) -> str:
        tn = t.topological_node
        assert tn is not None
        bus_phases.setdefault(tn.mrid, set()).update(phases)
        return tn.mrid

    for eq in objs:
        if not isinstance(eq, ConductingEquipment):
            continue
        if eq.in_service is False or (eq.in_service is None and eq.normally_in_service is False):
            continue
        label = f"{type(eq).__name__} {eq.mrid!r}"
        if isinstance(eq, Switch):
            is_open = eq.open if eq.open is not None else eq.normal_open
            if not is_open:
                ts = list(eq.terminals)
                nodes = {t.topological_node.mrid if t.topological_node else None for t in ts}
                if len(nodes) != 1 or None in nodes:
                    raise Unsupported(f"{label}: closed switch whose terminals are not one node")
            continue
        if isinstance(eq, EnergySource):
            (t,) = _terminals(eq, 1)
            ph = _phases(t)
            v_nom = float(eq.nominal_voltage or _nominal(eq, t.topological_node))
            view.sources.append(
                Source(
                    eq.mrid, eq.name or eq.mrid, bus_of(t, ph), t.mrid, ph,
                    v_nom=v_nom,
                    v_mag=float(eq.voltage_magnitude or v_nom),
                    angle_deg=math.degrees(_f(eq.voltage_angle)),
                    z1=complex(_req(eq.r, f"{label}: r"), _req(eq.x, f"{label}: x")),
                    z0=complex(_req(eq.r0, f"{label}: r0"), _req(eq.x0, f"{label}: x0")),
                )
            )  # fmt: skip
        elif isinstance(eq, ACLineSegment):
            t1, t2 = _terminals(eq, 2)
            ph = _phases(t1)
            if _phases(t2) != ph:
                raise Unsupported(f"{label}: terminal phases differ")
            z, y, seq = _line_matrices(eq, ph)
            view.lines.append(
                Line(
                    eq.mrid, eq.name or eq.mrid, bus_of(t1, ph), bus_of(t2, ph), t1.mrid,
                    t2.mrid, ph, z, y, eq.length, seq,
                )
            )  # fmt: skip
        elif isinstance(eq, PowerTransformer):
            for t in eq.terminals:
                if t.connected is False:
                    raise Unsupported(f"terminal {t.mrid!r} is disconnected (connected=false)")
            view.transformers.append(_transformer(eq, bus_of))
        elif isinstance(eq, EnergyConsumer):
            (t,) = _terminals(eq, 1)
            ph = _phases(t)
            conn = _shunt_connection(eq.phase_connection, eq.grounded, label, len(ph))
            view.loads.append(
                Load(
                    eq.mrid, eq.name or eq.mrid, bus_of(t, ph), t.mrid, ph, conn,
                    _load_parts(eq, ph, conn), _nominal(eq, t.topological_node), _load_model(eq),
                )
            )  # fmt: skip
        elif isinstance(eq, LinearShuntCompensator):
            (t,) = _terminals(eq, 1)
            ph = _phases(t)
            conn = _shunt_connection(eq.phase_connection, eq.grounded, label, len(ph))
            if eq.control_enabled:
                raise Unsupported(f"{label}: shunt control enabled")
            v_nom = float(eq.nom_u or _nominal(eq, t.topological_node))
            phs = list(eq.shunt_compensator_phase)
            parts: list[tuple[tuple[str, ...], complex]] = []
            if phs:
                seen: set[str] = set()
                for p in phs:
                    if p.phase is None or p.phase.value not in PHASES:
                        raise Unsupported(f"{label}: shunt phase {p.phase} not supported")
                    if p.phase.value in seen:
                        raise Unsupported(f"{label}: two shunt phases for {p.phase.value}")
                    seen.add(p.phase.value)
                    n = _sections(p, label)
                    y = complex(_f(p.g_per_section), _f(p.b_per_section)) * n
                    pp = _DELTA_PAIR[p.phase.value] if conn == "D" else (p.phase.value,)
                    if any(c not in ph for c in pp):
                        raise Unsupported(f"{label}: shunt phase not on the terminal")
                    parts.append((pp, y))
            else:
                if len(ph) == 2:
                    raise Unsupported(f"{label}: two-phase shunt without phase data")
                n = _sections(eq, label)
                parts.append((ph, complex(_f(eq.g_per_section), _f(eq.b_per_section)) * n))
            view.shunts.append(
                Shunt(eq.mrid, eq.name or eq.mrid, bus_of(t, ph), t.mrid, ph, conn, parts, v_nom)
            )
        else:
            raise Unsupported(f"{label}: equipment class not supported")

    for o in objs:
        if isinstance(o, TopologicalNode) and o.mrid in bus_phases:
            ph = tuple(p for p in PHASES if p in bus_phases[o.mrid])
            v = o.base_voltage.nominal_voltage if o.base_voltage is not None else None
            if not v:
                raise Unsupported(f"TopologicalNode {o.mrid!r}: no BaseVoltage")
            view.buses[o.mrid] = Bus(o.mrid, o.name or o.mrid, ph, float(v))
    missing = set(bus_phases) - set(view.buses)
    if missing:
        raise Unsupported(f"TopologicalNodes not in the network: {sorted(missing)[:5]}")
    if len(view.sources) != 1:
        raise Unsupported(f"exactly one EnergySource expected, found {len(view.sources)}")
    _check_connected(view)
    return view
