# Changelog

## [Unreleased]

### Added (documentation)

- `docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md` — post-stage-1 research roadmap:
  WP0–WP10 work packages, falsifiable hypotheses H1–H6, identifiability
  requirements, M0–M6 stage gates, near-term tasks RPH-NEXT-01..13 and the
  Phorbol prospective-validation protocol. Design document only.
- `docs/RPH_V5_Agentic_Architecture_Spec.md` — five-module (E/P/C/F/M)
  agentic architecture development spec: six architectural iron rules,
  three-level physics equation IR (Graph → Kinetic → Dissipation), deterministic
  Orchestrator with three-layer state machine, SQLite WAL blackboard,
  PREDICTIVE/EXPLANATORY isolation, residual-driven reverse loops and
  AM0–AM4 milestones. Records four open conflicts (D-1..D-4) found in the
  current V5 config/contracts. Design document only; no code changes.
- `docs/RPH_P_V5.2_DEVELOPMENT_PLAN.md` — RPH-P V5.2 development plan:
  minimal four-axis reaction classification, layered Pathway definition
  (ReactantState × Approach → TS → Product), effective terminal-state model
  Levels 0–2b, residual-driven recursive computation R0–R3, `rph-p/5.2`
  contract and the `enumerated_candidate` endpoint basis. Corrections from an
  independent math review: g_j ≡ 1 when TS conformers are explicitly
  enumerated, Σ_j δG_j = 0 gauge, L_gen + L_periph only additive across
  different intermediates, VoI (not ΔI) for recursion, Curtin–Hammett regime
  declared per system, ASSEMBLED join state and re-entrant COMPILED.
  ADR-025..027 added to the architecture spec. Design document only.
- Documentation index entries for all three documents in `README.md` /
  `README.zh-CN.md`.

## [5.0.0-stage1] - 2026-11-30

V5 stage 1: nitrone `[3+2]` full-table mechanism calculation and training
(see `docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`).

### Added

- `rph_core/v5/contracts.py` — versioned exchange contracts (`reaction_graph.v1`,
  `qc_asset.v1`, `features.v1`, `observations.v1`, `coverage.v1`), canonical
  JSON/hash rules, enum vocabularies, parquet column contracts and artifact
  validators shared by all four workstreams.
- Agent P (`rph_core/v5/mechanism/`) — `compile_graph()` from structure
  candidates + approved edits, conservation/atom-mapping checks, pathway kind
  classification (main/competitive/alternative/side-reaction), unresolved and
  divergent-review lists, provenance and label-invariant content hash; CLI
  `rph-p compile`.
- Agent C (`rph_core/v5/planning/`) — V5 L4/L3/L2/L1 theory profiles driven by
  the new additive `v5:` section of `config/defaults.yaml`, obligation planning
  (`plan_jobs`) with step-bound TS/frequency/IRC/bridge jobs, dry-run execution
  (`run_pending`) with `qc_asset.v1.json` evidence, SQLite job ledger
  (idempotency, leases, retries, resume), resource caps and evidence
  validation; CLI `rph-c plan/run/resume`.
- Agent F (`rph_features/`) — standalone F1 electronic-structure, F2 conformer
  ensemble, F3 path and F4 competition feature extraction from QC assets with
  explicit missing-value semantics and provenance; parquet bundle + feature
  index; CLI `rph-f extract`; zero QC calls on re-extraction.
- Agent T (`rph_ml/`) — workbook importer (merged cells, yield/dr label
  classification, source audit, structure candidates), observations/folds/OOF
  parquet artifacts, grouped-fold B0–B3 baselines, selectivity (`ln(A/B)` with
  one-sided bounds), ablation and coverage reporting; CLI
  `rph-t import-workbook/fit/evaluate/coverage`; `scripts/v5/audit_workbook.py`.
- M0 integration: `tests/test_v5_m0_integration.py` and
  `scripts/v5/m0_demo.py` run workbook import → compile → plan → dry-run →
  features → fit/coverage on synthetic fixtures with no QC.
- Docs: V5 implementation contract and implementation report; V5 sections in
  `README.md` / `README.zh-CN.md`.

