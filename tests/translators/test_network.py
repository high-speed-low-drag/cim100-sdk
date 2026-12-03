"""build_view refuses data it cannot represent instead of silently ignoring it."""

import pytest

from cim100 import (
    ACLineSegment,
    BaseFrequency,
    ConnectivityNode,
    PhaseCode,
    PowerTransformerEnd,
    RatioTapChanger,
    Switch,
    Terminal,
    TopologicalNode,
)
from cim100.translators import Unsupported
from cim100.translators.network import build_view
from tests.translators import test_opendss, test_opendss_transformer


def _line(objs, name):
    return next(o for o in objs if isinstance(o, ACLineSegment) and o.mrid == name)


def test_valid_networks_build():
    v = build_view(test_opendss.network())
    assert v.frequency == 50.0 and len(v.lines) == 2
    assert build_view([*test_opendss.network(), BaseFrequency(frequency=60.0)]).frequency == 60.0


def test_missing_sequence_number_raises():
    objs = test_opendss.network()
    for p in _line(objs, "L1").ac_line_segment_phases:
        p.sequence_number = None
    with pytest.raises(Unsupported, match="sequenceNumber"):
        build_view(objs)


def test_permuted_sequence_numbers_reorder_matrix():
    objs = test_opendss.network()
    ln = _line(objs, "L1")
    base = build_view(objs).lines[0].z
    order = {"A": 2, "B": 3, "C": 1}  # rows of the impedance data are now C, A, B
    for p in ln.ac_line_segment_phases:
        p.sequence_number = order[p.phase.value]
    z = build_view(objs).lines[0].z
    perm = [1, 2, 0]  # matrix index of A, B, C in the data
    assert z[0][1] == base[perm[0]][perm[1]] and z[2][2] == base[perm[2]][perm[2]]


def test_missing_diagonal_raises():
    objs = test_opendss.network()
    pli = _line(objs, "L1").per_length_impedance
    diag = next(d for d in pli.phase_impedance_data if d.row == 2 and d.column == 2)
    diag.phase_impedance = None
    with pytest.raises(Unsupported, match="diagonal"):
        build_view(objs)


def test_closed_switch_across_nodes_raises():
    objs = test_opendss.network()
    tn_x = TopologicalNode(mrid="tn-x", base_voltage=objs[0])
    cn_x = ConnectivityNode(mrid="cn-x", topological_node=tn_x)
    sw = Switch(mrid="sw", normal_open=False)
    ts = [
        Terminal(
            mrid=f"sw.t{i}",
            conducting_equipment=sw,
            topological_node=tn,
            connectivity_node=cn,
            sequence_number=i,
            phases=PhaseCode.ABC,
        )
        for i, (tn, cn) in enumerate(((objs[5], objs[6]), (tn_x, cn_x)), start=1)
    ]
    objs += [tn_x, cn_x, sw, *ts]
    with pytest.raises(Unsupported, match="closed switch"):
        build_view(objs)
    sw.normal_open = True  # open: fine (tn-x has no equipment, so it is not a bus)
    build_view(objs)


def test_island_raises():
    objs = test_opendss.network()
    _line(objs, "L1").in_service = False
    with pytest.raises(Unsupported, match="not connected to the source"):
        build_view(objs)


@pytest.mark.parametrize(
    "change, match",
    [
        (lambda e: setattr(e, "b", 1e-6), "magnetising"),
        (lambda e: setattr(e, "x0", 99.0), "zero-sequence"),
        (lambda e: setattr(e, "rground", 5.0), "grounding impedance"),
        (
            lambda e: RatioTapChanger(
                transformer_end=e,
                step=2,
                neutral_step=0,
                step_voltage_increment=1.0,
                control_enabled=True,
            ),
            "tap control",
        ),
    ],
)
def test_transformer_data_not_ignored(change, match):
    objs = test_opendss_transformer.network(True, True)
    end = next(o for o in objs if isinstance(o, PowerTransformerEnd) and o.end_number == 2)
    change(end)
    with pytest.raises(Unsupported, match=match):
        build_view(objs)


def test_fixed_tap_ratio():
    objs = test_opendss_transformer.network(True, True)
    end = next(o for o in objs if isinstance(o, PowerTransformerEnd) and o.end_number == 2)
    RatioTapChanger(
        transformer_end=end,
        step=4,
        neutral_step=0,
        step_voltage_increment=0.625,
        control_enabled=False,
    )
    w2 = build_view(objs).transformers[0].windings[1]
    assert w2.tap == pytest.approx(1.025)


def test_ungrounded_unbalanced_load_raises():
    objs = test_opendss.network()
    load = next(o for o in objs if getattr(o, "mrid", "") == "load-N1")
    load.grounded = False
    with pytest.raises(Unsupported, match="ungrounded"):
        build_view(objs)


def test_disconnected_terminal_raises():
    objs = test_opendss.network()
    t = next(o for o in objs if getattr(o, "mrid", "") == "L2.t2")
    t.connected = False
    with pytest.raises(Unsupported, match="disconnected"):
        build_view(objs)


def test_duplicate_shunt_phases_are_unsupported():
    from cim100 import LinearShuntCompensator, LinearShuntCompensatorPhase, SinglePhaseKind
    from tests.translators import test_pandapower

    objs = test_pandapower.network()
    (cap,) = (o for o in objs if isinstance(o, LinearShuntCompensator))
    for _ in range(2):
        objs.append(LinearShuntCompensatorPhase(shunt_compensator=cap, phase=SinglePhaseKind.A,
                                                sections=1.0, b_per_section=1e-3))  # fmt: skip
    with pytest.raises(Unsupported, match="two shunt phases"):
        build_view(objs, "t")


def test_missing_sections_or_load_values_are_unsupported():
    from cim100 import EnergyConsumer, LinearShuntCompensator
    from tests.translators import test_pandapower

    objs = test_pandapower.network()
    (cap,) = (o for o in objs if isinstance(o, LinearShuntCompensator))
    cap.sections = None
    with pytest.raises(Unsupported, match="no sections"):
        build_view(objs, "t")
    objs = test_pandapower.network()
    ld = next(o for o in objs if isinstance(o, EnergyConsumer) and o.mrid == "yload")
    for ph in list(ld.energy_consumer_phase):
        ph.p = ph.q = None
    with pytest.raises(Unsupported, match="no p/q"):
        build_view(objs, "t")
