"""Small helpers for writing benchmark feeders in CIM.

Every object gets a deterministic UUID5 mRID derived from the feeder id and a local name, so the
committed CIM files are stable from run to run, and the ids are UUIDs as CGMES expects. Each bus
is one ConnectivityNode with its own TopologicalNode (the benchmark feeders have no closed
switches between buses; a closed switch would put both of its nodes in one TopologicalNode).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from cim100 import (
    BaseFrequency,
    BaseVoltage,
    ConnectivityNode,
    Feeder,
    GeographicalRegion,
    LoadResponseCharacteristic,
    PhaseCode,
    SubGeographicalRegion,
    Substation,
    Terminal,
    TopologicalNode,
    VoltageLevel,
)

_NS = uuid.UUID("5f0d2c1e-9a4b-4c7e-8d3a-2b6f1e0c9a77")  # namespace for benchmark mRIDs


@dataclass
class FeederBuilder:
    """Collects the objects of one feeder. ``objects`` is the network to write."""

    feeder_id: str
    frequency: float = 50.0
    objects: list[Any] = field(default_factory=list)
    nodes: dict[str, TopologicalNode] = field(default_factory=dict)
    _cns: dict[str, ConnectivityNode] = field(default_factory=dict)
    _bvs: dict[float, BaseVoltage] = field(default_factory=dict)

    def mrid(self, name: str) -> str:
        return str(uuid.uuid5(_NS, f"{self.feeder_id}/{name}"))

    def add(self, cls: type, name: str, **kw: Any) -> Any:
        obj = cls(mrid=self.mrid(name), name=name, **kw)
        self.objects.append(obj)
        return obj

    def __post_init__(self) -> None:
        self.add(BaseFrequency, f"{self.frequency:g} Hz", frequency=self.frequency)
        region = self.add(GeographicalRegion, "region")
        sub_region = self.add(SubGeographicalRegion, "subregion", region=region)
        self.substation = self.add(Substation, "substation", region=sub_region)
        self.feeder = self.add(Feeder, "feeder", normal_energizing_substation=self.substation)
        self.constant_power = self.add(
            LoadResponseCharacteristic,
            "constant-power",
            exponent_model=False,
            p_constant_power=1.0,
            q_constant_power=1.0,
            p_constant_current=0.0,
            q_constant_current=0.0,
            p_constant_impedance=0.0,
            q_constant_impedance=0.0,
        )

    def base_voltage(self, volts: float) -> BaseVoltage:
        bv = self._bvs.get(volts)
        if bv is None:
            bv = self._bvs[volts] = self.add(
                BaseVoltage, f"BV {volts / 1000:g} kV", nominal_voltage=volts
            )
            self.add(
                VoltageLevel, f"VL {volts / 1000:g} kV", base_voltage=bv, substation=self.substation
            )
        return bv

    def bus(self, name: str, volts: float, node_of: str | None = None) -> ConnectivityNode:
        """A bus: ConnectivityNode + TopologicalNode at nominal line-to-line voltage `volts`.

        `node_of` puts the ConnectivityNode into another bus's TopologicalNode instead (two buses
        joined by a closed switch are one node in the topology).
        """
        bv = self.base_voltage(volts)
        if node_of is not None:
            tn = self.nodes[node_of]
        else:
            tn = self.add(TopologicalNode, name, base_voltage=bv)
        cn = self.add(
            ConnectivityNode,
            f"{name}.cn",
            topological_node=tn,
            connectivity_node_container=self.feeder,
        )
        self.nodes[name] = tn
        self._cns[name] = cn
        return cn

    def terminal(self, eq: Any, seq: int, bus: str, phases: PhaseCode = PhaseCode.ABC) -> Terminal:
        cn = self._cns[bus]
        return self.add(
            Terminal,
            f"{eq.name}.t{seq}",
            sequence_number=seq,
            phases=phases,
            conducting_equipment=eq,
            connectivity_node=cn,
            topological_node=cn.topological_node,
        )

    def phase_impedance(
        self, name: str, phases: str, r: list, x: list, b: list, scale_z: float, scale_b: float
    ) -> Any:
        """PerLengthPhaseImpedance for `phases` (e.g. "BC") from full a-b-c matrices.

        `r`, `x`, `b` are 3x3 matrices in a-b-c order (only the entries of `phases` are used);
        ``scale_z`` / ``scale_b`` convert them to ohm/m and S/m. Rows and columns are numbered in
        the order of `phases`, matching ACLineSegmentPhase.sequenceNumber (see `phase_line`).
        """
        from cim100 import PerLengthPhaseImpedance, PhaseImpedanceData

        pli = self.add(PerLengthPhaseImpedance, name, conductor_count=len(phases))
        idx = ["ABC".index(p) for p in phases]
        for i, pi in enumerate(idx):
            for j, pj in enumerate(idx[: i + 1]):
                self.objects.append(
                    PhaseImpedanceData(
                        phase_impedance=pli,
                        row=i + 1,
                        column=j + 1,
                        r=r[pi][pj] * scale_z,
                        x=x[pi][pj] * scale_z,
                        b=b[pi][pj] * scale_b,
                        g=0.0,
                    )
                )
        return pli

    def phase_line(
        self, name: str, f: str, t: str, phases: str, length: float, impedance: Any, volts: float
    ) -> Any:
        """ACLineSegment with one ACLineSegmentPhase per conductor (sequence numbers in the
        order of `phases`) and terminals carrying `phases`."""
        from cim100 import ACLineSegment, ACLineSegmentPhase, SinglePhaseKind

        ln = self.equipment(
            ACLineSegment,
            name,
            base_voltage=self.base_voltage(volts),
            length=length,
            per_length_impedance=impedance,
        )
        for k, p in enumerate(phases):
            self.add(
                ACLineSegmentPhase,
                f"{name}.{p}",
                ac_line_segment=ln,
                phase=SinglePhaseKind(p),
                sequence_number=k + 1,
            )
        code = PhaseCode("".join(sorted(phases)))
        self.terminal(ln, 1, f, code)
        self.terminal(ln, 2, t, code)
        return ln

    def equipment(self, cls: type, name: str, **kw: Any) -> Any:
        return self.add(cls, name, equipment_container=self.feeder, **kw)
