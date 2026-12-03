"""Three-phase equivalents and approximations for solvers without single-/two-phase models.

pandapower (``runpp_3ph``) and Power Grid Model only have three-phase buses and branches, and each
lacks some load and shunt types. `solve(view, solver)` rewrites a `NetworkView` into one those
translators accept, solves it, and maps the results back onto the original CIM terminals, nodes and
phases. Every workaround emits a `NonNativeTranslation` warning saying whether it is exact.

Equivalents (same load flow as the CIM model):

* **Phantom phases.** Every bus becomes three-phase. Added phases carry no load and are never
  reported, so only the real phases are compared.
* **Single-wire lines (SWER, single-phase laterals).** A three-phase line with Z1 = Z0 = the wire's
  self impedance (including earth return): the phases are uncoupled, so the real phase sees
  exactly its own impedance.
* **Single-phase transformers, phase to earth.** A YNyn0 bank of three identical units (rated S x 3,
  rated U x sqrt 3, same per-unit impedance). Per-phase decoupled, so exact for the loaded phase.
* **Single-phase transformers, phase to phase (SWER isolating transformers).** A Dyn bank: an AB
  winding drives LV phase a in Dyn11, BC drives b (Dyn11), AC drives c (Dyn5, as the CIM winding
  polarity is V_A - V_C). The single-phase island behind it is relabelled onto that phase and
  mapped back afterwards (a pure renaming: voltages and angles are physical).
* **Elements the solver lacks** (pandapower: constant current / impedance loads; PGM: delta loads;
  both: single-phase or unbalanced shunts, line charging of phase-matrix lines in pandapower) become
  per-phase wye constant power loads with S_k = V_k conj(I_k) evaluated from the CIM definition at
  the solved voltages. The load flow is repeated until these powers stop changing (fixed point);
  at convergence the currents are exactly those of the original element.

Approximations (change the answer, reported as such):

* **Phase-matrix lines in pandapower** (sequence data only): the series impedance is averaged into
  Z1 = mean(Zii) - mean(Zij), Z0 = mean(Zii) + 2 mean(Zij) over the real phases (the transposed-line
  equivalent). Shunt admittance stays exact (see above).
* **Banks of single-phase units with different taps** (e.g. IEEE 13 regulators): one tap for the
  bank, the mean of the unit taps. Different unit impedances or ratings are averaged as well.
"""

from __future__ import annotations

import cmath
import math
import warnings
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from cim100.translators import NonNativeTranslation, Unsupported, warn_non_native
from cim100.translators.network import (
    PHASES,
    Bus,
    Load,
    LoadPart,
    Matrix,
    NetworkView,
    SequenceData,
    Shunt,
    Transformer,
    Winding,
)
from cim100.translators.results import LoadFlowResults

SQRT3 = math.sqrt(3)
_ANG = {"A": 0.0, "B": -120.0, "C": 120.0}


@dataclass(frozen=True)
class Capabilities:
    """What a solver translator takes natively (beyond three-phase buses and branches)."""

    name: str
    phase_matrix_lines: bool  # full 3x3 line matrices (else sequence data only)
    delta_loads: bool  # delta-connected constant power loads
    voltage_dependent_loads: bool  # wye constant current / impedance loads


CAPABILITIES = {
    "pandapower": Capabilities("pandapower", False, True, False),
    "pgm": Capabilities("pgm", True, False, True),
}


def _rotation(src: str, dst: str) -> dict[str, str]:
    """Cyclic relabelling (keeps the phase sequence) taking phase `src` to `dst`."""
    n = (PHASES.index(dst) - PHASES.index(src)) % 3
    return {p: PHASES[(PHASES.index(p) + n) % 3] for p in PHASES}


_IDENTITY = {p: p for p in PHASES}
# phase-to-phase HV winding (first, second in ABC order) -> (LV phase it drives, Dyn clock)
_DYN = {("A", "B"): ("A", 11), ("B", "C"): ("B", 11), ("A", "C"): ("C", 5)}


