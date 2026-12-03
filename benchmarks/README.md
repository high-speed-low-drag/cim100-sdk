# cim100-benchmarks

Distribution feeders defined strictly in CIM, with reference load flow results stored in CIM. Any
solver can be checked for interoperability against them. The references come from OpenDSS, and the
repository also contains translators for pandapower and Power Grid Model (CIM → solver model and
solver results → CIM). Each solver reads the same `network.xml`, writes its per-phase results as
CIM, and those CIM results are compared with the reference.

The current matrix and worst-case differences are in [`docs/BENCHMARK_REPORT.md`](docs/BENCHMARK_REPORT.md).

| Feeder | What it tests | OpenDSS | pandapower | Power Grid Model |
|---|---|---|---|---|
| **B1** balanced 10-bus, 11 kV | baseline: balanced loads, Dyn11 transformer, sequence-data lines | reference | pass | pass |
| **B2** IEEE 13 Node Test Feeder (60 Hz) | untransposed phase-matrix lines, 1- and 2-phase laterals, single-phase regulators, delta/wye PQ/Z/I loads, capacitors, switch, Kersting distributed load | reference (checked against the published results) | unsupported | unsupported |
| **B3** artificial 22 kV / 400 V MV-LV, 102 buses | heavy single-phase unbalance (60/25/15 % on A/B/C), six Dyn11 substations with off-neutral taps, zero-sequence currents, size | reference | pass | pass |
| **B4** artificial rural 22 kV with 12.7 kV SWER | phase-to-phase isolating transformers, single-wire earth return lines with charging, SWER reactor, single-phase distribution transformers, PQ/Z/I loads | reference | unsupported | unsupported |

B3 and B4 draw on the Australian rural and MV-LV networks in [`examples/mvlv-networks`](../examples/mvlv-networks):
the voltage levels, Dyn11 22/0.433 kV units, the SWER isolating transformer convention (a
phase-to-phase primary and SWER conductor `A`) and typical conductor data.

## Usage

```
cd benchmarks
uv sync                          # installs cim100-sdk[loadflow]: OpenDSS, pandapower, Power Grid Model
uv run pytest -q                 # committed files are current and reproducible; physics checks
uv run cim100-bench build        # feeders/<id>/network.xml from the Python builders
uv run cim100-bench reference    # feeders/<id>/reference.xml from OpenDSS
uv run cim100-bench check        # re-solve with OpenDSS and compare with the committed reference
uv run cim100-bench run [b1 ...] [--solver pgm]   # solve, write results/<solver>/<id>.xml, compare
uv run cim100-bench report       # all solvers x all feeders -> docs/BENCHMARK_REPORT.md
uv run cim100-bench approx       # pandapower/PGM via three-phase equivalents -> docs/APPROXIMATION_REPORT.md
```

`run` and `report` exit with status 1 if any solver fails or errors. Unsupported cases are reported
with the reason and do not count as failures.

## Files

```
feeders/<id>/network.xml       the feeder: EQ + TP + SSH content in one CIM100 CIMXML document
feeders/<id>/reference.xml     OpenDSS results: SV document that refers into network.xml by mRID
results/<solver>/<id>.xml      each solver's results, same format
results/<solver>-approx/<id>.xml  pandapower / PGM results through three-phase equivalents
docs/BENCHMARK_REPORT.md       generated report
docs/APPROXIMATION_REPORT.md   generated report: % differences of the three-phase equivalents
src/cim100_benchmarks/         feeder builders, suite, CLI, report
```

The translators are in the SDK itself (`cim100.translators`, extras `cim100-sdk[opendss]`,
`[pandapower]`, `[pgm]`, or `[loadflow]` for all three):

| Module | Purpose |
|---|---|
| `network` | `build_view`: CIM → a solver-neutral `NetworkView` (strict: raises `Unsupported` rather than ignoring data) |
| `opendss`, `pandapower`, `pgm` | `to_dss` / `to_pandapower` / `to_pgm` and `solve(view) -> LoadFlowResults` |
| `results` | `LoadFlowResults`, `write_results` / `read_results` (SV CIMXML), `terminal_currents` |
| `topology` | `index_network`: nodes, terminals and per-unit bases |
| `compare` | `compare(reference, candidate, index)` with `Tolerances` |
| `approx` | `solve(view, "pandapower" \| "pgm")`: three-phase equivalents for single-/two-phase networks (SWER included), mapped back to the CIM phases |

## Testing another solver

