"""CIM -> OpenDSS translator, checked against an independent nodal solver (numpy).

The test network has an unbalanced phase-matrix line and Y, single-phase and delta loads, so a
mistake in the matrix, capacitance, kV or connection mapping shows up as a voltage difference.
"""

import math

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("opendssdirect")

from cim100 import (
    ACLineSegment,
    ACLineSegmentPhase,
    BaseVoltage,
    ConnectivityNode,
    EnergyConsumer,
    EnergyConsumerPhase,
    EnergySource,
    PerLengthPhaseImpedance,
    PhaseCode,
    PhaseImpedanceData,
    PhaseShuntConnectionKind,
    SinglePhaseKind,
    Terminal,
    TopologicalNode,
)
from cim100.translators import opendss
from cim100.translators.network import build_view, seq_to_phase
from cim100.translators.topology import index_network

V_LL = 11_000.0
F = 50.0
# Unbalanced (untransposed) per-metre phase matrix, ohm/m and S/m.
R = [[0.40e-3, 0.10e-3, 0.09e-3], [0.10e-3, 0.41e-3, 0.11e-3], [0.09e-3, 0.11e-3, 0.39e-3]]
X = [[0.80e-3, 0.35e-3, 0.30e-3], [0.35e-3, 0.78e-3, 0.38e-3], [0.30e-3, 0.38e-3, 0.82e-3]]
B = [[4.0e-9, -1.0e-9, -0.8e-9], [-1.0e-9, 4.2e-9, -1.1e-9], [-0.8e-9, -1.1e-9, 4.1e-9]]
LENGTHS = {"L1": 2000.0, "L2": 1500.0}
Z1, Z0 = complex(0.1, 0.8), complex(0.2, 2.0)
LOADS = {  # bus: (connection, {phase: S VA})
    "N1": ("Y", {"A": 300e3 + 100e3j, "B": 150e3 + 40e3j}),
    "N2": ("D", {"A": 200e3 + 80e3j, "C": 120e3 + 30e3j}),  # A = AB, C = CA
}


def network():
    objs = []
    bv = BaseVoltage(mrid="bv", nominal_voltage=V_LL)
    objs.append(bv)
    tn, cn = {}, {}
    for n in ("S", "N1", "N2"):
        tn[n] = TopologicalNode(mrid=f"tn-{n}", name=n, base_voltage=bv)
        cn[n] = ConnectivityNode(mrid=f"cn-{n}", topological_node=tn[n])
        objs += [tn[n], cn[n]]

    def term(eq, i, n):
        t = Terminal(
            mrid=f"{eq.mrid}.t{i}",
            sequence_number=i,
            phases=PhaseCode.ABC,
            conducting_equipment=eq,
            connectivity_node=cn[n],
            topological_node=tn[n],
        )
        objs.append(t)

    src = EnergySource(
        mrid="src",
        base_voltage=bv,
        nominal_voltage=V_LL,
        voltage_magnitude=V_LL,
        voltage_angle=0.0,
        r=Z1.real,
        x=Z1.imag,
        r0=Z0.real,
        x0=Z0.imag,
    )
    objs.append(src)
    term(src, 1, "S")
    pli = PerLengthPhaseImpedance(mrid="pli", conductor_count=3)
    objs.append(pli)
    for i in range(3):
        for j in range(i + 1):
            objs.append(
                PhaseImpedanceData(
                    phase_impedance=pli, row=i + 1, column=j + 1, r=R[i][j], x=X[i][j], b=B[i][j]
                )
            )
    for name, (a, b) in {"L1": ("S", "N1"), "L2": ("N1", "N2")}.items():
        ln = ACLineSegment(
            mrid=name, base_voltage=bv, length=LENGTHS[name], per_length_impedance=pli
        )
        objs.append(ln)
        for k, ph in enumerate("ABC"):
            objs.append(
                ACLineSegmentPhase(
                    ac_line_segment=ln, phase=SinglePhaseKind(ph), sequence_number=k + 1
                )
            )
        term(ln, 1, a)
        term(ln, 2, b)
    for bus, (conn, parts) in LOADS.items():
        ec = EnergyConsumer(
            mrid=f"load-{bus}", base_voltage=bv, phase_connection=PhaseShuntConnectionKind(conn)
        )
        objs.append(ec)
        for ph, s in parts.items():
            objs.append(
                EnergyConsumerPhase(
                    energy_consumer=ec, phase=SinglePhaseKind(ph), p=s.real, q=s.imag
                )
            )
        term(ec, 1, bus)
    return objs