def _phase_maps(view: NetworkView) -> dict[str, dict[str, str]]:
    """Per bus: original phase name -> phase name in the three-phase equivalent."""
    (src,) = view.sources
    perm: dict[str, dict[str, str]] = {src.bus: dict(_IDENTITY)}

    def assign(bus: str, m: dict[str, str], what: str) -> bool:
        if bus in perm:
            if perm[bus] != m:
                raise Unsupported(f"three-phase equivalent: conflicting phase mapping at {what}")
            return False
        perm[bus] = m
        return True

    changed = True
    while changed:
        changed = False
        for ln in view.lines:
            for a, b in ((ln.bus1, ln.bus2), (ln.bus2, ln.bus1)):
                if a in perm:
                    changed |= assign(b, perm[a], f"line {ln.name!r}")
        for tx in view.transformers:
            w1, w2 = tx.windings
            if w1.bus not in perm:
                continue
            m1 = perm[w1.bus]
            if not tx.single_phase:
                if m1 != _IDENTITY:
                    raise Unsupported(f"three-phase transformer {tx.name!r} in a relabelled island")
                changed |= assign(w2.bus, dict(_IDENTITY), f"transformer {tx.name!r}")
                continue
            if len(w2.phases) != 1:
                raise Unsupported(f"single-phase transformer {tx.name!r}: two-phase secondary")
            if len(w1.phases) == 1:
                target = m1[w1.phases[0]]
            else:
                pair = tuple(sorted(m1[p] for p in w1.phases))
                target = _DYN[pair][0]  # type: ignore[index]
            changed |= assign(w2.bus, _rotation(w2.phases[0], target), f"transformer {tx.name!r}")
    missing = [view.buses[b].name for b in view.buses if b not in perm]
    if missing:
        raise Unsupported(f"three-phase equivalent: buses not reached from the source: {missing}")
    return perm


# ------------------------------------------------------------------------------------------
# elements emulated by constant power loads
# ------------------------------------------------------------------------------------------


@dataclass
class Injection:
    """An element emulated by a wye constant power load, re-evaluated at the solved voltages.

    Phases are in the equivalent's labels. ``target`` is the terminal whose power it is; for line
    charging the power is added to the line terminal's series power (``add``).
    """

    id: str
    bus: str
    target: str
    phases: tuple[str, ...]
    current: Callable[[dict[str, complex]], dict[str, complex]]  # V -> conductor currents
    add: bool = False
    s: dict[str, complex] = field(default_factory=dict)

    def powers(self, v: dict[str, complex]) -> dict[str, complex]:
        i = self.current(v)
        return {p: v[p] * i[p].conjugate() for p in self.phases}


def _load_currents(ld: Load) -> Callable[[dict[str, complex]], dict[str, complex]]:
    k = {"PQ": 0, "I": 1, "Z": 2}[ld.model]

    def f(v: dict[str, complex]) -> dict[str, complex]:
        cur = dict.fromkeys(PHASES, 0j)
        for part in ld.parts:
            if ld.connection == "Y":
                for p in part.phases:
                    s = part.s / len(part.phases) * (abs(v[p]) / (ld.v_nom / SQRT3)) ** k
                    cur[p] += (s / v[p]).conjugate()
            else:
                pairs = list(zip(PHASES, PHASES[1:] + PHASES[:1], strict=True))
                pairs = pairs if len(part.phases) == 3 else [part.phases]  # type: ignore[list-item]
                for a, b in pairs:
                    vab = v[a] - v[b]
                    s = part.s / len(pairs) * (abs(vab) / ld.v_nom) ** k
                    i = (s / vab).conjugate()
                    cur[a] += i
                    cur[b] -= i
        return cur

    return f


