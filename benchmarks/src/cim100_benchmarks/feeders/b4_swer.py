"""B4: artificial rural 22 kV feeder with two 12.7 kV SWER (single-wire earth return) systems.

Modelled on the rural Australian networks in examples/mvlv-networks (SMR8, KLO14):

* Source: rural zone substation 22 kV at 1.03 pu behind Z1 = 1.5 + j6 ohm, Z0 = 2 + j8 ohm.
* Backbone: 36 km of three-phase 22 kV overhead line (sequence data) with two balanced three-phase
  loads.
* A "1-colour" distribution transformer on the 22 kV network: phase A to earth (12.7 kV winding),
  25 kVA, feeding a single-phase LV customer.
* Two isolating transformers (22 kV phase-to-phase winding -> 12.7 kV SWER winding, the
  "2-colour" units in the source data): ISO1 on phases BC (200 kVA, +5 % tap), ISO2 on AB
  (100 kVA, +2.5 % tap).
  As in the source data, the SWER conductor is phase ``A`` on the SWER side.
* SWER lines: one 3/4/2.5 ACSR conductor with earth return, as a 1 x 1 PerLengthPhaseImpedance
  (Carson: earth resistivity 100 ohm-m, r = 1.40 + 0.049 ohm/km, x = 0.78 ohm/km,
  b = 2.1 uS/km). About 84 km of SWER line in total; the line charging is part of the test.
* A 15 kvar SWER shunt reactor (compensating line charging, as is usual on long SWER lines).
* Single-phase 12.7/0.25 kV distribution transformers (10 and 25 kVA, z = 3 %, X/R = 1.5) with a
  short single-phase LV service (phase + neutral loop impedance as a 1 x 1 matrix, like the
  neutral-in-Z0 convention of B3) and a customer load: constant power, plus
  one constant-impedance and one constant-current load.

Base voltages: CIM BaseVoltage.nominalVoltage is line-to-line, so the SWER buses use 22 kV
(12.7 kV phase-to-ground) and single-phase LV buses 433 V (250 V phase-to-ground). Per-unit values
are then the usual V_phase-ground / (V_nominal / sqrt 3) everywhere. (The source data uses 12.7 kV
and 0.24 kV BaseVoltages for these buses instead.)

Polarity of a phase-to-phase winding: its voltage is V(first phase in ABC order) - V(second), e.g.
V_B - V_C for ISO1. The SWER bus angles depend on this. Earth electrode resistances (and the earth
potential rise at the isolating and distribution transformers) are not modelled.

pandapower and Power Grid Model have no single-phase buses or branches, so this feeder is expected
to be unsupported by both.
"""

from __future__ import annotations

import math

from cim100 import (
    ACLineSegment,
    EnergyConsumer,
    EnergyConsumerPhase,
    EnergySource,
    LinearShuntCompensator,
    LinearShuntCompensatorPhase,
    LoadResponseCharacteristic,
    PerLengthSequenceImpedance,
    PhaseCode,
    PhaseShuntConnectionKind,
    PowerTransformer,
    PowerTransformerEnd,
    RatioTapChanger,
    SinglePhaseKind,
    WindingConnection,
)

from cim100_benchmarks.build import FeederBuilder

ID = "b4"
TITLE = "B4 artificial rural 22 kV feeder with 12.7 kV SWER systems"

MV = 22_000.0
SWER = MV / math.sqrt(3)  # 12.7 kV winding voltage
LV = 433.0  # base for single-phase LV (250 V phase-to-ground)
LV_RATED = 250.0
KM = 1e-3  # ohm/km -> ohm/m, S/km -> S/m

# Three-phase backbone: bus -> (parent, km)
BACKBONE = {"B01": ("ZS", 8.0), "B02": ("B01", 6.0), "B03": ("B02", 10.0),
            "B04": ("B03", 7.0), "B05": ("B02", 5.0)}  # fmt: skip
THREE_PHASE_LOADS = {"B02": (300e3, 100e3), "B04": (150e3, 50e3)}

