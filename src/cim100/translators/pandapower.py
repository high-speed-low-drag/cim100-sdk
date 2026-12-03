"""CIM -> pandapower (three-phase power flow, ``runpp_3ph``) and results back to CIM.

`solve(view)` builds a pandapower network from a `NetworkView`, runs ``runpp_3ph`` and returns
`LoadFlowResults` keyed by CIM mRIDs (extra ``cim100-sdk[pandapower]``). `to_pandapower` raises
`Unsupported` for what pandapower's three-phase model cannot represent exactly:

* lines that are not three-phase, or not given by sequence data (pandapower assumes transposed
  lines, so a general phase matrix would be approximated);
* single-phase transformers, and vector groups other than Dyn (odd clock) and YNyn (clock 0):
  ``runpp_3ph`` only builds the zero-sequence network for Dyn, YNyn and Yzn;
* a zero source impedance (the source is modelled as an explicit impedance);
* constant current or constant impedance loads (``asymmetric_load`` is constant power only);
* unbalanced or delta shunts.

Mapping notes:

* pandapower's ``ext_grid`` is an ideal source in positive sequence (its short-circuit impedance
  only enters the negative and zero sequence). The EnergySource impedance is therefore an explicit
  1 km line (Z1, Z0, no shunt) from an internal slack bus to the source bus, and the ext_grid's own
  impedance is made negligible.
* Transformer ``shift_degree`` is the LV lag relative to HV in degrees (Dyn11 -> 330), and the HV
  side is always pandapower's ``hv_bus``, whatever the CIM end order.
* Terminal powers: lines, transformers and the source come from pandapower's per-phase results
  (V_k conj(I_k) per conductor). Load terminal powers are per-conductor powers computed from the
  solved bus voltages and the load definition (exact for constant power loads; for delta loads this
  converts branch powers to conductor powers, see `results`).
"""

from __future__ import annotations

import cmath
import math
import warnings
from dataclasses import dataclass, field
from typing import Any

from cim100.translators import Unsupported, warn_non_native
from cim100.translators.network import PHASES, Load, NetworkView, Transformer
from cim100.translators.results import LoadFlowResults

# (HV connection, LV connection) -> pandapower vector group letters
# runpp_3ph supports only these (pd2ppc_zero raises NotImplementedError for YNd, Yyn, ...)
_VECTOR_GROUPS = {("D", "Yn"): "Dyn", ("Yn", "Yn"): "YNyn"}


@dataclass
class PpModel:
    net: Any
    bus: dict[str, int] = field(default_factory=dict)  # CIM TopologicalNode mRID -> pp bus index
    lines: dict[int, tuple[str, str]] = field(default_factory=dict)  # pp line -> (t1, t2)
    source_line: int = -1
    source_terminal: str = ""
    trafos: dict[int, tuple[str, str]] = field(default_factory=dict)  # pp trafo -> (t_hv, t_lv)
    loads: list[Load] = field(default_factory=list)
    shunts: dict[int, str] = field(default_factory=dict)  # pp shunt -> terminal


def _pp() -> Any:
    try:
        import pandapower as pp
    except ImportError as e:  # pragma: no cover
        raise ImportError("pandapower translator needs `pip install cim100-sdk[pandapower]`") from e
    return pp


def _hv_lv(tx: Transformer) -> tuple[int, int, int]:
    """(index of HV winding, index of LV winding, LV lag vs HV in clock units)."""
    w1, w2 = tx.windings
    if w1.rated_u >= w2.rated_u:
        return 0, 1, w2.clock % 12
    return 1, 0, (-w2.clock) % 12  # winding 2 (HV) lags winding 1 (LV) by its clock