def _shunt_currents(sh: Shunt) -> Callable[[dict[str, complex]], dict[str, complex]]:
    def f(v: dict[str, complex]) -> dict[str, complex]:
        cur = dict.fromkeys(PHASES, 0j)
        for phs, y in sh.parts:
            if sh.connection == "Y":
                for p in phs:
                    cur[p] += y * v[p]
            else:
                pairs = list(zip(PHASES, PHASES[1:] + PHASES[:1], strict=True))
                for a, b in pairs if len(phs) == 3 else [phs]:
                    i = y * (v[a] - v[b])
                    cur[a] += i
                    cur[b] -= i
        return cur

    return f


def _charging_currents(
    phases: tuple[str, ...], y: Matrix
) -> Callable[[dict[str, complex]], dict[str, complex]]:
    def f(v: dict[str, complex]) -> dict[str, complex]:
        cur = dict.fromkeys(PHASES, 0j)
        for i, a in enumerate(phases):
            cur[a] = sum((y[i][j] / 2 * v[b] for j, b in enumerate(phases)), 0j)
        return cur

    return f


# ------------------------------------------------------------------------------------------
# building the equivalent
# ------------------------------------------------------------------------------------------


@dataclass
class Approximation:
    """A three-phase equivalent of `original` for one solver, and how to map results back."""

    original: NetworkView
    base: NetworkView  # the equivalent without the injection loads
    perm: dict[str, dict[str, str]]  # bus -> original phase -> equivalent phase
    terminals: dict[
        str, tuple[str, str, tuple[str, ...]]
    ]  # original terminal -> (eq term, bus, ph)
    injections: list[Injection] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def exact(self) -> bool:
        return not any("APPROXIMATION" in n for n in self.notes)

    def solver_view(self) -> NetworkView:
        """The equivalent with every injection as a wye constant power load at its current S."""
        loads = list(self.base.loads)
        for inj in self.injections:
            loads.append(
                Load(inj.id, inj.id, inj.bus, inj.id, inj.phases, "Y",
                     [LoadPart((p,), inj.s[p]) for p in inj.phases],
                     self.base.buses[inj.bus].v_nom, "PQ")
            )  # fmt: skip
        return replace(self.base, loads=loads)