def independent_solve():
    """Fixed-point nodal solve of the same network, written straight from the data above."""
    zs = np.array(seq_to_phase(Z1, Z0))
    zl = {k: (np.array(R) + 1j * np.array(X)) * L for k, L in LENGTHS.items()}
    yl = {k: 1j * np.array(B) * L for k, L in LENGTHS.items()}
    n = 9  # nodes S, N1, N2 x phases
    Y = np.zeros((n, n), complex)

    def add_series(i, j, z):
        y = np.linalg.inv(z)
        a, b = slice(3 * i, 3 * i + 3), slice(3 * j, 3 * j + 3)
        Y[a, a] += y
        Y[b, b] += y
        Y[a, b] -= y
        Y[b, a] -= y

    def add_shunt(i, y):
        a = slice(3 * i, 3 * i + 3)
        Y[a, a] += y

    add_shunt(0, np.linalg.inv(zs))  # source impedance to the ideal emf (Norton form)
    for k, (i, j) in {"L1": (0, 1), "L2": (1, 2)}.items():
        add_series(i, j, zl[k])
        add_shunt(i, yl[k] / 2)
        add_shunt(j, yl[k] / 2)
    e = V_LL / math.sqrt(3) * np.exp(1j * np.radians([0, -120, 120]))
    i_src = np.zeros(n, complex)
    i_src[:3] = np.linalg.inv(zs) @ e
    v = np.concatenate([e, e, e])
    idx = {"A": 0, "B": 1, "C": 2}
    pair = {"A": ("A", "B"), "B": ("B", "C"), "C": ("C", "A")}
    for _ in range(200):
        inj = i_src.copy()
        for bus_i, (conn, parts) in zip((1, 2), LOADS.values(), strict=True):
            for ph, s in parts.items():
                if conn == "Y":
                    k = 3 * bus_i + idx[ph]
                    inj[k] -= np.conj(s / v[k])
                else:
                    a, b = (3 * bus_i + idx[p] for p in pair[ph])
                    i = np.conj(s / (v[a] - v[b]))
                    inj[a] -= i
                    inj[b] += i
        v_new = np.linalg.solve(Y, inj)
        if np.max(np.abs(v_new - v)) < 1e-9:
            v = v_new
            break
        v = v_new
    else:  # pragma: no cover
        raise AssertionError("independent solver did not converge")
    return {
        (f"tn-{bus}", ph): v[3 * i + idx[ph]]
        for i, bus in enumerate(("S", "N1", "N2"))
        for ph in "ABC"
    }


def test_opendss_matches_independent_solver():
    objs = network()
    view = build_view(objs, "t")
    res = opendss.solve(view)
    ref = independent_solve()
    vb = V_LL / math.sqrt(3)
    for key, v in ref.items():
        assert abs(res.voltages[key] - v) / vb < 1e-7, key


def test_kcl_and_delta_currents():
    objs = network()
    view = build_view(objs, "t")
    res = opendss.solve(view)
    idx = index_network(objs)
    # Every bus balances: the powers into all equipment at a node sum to zero, per phase.
    for node in idx.nodes:
        for ph in "ABC":
            s = sum(
                p for (t, q), p in res.powers.items() if q == ph and idx.terminal_nodes[t] == node
            )
            assert abs(s) < 1e-3, (node, ph, s)
    # The delta load at N2 (branches AB and CA): line currents from the per-conductor powers.
    from cim100.translators.results import terminal_currents

    cur = terminal_currents(res, idx.terminal_nodes)
    v = {p: res.voltages[("tn-N2", p)] for p in "ABC"}
    i_ab = (LOADS["N2"][1]["A"] / (v["A"] - v["B"])).conjugate()
    i_ca = (LOADS["N2"][1]["C"] / (v["C"] - v["A"])).conjugate()
    assert cur[("load-N2.t1", "A")] == pytest.approx(i_ab - i_ca, rel=1e-6)
    assert cur[("load-N2.t1", "B")] == pytest.approx(-i_ab, rel=1e-6)
    assert cur[("load-N2.t1", "C")] == pytest.approx(i_ca, rel=1e-6)


def test_script_is_deterministic_text():
    a = opendss.to_dss(build_view(network(), "t")).script
    b = opendss.to_dss(build_view(network(), "t")).script
    assert a == b and "rmatrix=[" in a and "conn=delta" in a