# Isolating transformer: (22 kV bus, primary phases, kVA, tap steps of 2.5 % on the SWER side)
ISOLATING = {"ISO1": ("B03", "BC", 200.0, 2), "ISO2": ("B04", "AB", 100.0, 1)}
# SWER bus -> (parent, km); the "<iso>.00" buses are the isolating transformer secondaries
SWER_LINES = {
    "S1.01": ("S1.00", 12.0), "S1.02": ("S1.01", 9.0), "S1.03": ("S1.02", 11.0),
    "S1.04": ("S1.03", 8.0), "S1.05": ("S1.02", 10.0), "S1.06": ("S1.05", 7.0),
    "S2.01": ("S2.00", 15.0), "S2.02": ("S2.01", 12.0),
}  # fmt: skip
# Distribution transformer on a SWER bus: kVA, customer kW, load model (PQ / Z / I)
SWER_SUBS = {
    "S1.01": (25.0, 14.0, "PQ"), "S1.02": (10.0, 6.5, "Z"), "S1.03": (25.0, 18.0, "PQ"),
    "S1.04": (10.0, 7.0, "PQ"), "S1.05": (25.0, 12.0, "I"), "S1.06": (10.0, 8.0, "PQ"),
    "S2.01": (25.0, 16.0, "PQ"), "S2.02": (25.0, 20.0, "PQ"),
}  # fmt: skip


