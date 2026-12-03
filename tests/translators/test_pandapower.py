"""CIM -> pandapower, cross-checked against the OpenDSS translator.

OpenDSS is itself checked against independent numpy solvers (test_opendss*.py), so agreement here
validates the pandapower mapping: transposed sequence lines, the explicit source impedance, a Dyn11
transformer written LV-first with an off-neutral tap, an unbalanced wye load, a delta load and a
balanced capacitor.
"""

import math

import pytest

pytest.importorskip("pandapower")
pytest.importorskip("opendssdirect")

from cim100 import (
    ACLineSegment,
    BaseVoltage,
    ConnectivityNode,
    EnergyConsumer,
    EnergyConsumerPhase,
    EnergySource,
    LinearShuntCompensator,
    PhaseCode,
    PhaseShuntConnectionKind,
    PowerTransformer,
    PowerTransformerEnd,
    RatioTapChanger,
    SinglePhaseKind,
    Terminal,
    TopologicalNode,
    WindingConnection,
)
from cim100.translators import Unsupported, opendss
from cim100.translators import pandapower as pp_tr
from cim100.translators.compare import compare
from cim100.translators.network import build_view
from cim100.translators.topology import index_network
from tests.translators import test_opendss

HV, LV = 22_000.0, 415.0


def network():
    objs = []
    bvs = {u: BaseVoltage(mrid=f"bv{u:g}", nominal_voltage=u) for u in (HV, LV)}
    objs += bvs.values()
    tn, cn = {}, {}
    for n, u in (("S", HV), ("M", HV), ("L", LV), ("L2", LV)):
        tn[n] = TopologicalNode(mrid=f"tn-{n}", name=n, base_voltage=bvs[u])
        cn[n] = ConnectivityNode(mrid=f"cn-{n}", topological_node=tn[n])
        objs += [tn[n], cn[n]]

    def term(eq, i, n, phases=PhaseCode.ABC):
        objs.append(
            Terminal(mrid=f"{eq.mrid}.t{i}", sequence_number=i, phases=phases,
                     conducting_equipment=eq, connectivity_node=cn[n], topological_node=tn[n])
        )  # fmt: skip

    src = EnergySource(mrid="src", base_voltage=bvs[HV], nominal_voltage=HV,
                       voltage_magnitude=1.01 * HV, voltage_angle=math.radians(5.0),
                       r=0.3, x=2.0, r0=0.6, x0=5.0)  # fmt: skip
    objs.append(src)
    term(src, 1, "S")
    for name, a, b, u, (r, x, r0, x0, bch, b0) in (
        ("hvline", "S", "M", HV, (1.2, 1.8, 2.5, 6.0, 4e-5, 2e-5)),
        ("lvline", "L", "L2", LV, (0.01, 0.006, 0.03, 0.02, 0.0, 0.0)),
    ):
        ln = ACLineSegment(mrid=name, base_voltage=bvs[u], r=r, x=x, r0=r0, x0=x0, bch=bch,
                           b0ch=b0, gch=0.0, g0ch=0.0)  # fmt: skip
        objs.append(ln)
        term(ln, 1, a)
        term(ln, 2, b)
    tx = PowerTransformer(mrid="tx")
    objs.append(tx)
    zb = HV**2 / 1e6
    e1 = PowerTransformerEnd(mrid="tx.e1", power_transformer=tx, end_number=1, rated_u=LV,
                             rated_s=1e6, r=0.0, x=0.0, connection_kind=WindingConnection.Yn,
                             grounded=True, phase_angle_clock=0)  # fmt: skip
    e2 = PowerTransformerEnd(mrid="tx.e2", power_transformer=tx, end_number=2, rated_u=HV,
                             rated_s=1e6, r=0.01 * zb, x=0.05 * zb,
                             connection_kind=WindingConnection.D, phase_angle_clock=1)  # fmt: skip
    tap = RatioTapChanger(mrid="tap", transformer_end=e2, step=-2, neutral_step=0,
                          step_voltage_increment=2.5, control_enabled=False)  # fmt: skip
    objs += [e1, e2, tap]
    term(tx, 1, "L")
    term(tx, 2, "M")
    e1.terminal, e2.terminal = objs[-2], objs[-1]
    y = EnergyConsumer(
        mrid="yload", base_voltage=bvs[LV], phase_connection=PhaseShuntConnectionKind.Y
    )
    d = EnergyConsumer(
        mrid="dload", base_voltage=bvs[LV], phase_connection=PhaseShuntConnectionKind.D
    )
    objs += [y, d]
    for ec, parts in ((y, {"A": 60e3 + 20e3j, "B": 25e3 + 5e3j, "C": 40e3 + 12e3j}),
                      (d, {"A": 30e3 + 10e3j, "B": 15e3 + 0j})):  # fmt: skip
        for ph, s in parts.items():
            objs.append(EnergyConsumerPhase(energy_consumer=ec, phase=SinglePhaseKind(ph),
                                            p=s.real, q=s.imag))  # fmt: skip
    term(y, 1, "L2")
    term(d, 1, "L2")
    cap = LinearShuntCompensator(mrid="cap", base_voltage=bvs[LV], nom_u=LV, sections=1.0,
                                 b_per_section=100e3 / LV**2, g_per_section=0.0,
                                 phase_connection=PhaseShuntConnectionKind.Y)  # fmt: skip
    objs.append(cap)
    term(cap, 1, "L2")
    return objs


