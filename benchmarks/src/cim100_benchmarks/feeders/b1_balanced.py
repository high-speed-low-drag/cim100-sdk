"""B1: 10-bus balanced radial feeder, 11 kV, 50 Hz (artificial).

::

    SRC --L1-- N1 --L2-- N2 --L3-- N3 --L4-- N4 --L5-- N5
                         |         |
                         L6        L8
                         |         |
                         N6        N8 ==TX1 (Dyn11, 500 kVA)== LV1
                         |
                         L7
                         |
                         N7

* Source: EnergySource 11 kV at 1.02 pu, behind Z1 = 0.05 + j0.5 ohm and Z0 = 0.1 + j1.0 ohm.
* Lines: one overhead type (PerLengthSequenceImpedance), so every line is transposed and balanced.
* Loads: balanced, Y-connected, constant power (EnergyConsumer + LoadResponseCharacteristic).
* Transformer: 11 / 0.433 kV, 500 kVA, Dyn11, z = 4 % with X/R = 5, no core losses.

Every solver should agree on this feeder; it is the baseline for the translators.
"""

from __future__ import annotations

import math

from cim100 import (
    ACLineSegment,
    EnergyConsumer,
    EnergySource,
    PerLengthSequenceImpedance,
    PhaseShuntConnectionKind,
    PowerTransformer,
    PowerTransformerEnd,
    WindingConnection,
)

from cim100_benchmarks.build import FeederBuilder

ID = "b1"
TITLE = "B1 balanced 10-bus radial feeder (11 kV)"

MV = 11_000.0
LV = 433.0

# name: (from, to, length m)
LINES = {
    "L1": ("SRC", "N1", 1000.0),
    "L2": ("N1", "N2", 800.0),
    "L3": ("N2", "N3", 1200.0),
    "L4": ("N3", "N4", 600.0),
    "L5": ("N4", "N5", 1000.0),
    "L6": ("N2", "N6", 700.0),
    "L7": ("N6", "N7", 900.0),
    "L8": ("N3", "N8", 500.0),
}

# bus: (kW, kvar), three-phase totals
LOADS = {
    "N1": (300.0, 100.0),
    "N2": (400.0, 150.0),
    "N3": (200.0, 80.0),
    "N4": (500.0, 200.0),
    "N5": (600.0, 250.0),
    "N6": (300.0, 100.0),
    "N7": (450.0, 180.0),
    "LV1": (350.0, 120.0),
}


def build() -> list:
    b = FeederBuilder(ID)
    for name in ("SRC", "N1", "N2", "N3", "N4", "N5", "N6", "N7", "N8"):
        b.bus(name, MV)
    b.bus("LV1", LV)

    src = b.equipment(
        EnergySource,
        "Source",
        base_voltage=b.base_voltage(MV),
        nominal_voltage=MV,
        voltage_magnitude=1.02 * MV,
        voltage_angle=0.0,
        r=0.05,
        x=0.5,
        r0=0.1,
        x0=1.0,
    )
    b.terminal(src, 1, "SRC")

    oh = b.add(
        PerLengthSequenceImpedance,
        "OH 11kV",
        r=0.25e-3,
        x=0.33e-3,
        r0=0.55e-3,
        x0=1.25e-3,
        bch=3.6e-9,
        b0ch=1.6e-9,
        gch=0.0,
        g0ch=0.0,
    )
    for name, (f, t, length) in LINES.items():
        ln = b.equipment(
            ACLineSegment,
            name,
            base_voltage=b.base_voltage(MV),
            length=length,
            per_length_impedance=oh,
        )
        b.terminal(ln, 1, f)
        b.terminal(ln, 2, t)

    for bus, (kw, kvar) in LOADS.items():
        volts = LV if bus.startswith("LV") else MV
        ld = b.equipment(
            EnergyConsumer,
            f"Load {bus}",
            base_voltage=b.base_voltage(volts),
            phase_connection=PhaseShuntConnectionKind.Y,
            p=kw * 1e3,
            q=kvar * 1e3,
            load_response=b.constant_power,
        )
        b.terminal(ld, 1, bus)

    tx = b.equipment(PowerTransformer, "TX1", vector_group="Dyn11")
    s, z, xr = 500e3, 0.04, 5.0
    zb = MV**2 / s
    r_ohm = z * zb / math.sqrt(1 + xr**2)
    b.add(
        PowerTransformerEnd,
        "TX1.e1",
        power_transformer=tx,
        end_number=1,
        base_voltage=b.base_voltage(MV),
        rated_u=MV,
        rated_s=s,
        r=r_ohm,
        x=r_ohm * xr,
        connection_kind=WindingConnection.D,
        phase_angle_clock=0,
        terminal=b.terminal(tx, 1, "N8"),
    )
    b.add(
        PowerTransformerEnd,
        "TX1.e2",
        power_transformer=tx,
        end_number=2,
        base_voltage=b.base_voltage(LV),
        rated_u=LV,
        rated_s=s,
        r=0.0,
        x=0.0,
        connection_kind=WindingConnection.Yn,
        phase_angle_clock=11,
        grounded=True,
        terminal=b.terminal(tx, 2, "LV1"),
    )
    return b.objects
