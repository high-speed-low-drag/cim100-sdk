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

    def bus(self, name: str, volts: float) -> ConnectivityNode:
        """A bus: ConnectivityNode + TopologicalNode at nominal line-to-line voltage `volts`."""
        bv = self.base_voltage(volts)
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

    def equipment(self, cls: type, name: str, **kw: Any) -> Any:
        return self.add(cls, name, equipment_container=self.feeder, **kw)