1. Read `feeders/<id>/network.xml` (`cim100.serialization.read_cimxml`, or any CIM100 CIMXML reader).
2. Solve it, and express your results as `LoadFlowResults`, keyed by the CIM mRIDs. Voltages are
   per TopologicalNode and phase: complex phase-to-ground volts. Powers are per Terminal and
   phase: per-conductor S = V_k conj(I_k), flowing into the equipment.
3. Write them with `write_results(results, network, path)`, or write the same SV document yourself.
4. Compare the CIM:

```python
from cim100.serialization import read_cimxml
from cim100.translators.compare import compare
from cim100.translators.results import read_results
from cim100.translators.topology import index_network

net = read_cimxml("feeders/b3/network.xml")
ref = read_results("feeders/b3/reference.xml", net)
mine = read_results("my_results/b3.xml", net)
c = compare(ref, mine, index_network(net))
print(c.summary())   # markdown table; c.passed
```

Tolerances (`compare.Tolerances`):
- **Voltage magnitude:** 1e-4 pu.
- **Voltage angle:** 0.05° (only where |V| > 0.01 pu).
- **Current magnitude:** 0.5 % or 0.01 A, whichever is larger.
- **Current angle:** 0.1° (only where |I| > 1 % of the largest current).

Every node and phase, and every terminal and phase, in the reference must be present.

## Non-native translations and three-phase equivalents

When a translator uses a workaround instead of a native solver element it emits a
`cim100.translators.NonNativeTranslation` warning, e.g.

```
WARNING (non-native translation) PGM: per-phase taps in a bank not supported natively;
APPROXIMATION: the mean tap for all phases (Reg C 1.06875, Reg B 1.05000, Reg A 1.06250) [...]
```

Each message says whether the workaround is an exact equivalent or an APPROXIMATION. Filter with
`warnings.simplefilter("ignore", NonNativeTranslation)`, or turn the approximations into errors with
`"error"`.

`cim100.translators.approx` runs pandapower and Power Grid Model on networks they do not support
natively by rewriting them into three-phase equivalents. A SWER line becomes a three-phase line
with Z1 = Z0 = the wire's earth-return self impedance. Isolating transformers become Dyn banks,
phase-to-earth units become YNyn0 banks, and the added phases are left unloaded. Elements the
solver lacks become constant power loads iterated to the solved voltages, which is exact at
convergence. `cim100-bench approx` writes `docs/APPROXIMATION_REPORT.md`:

- **B4 (SWER):** exact in both solvers, about 1e-7 pu.
- **B2 (IEEE 13):** about 1 % off. The regulators share a mean tap in both solvers, and in
  pandapower the lines are also transposed.

## Results in CIM

- **`SvVoltage`:** one per TopologicalNode and phase.
  - `phase` is a `SinglePhaseKind`.
  - `v` is the phase-to-ground magnitude in V.
  - `angle` is in degrees.
- **`SvPowerFlow`:** one per Terminal and phase. `p` and `q` are in W and var, flowing into the
  equipment.
- **Per-conductor definition.** S_k = V_k · conj(I_k) for conductor k. This holds for delta loads
  and delta windings too, so it is not the power of a delta branch.
- **Currents.** These are not stored. They follow exactly from I_k = conj(S_k / V_k), so no class
  outside CGMES is needed.
- **Neutrals.** These are Kron-reduced, so no `N` values appear.
- **Phase-less summaries.** Every three-phase node also gets a phase-less `SvVoltage`
  (√3·|V1| and the angle of V1). Every three-phase terminal gets a phase-less `SvPowerFlow` with
  the total p and q. A CGMES-only consumer can read these.
- **Solver details.** The solver is recorded in `md:Model.description`, for example
  `Per-phase load flow results; solver=OpenDSS (DSS C-API 0.14.5)`. `md:Model.DependentOn` points
  to the network model.

## Network modelling

- **Lines.**
  - Balanced lines use `ACLineSegment` with `PerLengthSequenceImpedance` (r, x, bch, r0, x0, b0ch).
  - Untransposed, partial-phase and SWER lines use `ACLineSegmentPhase` and
    `PerLengthPhaseImpedance` with `PhaseImpedanceData`. The neutral and earth return are
    Kron-reduced into the matrix; a SWER line is a 1 × 1 matrix that includes the Carson earth
    return.
  - In B3 the LV neutral impedance is folded into Z0 (the neutral is earthed at the transformer
    only), so LV voltages include the neutral shift caused by unbalance.
