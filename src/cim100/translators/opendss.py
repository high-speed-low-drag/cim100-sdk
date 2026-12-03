"""CIM <-> OpenDSS: the reference solver.

* `to_dss(view)` gives a `DssModel`: the OpenDSS script (pure text, no OpenDSS needed) and the name
  maps between CIM mRIDs and OpenDSS element and bus names.
* `solve(view)` runs the script in OpenDSS (``opendssdirect.py``, extra ``cim100-sdk[opendss]``) and
  returns `LoadFlowResults` keyed by CIM mRIDs. Write them as CIM with `results.write_results`.

Mapping (SI in the view; OpenDSS takes kV, kW, kvar, nF):

* Phases A, B, C map to OpenDSS nodes 1, 2, 3 on every bus. Node 0 is ground.
* EnergySource -> ``Vsource`` (``Z1``/``Z0`` in ohm, ``pu`` = v_mag / v_nom).
* ACLineSegment -> ``Line`` with full ``rmatrix``/``xmatrix``/``cmatrix``, ``length=1 units=none``
  (the matrices are totals).
* PowerTransformer (2 windings) -> ``Transformer``. Three-phase: the vector group comes from the
  winding connections plus ``LeadLag``, which depends on which winding is HV (see `_leadlag`).
  Single-phase (connection I): ``phases=1``. %R/%X come from the ohmic values; fixed taps go to
  ``taps``.
* EnergyConsumer -> one ``Load`` per part (model 1 / 2 / 5 for constant P / Z / I; ``vminpu``/``vlowpu`` low enough
  that OpenDSS never switches to constant impedance).
* LinearShuntCompensator -> ``Capacitor`` (b > 0) or shunt ``Reactor`` (b < 0) per part.

Per-conductor terminal powers (``CktElement.Powers``) are exactly the SvPowerFlow definition in
`results` (V_k conj(I_k)).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from cim100.translators import Unsupported
from cim100.translators.network import Matrix, NetworkView, Transformer
from cim100.translators.results import LoadFlowResults

NODE = {"A": 1, "B": 2, "C": 3}
PHASE_OF_NODE = {v: k for k, v in NODE.items()}


@dataclass
class DssModel:
    script: str
    bus_names: dict[str, str] = field(default_factory=dict)  # CIM TopologicalNode mRID -> dss bus
    # dss element ("Line.l1") -> [(OpenDSS terminal index 0-based, CIM Terminal mRID)]
    terminals: dict[str, list[tuple[int, str]]] = field(default_factory=dict)


def _nodes(bus: str, phases: tuple[str, ...]) -> str:
    return bus + "".join(f".{NODE[p]}" for p in phases)


def _lower(m: Matrix, part: str, scale: float = 1.0) -> str:
    rows = []
    for i in range(len(m)):
        vals = [getattr(m[i][j], part) * scale for j in range(i + 1)]
        rows.append(" ".join(repr(v) for v in vals))
    return "[" + " | ".join(rows) + "]"


def _num(v: float) -> str:
    return repr(float(v))


_LOAD_MODEL = {"PQ": 1, "Z": 2, "I": 5}  # OpenDSS 5 = constant current magnitude


def _leadlag(tx: Transformer) -> str:
    """OpenDSS ``LeadLag`` for a 3-phase transformer.

    OpenDSS's ``Lag`` makes the *lower-voltage* winding lag the higher-voltage one by 30 deg (for
    delta-wye), whichever winding comes first. CIM's phaseAngleClock gives winding 2 relative to
    winding 1 (in 30 deg lag steps), so the mapping depends on which winding is HV.
    """
    w1, w2 = tx.windings
    shift = (w2.clock - w1.clock) % 12
    delta_wye = (w1.connection == "D") != (w2.connection == "D")
    if not delta_wye and shift == 0:
        return "Lag"  # no shift; LeadLag has no effect
    if not delta_wye or shift not in (1, 11):
        raise Unsupported(
            f"transformer {tx.id!r}: {w1.connection}{w2.connection} clock {shift} not supported"
        )
    lv_lags = shift == 1 if w1.rated_u >= w2.rated_u else shift == 11
    return "Lag" if lv_lags else "Lead"


def _transformer(name: str, tx: Transformer, bus: dict[str, str]) -> str:
    w1, w2 = tx.windings
    s = w1.rated_s
    pr = [w.r / (w.rated_u**2 / s) * 100 for w in tx.windings]
    xhl = sum(w.x / (w.rated_u**2 / s) for w in tx.windings) * 100
    kvs = f"kvs=[{_num(w1.rated_u / 1000)}, {_num(w2.rated_u / 1000)}]"
    common = (
        f"kvas=[{_num(s / 1000)}, {_num(s / 1000)}] %rs=[{_num(pr[0])}, {_num(pr[1])}] "
        f"xhl={_num(xhl)} taps=[{_num(w1.tap)}, {_num(w2.tap)}] %noloadloss=0 %imag=0"
    )
    if tx.single_phase:
        # One-phase winding: bus.n (other end to ground) or bus.n1.n2 (between phases); kv is
        # the winding voltage.
        buses = [_nodes(bus[w.bus], w.phases) for w in tx.windings]
        return (
            f"New Transformer.{name} phases=1 windings=2 buses=[{buses[0]}, {buses[1]}] "
            f"conns=[wye, wye] {kvs} {common}"
        )
    conns, buses = [], []
    for w in tx.windings:
        if w.connection == "D":
            conns.append("delta")
            buses.append(_nodes(bus[w.bus], w.phases))
        elif w.connection == "Yn":
            conns.append("wye")
            buses.append(_nodes(bus[w.bus], w.phases))  # neutral -> node 0 (solid ground)
        else:  # "Y": floating neutral on a spare node
            conns.append("wye")
            buses.append(_nodes(bus[w.bus], w.phases) + ".4")
    return (
        f"New Transformer.{name} phases=3 windings=2 buses=[{buses[0]}, {buses[1]}] "
        f"conns=[{conns[0]}, {conns[1]}] {kvs} {common} LeadLag={_leadlag(tx)}"
    )


def to_dss(view: NetworkView) -> DssModel:
    """OpenDSS script for `view`. Raises `Unsupported` for anything it cannot express."""
    m = DssModel(script="")
    bus = m.bus_names
    for i, b in enumerate(sorted(view.buses)):
        bus[b] = f"b{i}"
    lines: list[str] = ["Clear", f"Set DefaultBaseFrequency={_num(view.frequency)}"]

    (src,) = view.sources
    if src.phases != ("A", "B", "C"):
        raise Unsupported("OpenDSS translator: the source must be three-phase")
    lines.append(
        f"New Circuit.{view.name.replace(' ', '_')} phases=3 bus1={_nodes(bus[src.bus], src.phases)} "
        f"basekv={_num(src.v_nom / 1000)} pu={_num(src.v_mag / src.v_nom)} angle={_num(src.angle_deg)} "
        f"Z1=[{_num(src.z1.real)}, {_num(src.z1.imag)}] Z0=[{_num(src.z0.real)}, {_num(src.z0.imag)}]"
    )
    m.terminals["Vsource.source"] = [(0, src.terminal)]

    omega = 2 * math.pi * view.frequency
    for i, ln in enumerate(view.lines):
        name = f"l{i}"
        if any(abs(y.real) > 0 for row in ln.y for y in row):
            raise Unsupported(f"line {ln.id!r}: shunt conductance not supported by OpenDSS lines")
        lines.append(
            f"New Line.{name} phases={len(ln.phases)} bus1={_nodes(bus[ln.bus1], ln.phases)} "
            f"bus2={_nodes(bus[ln.bus2], ln.phases)} length=1 units=none "
            f"rmatrix={_lower(ln.z, 'real')} xmatrix={_lower(ln.z, 'imag')} "
            f"cmatrix={_lower(ln.y, 'imag', 1e9 / omega)}"
        )
        m.terminals[f"Line.{name}"] = [(0, ln.terminal1), (1, ln.terminal2)]

    for i, tx in enumerate(view.transformers):
        m.terminals[f"Transformer.t{i}"] = [
            (0, tx.windings[0].terminal),
            (1, tx.windings[1].terminal),
        ]
        lines.append(_transformer(f"t{i}", tx, bus))

    for i, ld in enumerate(view.loads):
        for k, part in enumerate(ld.parts):
            name = f"d{i}_{k}"
            n = len(part.phases)
            if ld.connection == "Y":
                kv = ld.v_nom / 1000 if n == 3 else ld.v_nom / 1000 / math.sqrt(3)
                if n not in (1, 3):
                    raise Unsupported(f"load {ld.id!r}: {n}-phase wye part not supported")
                phases, conn = n, "wye"
            else:
                kv = ld.v_nom / 1000
                if n == 2:
                    phases = 1
                elif n == 3:
                    phases = 3
                else:
                    raise Unsupported(f"load {ld.id!r}: delta part on {part.phases}")
                conn = "delta"
            lines.append(
                f"New Load.{name} phases={phases} bus1={_nodes(bus[ld.bus], part.phases)} "
                f"conn={conn} kv={_num(kv)} kw={_num(part.s.real / 1000)} "
                f"kvar={_num(part.s.imag / 1000)} model={_LOAD_MODEL[ld.model]} "
                "vminpu=0.1 vlowpu=0.05 vmaxpu=10"
            )
            m.terminals.setdefault(f"Load.{name}", []).append((0, ld.terminal))

    for i, sh in enumerate(view.shunts):
        for k, (phases, y) in enumerate(sh.parts):
            name = f"c{i}_{k}"
            n = len(phases)
            if y.real != 0 or y.imag == 0:
                raise Unsupported(f"shunt {sh.id!r}: only pure susceptance supported")
            if sh.connection == "Y":
                kv = sh.v_nom / 1000 if n == 3 else sh.v_nom / 1000 / math.sqrt(3)
                nph, conn = (3 if n == 3 else 1), "wye"
            else:
                kv = sh.v_nom / 1000
                nph, conn = (3 if n == 3 else 1), "delta"
            kvar = abs(y.imag) * (kv * 1000) ** 2 / 1000
            # b > 0: Capacitor; b < 0: shunt Reactor (no bus2: grounded wye or delta shunt)
            elem = f"Capacitor.{name}" if y.imag > 0 else f"Reactor.{name}"
            lines.append(
                f"New {elem} phases={nph} bus1={_nodes(bus[sh.bus], phases)} "
                f"conn={conn} kv={_num(kv)} kvar={_num(kvar)}"
            )
            m.terminals.setdefault(elem, []).append((0, sh.terminal))

    vbases = sorted({b.v_nom / 1000 for b in view.buses.values()})
    lines += [
        f"Set VoltageBases=[{', '.join(_num(v) for v in vbases)}]",
        "CalcVoltageBases",
        "Set Mode=Snapshot",
        "Set ControlMode=Off",
        "Set MaxIterations=100",
        "Set Tolerance=1e-10",
    ]
    m.script = "\n".join(lines) + "\n"
    return m


def solve(view: NetworkView, model: DssModel | None = None) -> LoadFlowResults:
    """Solve `view` in OpenDSS and return per-phase results keyed by CIM mRIDs."""
    try:
        import opendssdirect as dss
    except ImportError as e:  # pragma: no cover
        raise ImportError("OpenDSS translator needs `pip install cim100-sdk[opendss]`") from e
    model = model or to_dss(view)
    for line in model.script.splitlines():
        dss.Text.Command(line)
    dss.Text.Command("Solve")
    if not dss.Solution.Converged():
        raise RuntimeError(f"OpenDSS did not converge for {view.name!r}")
    import re

    m = re.search(r"version (\S+)", dss.Basic.Version())
    res = LoadFlowResults(
        solver=f"OpenDSS (DSS C-API {m.group(1) if m else '?'})",
        info={"iterations": str(dss.Solution.Iterations()), "tolerance": "1e-10"},
    )
    for mrid, name in model.bus_names.items():
        dss.Circuit.SetActiveBus(name)
        v = dss.Bus.Voltages()
        for k, node in enumerate(dss.Bus.Nodes()):
            ph = PHASE_OF_NODE.get(node)
            if ph is not None:
                res.voltages[(mrid, ph)] = complex(v[2 * k], v[2 * k + 1])
    for element, terms in model.terminals.items():
        dss.Circuit.SetActiveElement(element)
        ncond = dss.CktElement.NumConductors()
        nodes = dss.CktElement.NodeOrder()
        powers = dss.CktElement.Powers()
        for idx, term in terms:
            for c in range(idx * ncond, (idx + 1) * ncond):
                ph = PHASE_OF_NODE.get(nodes[c])
                if ph is None:
                    continue
                s = complex(powers[2 * c], powers[2 * c + 1]) * 1000
                res.powers[(term, ph)] = res.powers.get((term, ph), 0j) + s
    return res
