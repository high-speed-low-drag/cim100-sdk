"""B3: artificial 22 kV / 400 V MV-LV feeder with heavy single-phase unbalance, 50 Hz.

It draws on the characteristics of the Australian MV-LV networks (examples/mvlv-networks):
22 kV overhead backbone, 22/0.433 kV Dyn11 pole and ground transformers, and 230/400 V
four-wire LV networks with mostly single-phase residential customers.

* Source: zone substation 22 kV bus at 1.0 pu behind Z1 = 0.4 + j3.0 ohm, Z0 = 0.6 + j4.0 ohm.
* MV: 12 buses, overhead 22 kV (sequence data, transposed). Lumped balanced three-phase loads at
  M06, M10 and M11 stand for the rest of the feeder (3.2 MW), so the feeder tail sags and the boost
  taps further out are justified. One 900 kvar capacitor bank.
* Six distribution substations (Dyn11, 315 to 630 kVA, z = 4 %, X/R = 4). Two of them (DS3, DS5)
  sit on an off-neutral HV tap (-2.5 %, raising the LV voltage) towards the sagging feeder end.
* LV: each substation feeds two LV circuits of 7 poles (LV ABC / underground cable, 4-wire, as
  sequence data). The neutral impedance is folded into Z0 (Z0 = Zph + 3 Zn, i.e. the neutral is
  earthed at the transformer only), so the LV phase voltages include the neutral shift caused by
  the unbalance: the results are phase-to-ground at the transformer earth, which here equals
  phase-to-neutral at the customer.
* Loads: at each LV pole, single-phase residential customers (constant power, pf 0.95)
  deliberately skewed to phase A, plus a few balanced three-phase commercial loads. The loads
  are generated from a fixed seed, so the feeder is the same on every build.

Every element is three-phase with sequence data, so pandapower and Power Grid Model can both solve
it. This feeder tests heavy unbalance, zero-sequence currents through Dyn11 transformers, taps and
size (about 100 buses).
"""

from __future__ import annotations

import math
import random

from cim100 import (
    ACLineSegment,
    EnergyConsumer,
    EnergyConsumerPhase,
    EnergySource,
    LinearShuntCompensator,
    PerLengthSequenceImpedance,
    PhaseShuntConnectionKind,
    PowerTransformer,
    PowerTransformerEnd,
    RatioTapChanger,
    SinglePhaseKind,
    WindingConnection,
)

from cim100_benchmarks.build import FeederBuilder

ID = "b3"
TITLE = "B3 artificial 22 kV / 400 V MV-LV feeder with heavy unbalance"

MV = 22_000.0
LV = 400.0
LV_RATED = 433.0
SEED = 20261204

# MV buses: name -> (parent, length m)
MV_BUSES = {
    "M01": ("ZS", 2500.0),
    "M02": ("M01", 1800.0),
    "M03": ("M02", 2200.0),
    "M04": ("M03", 1500.0),
    "M05": ("M04", 2600.0),
    "M06": ("M05", 1900.0),
    "M07": ("M02", 1200.0),
    "M08": ("M07", 1600.0),
    "M09": ("M04", 1100.0),
    "M10": ("M09", 2100.0),
    "M11": ("M06", 1400.0),
}

# Rest of the feeder, lumped: MV bus -> (P W, Q var), balanced three-phase constant power
MV_LOADS = {"M06": (1.2e6, 0.40e6), "M10": (1.0e6, 0.35e6), "M11": (1.0e6, 0.30e6)}

# Distribution substation: (MV bus, kVA, HV tap steps of 2.5 %)
SUBS = {
    "DS1": ("M01", 630.0, 0),
    "DS2": ("M03", 500.0, 0),
    "DS3": ("M05", 315.0, -1),
    "DS4": ("M08", 500.0, 0),
    "DS5": ("M10", 315.0, -1),
    "DS6": ("M11", 630.0, 0),
}

POLES = 7  # per LV circuit; two circuits per substation
SPAN = (35.0, 60.0)  # m


