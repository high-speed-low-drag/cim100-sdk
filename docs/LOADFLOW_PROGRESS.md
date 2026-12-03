# Load flow benchmarks: development log

The milestone history of the load flow benchmarks, with the findings of each independent review and
the fixes applied. The plan is in `docs/LOADFLOW_PLAN.md`; `benchmarks/README.md` is the current
user documentation.

## Picking up the work
1. Check out the branch, then `uv sync --all-extras && uv run pytest -q && uv run ruff check .`, and
   in `benchmarks/`: `uv sync && uv run pytest -q && uv run cim100-bench report`.
2. Read this file and `docs/LOADFLOW_PLAN.md`.

## Milestones
| # | Title | Status | Commits |
|---|---|---|---|
| L0 | Plan, progress log, scaffold | done (self-reviewed: scaffold only) | see git log "L0:" |
| L1 | Results schema + comparator + NetworkIndex | done (review: FAIL, 1 blocker + 7 minor; all fixed with regression tests) | 6cf6948, 0d769ee, see git log "L1:" |
| L2 | B1 + OpenDSS translators + reference | done (review: PASS WITH NITS, 4 major fixed) | 46b377f, see git log "L2:" |
| L3 | B2 IEEE 13 + OpenDSS extensions + reference | done (review: PASS WITH NITS, all fixed) | 161721b, see git log "L3:" |
| L4 | pandapower translator + runner | done | see git log "L4:" |
| L5 | Power Grid Model translator | done | d36b43d, see git log "L5:" |
| L6 | B3 MV/LV unbalanced | done | see git log "L6:" |
| L7 | B4 SWER | done | see git log "L7:" |
| L8 | Report, docs, final review, PR | done | see git log "L8:" |

## Notes
- 2026-12-04: Solver versions checked on macOS arm64 / Python 3.12: OpenDSSDirect.py 0.9.4 (DSS-Python
  0.15.7), pandapower 3.5.6, power-grid-model 1.13.247 (has `asym_line`).
- L0: extras `opendss`, `pandapower`, `pgm`, `loadflow` added to the root pyproject; the
  `benchmarks/` uv project depends on `cim100-sdk[loadflow]` (editable path source).
- L1 review (independent): blocker = generated ids (gen0...) of mrid-less objects matched across
  documents when reading SV with a network context; fixed (context keyed by real mrids only, merge
  only on the same class). Also: per-conductor SvPowerFlow definition documented (translators must
  convert delta branch powers S_ab to per-conductor V_k conj(I_k)); empty reference no longer passes;
  missing base voltage reported; voltage angle gated at |V| > 0.01 pu; incomplete/duplicate SV
  handled; external refs warn/raise. Open: warn when a <3-phase node uses the default nominal/sqrt(3)
  base; handle in L7 (SWER) with explicit v_base overrides.
- L2 review (independent): verified units, cmatrix, kvar, Vsource, B1 Dyn11 angle. Fixed: (1) OpenDSS LeadLag
  depends on which winding is HV, not on order; it is now chosen from rated voltages. A new numpy
  three-unit transformer test (Dyn11/Dyn1 x HV-first/LV-first) fails with the old rule.
  (2) build_view now raises for magnetising g/b, r0/x0 != r/x, Yn grounded=false, grounding
  impedance, ungrounded unbalanced loads, connected=false, PhaseTapChanger, tap control enabled.
  (3) A closed switch must have both terminals in one TopologicalNode, and every bus must be
  connected to the source. (4) ACLineSegmentPhase sequence numbers are validated and diagonal
  entries required. Also: missing source r/x and line r0/x0 now raise; p/q vs pfixed/qfixed
  resolved per object; duplicate EnergyConsumerPhase rejected.
- Design change (for L3): single-phase transformers and regulators are PowerTransformer +
  PowerTransformerEnd with connectionKind=I and 1- or 2-phase terminals (CGMES classes) instead of
  TransformerTank/asset info. Fixed taps come from RatioTapChanger.step (SSH). Constant Z and I loads
  are supported (pure LoadResponseCharacteristic). Frequency comes from BaseFrequency.
