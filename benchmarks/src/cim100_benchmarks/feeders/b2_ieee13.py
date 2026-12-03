"""B2: IEEE 13 Node Test Feeder (IEEE PES Distribution System Analysis Subcommittee), 60 Hz.

Data from the published feeder package (``feeder13.zip``: "IEEE 13 Node Test Feeder.doc" and its
spreadsheets). Conversion choices:

* **Source:** node 650 is the stiff source (1.0 pu, 0 deg), as in the published results. The
  115/4.16 kV substation transformer is not modelled, because the published results start at 650.
  A very small source impedance (1e-5 + j1e-4 ohm) keeps every solver well-conditioned.
* **Regulator:** three single-phase, wye-connected step regulators 650 -> RG60, each a
  single-phase PowerTransformer (both ends ``connectionKind = I``, one phase). Taps are fixed at the
  published positions 10, 8, 11 (0.625 % per step, RatioTapChanger on end 2, control disabled).
  Impedance as in the OpenDSS model of this feeder: X = 0.01 %, R = 0.01 % on 1666 kVA.
* **Lines:** published phase impedance and susceptance matrices (configurations 601-607, including
  the original 606 cable data). Partial-phase laterals keep only their own phases.
* **Distributed load 632-671:** Kersting's exact lumped model: 2/3 of the load at node 670, a
  quarter of the way (500 ft) from 632, and 1/3 at 671. With this split the OpenDSS reference
  matches the published results to within their rounding. (The community OpenDSS model puts the
  whole load at 667 ft instead, which is 0.0013 pu further off.)
* **Switch 671-692:** closed, so 671 and 692 are one TopologicalNode.
* **Loads:** spot loads with their published models (Y/D, PQ/Z/I) via LoadResponseCharacteristic.
  Delta per-phase data follows CDPSM: phase B = BC, C = CA.
* **XFM-1:** 500 kVA 4.16 / 0.48 kV grounded wye-wye, R = 1.1 %, X = 2 %.
* **Capacitors:** 675 (200 kvar per phase, Y) and 611 (100 kvar, phase C) at 2.4 kV per phase.
"""

from __future__ import annotations

from cim100 import (
    EnergyConsumer,
    EnergyConsumerPhase,
    EnergySource,
    LinearShuntCompensator,
    LinearShuntCompensatorPhase,
    LoadResponseCharacteristic,
    PhaseCode,
    PhaseShuntConnectionKind,
    PowerTransformer,
    PowerTransformerEnd,
    RatioTapChanger,
    SinglePhaseKind,
    Switch,
    WindingConnection,
)

from cim100_benchmarks.build import FeederBuilder

ID = "b2"
TITLE = "B2 IEEE 13 Node Test Feeder"

MV = 4160.0
LV = 480.0
MILE = 1609.344
FT = 0.3048
OHM_PER_MILE = 1 / MILE
US_PER_MILE = 1e-6 / MILE

