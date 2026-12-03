"""Sanity check: the OpenDSS reference of B2 (IEEE 13, built from CIM) agrees with the published
IEEE results. These come from another program, are rounded to 4 digits, and treat the
distributed load 632-671 differently, so the limits are looser than the benchmark tolerances."""

import cmath
import math

from cim100.translators.topology import index_network

from cim100_benchmarks import suite
from cim100_benchmarks.feeders import b2_ieee13


def test_reference_matches_published_ieee13():
    net = suite.read_network("b2")
    ref = suite.read_reference("b2", net)
    idx = index_network(net)
    by_name = {idx.names[m]: m for m in idx.nodes}
    for bus, phases in b2_ieee13.PUBLISHED_VOLTAGES.items():
        node = by_name["671" if bus == "692" else bus]
        for ph, (vm, va) in phases.items():
            v = ref.voltages[(node, ph)]
            assert abs(abs(v) / idx.v_base[node] - vm) < 0.002, (bus, ph)
            assert abs((math.degrees(cmath.phase(v)) - va + 180) % 360 - 180) < 0.1, (bus, ph)


def test_input_power_matches_published():
    net = suite.read_network("b2")
    ref = suite.read_reference("b2", net)
    idx = index_network(net)
    src = next(t for t in idx.terminals if idx.names[t].startswith("Source"))
    s = -sum(v for (t, _), v in ref.powers.items() if t == src)
    assert abs(s.real / 1e3 - 3577.191) < 0.001 * 3577.191
    assert abs(s.imag / 1e3 - 1724.772) < 0.005 * 1724.772
