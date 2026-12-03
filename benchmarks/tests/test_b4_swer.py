"""B4 SWER feeder: physical checks on the OpenDSS reference beyond the generic suite tests."""

import pytest

pytest.importorskip("opendssdirect")

from cim100.translators.results import terminal_currents
from cim100.translators.topology import index_network

from cim100_benchmarks import suite


@pytest.fixture(scope="module")
def solved():
    net = suite.read_network("b4")
    idx = index_network(net)
    ref = suite.read_reference("b4", net)
    by_name = {v: k for k, v in idx.names.items()}
    return ref, idx, by_name, terminal_currents(ref, idx.terminal_nodes)


@pytest.mark.parametrize(("iso", "phases"), [("ISO1", "BC"), ("ISO2", "AB")])
def test_isolating_transformer_draws_equal_and_opposite_currents(solved, iso, phases):
    """A winding between two phases carries one current: in on one phase, out on the other."""
    _, _, by_name, cur = solved
    t = by_name[f"{iso}.t1"]
    i1, i2 = (cur[(t, p)] for p in phases)
    assert abs(i1) > 1.0
    assert abs(i1 + i2) < 1e-5 * abs(i1)  # currents are derived from S/V (solver tolerance)


def test_swer_current_continuity_and_tap(solved):
    """SWER current leaving the isolating transformer equals the line current (single conductor)
    and the SWER secondary voltage is the 12.7 kV system scaled by the +5 % tap."""
    ref, idx, by_name, cur = solved
    i_tx = cur[(by_name["ISO1.t2"], "A")]
    i_line = cur[(by_name["S1.00-S1.01.t1"], "A")]
    assert abs(i_tx + i_line) < 1e-5 * abs(i_line)
    v = abs(ref.voltages[(by_name["S1.00"], "A")]) / idx.v_base[by_name["S1.00"]]
    assert 1.03 < v < 1.08
