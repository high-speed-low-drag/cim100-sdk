import cmath
import io
import math

import pytest

from cim100 import (
    ACLineSegment,
    BaseVoltage,
    ConnectivityNode,
    PhaseCode,
    SvVoltage,
    Terminal,
    TopologicalNode,
)
from cim100.serialization import read_cimxml, to_cimxml_string
from cim100.translators.results import (
    LoadFlowResults,
    read_results,
    terminal_currents,
    to_sv_objects,
    write_results,
)
from cim100.translators.topology import index_network


def network():
    """Two nodes joined by one line; returns the object list."""
    bv = BaseVoltage(mrid="bv", nominal_voltage=11000.0)
    tn = [TopologicalNode(mrid=f"tn{i}", base_voltage=bv) for i in (1, 2)]
    cn = [ConnectivityNode(mrid=f"cn{i}", topological_node=tn[i - 1]) for i in (1, 2)]
    line = ACLineSegment(mrid="line", base_voltage=bv, r=1.0, x=2.0)
    ts = [
        Terminal(
            mrid=f"line.t{i}",
            sequence_number=i,
            phases=PhaseCode.ABC,
            conducting_equipment=line,
            connectivity_node=cn[i - 1],
            topological_node=tn[i - 1],
        )
        for i in (1, 2)
    ]
    return [bv, *tn, *cn, line, *ts]


def results():
    r = LoadFlowResults(solver="test", info={"iterations": "3"})
    for i, (ph, ang) in enumerate((("A", 0.0), ("B", -120.0), ("C", 120.0))):
        r.voltages[("tn1", ph)] = cmath.rect(6350.85, math.radians(ang))
        r.voltages[("tn2", ph)] = cmath.rect(6300.0 + i, math.radians(ang - 0.3))
        r.powers[("line.t1", ph)] = complex(100e3, 30e3 + i)
        r.powers[("line.t2", ph)] = complex(-99e3, -29e3)
    return r


def test_currents_are_conj_s_over_v():
    r = results()
    idx = index_network(network())
    cur = terminal_currents(r, idx.terminal_nodes)
    i = cur[("line.t1", "B")]
    assert i == pytest.approx((r.powers[("line.t1", "B")] / r.voltages[("tn1", "B")]).conjugate())
    # Power recomputed from V and I matches what was stored.
    assert r.voltages[("tn1", "B")] * i.conjugate() == pytest.approx(r.powers[("line.t1", "B")])


def test_currents_skip_missing_voltage():
    r = results()
    del r.voltages[("tn2", "C")]
    cur = terminal_currents(r, index_network(network()).terminal_nodes)
    assert ("line.t2", "C") not in cur and ("line.t2", "A") in cur


def test_round_trip_through_cimxml_exact():
    net_objs = network()
    net_doc = read_cimxml(io.StringIO(to_cimxml_string(net_objs)))
    buf = io.BytesIO()
    write_results(results(), net_doc, buf)
    # Writing leaves the network untouched.
    assert all(not tn.sv_voltage for tn in net_doc.objects if isinstance(tn, TopologicalNode))
    text = buf.getvalue().decode()
    assert "SvVoltage.phase" in text and "#_tn1" in text and "solver=test; iterations=3" in text
    back = read_results(io.BytesIO(buf.getvalue()), net_doc)
    ref = results()
    assert back.solver == "test" and back.info == {"iterations": "3"}
    assert back.powers == ref.powers
    for k, v in ref.voltages.items():  # polar <-> rectangular: equal to rounding
        assert back.voltages[k] == pytest.approx(v, rel=1e-14, abs=1e-9)
    assert all(not tn.sv_voltage for tn in net_doc.objects if isinstance(tn, TopologicalNode))


def test_read_results_rejects_unknown_references():
    buf = io.BytesIO()
    write_results(results(), network(), buf)
    other = network()[:3]  # no terminals
    with pytest.raises(ValueError, match="not found in the network"):
        read_results(io.BytesIO(buf.getvalue()), other)


def test_sv_objects_deterministic_and_phased():
    objs = network()
    idx = index_network(objs)
    svs = to_sv_objects(results(), idx.nodes, idx.terminals)
    volts = [o for o in svs if isinstance(o, SvVoltage) and o.phase is not None]
    assert [(o.topological_node.mrid, o.phase.value) for o in volts][:3] == [
        ("tn1", "A"),
        ("tn1", "B"),
        ("tn1", "C"),
    ]
    assert volts[1].angle == pytest.approx(-120.0)
    with pytest.raises(ValueError, match="unknown phase"):
        to_sv_objects(LoadFlowResults(voltages={("tn1", "X"): 1}), idx.nodes, idx.terminals)


