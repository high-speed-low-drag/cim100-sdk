"""Translators between CIM network models / results and load flow solvers.

The core of this package (``network``, ``results``, ``compare``) uses only the standard library and
the generated CIM classes. Solver-specific modules (``opendss``, ``pandapower``, ``pgm``) import
their solver lazily and need the matching optional extra, e.g. ``pip install cim100-sdk[opendss]``.

See ``docs/LOADFLOW_PLAN.md``.
"""


import warnings
from collections.abc import Iterable


class Unsupported(Exception):
    """The network uses a modelling feature that a translator or solver cannot represent."""


class NonNativeTranslation(UserWarning):
    """A CIM feature was translated with a workaround instead of a native solver element.

    ``exact`` workarounds (equivalents) give the same load flow as the CIM model; the others are
    approximations and change the answer.
    """


def warn_non_native(
    solver: str, what: str, how: str, *, exact: bool, items: Iterable[str] = ()
) -> str:
    """Emit a `NonNativeTranslation` warning and return its message.

    `what` is the CIM feature the solver lacks, `how` the workaround, `items` the affected elements.
    """
    names = sorted(items)
    shown = ", ".join(names[:6]) + (f" ... ({len(names)} in total)" if len(names) > 6 else "")
    kind = "equivalent (exact)" if exact else "APPROXIMATION"
    msg = f"{solver}: {what} not supported natively; {kind}: {how}"
    if shown:
        msg += f" [{shown}]"
    warnings.warn(msg, NonNativeTranslation, stacklevel=3)
    return msg


__all__ = ["NonNativeTranslation", "Unsupported", "warn_non_native"]
