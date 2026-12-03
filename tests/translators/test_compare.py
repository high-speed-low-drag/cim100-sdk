import cmath
import copy
import math

from cim100.translators.compare import Tolerances, angle_diff, compare
from cim100.translators.topology import index_network
from tests.translators.test_results import network, results


def test_identical_results_pass():
    idx = index_network(network())
    c = compare(results(), results(), idx)
    assert c.passed and not c.missing
    assert [s.compared for s in c.stats] == [6, 6, 6, 6]
    assert "PASS" in c.summary()


def _scaled(key, factor=1.0, dang=0.0):
    r = results()
    r.voltages[key] = r.voltages[key] * factor * cmath.rect(1, math.radians(dang))
    return r


def test_voltage_magnitude_limit():
    idx = index_network(network())
    vb = idx.v_base["tn2"]
    v = abs(results().voltages[("tn2", "B")])
    ok = _scaled(("tn2", "B"), 1 + 0.9e-4 * vb / v)
    bad = _scaled(("tn2", "B"), 1 + 1.1e-4 * vb / v)
    assert compare(results(), ok, idx).stats[0].failed == 0
    c = compare(results(), bad, idx)
    assert c.stats[0].failed == 1 and c.stats[0].worst_key == ("tn2", "B") and not c.passed


def test_voltage_angle_limit_and_wrap():
    idx = index_network(network())
    assert compare(results(), _scaled(("tn1", "C"), dang=0.04), idx).passed
    c = compare(results(), _scaled(("tn1", "C"), dang=0.06), idx)
    assert c.stats[1].failed == 1
    assert angle_diff(179.99, -179.99) < 0.03


def test_current_limits():
    idx = index_network(network())
    cand = results()
    cand.powers[("line.t1", "A")] *= 1.006  # current magnitude +0.6 %
    c = compare(results(), cand, idx)
    assert [s.failed for s in c.stats] == [0, 0, 1, 0]
    loose = compare(results(), cand, idx, Tolerances(i_mag_rel=0.01))
    assert loose.passed


def test_missing_values_fail_and_extra_counted():
    idx = index_network(network())
    cand = copy.deepcopy(results())
    del cand.voltages[("tn2", "A")]  # also removes the derived current at line.t2 A
    cand.voltages[("tn9", "A")] = 1.0
    c = compare(results(), cand, idx)
    assert not c.passed
    assert c.missing == ["voltage tn2.A", "current line.t2.A"]
    assert c.extra == 1
    assert "Missing from candidate (2)" in c.summary()


def test_empty_reference_does_not_pass():
    from cim100.translators.results import LoadFlowResults

    idx = index_network(network())
    c = compare(LoadFlowResults(), results(), idx)
    assert not c.passed and "No data" in c.summary()


def test_node_without_base_is_reported():
    idx = index_network(network())
    del idx.v_base["tn2"]
    c = compare(results(), results(), idx)
    assert "base voltage of node tn2" in c.missing and not c.passed


def test_voltage_angle_ignored_at_dead_node():
    idx = index_network(network())
    ref, cand = results(), results()
    for r in (ref, cand):
        r.voltages[("tn2", "C")] = 1e-3
    cand.voltages[("tn2", "C")] = -1e-3  # 180 deg off, but |V| is ~0
    c = compare(ref, cand, idx)
    assert c.stats[1].failed == 0