# Configuration: (R, X in ohm/mile; B in uS/mile), full a-b-c matrices from the published data.
CONFIGS = {
    "601": (
        [[0.3465, 0.1560, 0.1580], [0.1560, 0.3375, 0.1535], [0.1580, 0.1535, 0.3414]],
        [[1.0179, 0.5017, 0.4236], [0.5017, 1.0478, 0.3849], [0.4236, 0.3849, 1.0348]],
        [[6.2998, -1.9958, -1.2595], [-1.9958, 5.9597, -0.7417], [-1.2595, -0.7417, 5.6386]],
    ),
    "602": (
        [[0.7526, 0.1580, 0.1560], [0.1580, 0.7475, 0.1535], [0.1560, 0.1535, 0.7436]],
        [[1.1814, 0.4236, 0.5017], [0.4236, 1.1983, 0.3849], [0.5017, 0.3849, 1.2112]],
        [[5.6990, -1.0817, -1.6905], [-1.0817, 5.1795, -0.6588], [-1.6905, -0.6588, 5.4246]],
    ),
    "603": (
        [[0, 0, 0], [0, 1.3294, 0.2066], [0, 0.2066, 1.3238]],
        [[0, 0, 0], [0, 1.3471, 0.4591], [0, 0.4591, 1.3569]],
        [[0, 0, 0], [0, 4.7097, -0.8999], [0, -0.8999, 4.6658]],
    ),
    "604": (
        [[1.3238, 0, 0.2066], [0, 0, 0], [0.2066, 0, 1.3294]],
        [[1.3569, 0, 0.4591], [0, 0, 0], [0.4591, 0, 1.3471]],
        [[4.6658, 0, -0.8999], [0, 0, 0], [-0.8999, 0, 4.7097]],
    ),
    "605": (
        [[0, 0, 0], [0, 0, 0], [0, 0, 1.3292]],
        [[0, 0, 0], [0, 0, 0], [0, 0, 1.3475]],
        [[0, 0, 0], [0, 0, 0], [0, 0, 4.5193]],
    ),
    "606": (
        [[0.7982, 0.3192, 0.2849], [0.3192, 0.7891, 0.3192], [0.2849, 0.3192, 0.7982]],
        [[0.4463, 0.0328, -0.0143], [0.0328, 0.4041, 0.0328], [-0.0143, 0.0328, 0.4463]],
        [[96.8897, 0, 0], [0, 96.8897, 0], [0, 0, 96.8897]],
    ),
    "607": (
        [[1.3425, 0, 0], [0, 0, 0], [0, 0, 0]],
        [[0.5124, 0, 0], [0, 0, 0], [0, 0, 0]],
        [[88.9912, 0, 0], [0, 0, 0], [0, 0, 0]],
    ),
}

# name: (from, to, length ft, configuration, phases)
LINES = {
    "650-632": ("RG60", "632", 2000, "601", "ABC"),
    "632-670": ("632", "670", 500, "601", "ABC"),
    "670-671": ("670", "671", 1500, "601", "ABC"),
    "671-680": ("671", "680", 1000, "601", "ABC"),
    "632-633": ("632", "633", 500, "602", "ABC"),
    "632-645": ("632", "645", 500, "603", "BC"),
    "645-646": ("645", "646", 300, "603", "BC"),
    "692-675": ("692", "675", 500, "606", "ABC"),
    "671-684": ("671", "684", 300, "604", "AC"),
    "684-611": ("684", "611", 300, "605", "C"),
    "684-652": ("684", "652", 800, "607", "A"),
}

# name: (bus, connection, model, {phase: (kW, kvar)}); delta phases: A = AB, B = BC, C = CA
LOADS = {
    "634": ("634", "Y", "PQ", {"A": (160, 110), "B": (120, 90), "C": (120, 90)}),
    "645": ("645", "Y", "PQ", {"B": (170, 125)}),
    "646": ("646", "D", "Z", {"B": (230, 132)}),
    "652": ("652", "Y", "Z", {"A": (128, 86)}),
    "671": ("671", "D", "PQ", {"A": (385, 220), "B": (385, 220), "C": (385, 220)}),
    "675": ("675", "Y", "PQ", {"A": (485, 190), "B": (68, 60), "C": (290, 212)}),
    "692": ("692", "D", "I", {"C": (170, 151)}),
    "611": ("611", "Y", "I", {"C": (170, 80)}),
    # Distributed load 632-671 (A 17/10, B 66/38, C 117/68 kW/kvar): 2/3 at 670, 1/3 at 671.
    "670": ("670", "Y", "PQ", {"A": (34 / 3, 20 / 3), "B": (44, 76 / 3), "C": (78, 136 / 3)}),
    "671 dist": ("671", "Y", "PQ", {"A": (17 / 3, 10 / 3), "B": (22, 38 / 3), "C": (39, 68 / 3)}),
}

REG_TAPS = {"A": 10, "B": 8, "C": 11}

BUS_PHASES = {
    "650": "ABC", "RG60": "ABC", "632": "ABC", "633": "ABC", "634": "ABC", "645": "BC",
    "646": "BC", "670": "ABC", "671": "ABC", "680": "ABC", "684": "AC", "611": "C", "652": "A",
    "692": "ABC", "675": "ABC",
}  # fmt: skip


