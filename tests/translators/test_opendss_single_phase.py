"""Single-phase transformers and shunt reactors, CIM -> OpenDSS, against a hand-built numpy model.

The transformer is a SWER-style isolating unit: its HV winding sits between two phases of a
three-phase network (CIM: connectionKind I, terminal phases BC or AB; OpenDSS: ``bus.2.3``), its
LV winding between phase A and ground. Shunt reactors (negative bPerSection) are on both sides.
"""

import math

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("opendssdirect")

from cim100 import (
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
from cim100.translators import opendss
from cim100.translators.network import build_view, seq_to_phase

HV, LV_BASE, LV_RATED, S = 22_000.0, 22_000.0, 22_000.0 / math.sqrt(3), 200e3
Z_PU = 0.04 / math.sqrt(10) * complex(1, 3)
Z1, Z0 = complex(1.5, 6.0), complex(2.0, 8.0)
LOAD = 120e3 + 40e3j
Q_HV, Q_LV = 300e3, 20e3  # reactor ratings (three-phase total at HV, single-phase at LV)


def network(hv_phases: str, tap_steps: int = 0):
    objs = []
    bv = BaseVoltage(mrid="bv", nominal_voltage=HV)
    objs.append(bv)
    tn, cn = {}, {}
    for n in ("H", "L"):
        tn[n] = TopologicalNode(mrid=f"tn-{n}", base_voltage=bv)
        cn[n] = ConnectivityNode(mrid=f"cn-{n}", topological_node=tn[n])
        objs += [tn[n], cn[n]]

    def term(eq, i, n, phases):
        t = Terminal(mrid=f"{eq.mrid}.t{i}", sequence_number=i, phases=phases,
                     conducting_equipment=eq, connectivity_node=cn[n], topological_node=tn[n])
        objs.append(t)
        return t  # fmt: skip

    src = EnergySource(mrid="src", base_voltage=bv, nominal_voltage=HV, voltage_magnitude=HV,
                       voltage_angle=0.0, r=Z1.real, x=Z1.imag, r0=Z0.real, x0=Z0.imag)
    objs.append(src)
    term(src, 1, "H", PhaseCode.ABC)  # fmt: skip
    tx = PowerTransformer(mrid="tx")
    objs.append(tx)
    zb = HV**2 / S
    for k, (n, u, ph, z) in enumerate(
        (("H", HV, PhaseCode(hv_phases), Z_PU * zb), ("L", LV_RATED, PhaseCode.A, 0j)), start=1
    ):
        objs.append(
            PowerTransformerEnd(mrid=f"tx.e{k}", power_transformer=tx, end_number=k, rated_u=u,
                                rated_s=S, r=z.real, x=z.imag, phase_angle_clock=0,
                                connection_kind=WindingConnection.I, grounded=True,
                                terminal=term(tx, k, n, ph))
        )  # fmt: skip
    if tap_steps:  # on the LV (SWER) winding, 2.5 % per step
        objs.append(RatioTapChanger(mrid="tap", transformer_end=objs[-1], step=float(tap_steps),
                                    neutral_step=0, step_voltage_increment=2.5,
                                    control_enabled=False))  # fmt: skip
    ec = EnergyConsumer(mrid="load", base_voltage=bv, phase_connection=PhaseShuntConnectionKind.Y)
    objs += [ec, EnergyConsumerPhase(energy_consumer=ec, phase=SinglePhaseKind.A, p=LOAD.real,
                                     q=LOAD.imag)]  # fmt: skip
    term(ec, 1, "L", PhaseCode.A)
    for name, n, ph, b in (("rh", "H", PhaseCode.ABC, -Q_HV / HV**2),
                           ("rl", "L", PhaseCode.A, -Q_LV / LV_RATED**2)):  # fmt: skip
        sh = LinearShuntCompensator(mrid=name, base_voltage=bv, nom_u=HV, sections=1.0,
                                    b_per_section=b, g_per_section=0.0, grounded=True,
                                    phase_connection=PhaseShuntConnectionKind.Y)  # fmt: skip
        objs.append(sh)
        term(sh, 1, n, ph)
    return objs


def numpy_solve(hv_phases: str, tap: float = 1.0):
    """Nodes 0-2 HV A, B, C; node 3 the SWER conductor; ground is the reference."""
    p, q = ("ABC".index(c) for c in hv_phases)
    Y = np.zeros((4, 4), complex)
    zs = np.array(seq_to_phase(Z1, Z0))
    Y[:3, :3] += np.linalg.inv(zs)
    a = HV / (LV_RATED * tap)  # impedance stays in ohms on the untapped (HV) side
    z_unit = Z_PU * HV**2 / S  # referred to the HV winding
    c = np.zeros((2, 4))
    c[0, p], c[0, q] = 1, -1  # HV winding voltage V_p - V_q
    c[1, 3] = 1
    Y += c.T @ (np.array([[1, -a], [-a, a * a]]) / z_unit) @ c
    for k in range(3):
        Y[k, k] += -1j * Q_HV / HV**2  # per-phase y of the three-phase reactor
    Y[3, 3] += -1j * Q_LV / LV_RATED**2
    e = HV / math.sqrt(3) * np.exp(1j * np.radians([0, -120, 120]))
    i_src = np.zeros(4, complex)
    i_src[:3] = np.linalg.inv(zs) @ e
    v = np.append(e, (e[p] - e[q]) / a)
    for _ in range(100):
        inj = i_src.copy()
        inj[3] -= np.conj(LOAD / v[3])
        v_new = np.linalg.solve(Y, inj)
        if np.max(np.abs(v_new - v)) < 1e-10:
            break
        v = v_new
    v = v_new
    i_tx = (c.T @ (np.array([[1, -a], [-a, a * a]]) / z_unit) @ c) @ v  # into the transformer
    return v, i_tx


@pytest.mark.parametrize("tap_steps", [0, 2, -1])
@pytest.mark.parametrize("hv_phases", ["BC", "AB"])
def test_phase_to_phase_single_phase_transformer_matches_numpy(hv_phases, tap_steps):
    """Polarity: the winding voltage is V(first phase in ABC order) - V(second)."""
    res = opendss.solve(build_view(network(hv_phases, tap_steps), "t"))
    v, i_tx = numpy_solve(hv_phases, 1 + 0.025 * tap_steps)
    base = HV / math.sqrt(3)
    for k, ph in enumerate("ABC"):
        assert abs(res.voltages[("tn-H", ph)] - v[k]) / base < 1e-7
    assert abs(res.voltages[("tn-L", "A")] - v[3]) / base < 1e-7
    for ph in hv_phases:  # per-conductor powers at the HV terminal: V_k conj(I_k)
        k = "ABC".index(ph)
        assert abs(res.powers[("tx.t1", ph)] - v[k] * np.conj(i_tx[k])) < 1.0  # VA
    assert abs(res.powers[("tx.t2", "A")] - v[3] * np.conj(i_tx[3])) < 1.0
    # Reactors absorb Q = |V|^2 |b| per conductor.
    assert abs(res.powers[("rl.t1", "A")] - 1j * Q_LV * abs(v[3] / LV_RATED) ** 2) < 1.0
    for k, ph in enumerate("ABC"):
        assert abs(res.powers[("rh.t1", ph)] - 1j * Q_HV / 3 * abs(v[k] / base) ** 2) < 1.0
