# Load flow benchmark feeders: plan

Written 2026-12-04. Goal: a set of benchmark distribution feeders defined **strictly in CIM**, with
reference load flow results **also stored in CIM**. Any load flow engine can then be tested for
interoperability: read the CIM network, solve, write the results as CIM, and compare them with the reference.

```
 CIM network ──► translator ──► solver ──► results translator ──► CIM results ──► compare with reference
 (benchmarks/)   (cim100.translators.<solver>)                   (SV, per phase)  (cim100.translators.compare)
```

- **Reference solver:** OpenDSS (via `opendssdirect.py`).
- **Solvers under test:** pandapower (`runpp_3ph`) and Power Grid Model (asymmetric power flow).
- **Compared quantities:** node voltage per phase (magnitude and angle) and terminal current per phase
  (magnitude and angle).
- If a solver cannot represent a feeder (e.g. SWER), it is reported as `unsupported` with a reason, not as
  a failure. A solver that runs but gives results outside tolerance is reported as `fail`.

## Decisions (Michael, 2026-12-04)
1. **Layout:** translators live in the core package as `cim100.translators`, with each solver as an
   optional extra (`cim100-sdk[opendss]`, `[pandapower]`, `[pgm]`, `[benchmarks]`). The core stays
   import-clean without them. Feeder builders, committed CIM files and the runner live in the
   `benchmarks/` workspace (same pattern as `examples/mvlv-networks`).
2. **Results in CIM:** stay as close to CGMES as possible. Where CGMES cannot express something
   (per-phase data), use the fewest extra CIM100 classes or attributes possible, so the results can be
   ported to CDPSM later. Every non-CGMES class or attribute used is listed in
   `benchmarks/README.md` ("Deviations from CGMES").
3. **Feeders:** a mix. B2 is the IEEE 13-node test feeder converted to CIM. B1, B3 and B4 are artificial;
   B3 and B4 draw on the characteristics of the Australian MV-LV networks.
4. **Branch:** `claude/loadflow-benchmarks`, with incremental commits. One PR into `main` when everything
   below is done.

## Results schema (CIM)
| Quantity | CIM | CGMES? |
|---|---|---|
| Node voltage, per phase | `SvVoltage` (→ `TopologicalNode`), `phase: SinglePhaseKind`, `v` = phase-to-ground magnitude (V, SI in memory), `angle` (deg) | class yes; `phase` is CIM100-only |
| Terminal power, per phase | `SvPowerFlow` (→ `Terminal`), `phase`, `p`, `q` (W, var; flow **into** the equipment at that terminal) | class yes; `phase` CIM100-only |
| Terminal current, per phase | Derived exactly: I = conj((p + jq) / V), using the SvVoltage of the terminal's TopologicalNode and phase | no new class |
| Tap positions, switch states | `SvTapStep`, `SvSwitch`/`SvStatus` | yes |

- Balanced feeders also get a positive-sequence `SvVoltage` with no phase (pure CGMES SV), so CGMES-only
  tools can read them.
- Because currents are derived from per-phase S and V, no class outside CGMES is needed for them. The comparator
  works from these derived currents. If needed later, explicit currents can be added as
  `Analog`/`AnalogValue` measurements (`measurementType="LineCurrent"`, `phases`).
- Floats are written with full `repr` precision (to be checked in M1).

## Network modelling (CIM)
- **Topology:** `ConnectivityNode` plus `TopologicalNode` (TP), with `Terminal.phases` on every
  terminal.
- **Balanced three-phase lines:** `ACLineSegment` r/x/bch (+ r0/x0/b0ch) (CGMES).
- **Unbalanced or partial-phase lines:** `ACLineSegmentPhase` (one per conductor, `phase`,
  `sequenceNumber`) plus `PerLengthPhaseImpedance` with `PhaseImpedanceData` (row, column, r, x, b per length).
  These are CIM100/CDPSM classes and the minimum needed for unbalance. Neutrals are Kron-reduced into the
  phase matrix; there is no explicit neutral conductor.
- **Loads:** `EnergyConsumer` + `EnergyConsumerPhase` (`pfixed`/`qfixed` per phase) +
  `phaseConnection` (`PhaseShuntConnectionKind` Y / D) + `LoadResponseCharacteristic` (constant power by
  default).
- **Source:** `EnergySource` (nominalVoltage, voltageMagnitude, voltageAngle, r/x/r0/x0) is the slack.
- **Three-phase transformers:** `PowerTransformer` + `PowerTransformerEnd` (ratedU, ratedS, r, x,
  connectionKind, phaseAngleClock, grounding), as in CGMES.