def to_pandapower(view: NetworkView) -> PpModel:
    """pandapower network for `view`. Raises `Unsupported` for anything it cannot express."""
    pp = _pp()
    net = pp.create_empty_network(name=view.name, f_hz=view.frequency)
    m = PpModel(net=net)
    for mrid in sorted(view.buses):
        b = view.buses[mrid]
        if b.phases != PHASES:
            raise Unsupported(
                f"pandapower: bus {b.name!r} is not three-phase ({''.join(b.phases)})"
            )
        m.bus[mrid] = pp.create_bus(net, vn_kv=b.v_nom / 1000, name=b.name)

    (src,) = view.sources
    # Same nominal voltage as the source bus: a line between buses of different vn_kv would act as
    # an ideal ratio change.
    v_src = view.buses[src.bus].v_nom
    internal = pp.create_bus(net, vn_kv=v_src / 1000, name="source internal")
    pp.create_ext_grid(
        net, internal, vm_pu=src.v_mag / v_src, va_degree=src.angle_deg,
        s_sc_max_mva=1e9, rx_max=0.1, x0x_max=1.0, r0x0_max=0.1,
    )  # fmt: skip
    if abs(src.z1) == 0 or abs(src.z0) == 0:
        raise Unsupported("pandapower: zero source impedance")
    m.source_line = pp.create_line_from_parameters(
        net, internal, m.bus[src.bus], 1.0, src.z1.real, src.z1.imag, 0.0, 100.0,
        r0_ohm_per_km=src.z0.real, x0_ohm_per_km=src.z0.imag, c0_nf_per_km=0.0, name="source Z",
    )  # fmt: skip
    m.source_terminal = src.terminal
    warn_non_native(
        "pandapower", "source impedance in the positive sequence (ext_grid is ideal there)",
        "explicit Z1/Z0 line from an internal slack bus", exact=True, items=[src.name],
    )  # fmt: skip

    w = 2 * math.pi * view.frequency
    for ln in view.lines:
        if ln.phases != PHASES or ln.seq is None:
            raise Unsupported(
                f"pandapower: line {ln.name!r} is not a three-phase line with sequence data "
                "(runpp_3ph assumes transposed lines)"
            )
        s = ln.seq
        idx = pp.create_line_from_parameters(
            net, m.bus[ln.bus1], m.bus[ln.bus2], 1.0, s.z1.real, s.z1.imag, s.y1.imag / w * 1e9,
            100.0, r0_ohm_per_km=s.z0.real, x0_ohm_per_km=s.z0.imag,
            c0_nf_per_km=s.y0.imag / w * 1e9, g_us_per_km=s.y1.real * 1e6,
            g0_us_per_km=s.y0.real * 1e6, name=ln.name,
        )  # fmt: skip
        m.lines[idx] = (ln.terminal1, ln.terminal2)

    for tx in view.transformers:
        if tx.single_phase:
            raise Unsupported(f"pandapower: single-phase transformer {tx.name!r}")
        ih, il, lag = _hv_lv(tx)
        hv, lv = tx.windings[ih], tx.windings[il]
        vg = _VECTOR_GROUPS.get((hv.connection, lv.connection))
        if vg is None:
            raise Unsupported(
                f"pandapower: vector group {hv.connection}{lv.connection} not supported"
            )
        if (hv.connection == "D") != (lv.connection == "D") and lag % 2 == 0:
            raise Unsupported(f"pandapower: {vg} with even clock {lag} (inconsistent data)")
        if (hv.connection == "D") == (lv.connection == "D") and lag != 0:
            raise Unsupported(f"pandapower: {vg} with clock {lag}")
        z = tx.z_pu() * (hv.rated_s / tx.windings[0].rated_s)  # on hv.rated_s (same S both ends)
        kw: dict[str, Any] = {}
        taps = [(w_, side) for w_, side in ((hv, "hv"), (lv, "lv")) if w_.tap != 1.0]
        if len(taps) > 1:
            raise Unsupported(f"pandapower: taps on both windings of {tx.name!r}")
        if taps:
            w_, side = taps[0]
            # pandapower wants a positive step size; the direction goes in tap_pos.
            step = abs(w_.tap - 1.0) * 100
            kw = {"tap_side": side, "tap_pos": 1 if w_.tap > 1 else -1, "tap_neutral": 0,
                  "tap_min": -1, "tap_max": 1, "tap_step_percent": step,
                  "tap_step_degree": 0.0, "tap_changer_type": "Ratio"}  # fmt: skip
        idx = pp.create_transformer_from_parameters(
            net, m.bus[hv.bus], m.bus[lv.bus], hv.rated_s / 1e6, hv.rated_u / 1e3,
            lv.rated_u / 1e3, vkr_percent=z.real * 100, vk_percent=abs(z) * 100, pfe_kw=0.0,
            i0_percent=0.0, shift_degree=30.0 * lag, vector_group=vg, vk0_percent=abs(z) * 100,
            vkr0_percent=z.real * 100, mag0_percent=1e8, mag0_rx=0.0, si0_hv_partial=0.9,
            name=tx.name, **kw,
        )  # fmt: skip
        m.trafos[idx] = (hv.terminal, lv.terminal)

    for ld in view.loads:
        if ld.model != "PQ":
            raise Unsupported(
                f"pandapower: load {ld.name!r} model {ld.model} (constant power only)"
            )
        per = {p: 0j for p in PHASES}
        for part in ld.parts:
            if len(part.phases) == 3:
                for p in PHASES:
                    per[p] += part.s / 3
            elif ld.connection == "Y":
                per[part.phases[0]] += part.s
            else:  # delta pair (A,B) -> pandapower delta phase a (= AB), (B,C) -> b, (C,A) -> c
                per[part.phases[0]] += part.s
        pp.create_asymmetric_load(
            net, m.bus[ld.bus], type="wye" if ld.connection == "Y" else "delta", name=ld.name,
            **{f"p_{p.lower()}_mw": per[p].real / 1e6 for p in PHASES},
            **{f"q_{p.lower()}_mvar": per[p].imag / 1e6 for p in PHASES},
        )  # fmt: skip
        m.loads.append(ld)

    for sh in view.shunts:
        ys = [y for _, y in sh.parts]
        if sh.connection != "Y" or sh.phases != PHASES:
            raise Unsupported(f"pandapower: shunt {sh.name!r} must be three-phase wye")
        if len(sh.parts) == 1 and len(sh.parts[0][0]) == 3:
            y_phase = ys[0]  # a three-phase part holds the per-phase admittance
        elif len(sh.parts) == 3 and all(abs(y - ys[0]) <= 1e-12 * abs(ys[0]) for y in ys):
            y_phase = ys[0]
        else:
            raise Unsupported(f"pandapower: unbalanced shunt {sh.name!r}")
        v_ph = sh.v_nom / math.sqrt(3)
        s = 3 * y_phase.conjugate() * v_ph**2  # S absorbed at nominal voltage
        idx = pp.create_shunt(
            net, m.bus[sh.bus], q_mvar=s.imag / 1e6, p_mw=s.real / 1e6, vn_kv=sh.v_nom / 1000,
            name=sh.name,
        )  # fmt: skip
        m.shunts[idx] = sh.terminal
    if view.loads:
        warn_non_native(
            "pandapower", "per-conductor load terminal powers",
            "rebuilt from the load definition at the solved voltages", exact=True,
            items=[ld.name for ld in view.loads if not ld.id.startswith("~")],
        )  # fmt: skip
    return m


