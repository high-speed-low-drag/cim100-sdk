"""Solver-neutral view of a CIM network for load flow translators.

`build_view` reads a CIM object graph (with TopologicalNodes) and returns a `NetworkView`: buses,
sources, lines, transformers, loads and shunts in SI units, with phase names ``"A"``, ``"B"``,
``"C"``. Each solver translator maps the view to its own data model, so the CIM interpretation lives
in one place. Anything the view cannot represent raises `Unsupported` with the reason.

Conventions:

* Buses are TopologicalNodes. Closed switches are expected to be merged into one TopologicalNode
  already (as the TP profile does). Switches are therefore not part of the view, and their
  terminals get no results.
* Neutral conductors are Kron-reduced into the phase impedances. ``N`` in a terminal's phases is
  dropped.
* Line impedance is always given as a phase matrix (``z``, ``y``; totals for the whole segment). For
  lines defined by sequence values, the sequence data is kept as well (``seq``) for solvers that take
  sequence data.
* Delta-connected parts of a load or shunt name the phase pair they connect, e.g. ``("A", "B")``.
  Per-phase delta data (``EnergyConsumerPhase.phase``) follows CDPSM: A = AB, B = BC, C = CA.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from cim100 import (
    ACLineSegment,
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
    rated_u: float  # V line-to-line
    rated_s: float  # VA
    r: float  # ohm, referred to this winding
    x: float  # ohm
    connection: str  # "D", "Y" or "Yn"
    clock: int  # phase angle clock number (x 30 deg lag relative to winding 1)
    z_ground: complex = 0j  # neutral grounding impedance for Yn, ohm


@dataclass
class Transformer:
    id: str
    name: str
    windings: list[Winding]
    vector_group: str = ""

    def z_pu(self) -> complex:
        """Short-circuit impedance between windings 1 and 2 in pu on winding 1's rated S."""
        w1, w2 = self.windings
        z = complex(w1.r, w1.x) / (w1.rated_u**2 / w1.rated_s)
        z += complex(w2.r, w2.x) / (w2.rated_u**2 / w1.rated_s)
        return z


@dataclass
class LoadPart:
    phases: tuple[str, ...]  # Y: ("A",) or ("A","B","C") balanced; D: ("A","B") or ("A","B","C")
    s: complex  # VA, total for this part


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
    model: str = "PQ"  # constant power


@dataclass
class Shunt:
    """Shunt capacitor or reactor (LinearShuntCompensator) as admittance per part, at nominal V."""

    id: str
    name: str
    bus: str
    terminal: str
    phases: tuple[str, ...]
    connection: str  # "Y" or "D"
    parts: list[tuple[tuple[str, ...], complex]]  # (phases, admittance in S, total for the part)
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
    return ts


def _nominal(eq: Any, tn: TopologicalNode | None = None) -> float:
    for bv in (getattr(eq, "base_voltage", None), tn.base_voltage if tn is not None else None):
        if bv is not None and bv.nominal_voltage:
            return float(bv.nominal_voltage)
    raise Unsupported(f"{type(eq).__name__} {eq.mrid!r}: no nominal voltage")


def _f(v: float | None) -> float:
    return float(v) if v is not None else 0.0


def seq_to_phase(z1: complex, z0: complex, n: int = 3) -> Matrix:
    """Phase matrix of a transposed n-phase element from sequence values (n = 3, 2 or 1)."""
    zs, zm = (2 * z1 + z0) / 3, (z0 - z1) / 3
    return [[zs if i == j else zm for j in range(n)] for i in range(n)]


