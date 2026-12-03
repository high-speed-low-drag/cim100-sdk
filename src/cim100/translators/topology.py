"""Lookups over a CIM network that the result translators and the comparator need."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from cim100 import Terminal, TopologicalNode
from cim100.serialization._common import CimDocument


@dataclass
class NetworkIndex:
    """mRID lookups for TopologicalNodes and Terminals.

    ``v_base[node]`` is the per-unit base for comparing phase-to-ground voltages at a node:
    ``BaseVoltage.nominalVoltage / sqrt(3)`` by default (nominalVoltage is line-to-line, also on
    single-phase buses such as SWER). `index_network` takes overrides for data that does not
    follow that convention.
    """

    nodes: dict[str, TopologicalNode] = field(default_factory=dict)
    terminals: dict[str, Terminal] = field(default_factory=dict)
    terminal_nodes: dict[str, str] = field(default_factory=dict)
    v_base: dict[str, float] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)  # mRID -> readable label (for reports)


def _node_voltage(tn: TopologicalNode) -> float | None:
    bv = tn.base_voltage
    if bv is not None and bv.nominal_voltage:
        return float(bv.nominal_voltage)
    for t in tn.terminal:  # fall back to the equipment's base voltage
        eq = t.conducting_equipment
        bv = getattr(eq, "base_voltage", None) if eq is not None else None
        if bv is not None and bv.nominal_voltage:
            return float(bv.nominal_voltage)
    return None


def index_network(
    network: Iterable[Any] | CimDocument, v_base_override: dict[str, float] | None = None
) -> NetworkIndex:
    """Build a `NetworkIndex`. Every TopologicalNode needs a nominal voltage (from its BaseVoltage
    or a connected equipment's) unless `v_base_override` gives its phase-to-ground base."""
    objs = network.objects if isinstance(network, CimDocument) else network
    idx = NetworkIndex()
    for o in objs:
        if isinstance(o, TopologicalNode):
            idx.nodes[o.mrid] = o
        elif isinstance(o, Terminal):
            idx.terminals[o.mrid] = o
    for mrid, tn in idx.nodes.items():
        idx.names[mrid] = tn.name or mrid
    for mrid, t in idx.terminals.items():
        eq = t.conducting_equipment
        idx.names[mrid] = t.name or (
            f"{eq.name or eq.mrid}.t{t.sequence_number}" if eq is not None else mrid
        )
        if t.topological_node is not None:
            idx.terminal_nodes[mrid] = t.topological_node.mrid
    override = v_base_override or {}
    for mrid, tn in idx.nodes.items():
        if mrid in override:
            idx.v_base[mrid] = override[mrid]
            continue
        u = _node_voltage(tn)
        if u is None:
            raise ValueError(f"TopologicalNode {mrid!r} has no nominal voltage")
        idx.v_base[mrid] = u / math.sqrt(3)
    return idx