def _lrc(b: FeederBuilder, model: str) -> LoadResponseCharacteristic:
    if model == "PQ":
        return b.constant_power
    z, i = (1.0, 0.0) if model == "Z" else (0.0, 1.0)
    name = "constant-impedance" if model == "Z" else "constant-current"
    existing = next((o for o in b.objects if getattr(o, "name", None) == name), None)
    if existing is not None:
        return existing
    return b.add(
        LoadResponseCharacteristic,
        name,
        exponent_model=False,
        p_constant_power=0.0,
        q_constant_power=0.0,
        p_constant_impedance=z,
        q_constant_impedance=z,
        p_constant_current=i,
        q_constant_current=i,
    )


def build() -> list:
    b = FeederBuilder(ID, frequency=60.0)
    for name in BUS_PHASES:
        if name == "692":
            b.bus(name, MV, node_of="671")
        else:
            b.bus(name, LV if name == "634" else MV)

    src = b.equipment(
        EnergySource,
        "Source 650",
        base_voltage=b.base_voltage(MV),
        nominal_voltage=MV,
        voltage_magnitude=MV,
        voltage_angle=0.0,
        r=1e-5,
        x=1e-4,
        r0=1e-5,
        x0=1e-4,
    )
    b.terminal(src, 1, "650")

    # Regulator bank: three single-phase regulators, phase-to-ground windings.
    s_reg, u_reg = 1666e3, MV / 3**0.5
    zb = u_reg**2 / s_reg
    for ph, tap in REG_TAPS.items():
        tx = b.equipment(PowerTransformer, f"Reg {ph}")
        code = PhaseCode(ph)
        for end, bus in ((1, "650"), (2, "RG60")):
            e = b.add(
                PowerTransformerEnd,
                f"Reg {ph}.e{end}",
                power_transformer=tx,
                end_number=end,
                base_voltage=b.base_voltage(MV),
                rated_u=u_reg,
                rated_s=s_reg,
                r=0.00005 * zb,
                x=0.0001 * zb if end == 1 else 0.0,
                connection_kind=WindingConnection.I,
                phase_angle_clock=0,
                grounded=True,
                terminal=b.terminal(tx, end, bus, code),
            )
            if end == 2:
                b.add(
                    RatioTapChanger,
                    f"Reg {ph}.tap",
                    transformer_end=e,
                    step=float(tap),
                    normal_step=tap,
                    neutral_step=0,
                    low_step=-16,
                    high_step=16,
                    neutral_u=u_reg,
                    step_voltage_increment=0.625,
                    control_enabled=False,
                    ltc_flag=True,
                )

    impedances = {}
    for name, (f, t, length, cfg, phases) in LINES.items():
        key = (cfg, phases)
        if key not in impedances:
            r, x, bb = CONFIGS[cfg]
            impedances[key] = b.phase_impedance(
                f"Config {cfg}", phases, r, x, bb, OHM_PER_MILE, US_PER_MILE
            )
        b.phase_line(name, f, t, phases, length * FT, impedances[key], MV)

    sw = b.equipment(Switch, "Switch 671-692", normal_open=False, open=False)
    b.terminal(sw, 1, "671")
    b.terminal(sw, 2, "692")

    xfm = b.equipment(PowerTransformer, "XFM-1", vector_group="YNyn0")
    for end, bus, u, r_pct in ((1, "633", MV, 0.55), (2, "634", LV, 0.55)):
        zb_e = u**2 / 500e3
        b.add(
            PowerTransformerEnd,
            f"XFM-1.e{end}",
            power_transformer=xfm,
            end_number=end,
            base_voltage=b.base_voltage(u),
            rated_u=u,
            rated_s=500e3,
            r=r_pct / 100 * zb_e,
            x=(0.02 * zb_e) if end == 1 else 0.0,
            connection_kind=WindingConnection.Yn,
            phase_angle_clock=0,
            grounded=True,
            terminal=b.terminal(xfm, end, bus),
        )

    for name, (bus, conn, model, parts) in LOADS.items():
        phases = BUS_PHASES[bus]
        volts = LV if bus == "634" else MV
        if conn == "D":
            pairs = {"A": "AB", "B": "BC", "C": "AC"}
            used = sorted({c for p in parts for c in pairs[p]})
            code = PhaseCode("".join(used))
        else:
            code = PhaseCode("".join(sorted(parts)) if len(parts) < len(phases) else phases)
        ec = b.equipment(
            EnergyConsumer,
            f"Load {name}",
            base_voltage=b.base_voltage(volts),
            phase_connection=PhaseShuntConnectionKind(conn),
            load_response=_lrc(b, model),
            p=sum(kw for kw, _ in parts.values()) * 1e3,
            q=sum(kvar for _, kvar in parts.values()) * 1e3,
        )
        for ph, (kw, kvar) in parts.items():
            b.add(
                EnergyConsumerPhase,
                f"Load {name}.{ph}",
                energy_consumer=ec,
                phase=SinglePhaseKind(ph),
                p=kw * 1e3,
                q=kvar * 1e3,
            )
        b.terminal(ec, 1, bus, code)

    u_ph = MV / 3**0.5
    for name, bus, per_phase in (
        ("Cap 675", "675", {"A": 200, "B": 200, "C": 200}),
        ("Cap 611", "611", {"C": 100}),
    ):
        cap = b.equipment(
            LinearShuntCompensator,
            name,
            base_voltage=b.base_voltage(MV),
            nom_u=MV,
            phase_connection=PhaseShuntConnectionKind.Y,
            grounded=True,
            sections=1.0,
            normal_sections=1,
            maximum_sections=1,
            b_per_section=next(iter(per_phase.values())) * 1e3 / u_ph**2,  # per phase (uniform)
            g_per_section=0.0,
        )
        for ph, kvar in per_phase.items():
            b.add(
                LinearShuntCompensatorPhase,
                f"{name}.{ph}",
                shunt_compensator=cap,
                phase=SinglePhaseKind(ph),
                b_per_section=kvar * 1e3 / u_ph**2,
                g_per_section=0.0,
                sections=1.0,
                normal_sections=1,
                maximum_sections=1,
            )
        b.terminal(cap, 1, bus, PhaseCode("".join(sorted(per_phase))))
    return b.objects