def _line_matrices(
    line: ACLineSegment, phases: tuple[str, ...]
) -> tuple[Matrix, Matrix, SequenceData | None]:
    n = len(phases)
    pli = line.per_length_impedance
    length = line.length
    if isinstance(pli, PerLengthPhaseImpedance):
        if length is None:
            raise Unsupported(f"ACLineSegment {line.mrid!r}: per-length impedance without length")
        seg_phases = sorted(line.ac_line_segment_phases, key=lambda p: p.sequence_number or 0)
        if seg_phases:
            order = [p.phase.value for p in seg_phases if p.phase is not None]
            seqno = {p.phase.value: p.sequence_number for p in seg_phases if p.phase is not None}
            if tuple(c for c in order if c in PHASES) != phases:
                raise Unsupported(
                    f"ACLineSegment {line.mrid!r}: ACLineSegmentPhase phases {order} do not "
                    f"match the terminal phases {phases}"
                )
            idx = [seqno[p] for p in phases]
        else:
            idx = list(range(1, n + 1))
        data = {}
        for d in pli.phase_impedance_data:
            v = (complex(_f(d.r), _f(d.x)), complex(_f(d.g), _f(d.b)))
            data[(d.row, d.column)] = v
            data.setdefault((d.column, d.row), v)
        size = pli.conductor_count or max((max(k) for k in data), default=0)
        if size != n:
            raise Unsupported(
                f"ACLineSegment {line.mrid!r}: {size}-conductor impedance for {n} phases "
                "(explicit neutrals are not supported; Kron-reduce them)"
            )
        z = [[data.get((i, j), (0j, 0j))[0] * length for j in idx] for i in idx]
        y = [[data.get((i, j), (0j, 0j))[1] * length for j in idx] for i in idx]
        return z, y, None
    if isinstance(pli, PerLengthSequenceImpedance):
        if length is None:
            raise Unsupported(f"ACLineSegment {line.mrid!r}: per-length impedance without length")
        src, k = pli, length
    else:
        src, k = line, 1.0
    if src.r is None or src.x is None:
        raise Unsupported(f"ACLineSegment {line.mrid!r}: no impedance")
    z1 = complex(src.r, src.x) * k
    z0 = (
        complex(src.r0 if src.r0 is not None else src.r, src.x0 if src.x0 is not None else src.x)
        * k
    )
    y1 = complex(_f(src.gch), _f(src.bch)) * k
    y0 = (
        complex(
            _f(src.g0ch if src.g0ch is not None else src.gch),
            _f(src.b0ch if src.b0ch is not None else src.bch),
        )
        * k
    )
    if n != 3:
        raise Unsupported(
            f"ACLineSegment {line.mrid!r}: sequence impedance on a {n}-phase line "
            "(use PerLengthPhaseImpedance)"
        )
    return seq_to_phase(z1, z0), seq_to_phase(y1, y0), SequenceData(z1, z0, y1, y0)


def _load_parts(ec: EnergyConsumer, phases: tuple[str, ...], conn: str) -> list[LoadPart]:
    lrc = ec.load_response
    if lrc is not None:
        const_p = (
            lrc.exponent_model is not True
            and (lrc.p_constant_power or 0) == 1
            and (lrc.q_constant_power or 0) == 1
        )
        if not const_p:
            raise Unsupported(
                f"EnergyConsumer {ec.mrid!r}: only constant power loads are supported"
            )
    ecp = list(ec.energy_consumer_phase)
    if ecp:
        parts = []
        for p in sorted(ecp, key=lambda p: p.phase.value if p.phase else ""):
            if p.phase is None or p.phase.value not in PHASES:
                raise Unsupported(f"EnergyConsumerPhase {p.mrid!r}: phase {p.phase} not supported")
            s = complex(
                _f(p.p if p.p is not None else p.pfixed), _f(p.q if p.q is not None else p.qfixed)
            )
            ph = _DELTA_PAIR[p.phase.value] if conn == "D" else (p.phase.value,)
            if any(c not in phases for c in ph):
                raise Unsupported(f"EnergyConsumerPhase {p.mrid!r}: phase not on the terminal")
            parts.append(LoadPart(ph, s))
        return parts
    s = complex(
        _f(ec.p if ec.p is not None else ec.pfixed), _f(ec.q if ec.q is not None else ec.qfixed)
    )
    if conn == "D" and len(phases) == 1:
        raise Unsupported(f"EnergyConsumer {ec.mrid!r}: delta on one phase")
    return [LoadPart(phases, s)]


def _connection(kind: Any, what: str) -> str:
    v = kind.value if kind is not None else "Y"
    if v in ("Y", "Yn", "G"):
        return "Y"
    if v == "D":
        return "D"
    raise Unsupported(f"{what}: connection {v!r} not supported")


# ------------------------------------------------------------------------------------------
# build
# ------------------------------------------------------------------------------------------