### Fixed

- Four V4 regression tests (`test_s0_record_restore`,
  `test_v4_variant_orchestration` ×3) that constructed `V4Orchestrator` via
  `object.__new__` without `rerun_failed_s3`/`rescue_only`; the plan's V4
  regression set is now 59 passed.

## [4.0.1] - 2026-08-12

### Added

- Unified S3/S4 `RefinementEngine` (3-pass DAG: preflight → primary → rescue → canonical) under `rph_core/steps/refinement/`.
- `FidelityProfile` dataclass as the single source of S3 vs S4 stage differences (methods, bases, routes, grid/SCF, rescue flags, resources, thermo).
- P0–P2 pipeline hardening modules: `stale_recovery`, `superseded_archive`, `attempt_recorder`, `artifact_reconciler`, `identity`, `run_id`, `provenance`, `soft_mode_review`, `orca_failure_classifier`, `orca_optimization_monitor`, `irc_trajectory`, `ml_quality`.
- S2 PEB refinements: `path_selector` (TS/INT seed selection), `path_profile`, `relaxed_scan_rescue`.
- Hierarchical AGENTS.md refresh (root, `rph_core/`, `rph_core/utils/`, new `tests/AGENTS.md`) with stale V3 references corrected.
- Design docs: V4 atom-mapping contract, V4 ML contract, S3 optimization/rescue normalization plan, S2 ORCA rescue unified selection plan.

### Changed

- Standardized the supported S4 runtime on ORCA: M062X/def2-SVP OPT/OptTS/FREQ followed by wB97M-V/def2-TZVPP SP.
- Upgraded the S4 manifest and checkpoint signature schemas to v3.
- Simplified S2 to one root-level `scan_profile.png` and retired legacy publication/diagnostic plot variants.
- Selected S2 TS guesses from refined B97-3c PATH extrema; xTB PATH estimates are diagnostics only.
- Reframed S2 INT output as an S3 search seed: a pre-TS basin when resolved, otherwise a pre-TS arc-length midpoint.
- CI gate `py_compile` target updated from removed `stage_calculator.py` to `refinement/engine.py`.
- `rph_core/__init__.py` package docstring corrected from stale "v5" to "v4 - S0–S4 DFT Pipeline".

### Fixed

- Propagated ORCA grid and SCF controls into optimization and frequency routes.
- Prevented failed S4 optimizations from being marked usable for ML or checkpointed as complete.

### Removed

- Retired legacy Kneedle, xTB-TS-priority, post-TS plateau, corridor, and multi-panel plotting logic from the active S2 flow.
- Deleted V3 remnants: `stage_calculator.py`, `step3_lowlevel/engine.py`, `step4_highlevel/engine.py` (replaced by `refinement/engine.py` + alias `__init__.py` subclasses).
- Removed stale `pytest.ini` `norecursedirs` entries for nonexistent `tests/deprecated{,_v3}`.
- Excluded `scripts/audit/` ML training scripts from the release scope (out-of-bounds per AGENTS.md; belong in `RPH_Postprocess`).

## [4.0.0] - 2026-07-13

### Added

- S0 mechanism validation and manifest generation.
- S1 CENSO-LITE conformer search with torsion-signature deduplication.
- S2 PEB scanning.
- S3 low-level ORCA B97-3c optimization and r2SCAN-3c single-point calculation.
- S4 high-level Gaussian M062X optimization and ORCA wB97M-V single-point calculation.
- Versioned manifests, checkpoint/resume state, structured UI events, and V4 contract tests.

### Changed

- V4 is the supported runtime: S0 mechanism → S1 CENSO-LITE → S2 PEB → S3 low-level → S4 high-level.
- Feature extraction and ML training remain external responsibilities of `RPH_Postprocess`.

### Removed

- V3 orchestration, `QCTaskRunner`, Berny/QST2/IRC rescue, and S2 pre-optimization.

### Validation

- Automated tests cover V4 protocol contracts, checkpointing, stage calculation, and UI adapters.
- Real WSL/QC validation remains governed by `docs/WSL_TEST_PLAN_V4.md`.