- **Transformers.**
  - Two-winding `PowerTransformer` with `PowerTransformerEnd` (ratedU, ratedS, r, x,
    connectionKind, phaseAngleClock).
  - Single-phase units have `connectionKind = I` on 1- or 2-phase terminals, with ratedU equal to
    the winding's own voltage. A phase-to-phase winding is an `I` winding on a two-phase terminal,
    for example a SWER isolating transformer on `BC`.
  - **Polarity:** the voltage of a phase-to-phase winding is V(first phase in ABC order) minus
    V(second), for example V_B − V_C on `BC` and V_A − V_C on `AC`. `PhaseCode` itself is
    unordered, and the reversed choice gives the same magnitudes but angles 180° out on every
    bus behind the winding.
  - Fixed taps use `RatioTapChanger.step`.
- **Loads.** `EnergyConsumer` + `EnergyConsumerPhase` + `phaseConnection` (Y or D) +
  `LoadResponseCharacteristic` for constant power, current or impedance. For delta loads, phase A
  is AB, B is BC and C is CA.
- **Shunts.** `LinearShuntCompensator` (and `LinearShuntCompensatorPhase`). Capacitors have
  positive bPerSection and reactors negative.
- **Source.** `EnergySource` (nominalVoltage, voltageMagnitude, voltageAngle, r, x, r0, x0) is
  the slack bus.
- **Frequency.** Taken from `BaseFrequency`.
- **Base voltages.** `BaseVoltage.nominalVoltage` is line-to-line, also on single-phase buses. The
  SWER buses use 22 kV, which is 12.7 kV phase-to-ground, so per unit is always
  V_phase-ground / (V_nominal / √3).

## Deviations from CGMES

The goal is to stay as close to CGMES 3.0 as possible, and to use other CIM100 classes only where
CGMES has no way to express distribution data. Every class used below is in CIM100 and is expected
in CDPSM, so the files can be moved to CDPSM once its profiles are public.

| What | Used here | CGMES 3.0 |
|---|---|---|
| Per-phase voltages and powers | `SvVoltage.phase`, `SvPowerFlow.phase`, several SvVoltage per node | no `phase`; one SvVoltage per node. Phase-less summary records are included as well |
| Unbalanced and partial-phase lines | `ACLineSegmentPhase`, `PerLengthPhaseImpedance`, `PhaseImpedanceData` | not in any CGMES profile |
| Sequence line data per length | `PerLengthSequenceImpedance` | not in CGMES, which puts r, x, … directly on `ACLineSegment` (B1 and B3 could be expressed that way) |
| Per-phase loads | `EnergyConsumerPhase` | not in CGMES |
| Per-phase shunts | `LinearShuntCompensatorPhase` (B2) | not in CGMES |
| Single-phase windings | `WindingConnection.I` on 1- and 2-phase terminals | CGMES has the literal, but its transformers are three-phase |
| Load model | `LoadResponseCharacteristic` | same as CGMES |
| Feeder container | `Feeder` | CGMES uses `Line` / `VoltageLevel` / `Substation` |
| One file per feeder | EQ, TP and SSH content in one document; SV in a second document that refers in by mRID | one file per profile, linked by `md:Model.DependentOn` |
| Units | SI (V, W, var, m), as written by the SDK's generic CIMXML writer | fixed multipliers (kV, MW, km); `cim100.serialization.cgmes.write_cgmes` rescales |
| Profile header | no CGMES profile URI on the results (they are not CGMES-conformant) | — |

## How the references are verified

- **OpenDSS translator.** Checked against independent numpy nodal models to 1e-7 pu:
  - phase-matrix lines with wye and delta loads;
  - delta-wye transformers, Dyn11 and Dyn1, with the HV winding as either end in CIM;
  - single-phase phase-to-phase windings with shunt reactors.
  See `tests/translators`.
- **B2 against the published IEEE 13 results:**
  - voltages within 0.0005 pu and 0.03°;
  - powers within 0.05 % (P) and 0.1 % (Q), with Z and I loads and capacitors checked separately.
  See `tests/test_b2_published.py`.
- **Cross-checks between solvers.** pandapower and Power Grid Model each agree with OpenDSS to
  about 1e-7 pu on the feeders they support. Unit tests cover taps, LV-first winding order,
  constant-current and constant-impedance loads, and 60 Hz.
- **Physics checks on the references:**
  - power balance at every node;
  - equal and opposite currents in phase-to-phase windings;
  - SWER current continuity.

## Not covered yet

- Three-winding and centre-tapped (split-phase) transformers, `TransformerTank`, and regulator
  control. B2's regulators use the published fixed taps.
- Neutral conductors and grounding impedances as explicit elements (neutrals are Kron-reduced).
- DER, switching devices other than closed switches merged by topology, and time series.
