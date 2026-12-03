"""Delta-wye transformer mapping CIM -> OpenDSS, against a hand-built numpy transformer model.

The numpy model is three single-phase units. Each HV winding sits between two HV phases (delta),
and each LV winding between one LV phase and ground (grounded wye). "LV leads by 30 deg" (Dyn11)
pairs LV phase k with HV phases (k, k+1); "LV lags" (Dyn1) pairs it with (k, k-1). Each case is
written in CIM twice: HV as end 1, and LV as end 1 (with the clock number seen from the LV side),
because OpenDSS's LeadLag depends on which winding is HV.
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
    PhaseCode,
    PhaseShuntConnectionKind,
    PowerTransformer,
    PowerTransformerEnd,
    SinglePhaseKind,
    Terminal,
    TopologicalNode,
    WindingConnection,
)
from cim100.translators import opendss
from cim100.translators.network import build_view, seq_to_phase

HV, LV, S = 11_000.0, 433.0, 500e3
Z_PU = 0.04 / math.sqrt(26) * complex(1, 5)
Z1, Z0 = complex(0.2, 1.5), complex(0.4, 3.0)
LOADS = {"a": 60e3 + 25e3j, "b": 20e3 + 5e3j, "c": 0j}  # unbalanced LV wye load


def network(lv_leads: bool, hv_first: bool):
    objs = []
    bvs = {u: BaseVoltage(mrid=f"bv{u}", nominal_voltage=u) for u in (HV, LV)}
    objs += bvs.values()
    tn, cn = {}, {}
    for n, u in (("H", HV), ("L", LV)):
        tn[n] = TopologicalNode(mrid=f"tn-{n}", base_voltage=bvs[u])
        cn[n] = ConnectivityNode(mrid=f"cn-{n}", topological_node=tn[n])
        objs += [tn[n], cn[n]]

    def term(eq, i, n, phases=PhaseCode.ABC):
        t = Terminal(
            mrid=f"{eq.mrid}.t{i}",
            sequence_number=i,
            phases=phases,
            conducting_equipment=eq,
            connectivity_node=cn[n],
            topological_node=tn[n],
        )
        objs.append(t)
        return t

    src = EnergySource(
        mrid="src",
        base_voltage=bvs[HV],
        nominal_voltage=HV,
        voltage_magnitude=HV,
        voltage_angle=0.0,
        r=Z1.real,
        x=Z1.imag,
        r0=Z0.real,
        x0=Z0.imag,
    )
    objs.append(src)
    term(src, 1, "H")
    tx = PowerTransformer(mrid="tx")
    objs.append(tx)
    zb = HV**2 / S
    hv = {
        "rated_u": HV,
        "connection_kind": WindingConnection.D,
        "r": Z_PU.real * zb,
        "x": Z_PU.imag * zb,
    }
    lv = {
        "rated_u": LV,
        "connection_kind": WindingConnection.Yn,
        "grounded": True,
        "r": 0.0,
        "x": 0.0,
    }
    if hv_first:
        ends = [("H", hv, 0), ("L", lv, 11 if lv_leads else 1)]
    else:  # LV end 1; HV seen from LV: HV lags when LV leads
        ends = [("L", lv, 0), ("H", hv, 1 if lv_leads else 11)]
    for k, (n, kw, clock) in enumerate(ends, start=1):
        objs.append(
            PowerTransformerEnd(
                mrid=f"tx.e{k}",
                power_transformer=tx,
                end_number=k,
                rated_s=S,
                phase_angle_clock=clock,
                terminal=term(tx, k, n),
                **kw,
            )
        )
    ec = EnergyConsumer(
        mrid="load", base_voltage=bvs[LV], phase_connection=PhaseShuntConnectionKind.Y
    )
    objs.append(ec)
    for ph, s in zip("ABC", LOADS.values(), strict=True):
        if s:
            objs.append(
                EnergyConsumerPhase(
                    energy_consumer=ec, phase=SinglePhaseKind(ph), p=s.real, q=s.imag
                )
            )
    term(ec, 1, "L", PhaseCode.AB)
    return objs


def numpy_solve(lv_leads: bool):
    """Nodes 0-2 HV A,B,C; 3-5 LV a,b,c; ground is the reference."""
    Y = np.zeros((6, 6), complex)
    zs = np.array(seq_to_phase(Z1, Z0))
    Y[:3, :3] += np.linalg.inv(zs)
    a = HV / (LV / math.sqrt(3))  # turns ratio of each unit
    z_unit = Z_PU * HV**2 / (S / 3)  # referred to the HV winding
    y_unit = np.array([[1, -a], [-a, a * a]]) / z_unit
    for k in range(3):
        other = (k + 1) % 3 if lv_leads else (k - 1) % 3
        c = np.zeros((2, 6))
        c[0, k], c[0, other] = 1, -1  # HV winding voltage V_k - V_other
        c[1, 3 + k] = 1  # LV winding voltage V_lv,k - 0
        Y += c.T @ y_unit @ c
    e = HV / math.sqrt(3) * np.exp(1j * np.radians([0, -120, 120]))
    i_src = np.zeros(6, complex)
    i_src[:3] = np.linalg.inv(zs) @ e
    v = np.zeros(6, complex)
    v[:3] = e
    v[3:] = (
        LV
        / math.sqrt(3)
        * np.exp(1j * np.radians([0, -120, 120]) + (1j if lv_leads else -1j) * math.pi / 6)
    )
    for _ in range(100):
        inj = i_src.copy()
        for k, s in enumerate(LOADS.values()):
            inj[3 + k] -= np.conj(s / v[3 + k])
        v_new = np.linalg.solve(Y, inj)
        if np.max(np.abs(v_new - v)) < 1e-10:
            break
        v = v_new
    v = v_new
    i_hv = (Y[:3, :] @ v) - np.linalg.inv(zs) @ v[:3]  # current into the transformer at HV
    return v, i_hv


@pytest.mark.parametrize("hv_first", [True, False], ids=["HV-end1", "LV-end1"])
@pytest.mark.parametrize("lv_leads", [True, False], ids=["Dyn11", "Dyn1"])
def test_delta_wye_matches_numpy(lv_leads, hv_first):
    res = opendss.solve(build_view(network(lv_leads, hv_first), "t"))
    v, i_hv = numpy_solve(lv_leads)
    for k, ph in enumerate("ABC"):
        assert abs(res.voltages[("tn-H", ph)] - v[k]) / (HV / math.sqrt(3)) < 1e-7
        assert abs(res.voltages[("tn-L", ph)] - v[3 + k]) / (LV / math.sqrt(3)) < 1e-7
        # HV per-conductor power of the transformer terminal equals V_k conj(I_k).
        hv_term = "tx.t1" if hv_first else "tx.t2"
        s_ref = v[k] * np.conj(i_hv[k])
        assert abs(res.powers[(hv_term, ph)] - s_ref) < 1e-3 * abs(sum(LOADS.values())) + 1


def test_lv_angle_direction():
    """Sanity check of the physics itself: Dyn11 puts LV 30 deg ahead of HV, Dyn1 30 deg behind."""
    for lv_leads, sign in ((True, 1), (False, -1)):
        res = opendss.solve(build_view(network(lv_leads, True), "t"))
        d = math.degrees(
            np.angle(res.voltages[("tn-L", "C")]) - np.angle(res.voltages[("tn-H", "C")])
        )
        d = (d + 180) % 360 - 180
        assert 25 < sign * d < 31