- L3: the B2 OpenDSS reference (from CIM) vs the published IEEE 13 results: worst |dV| 0.0013 pu and
  |d angle| 0.07 deg (all downstream of 670, explained by the distributed-load lumping); input
  power 3576.7 kW vs 3577.2 kW published. Published package: IEEE PES feeder13.zip (data read from
  the .doc; not committed).
- L3 review (independent): no data or mapping errors found. Applied: Kersting distributed-load split (2/3 at
  670 at 500 ft, 1/3 at 671), which brings OpenDSS vs published to <= 0.0002 pu / 0.01 deg; the
  published test is tightened to 0.0005 pu / 0.03 deg / 0.05 % P / 0.1 % Q; added 692 and a test
  of the published powers of Z/I loads and Cap 611; parent bPerSection is per-phase b. Open: a unit
  test for a phase-to-phase single-phase winding (bus.n1.n2) goes with L7 (SWER isolating
  transformer).
- L4: pandapower findings: ext_grid is ideal in positive sequence (its sc impedance only enters
  neg/zero sequence), so the source impedance is an explicit 1 km line from an internal slack bus;
  shift_degree is the LV lag (Dyn11 = 330); tap_step_percent must be positive (the sign goes in
  tap_pos); mag0_percent must be huge (no zero-sequence magnetising, as in OpenDSS); there is no
  res_shunt_3ph, so shunt terminal power = |V|^2 conj(y). Cross-checked against OpenDSS to 4e-8 pu
  (sequence lines, LV-first Dyn11 with tap, unbalanced Y, delta, capacitor). Delta asymmetric_load
  phase a = AB (confirmed).
  Runner: `cim100-bench run` writes results/<solver>/<fid>.xml (CIM SV) and compares the CIM
  read back. B1: pandapower PASS (2.5e-8 pu); B2: pandapower unsupported (1- and 2-phase buses).
- L4 review (independent): mapping confirmed from pandapower source (ext_grid, line shunts, z base, taps,
  mag0, shunts in all sequences, per-conductor branch powers). Applied: only Dyn/YNyn accepted
  (runpp_3ph raises NotImplementedError for YNd/Yyn, which surfaced as "error"); internal source
  bus at the source bus's nominal voltage (EnergySource.nominalVoltage != bus base gave 4.8 %
  error; same fix in PGM); Dyn with an even clock rejected; `cim100-bench run` exits 1 on
  fail/error; stale results removed on unsupported/error. Kept: zero source impedance is reported
  unsupported; load/shunt terminal powers are rebuilt from the definition at solved voltages
  (load modelling errors show in voltages only) - state in the report; full-precision floats in
  results (byte-identical here; revisit if cross-platform churn appears).
- L5: PGM translator: source impedance as an explicit line; sequence lines -> line, phase-matrix
  lines -> asym_line (exact for untransposed lines); transformer clock = CIM phaseAngleClock of end 2
  (LV-first case verified); tap_size in volts; asym_load const P/I/Z (wye only); balanced shunt.
  Cross-checked against OpenDSS: 3.5e-8 pu (sequence lines, LV-first Dyn11 with tap, cap, P/Z/I loads)
  and 1.6e-12 pu (untransposed phase-matrix lines). B1: PASS; B2: unsupported (1-/2-phase buses).
- L6: B3 = 102 buses: 22 kV OH backbone (sequence data), 900 kvar cap, six Dyn11 22/0.433 kV
  substations (three on HV taps -2.5/-5 %), 2 x 7-pole LV circuits each (Kron-reduced 4-wire
  sequence data), seeded single-phase residential loads skewed to phase A (60/25/15 %) plus two
  three-phase commercial loads. LV phase means A/B/C = 1.049/1.088/1.111 pu (min 0.973, max
  1.162 pu: heavy unbalance + neutral shift by design). OpenDSS / pandapower / PGM all PASS
  (worst 1.2e-7 pu, 1.2e-4 A).