def build() -> list:
    rng = random.Random(SEED)
    b = FeederBuilder(ID, frequency=50.0)
    b.bus("ZS", MV)
    src = b.equipment(
        EnergySource, "Zone substation", base_voltage=b.base_voltage(MV), nominal_voltage=MV,
        voltage_magnitude=MV, voltage_angle=0.0, r=0.4, x=3.0, r0=0.6, x0=4.0,
    )  # fmt: skip
    b.terminal(src, 1, "ZS")

    oh = b.add(
        PerLengthSequenceImpedance, "OH 22kV 19/3.25 AAC", r=0.27e-3, x=0.37e-3, r0=0.45e-3,
        x0=1.55e-3, bch=3.0e-9, b0ch=1.3e-9, gch=0.0, g0ch=0.0,
    )  # fmt: skip
    lv_cable = b.add(
        PerLengthSequenceImpedance, "LV ABC 4x95", r=0.32e-3, x=0.08e-3, r0=1.28e-3,
        x0=0.35e-3, bch=0.0, b0ch=0.0, gch=0.0, g0ch=0.0,
    )  # fmt: skip

    def line(name: str, f: str, t: str, length: float, imp, volts: float) -> None:
        ln = b.equipment(ACLineSegment, name, base_voltage=b.base_voltage(volts), length=length,
                         per_length_impedance=imp)  # fmt: skip
        b.terminal(ln, 1, f)
        b.terminal(ln, 2, t)

    for name, (parent, length) in MV_BUSES.items():
        b.bus(name, MV)
        line(f"{parent}-{name}", parent, name, length, oh, MV)

    for bus, (p, q) in MV_LOADS.items():
        ec = b.equipment(EnergyConsumer, f"Feeder load {bus}", base_voltage=b.base_voltage(MV),
                         phase_connection=PhaseShuntConnectionKind.Y,
                         load_response=b.constant_power, p=p, q=q)  # fmt: skip
        b.terminal(ec, 1, bus)

    cap = b.equipment(
        LinearShuntCompensator, "Cap M04", base_voltage=b.base_voltage(MV), nom_u=MV,
        phase_connection=PhaseShuntConnectionKind.Y, grounded=True, sections=1.0,
        normal_sections=1, maximum_sections=1, b_per_section=900e3 / MV**2, g_per_section=0.0,
    )  # fmt: skip
    b.terminal(cap, 1, "M04")

    for sub, (mv_bus, kva, tap) in SUBS.items():
        lv0 = f"{sub}.LV"
        b.bus(lv0, LV)
        tx = b.equipment(PowerTransformer, sub, vector_group="Dyn11")
        s = kva * 1e3
        zb = MV**2 / s
        r = 0.04 * zb / math.sqrt(17)
        e1 = b.add(
            PowerTransformerEnd, f"{sub}.e1", power_transformer=tx, end_number=1,
            base_voltage=b.base_voltage(MV), rated_u=MV, rated_s=s, r=r, x=4 * r,
            connection_kind=WindingConnection.D, phase_angle_clock=0,
            terminal=b.terminal(tx, 1, mv_bus),
        )  # fmt: skip
        b.add(
            PowerTransformerEnd, f"{sub}.e2", power_transformer=tx, end_number=2,
            base_voltage=b.base_voltage(LV), rated_u=LV_RATED, rated_s=s, r=0.0, x=0.0,
            connection_kind=WindingConnection.Yn, phase_angle_clock=11, grounded=True,
            terminal=b.terminal(tx, 2, lv0),
        )  # fmt: skip
        b.add(
            RatioTapChanger, f"{sub}.tap", transformer_end=e1, step=float(tap), normal_step=tap,
            neutral_step=0, low_step=-4, high_step=2, neutral_u=MV, step_voltage_increment=2.5,
            control_enabled=False, ltc_flag=False,
        )  # fmt: skip

        for circuit in ("N", "S"):
            prev = lv0
            for k in range(1, POLES + 1):
                pole = f"{sub}.{circuit}{k}"
                b.bus(pole, LV)
                line(f"{prev}-{pole}", prev, pole, round(rng.uniform(*SPAN), 1), lv_cable, LV)
                prev = pole
                # Residential: 1-4 customers of 1.5-4.5 kW, skewed to phase A (60 % / 25 % / 15 %).
                per = {"A": 0.0, "B": 0.0, "C": 0.0}
                for _ in range(rng.randint(1, 4)):
                    ph = rng.choices("ABC", weights=(60, 25, 15))[0]
                    per[ph] += round(rng.uniform(1.5, 4.5), 2)
                tanphi = math.tan(math.acos(0.95))
                ec = b.equipment(
                    EnergyConsumer, f"Load {pole}", base_voltage=b.base_voltage(LV),
                    phase_connection=PhaseShuntConnectionKind.Y, load_response=b.constant_power,
                    p=sum(per.values()) * 1e3, q=sum(per.values()) * 1e3 * tanphi,
                )  # fmt: skip
                for ph, kw in per.items():
                    b.add(
                        EnergyConsumerPhase, f"Load {pole}.{ph}", energy_consumer=ec,
                        phase=SinglePhaseKind(ph), p=kw * 1e3, q=kw * 1e3 * tanphi,
                    )  # fmt: skip
                b.terminal(ec, 1, pole)
                if k == POLES and circuit == "N" and sub in ("DS1", "DS6"):
                    com = b.equipment(
                        EnergyConsumer, f"Commercial {pole}", base_voltage=b.base_voltage(LV),
                        phase_connection=PhaseShuntConnectionKind.Y,
                        load_response=b.constant_power, p=45e3, q=15e3,
                    )  # fmt: skip
                    b.terminal(com, 1, pole)
    return b.objects