def test_pandapower_matches_opendss():
    objs = network()
    view = build_view(objs, "t")
    ref = opendss.solve(view)
    cand = pp_tr.solve(build_view(objs, "t"))
    c = compare(ref, cand, index_network(objs))
    assert c.passed, c.summary()
    assert c.stats[0].worst < 1e-6 and c.stats[2].compared >= 21


def test_unsupported_features_are_reported():
    with pytest.raises(Unsupported, match="sequence data"):
        pp_tr.to_pandapower(build_view(test_opendss.network(), "t"))


def _ends(objs):
    by = {o.mrid: o for o in objs if isinstance(o, PowerTransformerEnd)}
    return by["tx.e1"], by["tx.e2"]


@pytest.mark.parametrize(
    ("lv", "hv", "clock", "match"),
    [
        (WindingConnection.D, WindingConnection.Yn, 1, "vector group YnD"),  # YNd
        (WindingConnection.Yn, WindingConnection.Y, 0, "vector group YYn"),  # Yyn
        (WindingConnection.Yn, WindingConnection.D, 2, "even clock"),  # Dyn10 written as Dyn2
    ],
)
def test_unsupported_vector_groups(lv, hv, clock, match):
    objs = network()
    e1, e2 = _ends(objs)  # e1 = LV, e2 = HV
    e1.connection_kind, e2.connection_kind, e2.phase_angle_clock = lv, hv, clock
    with pytest.raises(Unsupported, match=match):
        pp_tr.to_pandapower(build_view(objs, "t"))


def test_yn_yn_and_source_nominal_other_than_bus_base():
    objs = network()
    _, e2 = _ends(objs)
    e2.connection_kind, e2.grounded, e2.phase_angle_clock = WindingConnection.Yn, True, 0
    (src,) = (o for o in objs if isinstance(o, EnergySource))
    src.nominal_voltage = 1.05 * HV  # only the bus base voltage defines per unit
    objs = _without_delta_load(objs)
    ref = opendss.solve(build_view(objs, "t"))
    c = compare(ref, pp_tr.solve(build_view(objs, "t")), index_network(objs))
    assert c.passed, c.summary()
    assert c.stats[0].worst < 1e-6


def _without_delta_load(objs):
    for o in objs:
        if isinstance(o, EnergyConsumer) and o.mrid == "dload":
            o.in_service = False
    return objs