def _scale_winding(w: Winding, rated_u: float, rated_s: float, conn: str, clock: int) -> Winding:
    """Winding of the bank with the same per-unit impedance as the unit `w`."""
    k = (rated_u**2 / rated_s) / (w.rated_u**2 / w.rated_s)
    return replace(
        w, phases=PHASES, rated_u=rated_u, rated_s=rated_s, r=w.r * k, x=w.x * k,
        connection=conn, clock=clock,
    )  # fmt: skip


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def approximate(view: NetworkView, solver: str) -> Approximation:
    """Three-phase equivalent of `view` for `solver` ("pandapower" or "pgm").

    Emits one `NonNativeTranslation` warning per kind of workaround used.
    """
    caps = CAPABILITIES[solver]
    perm = _phase_maps(view)
    used: dict[tuple[str, str, bool], list[str]] = defaultdict(list)  # (what, how, exact) -> names
    terminals: dict[str, tuple[str, str, tuple[str, ...]]] = {}
    injections: list[Injection] = []

    def note(what: str, how: str, exact: bool, name: str) -> None:
        used[(what, how, exact)].append(name)

    def keep(term: str, bus: str, phases: tuple[str, ...]) -> None:
        terminals[term] = (term, bus, phases)

    def inject(target: str, bus: str, phases: tuple[str, ...], fn: Callable, add: bool) -> None:
        injections.append(
            Injection(f"~inj{len(injections)}:{target}", bus, target, phases, fn, add)
        )

    def relabel(bus: str, phases: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(perm[bus][p] for p in phases)

    buses = {}
    for mrid, b in view.buses.items():
        buses[mrid] = Bus(b.id, b.name, PHASES, b.v_nom)
        if b.phases != PHASES:
            note(
                "single-/two-phase bus",
                "three-phase bus; added phases unloaded and not reported",
                True,
                b.name,
            )
    (src,) = view.sources
    keep(src.terminal, src.bus, src.phases)

    lines = []
    for ln in view.lines:
        keep(ln.terminal1, ln.bus1, ln.phases)
        keep(ln.terminal2, ln.bus2, ln.phases)
        if ln.phases == PHASES and ln.seq is not None:
            lines.append(ln)  # rotation-invariant (only identity maps reach three-phase lines)
            continue
        ph = relabel(ln.bus1, ln.phases)
        n = len(ph)
        idx = [PHASES.index(p) for p in ph]
        z_self = [ln.z[i][i] for i in range(n)]
        z_mut = [ln.z[i][j] for i in range(n) for j in range(n) if i != j]
        has_y = any(ln.y[i][j] for i in range(n) for j in range(n))
        if not caps.phase_matrix_lines:
            zs = sum(z_self, 0j) / n
            zm = sum(z_mut, 0j) / len(z_mut) if z_mut else 0j
            seq = SequenceData(zs - zm, zs + 2 * zm, 0j, 0j)
            z3 = [[zs if i == j else zm for j in range(3)] for i in range(3)]
            lines.append(replace(ln, phases=PHASES, z=z3, y=[[0j] * 3 for _ in range(3)], seq=seq))
            if n == 1:
                note(
                    "single-wire line",
                    "three-phase line with Z1 = Z0 = the wire's self impedance",
                    True,
                    ln.name,
                )
            elif n == 2 and z_self[0] == z_self[1]:
                note(
                    "two-phase line",
                    "three-phase line from the 2x2 matrix (equal self impedances: exact)",
                    True,
                    ln.name,
                )
            else:
                note(
                    "phase-matrix line",
                    "series impedance averaged into Z1/Z0 over the real phases (transposition)",
                    False,
                    ln.name,
                )
            if has_y:
                y = ln.y
                inject(ln.terminal1, ln.bus1, ph, _charging_currents(ph, y), True)
                inject(ln.terminal2, ln.bus2, ph, _charging_currents(ph, y), True)
                note(
                    "line shunt admittance on a phase-matrix line",
                    "per-phase injections at both ends, updated to the solved voltages",
                    True,
                    ln.name,
                )
            continue
        # PGM asym_line: embed; added phases get the mean self impedance, no coupling, no shunt
        zs = sum(z_self, 0j) / n
        z3 = [[zs if i == j else 0j for j in range(3)] for i in range(3)]
        y3 = [[0j] * 3 for _ in range(3)]
        for a, i in enumerate(idx):
            for b, j in enumerate(idx):
                z3[i][j] = ln.z[a][b]
                y3[i][j] = ln.y[a][b]
        lines.append(replace(ln, phases=PHASES, z=z3, y=y3, seq=None))
        if n < 3:
            note(
                f"{n}-phase line",
                "three-phase asym_line; added phases uncoupled, no charging",
                True,
                ln.name,
            )

    transformers = []
    banks: dict[tuple[str, str], list[Transformer]] = defaultdict(list)
    for tx in view.transformers:
        w1, w2 = tx.windings
        if not tx.single_phase:
            transformers.append(tx)
            keep(w1.terminal, w1.bus, w1.phases)
            keep(w2.terminal, w2.bus, w2.phases)
        elif len(w1.phases) == 2:
            pair = tuple(sorted(perm[w1.bus][p] for p in w1.phases))
            _, clock = _DYN[pair]  # type: ignore[index]
            s3 = 3 * w1.rated_s
            u2 = w2.rated_u * SQRT3
            if math.isclose(u2, w1.rated_u, rel_tol=1e-9):
                u2 = w1.rated_u  # keep the delta side as HV for the solver
            ws = [
                _scale_winding(w1, w1.rated_u, s3, "D", 0),
                _scale_winding(w2, u2, s3, "Yn", clock),
            ]
            transformers.append(Transformer(tx.id, tx.name, ws, f"Dyn{clock}"))
            keep(w1.terminal, w1.bus, w1.phases)
            keep(w2.terminal, w2.bus, w2.phases)
            note(
                "single-phase transformer, phase to phase",
                "Dyn bank of three units; island behind it relabelled onto the driven phase",
                True,
                tx.name,
            )
        else:
            banks[(w1.bus, w2.bus)].append(tx)
    for (b1, b2), units in banks.items():
        u1s = [u.windings[0] for u in units]
        u2s = [u.windings[1] for u in units]
        ph = [perm[b1][w.phases[0]] for w in u1s]
        if len(set(ph)) != len(ph):
            raise Unsupported(f"two single-phase transformers on one phase between {b1} and {b2}")
        name = "+".join(u.name for u in units)
        tid = units[0].id if len(units) == 1 else "~bank:" + name

        def avg(ws: list[Winding]) -> Winding:
            return replace(ws[0], rated_s=_mean([w.rated_s for w in ws]), r=_mean([w.r for w in ws]),
                           x=_mean([w.x for w in ws]), tap=_mean([w.tap for w in ws]))  # fmt: skip

        a1, a2 = avg(u1s), avg(u2s)
        s3 = 3 * a1.rated_s
        ws = [_scale_winding(a1, a1.rated_u * SQRT3, s3, "Yn", 0),
              _scale_winding(a2, a2.rated_u * SQRT3, s3, "Yn", 0)]  # fmt: skip
        if len(units) == 1:
            ws = [replace(ws[0], terminal=a1.terminal), replace(ws[1], terminal=a2.terminal)]
            keep(a1.terminal, b1, u1s[0].phases)
            keep(a2.terminal, b2, u2s[0].phases)
            note(
                "single-phase transformer, phase to earth",
                "YNyn0 bank of three identical units",
                True,
                name,
            )
        else:
            ws = [replace(ws[0], terminal=f"{tid}:1"), replace(ws[1], terminal=f"{tid}:2")]
            for u in units:
                w1, w2 = u.windings
                terminals[w1.terminal] = (f"{tid}:1", b1, w1.phases)
                terminals[w2.terminal] = (f"{tid}:2", b2, w2.phases)
            note("single-phase transformer bank", "one YNyn0 transformer", True, name)
            if len({(u.windings[0].tap, u.windings[1].tap) for u in units}) > 1:
                taps = ", ".join(f"{u.name} {u.windings[0].tap * u.windings[1].tap:.5f}"
                                 for u in units)  # fmt: skip
                note(
                    "per-phase taps in a bank", f"the mean tap for all phases ({taps})", False, name
                )
            if (
                len({(w.rated_s, w.r, w.x) for w in u1s}) > 1
                or len({(w.rated_s, w.r, w.x) for w in u2s}) > 1
            ):
                note("different unit ratings / impedances in a bank", "their mean", False, name)
        transformers.append(Transformer(tid, name, ws, "YNyn0"))

    loads = []
    for ld in view.loads:
        ph = relabel(ld.bus, ld.phases)
        parts = [LoadPart(relabel(ld.bus, pt.phases), pt.s) for pt in ld.parts]
        new = replace(ld, phases=ph, parts=parts)
        keep(ld.terminal, ld.bus, ld.phases)
        if ld.connection == "D" and not caps.delta_loads:
            inject(ld.terminal, ld.bus, ph, _load_currents(new), False)
            note(
                "delta-connected load",
                "per-phase wye injections updated to the solved voltages",
                True,
                ld.name,
            )
        elif ld.model != "PQ" and not caps.voltage_dependent_loads:
            inject(ld.terminal, ld.bus, ph, _load_currents(new), False)
            note(
                "constant current / impedance load",
                "constant power load updated to the solved voltages",
                True,
                ld.name,
            )
        else:
            loads.append(new)

    shunts = []
    for sh in view.shunts:
        keep(sh.terminal, sh.bus, sh.phases)
        ys = [y for _, y in sh.parts]
        balanced = (
            sh.connection == "Y"
            and sh.phases == PHASES
            and (
                (len(sh.parts) == 1 and len(sh.parts[0][0]) == 3)
                or (
                    sorted(p for phs, _ in sh.parts for p in phs) == list(PHASES)
                    and all(abs(y - ys[0]) <= 1e-12 * abs(ys[0]) for y in ys)
                )
            )
        )
        if balanced:
            shunts.append(sh)
            continue
        ph = relabel(sh.bus, sh.phases)
        new = replace(sh, phases=ph, parts=[(relabel(sh.bus, phs), y) for phs, y in sh.parts])
        inject(sh.terminal, sh.bus, ph, _shunt_currents(new), False)
        note(
            "single-phase / unbalanced shunt",
            "per-phase injections updated to the solved voltages",
            True,
            sh.name,
        )

    base = NetworkView(view.name, view.frequency, buses, list(view.sources), lines, transformers,
                       loads, shunts)  # fmt: skip
    ap = Approximation(view, base, perm, terminals, injections)
    label = {"pgm": "PGM"}.get(solver, solver)
    for (what, how, exact), names in used.items():
        ap.notes.append(warn_non_native(label, what, how, exact=exact, items=names))
    for inj in injections:  # start from nominal voltages
        v_ph = buses[inj.bus].v_nom / SQRT3
        inj.s = inj.powers({p: cmath.rect(v_ph, math.radians(_ANG[p])) for p in PHASES})
    return ap


def _solver(name: str) -> Callable[[NetworkView], LoadFlowResults]:
    if name == "pandapower":
        from cim100.translators import pandapower

        return pandapower.solve
    if name == "pgm":
        from cim100.translators import pgm

        return pgm.solve
    raise ValueError(f"no three-phase approximation for solver {name!r}")


def solve(
    view: NetworkView, solver: str, *, max_iterations: int = 100, tol_va: float = 1e-6
) -> LoadFlowResults:
    """Solve `view` with `solver` through its three-phase equivalent; results keyed like `view`.

    Raises RuntimeError when the injection fixed point does not converge.
    """
    ap = approximate(view, solver)
    run = _solver(solver)
    for it in range(1, max_iterations + 1):
        with warnings.catch_warnings():
            if it > 1:  # the solver translator's own notes were shown on the first pass
                warnings.simplefilter("ignore", NonNativeTranslation)
            res = run(ap.solver_view())
        worst = 0.0
        for inj in ap.injections:
            v = {p: res.voltages[(inj.bus, p)] for p in PHASES}
            new = inj.powers(v)
            worst = max([worst, *(abs(new[p] - inj.s[p]) for p in inj.phases)])
            inj.s = new
        if worst <= tol_va:
            break
    else:
        raise RuntimeError(f"{solver}: injection fixed point did not converge ({worst:.3g} VA)")
    # the last solve used the converged powers (to within tol_va); write the element powers
    for inj in ap.injections:
        for p in inj.phases:
            res.powers.pop((inj.id, p), None)
            key = (inj.target, p)
            res.powers[key] = (res.powers.get(key, 0j) if inj.add else 0j) + inj.s[p]
    out = LoadFlowResults(solver=f"{res.solver} + three-phase equivalent", info=dict(res.info))
    out.info["approximation"] = "exact equivalent" if ap.exact else "approximate"
    out.info["fixed_point_iterations"] = str(it)
    for bus, b in view.buses.items():
        for p in b.phases:
            out.voltages[(bus, p)] = res.voltages[(bus, ap.perm[bus][p])]
    for term, (eq_term, bus, phases) in ap.terminals.items():
        for p in phases:
            out.powers[(term, p)] = res.powers[(eq_term, ap.perm[bus][p])]
    return out