# Published voltage profile (pu, deg) from "IEEE 13 Node Test Feeder.doc", for the sanity check of
# the OpenDSS reference (the published results come from another program and are rounded).
PUBLISHED_VOLTAGES = {
    "650": {"A": (1.0000, 0.00), "B": (1.0000, -120.00), "C": (1.0000, 120.00)},
    "RG60": {"A": (1.0625, 0.00), "B": (1.0500, -120.00), "C": (1.0687, 120.00)},
    "632": {"A": (1.0210, -2.49), "B": (1.0420, -121.72), "C": (1.0174, 117.83)},
    "633": {"A": (1.0180, -2.56), "B": (1.0401, -121.77), "C": (1.0148, 117.82)},
    "634": {"A": (0.9940, -3.23), "B": (1.0218, -122.22), "C": (0.9960, 117.34)},
    "645": {"B": (1.0329, -121.90), "C": (1.0155, 117.86)},
    "646": {"B": (1.0311, -121.98), "C": (1.0134, 117.90)},
    "671": {"A": (0.9900, -5.30), "B": (1.0529, -122.34), "C": (0.9778, 116.02)},
    "692": {"A": (0.9900, -5.31), "B": (1.0529, -122.34), "C": (0.9777, 116.02)},
    "680": {"A": (0.9900, -5.30), "B": (1.0529, -122.34), "C": (0.9778, 116.02)},
    "684": {"A": (0.9881, -5.32), "C": (0.9758, 115.92)},
    "611": {"C": (0.9738, 115.78)},
    "652": {"A": (0.9825, -5.25)},
    "675": {"A": (0.9835, -5.56), "B": (1.0553, -122.52), "C": (0.9758, 116.03)},
}

# Published powers of voltage-dependent elements (kW, kvar): checks the Z / I load models, the
# delta phase pairing and the capacitor model.
PUBLISHED_POWERS = {
    "Load 646": (240.66, 138.12),
    "Load 692": (168.37, 149.55),
    "Load 611": (165.54, 77.90),
    "Load 652": (123.56, 83.02),
    "Cap 611": (0.0, -94.82),
}
