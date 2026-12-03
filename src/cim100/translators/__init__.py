"""Translators between CIM network models / results and load flow solvers.

The core of this package (``network``, ``results``, ``compare``) uses only the standard library and
the generated CIM classes. Solver-specific subpackages (``opendss``, ``pandapower``, ``pgm``) import
their solver lazily and need the matching optional extra, e.g. ``pip install cim100-sdk[opendss]``.

See ``docs/LOADFLOW_PLAN.md``.
"""


class Unsupported(Exception):
    """The network uses a modelling feature that a translator or solver cannot represent."""


__all__ = ["Unsupported"]
