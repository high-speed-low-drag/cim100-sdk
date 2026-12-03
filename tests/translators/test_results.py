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
        Terminal(mrid=f"line.t{i}", sequence_number=i, phases=PhaseCode.ABC,
                 conducting_equipment=line, connectivity_node=cn[i - 1],
                 topological_node=tn[i - 1])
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
    assert "SvVoltage.phase" in text and "#_tn1" in text and "solver.name" in text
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
    volts = [o for o in svs if isinstance(o, SvVoltage)]
    assert [(o.topological_node.mrid, o.phase.value) for o in volts][:3] == [
        ("tn1", "A"), ("tn1", "B"), ("tn1", "C")]
    assert volts[1].angle == pytest.approx(-120.0)
    with pytest.raises(ValueError, match="unknown phase"):
        to_sv_objects(LoadFlowResults(voltages={("tn1", "X"): 1}), idx.nodes, idx.terminals)


def test_index_v_base_and_override():
    idx = index_network(network(), v_base_override={"tn2": 12700.0})
    assert idx.v_base["tn1"] == pytest.approx(11000 / math.sqrt(3))
    assert idx.v_base["tn2"] == 12700.0
    assert idx.terminal_nodes == {"line.t1": "tn1", "line.t2": "tn2"}
