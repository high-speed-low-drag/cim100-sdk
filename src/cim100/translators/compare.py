"""Compare a candidate load flow result set with a reference, per phase.

Compared: node voltage magnitude (in pu of the node's phase-to-ground base) and angle, and terminal
current magnitude and angle (currents derived from SvPowerFlow and SvVoltage, see
`results.terminal_currents`). A reference value missing from the candidate is a failure. Values
only in the candidate are counted but not judged.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from cim100.translators.results import Key, LoadFlowResults, terminal_currents
from cim100.translators.topology import NetworkIndex


@dataclass(frozen=True)
class Tolerances:
    """Pass limits (see docs/LOADFLOW_PLAN.md)."""

    v_mag_pu: float = 1e-4
    v_angle_deg: float = 0.05
    v_angle_min_pu: float = 0.01  # voltage angles judged only where |V| > this (pu)
    i_mag_rel: float = 5e-3
    i_mag_abs: float = 0.01  # A
    i_angle_deg: float = 0.1
    i_angle_min_frac: float = 0.01  # angles judged only where |I| > this x the largest |I|


@dataclass
class QuantityStats:
    """Worst error of one quantity over every compared value."""

    name: str
    unit: str
    limit: str
    compared: int = 0
    failed: int = 0
    worst: float = 0.0
    worst_key: Key | None = None

    def add(self, key: Key, error: float, ok: bool) -> None:
        self.compared += 1
        if not ok:
            self.failed += 1
        if error > self.worst or self.worst_key is None:
            self.worst, self.worst_key = error, key


@dataclass
class Comparison:
    reference: str
    candidate: str
    stats: list[QuantityStats]
    missing: list[str] = field(default_factory=list)
    extra: int = 0
    names: dict[str, str] = field(default_factory=dict)  # mRID -> label for `summary`

    @property
    def passed(self) -> bool:
        """No missing values, no failures, and at least one voltage and one current compared."""
        has_data = self.stats[0].compared > 0 and self.stats[2].compared > 0
        return has_data and not self.missing and all(s.failed == 0 for s in self.stats)

    def summary(self) -> str:
        """Markdown table of the worst errors plus the verdict."""
        verdict = "PASS" if self.passed else "FAIL"
        lines = [
            f"{self.candidate or 'candidate'} vs {self.reference or 'reference'}: {verdict}",
            "",
            "| Quantity | Compared | Failed | Worst error | Limit | Where |",
            "|---|---:|---:|---:|---|---|",
        ]
        for s in self.stats:
            where = ""
            if s.worst_key:
                where = f"{self.names.get(s.worst_key[0], s.worst_key[0])} {s.worst_key[1]}"
            lines.append(
                f"| {s.name} | {s.compared} | {s.failed} | {s.worst:.3g} {s.unit} | {s.limit} "
                f"| {where} |"
            )
        if self.stats[0].compared == 0 or self.stats[2].compared == 0:
            lines += ["", "No data: the reference has no voltages or no currents to compare."]
        if self.missing:
            shown = ", ".join(self.missing[:10]) + (" ..." if len(self.missing) > 10 else "")
            lines += ["", f"Missing from candidate ({len(self.missing)}): {shown}"]
        return "\n".join(lines)


def angle_diff(a_deg: float, b_deg: float) -> float:
    """Absolute difference of two angles in degrees, wrapped to [0, 180]."""
    return abs((a_deg - b_deg + 180.0) % 360.0 - 180.0)


def _deg(z: complex) -> float:
    return math.degrees(math.atan2(z.imag, z.real))


def _compare_set(
    ref: dict[Key, complex],
    cand: dict[Key, complex],
    label: str,
    missing: list[str],
    checks: list[
        tuple[QuantityStats, Callable[[Key, complex, complex], tuple[float, bool] | None]]
    ],
) -> int:
    for key, r in sorted(ref.items()):
        c = cand.get(key)
        if c is None:
            missing.append(f"{label} {key[0]}.{key[1]}")
            continue
        for stats, fn in checks:
            res = fn(key, r, c)
            if res is not None:
                stats.add(key, *res)
    return sum(1 for k in cand if k not in ref)


def compare(
    reference: LoadFlowResults,
    candidate: LoadFlowResults,
    index: NetworkIndex,
    tol: Tolerances | None = None,
) -> Comparison:
    """Compare `candidate` against `reference` on the network described by `index`."""
    tol = tol or Tolerances()
    vm = QuantityStats("Voltage magnitude", "pu", f"<= {tol.v_mag_pu:g} pu")
    va = QuantityStats(
        "Voltage angle",
        "deg",
        f"<= {tol.v_angle_deg:g} deg where |V| > {tol.v_angle_min_pu:g} pu",
    )
    im = QuantityStats(
        "Current magnitude", "A", f"<= max({tol.i_mag_rel:.2%}, {tol.i_mag_abs:g} A)"
    )
    ia = QuantityStats(
        "Current angle",
        "deg",
        f"<= {tol.i_angle_deg:g} deg where |I| > {tol.i_angle_min_frac:.0%} of max",
    )
    missing: list[str] = []

    no_base = sorted({n for n, _ in reference.voltages if n not in index.v_base})
    missing += [f"base voltage of node {n}" for n in no_base]
    ref_v = {k: v for k, v in reference.voltages.items() if k[0] in index.v_base}

    def v_mag(key: Key, r: complex, c: complex) -> tuple[float, bool]:
        err = abs(abs(c) - abs(r)) / index.v_base[key[0]]
        return err, err <= tol.v_mag_pu

    def v_ang(key: Key, r: complex, c: complex) -> tuple[float, bool] | None:
        if abs(r) <= tol.v_angle_min_pu * index.v_base[key[0]]:
            return None
        err = angle_diff(_deg(c), _deg(r))
        return err, err <= tol.v_angle_deg

    extra = _compare_set(ref_v, candidate.voltages, "voltage", missing, [(vm, v_mag), (va, v_ang)])

    i_ref = terminal_currents(reference, index.terminal_nodes)
    i_cand = terminal_currents(candidate, index.terminal_nodes)
    i_max = max((abs(i) for i in i_ref.values()), default=0.0)

    def i_mag(key: Key, r: complex, c: complex) -> tuple[float, bool]:
        err = abs(abs(c) - abs(r))
        return err, err <= max(tol.i_mag_rel * abs(r), tol.i_mag_abs)

    def i_ang(key: Key, r: complex, c: complex) -> tuple[float, bool] | None:
        if abs(r) <= tol.i_angle_min_frac * i_max:
            return None
        err = angle_diff(_deg(c), _deg(r))
        return err, err <= tol.i_angle_deg

    extra += _compare_set(i_ref, i_cand, "current", missing, [(im, i_mag), (ia, i_ang)])
    return Comparison(
        reference.solver, candidate.solver, [vm, va, im, ia], missing, extra, dict(index.names)
    )