- **Single-phase / per-phase-regulated transformers** (IEEE 13 regulators, SWER isolating and
  distribution transformers): one `PowerTransformer` per phase unit with `PowerTransformerEnd`s
  (`connectionKind = I`, ratedU = the winding's own voltage), with the terminal carrying one phase
  (phase-to-ground winding) or two phases (phase-to-phase winding). This stays within CGMES classes;
  CDPSM `TransformerTank` modelling can be added later.
- **Regulators:** `RatioTapChanger` with **fixed** taps given by `step` (SSH) and control disabled, so
  every solver solves the same network. Tap control behaviour is out of scope.
- **Frequency:** `BaseFrequency` (50 Hz if absent).
- **Load models:** constant P, I or Z (pure `LoadResponseCharacteristic`), as IEEE 13 needs.
- **Capacitors:** `LinearShuntCompensator` (+ `LinearShuntCompensatorPhase` when per phase).
- **Switches:** `Switch`/`Breaker` with `normalOpen`; closed switches merge into one TopologicalNode.

## Comparison tolerances (defaults; can be changed per feeder)
| Quantity | Pass if |
|---|---|
| Voltage magnitude | abs error ≤ 1e-4 pu (of the node's nominal phase-to-ground voltage) |
| Voltage angle | abs error ≤ 0.05° |
| Current magnitude | error ≤ max(0.5 % of reference, 0.01 A) |
| Current angle | error ≤ 0.1° (only checked where \|I\| > 1 % of the feeder's largest current) |

- Every comparison writes a per-quantity table (worst error and where it occurs) and a
  pass / fail / unsupported verdict.

## Package layout
```
src/cim100/translators/
  network.py        CIM graph -> solver-neutral NetworkView (buses/phases, branches with Zabc, transformers,
                    loads, sources, switches); validates what is supported and raises Unsupported(reason)
  results.py        per-phase results <-> CIM SV objects (write/read), current derivation
  compare.py        compare two CIM result sets -> Report
  opendss/          to_dss (pure text, no dependency), run (opendssdirect), results_to_cim
  pandapower/       to_pandapower, run, results_to_cim   (+ capability check)
  pgm/              to_pgm, run, results_to_cim          (+ capability check)
benchmarks/         uv workspace project "cim100-benchmarks"
  src/cim100_benchmarks/feeders/b1_*.py ... builders (CIM in code)
  feeders/<id>/network.xml        committed CIMXML (EQ+TP content)
  feeders/<id>/reference.xml      committed OpenDSS reference results (SV)
  runner (CLI): build | reference | run --solver X | report
  docs/BENCHMARK_REPORT.md        generated matrix of solver x feeder results
```

## Feeders (increasing complexity)
| ID | Feeder | Characteristics | Expected pandapower / PGM |
|---|---|---|---|
| B1 | 10-bus balanced radial, 11 kV | 3-phase lines (sequence impedance), balanced Y PQ loads, one 11/0.433 kV Dyn11 transformer | pass / pass |
| B2 | IEEE 13-node | unbalanced phase matrices, 1- and 2-phase laterals, Y and D loads, regulators (fixed taps), in-line transformer, capacitors, switch | partial or unsupported (1- and 2-phase laterals) |
| B3 | Artificial MV/LV, ~100+ buses | 22 kV backbone, several Dyn11 distribution transformers, 400 V LV with heavy single-phase unbalance (Kron-reduced 4-wire) | pp: lines sequence-only (non-transposed may fail); PGM: asym_line |
| B4 | Artificial rural SWER | 22 kV 3-phase backbone, 2-phase isolating transformer to 12.7 kV SWER (single wire, earth return in the impedance), single-phase distribution transformers | likely unsupported |

## Milestones
| # | Title | Done when |
|---|---|---|
| L0 | Plan, progress log, scaffold (`cim100.translators` package, extras, `benchmarks/` project), solvers install | tests and ruff pass; `uv sync --extra benchmarks` works |
| L1 | Results schema (`results.py`) + comparator (`compare.py`) + `topology.NetworkIndex` (NetworkView moved to L2, where the first translator uses it) | unit tests: SV round trip through CIMXML, derived currents, comparator verdicts |
| L2 | NetworkView + B1 feeder + CIM→OpenDSS + OpenDSS→CIM; reference committed | B1 solves; power balance checked; reference.xml round-trips; OpenDSS result re-compared with itself passes |
| L3 | B2 IEEE 13 in CIM + OpenDSS translator extended (phase matrices, D loads, tanks/regulators, caps, switches) | OpenDSS(CIM-derived) agrees with the published IEEE 13 results within the published tolerance; reference committed |
| L4 | pandapower translator + results→CIM + runner + capability flags | B1 pass; B2 reported honestly |
| L5 | Power Grid Model translator + results→CIM | B1 pass; B2 reported |
| L6 | B3 MV/LV unbalanced feeder | reference committed; all solvers reported |
| L7 | B4 SWER feeder | reference committed; all solvers reported |
| L8 | Report generator, docs (README, deviations from CGMES), final independent review, PR | PR open |

**Each milestone:** implement, run the tests and ruff, get an independent review (fresh agent), apply the
fixes, update `docs/LOADFLOW_PROGRESS.md`, then commit and push.

## Model use (cost vs safety; Michael prefers safety)
- **Opus** (main session): design, the CIM↔solver mappings and their physics (transformers, delta loads,
  phase matrices, SWER), and the independent review of each milestone.
- **Sonnet subagents:** clearly specified code (scaffolding, CLI, report generation, tests to spec).
- **Haiku:** mechanical tasks only (e.g. reformatting data tables), always checked afterwards.
- When unsure, use the stronger model.

## Risks
- **pandapower `runpp_3ph`:** three-phase elements only, and lines from sequence data (it assumes
  transposed lines). B2–B4 will be partly `unsupported`, and non-transposed lines will show differences.
  This is expected and documented.
- **Delta-connected loads / transformer vector groups:** each solver uses a different convention for
  angles (30° shift). The comparator checks angles referenced to the source, so the translators must map
  vector groups exactly.
- **OpenDSS reference vs IEEE published results:** the published results come from a different solver, so
  small differences are expected (OpenDSS's own comparison: < 0.1 %). Check this in L3 as a sanity check
  only; the benchmark reference is OpenDSS.