- L7: B4 = rural 22 kV backbone (36 km) + two 12.7 kV SWER systems behind isolating transformers
  (ISO1 on BC with +5 % tap, ISO2 on AB; secondary phase A as in the Australian source data),
  84 km of single-wire earth-return line (1x1 Carson impedance incl. earth return, charging), a
  15 kvar SWER reactor, a 22 kV phase-to-earth "1-colour" unit, single-phase 12.7/0.25 kV
  distribution transformers, LV services and PQ/Z/I customer loads. 46 node-phases, 0.959 to
  1.060 pu. OpenDSS PASS; pandapower and PGM unsupported (single-phase buses).
  Decision: no v_base override. SWER buses use BaseVoltage 22 kV and single-phase LV 433 V
  (line-to-line equivalents, the CIM convention), so per unit is V_pg / (V_nom / sqrt 3) everywhere
  and OpenDSS load/shunt kV stay consistent. (The source data uses 12.7 / 0.24 kV bases.)
  OpenDSS translator: shunt reactors (b < 0) -> Reactor. New numpy-verified test of a phase-to-phase
  single-phase winding (bus.n1.n2, BC and AB) with reactors on both sides, to 1e-7 pu (closes the
  L3 review item). B4 physics tests: equal and opposite HV currents on isolating transformers,
  SWER current continuity.
- L5 review (independent): mapping confirmed (line/asym_line conventions, uk/pk, clock = to-side lag,
  taps either side, source sk, shunt signs, result sign conventions; cascade and YNyn/Yyn/DD/YY pass).
  Applied: system frequency passed to PGM (60 Hz line charging was silently scaled by 50/60);
  I/Z loads rescaled from the load's nominal to the node's u_rated; clock parity -> Unsupported
  (PGM raised InvalidTransformerClock); duplicate LinearShuntCompensatorPhase phases rejected in
  the view; PGM load/shunt results only for connected phases; dead code removed. New tests: 60 Hz
  cases, I/Z load with BaseVoltage != bus, inconsistent clock, single-phase load result phases,
  duplicate shunt phases.
- L6/L7 review (independent): numerically sound and reproducible; OpenDSS Reactor kv semantics and the
  SWER tap direction confirmed by experiment. Applied: B3 realism (lumped 3.2 MW "rest of feeder"
  MV loads so the tail sags to 0.958 pu; boost taps only on DS3/DS5 at -2.5 %; LV now
  0.944-1.103 pu instead of up to 1.16) and wording (LV neutral folded into Z0, not Kron-reduced);
  phase-to-phase winding polarity documented (V of first phase in ABC order minus the second);
  B4 reactor gets a LinearShuntCompensatorPhase row; LV service uses the phase+neutral loop
  impedance; small single-phase units z = 3 %, X/R = 1.5; ISO2 +2.5 % tap (far customer 0.962 pu);
  earth electrodes noted as not modelled; single-phase transformer numpy test now covers taps
  (+5 %, -2.5 %) on both polarities.
- L8: report generator (`cim100-bench report`, docs/BENCHMARK_REPORT.md); phase-less
  CGMES summary SV records; benchmarks/README.md with "Deviations from CGMES".


- Final review (independent): all requirements met; no silent wrong answers found on the four
  feeders (extra check: PGM asym_line charging with B x 1000 matches OpenDSS to 1.6e-12 pu).
  Applied: process notes removed from the docs; shunts without a section count and loads without
  p/q now raise Unsupported instead of being treated as zero; stale plan statements corrected;
  docstring fixes (closed switch in B2, base voltage convention, modules not subpackages); the
  report's "Not supported" section renamed and fails get a detail; README lists `check`.

- L9: three-phase equivalents and non-native warnings. `cim100.translators.approx` rewrites a view
  for pandapower / PGM. Phantom phases. Single-wire lines -> Z1 = Z0 = self impedance. Phase-to-earth
  units -> YNyn0 bank. Phase-to-phase units -> Dyn11 (AB->a, BC->b) / Dyn5 (AC->c), with the island
  behind relabelled. Banks of single-phase units -> one YNyn0 transformer at the mean tap.
  Unsupported loads, shunts and phase-matrix line charging -> wye constant power injections,
  iterated to a fixed point (exact). The only approximations left are the mean bank tap and
  pandapower's transposed lines. `NonNativeTranslation` warnings for every workaround, including
  the native translators' (source impedance as a line, rebuilt load powers, I/Z rescaling).
  Results: B4 exact in both (1.4e-7 pu); B2 max |dV| 1.0 % (pandapower) / 1.1 % (PGM). With equal
  regulator taps PGM matches OpenDSS on B2 to 2e-8 pu. The Dyn5 path was checked against the numpy
  model. `cim100-bench approx`, docs/APPROXIMATION_REPORT.md.
