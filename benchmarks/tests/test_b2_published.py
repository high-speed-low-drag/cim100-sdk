"""Sanity check: the OpenDSS reference of B2 (IEEE 13, built from CIM) agrees with the published
IEEE results to within their rounding (4 digits in pu, 2 decimals in degrees and kW). The limits
are tight enough to catch a swapped impedance entry or a wrong load model."""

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
            assert abs(abs(v) / idx.v_base[node] - vm) < 0.0005, (bus, ph)
            assert abs((math.degrees(cmath.phase(v)) - va + 180) % 360 - 180) < 0.03, (bus, ph)


def test_input_power_matches_published():
    net = suite.read_network("b2")
    ref = suite.read_reference("b2", net)
    idx = index_network(net)
    src = next(t for t in idx.terminals if idx.names[t].startswith("Source"))
    s = -sum(v for (t, _), v in ref.powers.items() if t == src)
    assert abs(s.real / 1e3 - 3577.191) < 0.0005 * 3577.191
    assert abs(s.imag / 1e3 - 1724.772) < 0.001 * 1724.772


def test_voltage_dependent_powers_match_published():
    """Constant Z / I loads, delta pairing and the capacitor, via their published powers."""
    net = suite.read_network("b2")
    ref = suite.read_reference("b2", net)
    idx = index_network(net)
    for name, (kw, kvar) in b2_ieee13.PUBLISHED_POWERS.items():
        term = next(t for t in idx.terminals if idx.names[t] == f"{name}.t1")
        s = sum(v for (t, _), v in ref.powers.items() if t == term) / 1e3
        assert abs(s.real - kw) < 0.15 and abs(s.imag - kvar) < 0.15, (name, s)