def test_index_v_base_and_override():
    idx = index_network(network(), v_base_override={"tn2": 12700.0})
    assert idx.v_base["tn1"] == pytest.approx(11000 / math.sqrt(3))
    assert idx.v_base["tn2"] == 12700.0
    assert idx.terminal_nodes == {"line.t1": "tn1", "line.t2": "tn2"}


def test_delta_load_line_currents_recovered():
    """Per-conductor S = V_k conj(I_k) of a delta load gives back the line currents exactly."""
    v = {p: cmath.rect(6350.0, math.radians(a)) for p, a in (("A", 0), ("B", -120), ("C", 120))}
    z = complex(500.0, 200.0)  # one delta branch AB only
    i_ab = (v["A"] - v["B"]) / z
    lines = {"A": i_ab, "B": -i_ab}
    r = LoadFlowResults()
    for p in "ABC":
        r.voltages[("tn1", p)] = v[p]
    for p, i in lines.items():
        r.powers[("line.t1", p)] = v[p] * i.conjugate()
    cur = terminal_currents(r, {"line.t1": "tn1"})
    assert cur[("line.t1", "A")] == pytest.approx(i_ab)
    assert cur[("line.t1", "B")] == pytest.approx(-i_ab)
    # The branch power S_ab is not the per-conductor form: using it would give a wrong current.
    s_ab = (v["A"] - v["B"]) * i_ab.conjugate()
    assert abs((s_ab / v["A"]).conjugate() - i_ab) > 0.1 * abs(i_ab)


def test_neutral_powers_ignored_for_currents():
    r = results()
    r.powers[("line.t1", "N")] = 1 + 1j
    assert ("line.t1", "N") not in terminal_currents(r, {"line.t1": "tn1"})


def test_incomplete_and_duplicate_state_variables():
    from cim100 import SinglePhaseKind, SvPowerFlow
    from cim100.translators.results import from_sv_objects

    objs = network()
    tn1, t1 = objs[1], objs[-2]
    res = from_sv_objects(
        [
            SvVoltage(v=1.0, phase=SinglePhaseKind.A, topological_node=tn1),  # no angle
            SvPowerFlow(p=1.0, phase=SinglePhaseKind.A, terminal=t1),  # no q
        ]
    )
    assert res.voltages == {} and res.powers == {}
    dup = [
        SvVoltage(v=1.0, angle=0.0, phase=SinglePhaseKind.A, topological_node=tn1) for _ in range(2)
    ]
    with pytest.raises(ValueError, match="two SvVoltage"):
        from_sv_objects(dup)


def test_written_results_are_byte_identical():
    a, b = io.BytesIO(), io.BytesIO()
    write_results(results(), network(), a)
    write_results(results(), network(), b)
    assert a.getvalue() == b.getvalue()



def test_cgmes_summary_records():
    """Three-phase nodes/terminals also get phase-less CGMES SV: sqrt(3)|V1| and total S."""
    from cim100 import SvPowerFlow
    from cim100.translators.results import from_sv_objects

    idx = index_network(network())
    res = results()
    svs = to_sv_objects(res, idx.nodes, idx.terminals)
    summ_v = [o for o in svs if isinstance(o, SvVoltage) and o.phase is None]
    summ_p = [o for o in svs if isinstance(o, SvPowerFlow) and o.phase is None]
    three = {n for n, _ in res.voltages if all((n, p) in res.voltages for p in "ABC")}
    assert {o.topological_node.mrid for o in summ_v} == three
    v1 = summ_v[0]
    assert v1.v == pytest.approx(6350.85 * math.sqrt(3)) and v1.angle == pytest.approx(0.0)
    for o in summ_p:
        t = o.terminal.mrid
        tot = sum(res.powers[(t, p)] for p in "ABC")
        assert (o.p, o.q) == pytest.approx((tot.real, tot.imag))
    plain = to_sv_objects(res, idx.nodes, idx.terminals, cgmes_summary=False)
    assert from_sv_objects(svs) == from_sv_objects(plain)
