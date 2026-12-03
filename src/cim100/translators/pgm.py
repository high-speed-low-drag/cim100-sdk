"""CIM -> Power Grid Model (asymmetric power flow) and results back to CIM.

`solve(view)` builds Power Grid Model input from a `NetworkView`, runs an asymmetric Newton-Raphson
power flow and returns `LoadFlowResults` keyed by CIM mRIDs (extra ``cim100-sdk[pgm]``).
`to_pgm` raises `Unsupported` for what Power Grid Model cannot represent:

* buses, lines or transformers that are not three-phase (no single-phase branches);
* delta-connected loads and shunts (``asym_load``/``shunt`` are wye-grounded);
* unbalanced shunts (``shunt`` is balanced);
* line shunt conductance on a line without capacitance.

Mapping notes:

* The EnergySource impedance is an explicit ``line`` (Z1, Z0, no capacitance) from an internal
  node to the source bus. The PGM ``source`` there gets a negligible impedance, so the source model
  is the same as in OpenDSS (an ideal EMF behind Z1/Z0), whatever PGM's own source assumptions.
* Lines with sequence data -> ``line`` (r1/x1/c1/r0/x0/c0, totals). Lines with a phase matrix ->
  ``asym_line`` (full 3x3 r, x, c), so untransposed lines are represented exactly.
* Transformers: ``uk``/``pk`` from the ohmic data, ``clock`` from the phase angle clock (the
  to-side lags the from-side by clock x 30 deg, as in CIM), and a fixed tap as ``tap_pos`` with
  ``tap_size`` in volts on the tap side.
* Loads -> ``asym_load`` (wye), with type const_power / const_current / const_impedance. PGM
  takes the node's rated voltage as the load's nominal voltage, so constant current / impedance
  loads are rescaled when the EnergyConsumer's own nominal voltage differs from the bus's.
* The system frequency is passed to PGM (line capacitances are computed with it).
* Transformer clocks must have the parity of the winding connections (odd for D-Y / Y-D, even
  otherwise); only 0, 1 and 11 are exercised against the OpenDSS reference.
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, field
from typing import Any

from cim100.translators import Unsupported, warn_non_native
from cim100.translators.network import PHASES, NetworkView
from cim100.translators.results import LoadFlowResults

_WINDING = {"Yn": "wye_n", "Y": "wye", "D": "delta"}
_LOAD = {"PQ": "const_power", "I": "const_current", "Z": "const_impedance"}


@dataclass
class PgmModel:
    input: dict[str, Any]
    node: dict[str, int] = field(default_factory=dict)  # CIM TopologicalNode mRID -> PGM id
    # PGM branch id -> (component, from terminal, to terminal); the source line has from = ""
    branches: dict[int, tuple[str, str, str]] = field(default_factory=dict)
    loads: dict[int, tuple[str, tuple[str, ...]]] = field(default_factory=dict)  # -> terminal, phases
    shunts: dict[int, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    frequency: float = 50.0


def _pgm() -> Any:
    try:
        import power_grid_model as pgm
    except ImportError as e:  # pragma: no cover
        raise ImportError("Power Grid Model translator needs `pip install cim100-sdk[pgm]`") from e
    return pgm


def to_pgm(view: NetworkView) -> PgmModel:
    """Power Grid Model input for `view`. Raises `Unsupported` for anything it cannot express."""
    pgm = _pgm()
    from power_grid_model import ComponentType, DatasetType, initialize_array

    ids = iter(range(1, 10**9))
    m = PgmModel(input={}, frequency=view.frequency)
    w = 2 * math.pi * view.frequency

    for mrid in sorted(view.buses):
        b = view.buses[mrid]
        if b.phases != PHASES:
            raise Unsupported(f"PGM: bus {b.name!r} is not three-phase ({''.join(b.phases)})")
        m.node[mrid] = next(ids)
    (src,) = view.sources
    internal = next(ids)
    v_src = view.buses[src.bus].v_nom  # internal node at the source bus's nominal voltage
    node_u = {m.node[k]: view.buses[k].v_nom for k in m.node} | {internal: v_src}

    lines: list[dict[str, Any]] = []
    asym: list[dict[str, Any]] = []
    if abs(src.z1) == 0 or abs(src.z0) == 0:
        raise Unsupported("PGM: zero source impedance")
    sid = next(ids)
    lines.append({"id": sid, "from_node": internal, "to_node": m.node[src.bus], "r1": src.z1.real,
                      "x1": src.z1.imag, "c1": 0.0, "tan1": 0.0, "r0": src.z0.real, "x0": src.z0.imag,
                      "c0": 0.0, "tan0": 0.0})  # fmt: skip
    m.branches[sid] = ("line", "", src.terminal)
    warn_non_native(
        "PGM", "source impedance given as Z1/Z0 in ohm", "explicit line from an internal node "
        "to the source bus, ideal PGM source", exact=True, items=[src.name],
    )  # fmt: skip
    for ln in view.lines:
        if ln.phases != PHASES:
            raise Unsupported(f"PGM: line {ln.name!r} is not three-phase")
        lid = next(ids)
        if ln.seq is not None:
            s = ln.seq
            c1, c0 = s.y1.imag / w, s.y0.imag / w
            for g, c in ((s.y1.real, c1), (s.y0.real, c0)):
                if g and not c:
                    raise Unsupported(f"PGM: line {ln.name!r} has conductance without capacitance")
            lines.append({
                "id": lid, "from_node": m.node[ln.bus1], "to_node": m.node[ln.bus2], "r1": s.z1.real,
                "x1": s.z1.imag, "c1": c1, "tan1": s.y1.real / (w * c1) if c1 else 0.0, "r0": s.z0.real,
                "x0": s.z0.imag, "c0": c0, "tan0": s.y0.real / (w * c0) if c0 else 0.0,
            })  # fmt: skip
            m.branches[lid] = ("line", ln.terminal1, ln.terminal2)
        else:
            if any(y.real for row in ln.y for y in row):
                raise Unsupported(f"PGM: asym_line {ln.name!r} with shunt conductance")
            row: dict[str, Any] = {
                "id": lid,
                "from_node": m.node[ln.bus1],
                "to_node": m.node[ln.bus2],
            }
            for i, a in enumerate("abc"):
                for j, b in enumerate("abc"[: i + 1]):
                    row[f"r_{a}{b}"] = ln.z[i][j].real
                    row[f"x_{a}{b}"] = ln.z[i][j].imag
                    row[f"c_{a}{b}"] = ln.y[i][j].imag / w
            asym.append(row)
            m.branches[lid] = ("asym_line", ln.terminal1, ln.terminal2)

    trafos: list[dict[str, Any]] = []
    for tx in view.transformers:
        if tx.single_phase:
            raise Unsupported(f"PGM: single-phase transformer {tx.name!r}")
        w1, w2 = tx.windings
        if ((w1.connection == "D") != (w2.connection == "D")) != (w2.clock % 2 == 1):
            raise Unsupported(
                f"PGM: {w1.connection}{w2.connection} with clock {w2.clock} (inconsistent parity)"
            )
        z = tx.z_pu()  # pu on winding 1's rated S
        sn = w1.rated_s
        row = {
            "id": next(ids), "from_node": m.node[w1.bus], "to_node": m.node[w2.bus], "u1": w1.rated_u,
            "u2": w2.rated_u, "sn": sn, "uk": abs(z), "pk": z.real * sn, "i0": 0.0, "p0": 0.0,
            "i0_zero_sequence": 0.0, "p0_zero_sequence": 0.0,
            "winding_from": getattr(pgm.WindingType, _WINDING[w1.connection]),
            "winding_to": getattr(pgm.WindingType, _WINDING[w2.connection]),
            "clock": w2.clock % 12, "tap_side": pgm.enum.BranchSide.from_side, "tap_pos": 0, "tap_min": -1,
            "tap_max": 1, "tap_nom": 0, "tap_size": 0.0,
        }  # fmt: skip
        taps = [(k, wd) for k, wd in enumerate(tx.windings) if wd.tap != 1.0]
        if len(taps) > 1:
            raise Unsupported(f"PGM: taps on both windings of {tx.name!r}")
        if taps:
            k, wd = taps[0]
            row["tap_side"] = (
                pgm.enum.BranchSide.from_side if k == 0 else pgm.enum.BranchSide.to_side
            )
            row["tap_pos"] = 1 if wd.tap > 1 else -1
            row["tap_size"] = abs(wd.tap - 1.0) * wd.rated_u
        trafos.append(row)
        m.branches[row["id"]] = ("transformer", w1.terminal, w2.terminal)

    loads: list[dict[str, Any]] = []
    rescaled = [ld.name for ld in view.loads
                if ld.model != "PQ" and ld.v_nom != view.buses[ld.bus].v_nom]  # fmt: skip
    if rescaled:
        warn_non_native(
            "PGM", "load nominal voltage different from the node's u_rated",
            "constant current / impedance powers rescaled to u_rated", exact=True, items=rescaled,
        )  # fmt: skip
    for ld in view.loads:
        if ld.connection != "Y":
            raise Unsupported(f"PGM: delta-connected load {ld.name!r}")
        per = {p: 0j for p in PHASES}
        for part in ld.parts:
            for p in part.phases:
                per[p] += part.s / len(part.phases)
        # PGM's nominal is the node's u_rated; rescale I / Z loads given at another voltage.
        k = view.buses[ld.bus].v_nom / ld.v_nom
        scale = {"PQ": 1.0, "I": k, "Z": k * k}[ld.model]
        per = {p: s * scale for p, s in per.items()}
        lid = next(ids)
        loads.append({"id": lid, "node": m.node[ld.bus], "status": 1,
                          "type": getattr(pgm.LoadGenType, _LOAD[ld.model]),
                          "p_specified": [per[p].real for p in PHASES],
                          "q_specified": [per[p].imag for p in PHASES]})  # fmt: skip
        m.loads[lid] = (ld.terminal, tuple(sorted({p for pt in ld.parts for p in pt.phases})))

    shunts: list[dict[str, Any]] = []
    for sh in view.shunts:
        ys = [y for _, y in sh.parts]
        if (
            sh.connection != "Y"
            or sh.phases != PHASES
            or sorted(p for ph, _ in sh.parts for p in ph) != list(PHASES)
        ):
            raise Unsupported(f"PGM: shunt {sh.name!r} must be three-phase wye")
        if (
            len(sh.parts) == 1
            and len(sh.parts[0][0]) == 3
            or len(sh.parts) == 3
            and all(abs(v - ys[0]) <= 1e-12 * abs(ys[0]) for v in ys)
        ):
            y = ys[0]
        else:
            raise Unsupported(f"PGM: unbalanced shunt {sh.name!r}")
        hid = next(ids)
        shunts.append({"id": hid, "node": m.node[sh.bus], "status": 1, "g1": y.real, "b1": y.imag,
                           "g0": y.real, "b0": y.imag})  # fmt: skip
        m.shunts[hid] = (sh.terminal, PHASES)

    def table(name: str, rows: list[dict[str, Any]]) -> Any:
        arr = initialize_array(DatasetType.input, name, len(rows))
        for i, row in enumerate(rows):
            for k, v in row.items():
                arr[k][i] = v
        for k in ("from_status", "to_status", "status"):
            if k in arr.dtype.names:
                arr[k] = 1
        return arr

    nodes = sorted(node_u.items())
    node_arr = initialize_array(DatasetType.input, ComponentType.node, len(nodes))
    node_arr["id"] = [n for n, _ in nodes]
    node_arr["u_rated"] = [u for _, u in nodes]
    source = table("source", [{"id": next(ids), "node": internal, "u_ref": src.v_mag / v_src,
                                   "u_ref_angle": math.radians(src.angle_deg), "sk": 1e20,
                                   "rx_ratio": 0.1, "z01_ratio": 1.0}])  # fmt: skip
    m.input = {"node": node_arr, "source": source, "line": table("line", lines)}
    for name, rows in (("asym_line", asym), ("transformer", trafos), ("asym_load", loads),
                       ("shunt", shunts)):  # fmt: skip
        if rows:
            m.input[name] = table(name, rows)
    return m


def solve(view: NetworkView, model: PgmModel | None = None) -> LoadFlowResults:
    """Run an asymmetric power flow in Power Grid Model and return per-phase results."""
    pgm = _pgm()
    from power_grid_model import CalculationMethod, PowerGridModel

    m = model or to_pgm(view)
    grid = PowerGridModel(m.input, system_frequency=m.frequency)
    out = grid.calculate_power_flow(
        symmetric=False, error_tolerance=1e-12, max_iterations=100,
        calculation_method=CalculationMethod.newton_raphson,
    )  # fmt: skip
    res = LoadFlowResults(solver=f"power-grid-model {pgm.__version__} (asymmetric NR)")
    node_out = out["node"]
    row_of = {int(i): k for k, i in enumerate(node_out["id"])}
    for mrid, nid in m.node.items():
        k = row_of[nid]
        for j, p in enumerate(PHASES):
            res.voltages[(mrid, p)] = cmath.rect(
                float(node_out["u"][k][j]), float(node_out["u_angle"][k][j])
            )
    for comp in ("line", "asym_line", "transformer"):
        if comp not in out:
            continue
        o = out[comp]
        for k, bid in enumerate(o["id"]):
            _, t_from, t_to = m.branches[int(bid)]
            for j, p in enumerate(PHASES):
                if t_from:
                    res.powers[(t_from, p)] = complex(o["p_from"][k][j], o["q_from"][k][j])
                res.powers[(t_to, p)] = complex(o["p_to"][k][j], o["q_to"][k][j])
    for comp, mapping in (("asym_load", m.loads), ("shunt", m.shunts)):
        if comp not in out:
            continue
        o = out[comp]
        for k, cid in enumerate(o["id"]):
            terminal, phases = mapping[int(cid)]
            for j, p in enumerate(PHASES):
                if p in phases:  # no results for phases the element is not connected to
                    res.powers[(terminal, p)] = complex(o["p"][k][j], o["q"][k][j])
    return res