def build_view(
    network: Iterable[Any] | CimDocument, name: str = "network", frequency: float = 50.0
) -> NetworkView:
    """Read `network` into a `NetworkView`. Raises `Unsupported` for anything it cannot represent.

    Equipment with ``inService`` / ``normallyInService`` false and open switches are ignored. Classes
    with no load flow meaning (containers, base voltages, ...) are skipped. Conducting equipment of
    any other class raises `Unsupported`, so nothing is silently dropped.
    """
    objs = list(network.objects if isinstance(network, CimDocument) else network)
    view = NetworkView(name=name, frequency=frequency)
    bus_phases: dict[str, set[str]] = {}

    def bus_of(t: Terminal, phases: tuple[str, ...]) -> str:
        tn = t.topological_node
        assert tn is not None
        bus_phases.setdefault(tn.mrid, set()).update(phases)
        return tn.mrid

    from cim100 import ConductingEquipment

    for eq in objs:
        if not isinstance(eq, ConductingEquipment):
            continue
        if eq.in_service is False or (eq.in_service is None and eq.normally_in_service is False):
            continue
        label = f"{type(eq).__name__} {eq.mrid!r}"
        if isinstance(eq, Switch):
            continue  # closed switches are merged by topology; open ones disconnect
        if isinstance(eq, EnergySource):
            (t,) = _terminals(eq, 1)
            ph = _phases(t)
            v_nom = _nominal(eq, t.topological_node)
            view.sources.append(
                Source(
                    eq.mrid,
                    eq.name or eq.mrid,
                    bus_of(t, ph),
                    t.mrid,
                    ph,
                    v_nom=float(eq.nominal_voltage or v_nom),
                    v_mag=float(eq.voltage_magnitude or eq.nominal_voltage or v_nom),
                    angle_deg=math.degrees(_f(eq.voltage_angle)),
                    z1=complex(_f(eq.r), _f(eq.x)),
                    z0=complex(
                        _f(eq.r0 if eq.r0 is not None else eq.r),
                        _f(eq.x0 if eq.x0 is not None else eq.x),
                    ),
                )
            )
        elif isinstance(eq, ACLineSegment):
            t1, t2 = _terminals(eq, 2)
            ph = _phases(t1)
            if _phases(t2) != ph:
                raise Unsupported(f"{label}: terminal phases differ")
            z, y, seq = _line_matrices(eq, ph)
            view.lines.append(
                Line(
                    eq.mrid,
                    eq.name or eq.mrid,
                    bus_of(t1, ph),
                    bus_of(t2, ph),
                    t1.mrid,
                    t2.mrid,
                    ph,
                    z,
                    y,
                    eq.length,
                    seq,
                )
            )
        elif isinstance(eq, PowerTransformer):
            if list(eq.transformer_tanks):
                raise Unsupported(f"{label}: TransformerTank modelling not supported yet")
            ends = sorted(eq.power_transformer_end, key=lambda e: e.end_number or 0)
            if len(ends) != 2:
                raise Unsupported(f"{label}: {len(ends)} windings (only 2-winding supported)")
            ws = []
            for e in ends:
                t = e.terminal
                if t is None or t.topological_node is None:
                    raise Unsupported(f"{label}: end {e.end_number} has no connected terminal")
                ph = _phases(t)
                if ph != PHASES:
                    raise Unsupported(f"{label}: only 3-phase PowerTransformerEnds (use tanks)")
                if e.rated_u is None or e.rated_s is None:
                    raise Unsupported(f"{label}: end {e.end_number} has no ratedU/ratedS")
                if e.ratio_tap_changer is not None and e.ratio_tap_changer.step not in (
                    None,
                    e.ratio_tap_changer.neutral_step,
                ):
                    raise Unsupported(f"{label}: off-neutral tap positions not supported yet")
                conn = e.connection_kind.value if e.connection_kind is not None else "Y"
                if conn not in ("D", "Y", "Yn"):
                    raise Unsupported(f"{label}: winding connection {conn!r} not supported")
                ws.append(
                    Winding(
                        t.mrid,
                        bus_of(t, ph),
                        ph,
                        float(e.rated_u),
                        float(e.rated_s),
                        _f(e.r),
                        _f(e.x),
                        conn,
                        int(e.phase_angle_clock or 0),
                        complex(_f(e.rground), _f(e.xground)),
                    )
                )
            if ws[0].clock != 0:
                raise Unsupported(f"{label}: winding 1 must have phaseAngleClock 0")
            view.transformers.append(
                Transformer(eq.mrid, eq.name or eq.mrid, ws, eq.vector_group or "")
            )
        elif isinstance(eq, EnergyConsumer):
            (t,) = _terminals(eq, 1)
            ph = _phases(t)
            conn = _connection(eq.phase_connection, label)
            view.loads.append(
                Load(
                    eq.mrid,
                    eq.name or eq.mrid,
                    bus_of(t, ph),
                    t.mrid,
                    ph,
                    conn,
                    _load_parts(eq, ph, conn),
                    _nominal(eq, t.topological_node),
                )
            )
        elif isinstance(eq, LinearShuntCompensator):
            (t,) = _terminals(eq, 1)
            ph = _phases(t)
            conn = _connection(eq.phase_connection, label)
            v_nom = float(eq.nom_u or _nominal(eq, t.topological_node))
            phs = list(eq.shunt_compensator_phase)
            parts: list[tuple[tuple[str, ...], complex]] = []
            if phs:
                for p in phs:
                    if p.phase is None or p.phase.value not in PHASES:
                        raise Unsupported(f"{label}: shunt phase {p.phase} not supported")
                    n = p.sections if p.sections is not None else (p.normal_sections or 0)
                    y = complex(_f(p.g_per_section), _f(p.b_per_section)) * n
                    parts.append(
                        (_DELTA_PAIR[p.phase.value] if conn == "D" else (p.phase.value,), y)
                    )
            else:
                n = eq.sections if eq.sections is not None else (eq.normal_sections or 0)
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
    return view
