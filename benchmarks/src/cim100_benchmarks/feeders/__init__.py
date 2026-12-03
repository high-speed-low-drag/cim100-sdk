"""Feeder builders. Each module has ``ID``, ``TITLE`` and ``build() -> list`` of CIM objects."""

from types import ModuleType

from cim100_benchmarks.feeders import b1_balanced, b2_ieee13, b3_mvlv, b4_swer

FEEDERS: dict[str, ModuleType] = {m.ID: m for m in (b1_balanced, b2_ieee13, b3_mvlv, b4_swer)}