def _load_powers(ld: Load, v: dict[str, complex]) -> dict[str, complex]:
    """Per-conductor powers V_k conj(I_k) of a constant power load at solved voltages `v`."""
    cur = {p: 0j for p in PHASES}
    for part in ld.parts:
        if ld.connection == "Y":
            phs = part.phases
            for p in phs:
                cur[p] += (part.s / len(phs) / v[p]).conjugate()
        else:
            pairs = [("A", "B"), ("B", "C"), ("C", "A")] if len(part.phases) == 3 else [part.phases]
            for a, b in pairs:
                i = (part.s / len(pairs) / (v[a] - v[b])).conjugate()
                cur[a] += i
                cur[b] -= i
    return {p: v[p] * cur[p].conjugate() for p in ld.phases}


def solve(view: NetworkView, model: PpModel | None = None) -> LoadFlowResults:
    """Run pandapower ``runpp_3ph`` on `view` and return per-phase results keyed by CIM mRIDs."""
    pp = _pp()
    m = model or to_pandapower(view)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pp.runpp_3ph(m.net, tolerance_mva=1e-10, max_iteration=100)
    if not m.net.converged:
        raise RuntimeError(f"pandapower did not converge for {view.name!r}")
    res = LoadFlowResults(solver=f"pandapower {pp.__version__} (runpp_3ph)")
    rb = m.net.res_bus_3ph
    volts: dict[str, dict[str, complex]] = {}
    for mrid, b in m.bus.items():
        base = view.buses[mrid].v_nom / math.sqrt(3)
        volts[mrid] = {}
        for p in PHASES:
            lo = p.lower()
            v = cmath.rect(
                rb.at[b, f"vm_{lo}_pu"] * base, math.radians(rb.at[b, f"va_{lo}_degree"])
            )
            res.voltages[(mrid, p)] = volts[mrid][p] = v

    def put(term: str, table: Any, idx: int, suffix: str, sign: float = 1.0) -> None:
        for p in PHASES:
            lo = p.lower()
            s = complex(
                table.at[idx, f"p_{lo}_{suffix}_mw"], table.at[idx, f"q_{lo}_{suffix}_mvar"]
            )
            res.powers[(term, p)] = sign * s * 1e6

    rl = m.net.res_line_3ph
    for idx, (t1, t2) in m.lines.items():
        put(t1, rl, idx, "from")
        put(t2, rl, idx, "to")
    put(m.source_terminal, rl, m.source_line, "to")  # power from the source bus into the source
    rt = m.net.res_trafo_3ph
    for idx, (th, tl) in m.trafos.items():
        put(th, rt, idx, "hv")
        put(tl, rt, idx, "lv")
    for ld in m.loads:
        for p, s in _load_powers(ld, volts[ld.bus]).items():
            res.powers[(ld.terminal, p)] = s
    rs = m.net.res_shunt_3ph if "res_shunt_3ph" in m.net and len(m.net.res_shunt_3ph) else None
    for idx, term in m.shunts.items():
        bus = m.net.shunt.at[idx, "bus"]
        mrid = next(k for k, v in m.bus.items() if v == bus)
        if rs is not None and "p_a_mw" in rs:
            for p in PHASES:
                lo = p.lower()
                res.powers[(term, p)] = (
                    complex(rs.at[idx, f"p_{lo}_mw"], rs.at[idx, f"q_{lo}_mvar"]) * 1e6
                )
        else:  # constant admittance: S_k = |V_k|^2 conj(y)
            sh = next(s for s in view.shunts if s.terminal == term)
            y = sh.parts[0][1]
            for p in PHASES:
                res.powers[(term, p)] = abs(volts[mrid][p]) ** 2 * y.conjugate()
    return res