def _diag(v: float) -> list[list[float]]:
    return [[v, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]


def build() -> list:
    b = FeederBuilder(ID, frequency=50.0)
    lrc = {
        "PQ": b.constant_power,
        "Z": b.add(
            LoadResponseCharacteristic, "Constant impedance", exponent_model=False,
            p_constant_power=0.0, q_constant_power=0.0, p_constant_impedance=1.0,
            q_constant_impedance=1.0, p_constant_current=0.0, q_constant_current=0.0,
        ),
        "I": b.add(
            LoadResponseCharacteristic, "Constant current", exponent_model=False,
            p_constant_power=0.0, q_constant_power=0.0, p_constant_impedance=0.0,
            q_constant_impedance=0.0, p_constant_current=1.0, q_constant_current=1.0,
        ),
    }  # fmt: skip

    b.bus("ZS", MV)
    src = b.equipment(
        EnergySource, "Zone substation", base_voltage=b.base_voltage(MV), nominal_voltage=MV,
        voltage_magnitude=1.03 * MV, voltage_angle=0.0, r=1.5, x=6.0, r0=2.0, x0=8.0,
    )  # fmt: skip
    b.terminal(src, 1, "ZS")

    oh = b.add(
        PerLengthSequenceImpedance, "OH 22kV 7/4.50 AAC", r=0.25e-3, x=0.36e-3, r0=0.43e-3,
        x0=1.52e-3, bch=3.1e-9, b0ch=1.4e-9, gch=0.0, g0ch=0.0,
    )  # fmt: skip
    for name, (parent, km) in BACKBONE.items():
        b.bus(name, MV)
        ln = b.equipment(ACLineSegment, f"{parent}-{name}", base_voltage=b.base_voltage(MV),
                         length=km * 1e3, per_length_impedance=oh)  # fmt: skip
        b.terminal(ln, 1, parent)
        b.terminal(ln, 2, name)
    for bus, (p, q) in THREE_PHASE_LOADS.items():
        ec = b.equipment(EnergyConsumer, f"Load {bus}", base_voltage=b.base_voltage(MV),
                         phase_connection=PhaseShuntConnectionKind.Y,
                         load_response=b.constant_power, p=p, q=q)  # fmt: skip
        b.terminal(ec, 1, bus)

    swer = b.phase_impedance("SWER 3/4/2.5 ACSR earth return", "A", _diag(1.449), _diag(0.783),
                             _diag(2.11e-6), KM, KM)  # fmt: skip
    service = b.phase_impedance("LV service 2x25 loop", "A", _diag(2.40), _diag(0.16),
                                _diag(0.0), KM, KM)  # fmt: skip

    def single_phase_tx(name: str, kva: float, hv: tuple[str, str, float],
                        lv: tuple[str, float], tap: int = 0) -> None:  # fmt: skip
        """Two single-phase (connectionKind I) windings: hv = (bus, phases, ratedU),
        lv = (bus, ratedU); the LV terminal is phase A. Impedance on the HV winding: z = 4 %,
        X/R = 3 for the isolating transformers, z = 3 %, X/R = 1.5 for units of 25 kVA or less."""
        tx = b.equipment(PowerTransformer, name)
        s = kva * 1e3
        zb = hv[2] ** 2 / s
        z, xr = (0.03, 1.5) if kva <= 25 else (0.04, 3.0)
        r = z * zb / math.sqrt(1 + xr * xr)
        for end, (bus, phases, u) in ((1, hv), (2, (lv[0], "A", lv[1]))):
            e = b.add(
                PowerTransformerEnd, f"{name}.e{end}", power_transformer=tx, end_number=end,
                base_voltage=b.base_voltage(MV if end == 1 or lv[1] == SWER else LV),
                rated_u=u, rated_s=s, r=r if end == 1 else 0.0, x=xr * r if end == 1 else 0.0,
                connection_kind=WindingConnection.I, phase_angle_clock=0, grounded=True,
                terminal=b.terminal(tx, end, bus, PhaseCode(phases)),
            )  # fmt: skip
            if end == 2 and tap:
                b.add(
                    RatioTapChanger, f"{name}.tap", transformer_end=e, step=float(tap),
                    normal_step=tap, neutral_step=0, low_step=-2, high_step=4, neutral_u=u,
                    step_voltage_increment=2.5, control_enabled=False, ltc_flag=False,
                )  # fmt: skip

    def customer(bus: str, kw: float, model: str) -> None:
        """Single-phase LV service from `bus` to a customer load on phase A (pf 0.95)."""
        cust = f"{bus}.C"
        b.bus(cust, LV)
        b.phase_line(f"{bus}-{cust}", bus, cust, "A", 60.0, service, LV)
        p, q = kw * 1e3, kw * 1e3 * math.tan(math.acos(0.95))
        ec = b.equipment(EnergyConsumer, f"Customer {cust}", base_voltage=b.base_voltage(LV),
                         phase_connection=PhaseShuntConnectionKind.Y, load_response=lrc[model],
                         p=p, q=q)  # fmt: skip
        b.add(EnergyConsumerPhase, f"Customer {cust}.A", energy_consumer=ec,
              phase=SinglePhaseKind.A, p=p, q=q)  # fmt: skip
        b.terminal(ec, 1, cust, PhaseCode.A)

    # 1-colour unit on the three-phase 22 kV network: phase A to earth.
    b.bus("B05.LV", LV)
    single_phase_tx("B05 lvtx", 25.0, ("B05", "A", SWER), ("B05.LV", LV_RATED))
    customer("B05.LV", 15.0, "PQ")

    for iso, (bus, phases, kva, tap) in ISOLATING.items():
        sec = f"S{iso[-1]}.00"
        b.bus(sec, MV)
        single_phase_tx(iso, kva, (bus, phases, MV), (sec, SWER), tap)
    for name, (parent, km) in SWER_LINES.items():
        b.bus(name, MV)
        b.phase_line(f"{parent}-{name}", parent, name, "A", km * 1e3, swer, MV)

    reactor = b.equipment(
        LinearShuntCompensator, "Reactor S1.04", base_voltage=b.base_voltage(MV), nom_u=MV,
        phase_connection=PhaseShuntConnectionKind.Y, grounded=True, sections=1.0,
        normal_sections=1, maximum_sections=1, b_per_section=-15e3 / SWER**2, g_per_section=0.0,
    )  # fmt: skip
    b.add(LinearShuntCompensatorPhase, "Reactor S1.04.A", shunt_compensator=reactor,
          phase=SinglePhaseKind.A, sections=1.0, normal_sections=1, maximum_sections=1,
          b_per_section=-15e3 / SWER**2, g_per_section=0.0)  # fmt: skip
    b.terminal(reactor, 1, "S1.04", PhaseCode.A)

    for bus, (kva, kw, model) in SWER_SUBS.items():
        lvb = f"{bus}.LV"
        b.bus(lvb, LV)
        single_phase_tx(f"{bus} lvtx", kva, (bus, "A", SWER), (lvb, LV_RATED))
        customer(lvb, kw, model)
    return b.objects
