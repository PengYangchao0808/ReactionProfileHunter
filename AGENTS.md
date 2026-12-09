# AGENTS.md — ReactionProfileHunter V4 Coding Guide

## Scope

This repository owns the V4 S0–S4 DFT pipeline. Feature extraction and ML training are external responsibilities of `RPH_Postprocess`.

The only supported runtime is:

```text
S0 mechanism → S1 CENSO-LITE → S2 PEB → S3 low-level → S4 high-level
```

V3 orchestration, `QCTaskRunner`, Berny/QST2/IRC rescue and S2 pre-optimization are removed and must not be reintroduced.

## Authoritative locations

| Concern | Location |
|---|---|
| Pipeline orchestration and resume | `rph_core/v4_orchestrator.py`, `rph_core/utils/v4_checkpoint.py` |
| Single source of configuration | `config/defaults.yaml` |
| S1 runtime | `rph_core/steps/conformer_search/censo_lite.py`, `censo_lite_runtime.py` |
| S1 torsion deduplication | `rph_core/steps/conformer_search/torsion_signature.py`, `deduplicator.py` |
| S0 SMARTS mechanism validation | `rph_core/steps/step2_retro/smarts_matcher.py` |
| S2 PEB | `rph_core/steps/step2_retro/peb_scanner.py` |
| S3/S4 stage policy | `rph_core/steps/refinement/` (unified engine); `step3_lowlevel/` and `step4_highlevel/` are backward-compat aliases |
| QC job mapping | `rph_core/utils/qc_models.py`, `qc_jobs.py` |
| Low-level QC interfaces | `rph_core/utils/orca_interface.py`, `qc_interface.py` |
| UI state / status adapters | `rph_core/utils/ui_state.py`, `rph_core/utils/ui_adapter.py` |
| Terminal UI reporter | `rph_core/utils/ui_reporter.py` |
| Shared Rich console / theme | `rph_core/utils/shared_console.py` |
| Logging setup | `rph_core/utils/log_manager.py` |
| Live terminal watcher | `rph_core/v4_watch.py` |

## Theory contract

```text
S1: CREST/GFN2 + B97-3c SP ranking + xTB mRRHO; no DFT OPT/FREQ
S3: ORCA B97-3c OPT/OptTS → ORCA r2SCAN-3c SP
S4: ORCA M062X OPT/OptTS/FREQ → ORCA wB97M-V SP
```

All methods, paths, resources and timeouts belong in `config/defaults.yaml`. Do not hardcode them in stage code.

## Coding rules

- Use absolute `rph_core...` imports only.
- Use `pathlib.Path` for paths.
- Route every external QC job through `qc_jobs.py` and the existing QC interfaces.
- Never add `subprocess.run` to a stage module.
- Preserve XYZ, output logs and failure diagnostics when a job degrades.
- A failed S4 job must never delete or replace usable S3 outputs.
- Every stage writes a versioned manifest and is resumable through `pipeline.state`.
- **UI / logging**
  - Use `logging.getLogger(__name__)` or `LoggerMixin`; no `print()` in library code.
  - V4 logging is configured via `rph_core.utils.log_manager.setup_v4_logging()`. It configures the `root` logger, preserves host handlers, and avoids duplicate `FileHandler` registrations.
  - Console output is Rich-enhanced in TTY mode; it falls back to plain text for `--no-color`, non-TTY, or when `rich` is unavailable.
  - `rph_v4.log` is always plain text and must not contain ANSI escape sequences or Rich markup.
  - Terminal UI uses `rph_core.utils.shared_console.get_console()` and the shared `RPH_THEME`.
  - Progress reporters emit structured events via `event_callback`; UI failures are swallowed and must never abort a QC job.
  - Stage status payloads are normalized through `rph_core.utils.ui_adapter` before rendering; do not assume S3/S4 structure layouts are identical.
  - `rph_core/v4_watch.py` is the only CLI module that may render a full-screen dashboard; stage modules must not use `rich.live.Live`.

## Output contract

```text
S0_Mechanism/mechanism.json
S1_ConfSearch/product/manifest.json
S2_PEB/manifest.json
S3_LowLevel/manifest.json
S4_HighLevel/manifest.json
pipeline.state
pipeline.result.json
```

`forming_bonds` are authoritative in the S0 manifest and use 0-based XYZ indices. Each S3/S4 structure record must retain input, optimized geometry when available, output files, energies, status and `usable_for_ml`.

## V4 Pipeline Hardening (P0-P2 batches)

- `rph_core/steps/step2_retro/peb_engine.py` — unified refinement corridor planning for shared TS/INT local windows.
- `rph_core/utils/orca_failure_classifier.py` — ORCA failure parsing/classification for manifest error reporting.
- `rph_core/utils/superseded_archive.py` — archive stale stage outputs before replacement.
- `rph_core/utils/stale_recovery.py` — detect interrupted/stale runs from heartbeat artifacts before resume.
- `rph_core/utils/attempt_recorder.py` — structured attempt/audit records for QC retries and degradations.
- `rph_core/steps/refinement/engine.py` — unified S3/S4 `RefinementEngine` (3-pass DAG, soft-mode review, canonical selection).
- `rph_core/utils/provenance.py` — parent-manifest, atom-mapping and run-chain provenance utilities.
- `rph_core/utils/run_id.py` — per-run identity propagated into manifests, status snapshots and UI filtering.

## V5 stage 1 (nitrone [3+2]) — parallel package map

V5 stage 1 lives beside the V4 pipeline and **must not change V4 behaviour**. It is
organized as four independently versioned workstreams that exchange files validated by
`rph_core/v5/contracts.py`; see `docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md` for the
formats and `docs/V5_STAGE1_DEVELOPMENT_PLAN.md` for the science plan.

| Workstream | Package / entry point | Output |
|---|---|---|
| Contract | `rph_core/v5/contracts.py` | schemas, canonical hashing, enums, parquet columns, validators |
| P chemistry/S0 | `rph_core/v5/mechanism/`, `bin/rph-p` | `reaction_graph.v1.json`, `approved_edits.v1.json`, `mapping_report.v1.json` |
| C planning/execution | `rph_core/v5/planning/`, `bin/rph-c` | `obligations.json`, `qc_asset.v1.json`, `run_manifest.v1.json`, `job_state.sqlite`, `geometry_index.json` |
| F intrinsic features | `rph_features/`, `bin/rph-f` | `species/path/pair_features.parquet`, `features.v1.json` |
| T labels/training | `rph_ml/`, `bin/rph-t` | `observations.parquet`, `fold_assignments.parquet`, `oof_predictions.parquet`, `coverage.v1.json`, `models.v1.json` |

Rules specific to V5:

- V5 configuration is the additive top-level `v5:` section of `config/defaults.yaml`;
  never edit the V4 keys (`theory.*`, `refinement.*`, `step1/step2`, `resources`) for V5.
- `rph-p map` turns unmapped workbook SMILES into mapped species + `approved_edits.v1`
  with a deterministic, template-aware graph search
  (`rph_core/v5/mechanism/mapping.py`); rows that cannot be mapped cleanly stay in
  `mapping_report.v1.json` and never enter the graph.
- `run_pending` keeps a **dry-run** default that writes contract-shaped assets with
  deterministic synthetic evidence. `rph-c run --real` dispatches the same obligations
  through `rph_core/v5/planning/executor.py`, which routes every job type to
  `rph_core/utils/qc_jobs.py` (ORCA/CREST/xTB/AvgFlow) and records real energies,
  frequencies and file hashes; starting geometries come from
  `rph_core/v5/planning/geometry.py` (RDKit embed, map-number -> XYZ order) and
  prior-level `geometry_index.json` files.
- L4 is **two jobs**: `conformer_generate` + `conformer_search`. The default
  generation engine is **CREST GFN-FF on CPU** (`engine: crest`): one full
  search (`crest input.xyz -gff -T <n> --ewin 10`), then a stereo gate and a
  **6 kcal GFN-FF preselection**; it writes the four-file contract `raw.xyz`,
  `accepted.xyz`, `stereo.jsonl` and `generation_manifest.json` (raw + accepted
  hashes, window counts, wall time).  CREST is launched with the species
  charge/spin, the runtime `--resources` timeout/thread ceiling (never the
  config default), and a fresh `crest/attempt_NN/` directory per attempt; a
  timeout or non-zero exit is `crest_search_incomplete` (the partial ensemble
  stays as a diagnostic), and the 6 kcal preselect anchors on the lowest
  **stereo-valid** frame. `conformer_search` (CPU) consumes the
  generation job's `accepted.xyz` (no second raw gate), then runs GFN2-xTB
  **tight** opt -> unconditional post-opt stereo re-check -> symmetry-aware dedup
  -> 6 kcal candidates -> **electronic-energy ranking** (`retention_rule:
  electronic_energy_only`): no HF-3c/mRRHO layer, `conformers.xyz` holds the
  retained candidates sorted by `E_GFN2`, and `best_conformer.xyz` is the lowest
  one. The L4 `single_point` that follows is ORCA **r2SCAN-3c** on that
  conformer. A generation job that cannot reach 256 accepted frames fails with
  `low_stereo_yield`; the CPU hard floor is also 256 (`256–511 low_yield`).
  The **AvgFlow 64M GPU engine stays implemented** behind `engine: avgflow`
  (adaptive per-round stereo gate, `max_raw_conformers=16384`, checkpoint/resume,
  same four-file contract); switching back is a job-spec change,
  `docs/V5_L4_AVGFLOW_ASSET_ARCHIVE.md` records the model/asset inventory, and
  `docs/V5_L4_ELECTRONIC_ENERGY_CALIBER.md` is the current L4 caliber.
  There is **no runtime CREST fallback inside `conformer_search`**; the
  generation engine is chosen by config only. `rph-c run --class gpu|cpu`
  executes one node's share (the default L4 share is all CPU); the other class
  stays pending. A dry-run `conformer_generate` is `skipped`, never a fabricated
  `done`.
- The research workbook and its derivatives are **never committed** (public repo):
  local products go to `.v5_local/`; tests use synthetic fixtures only.
- V5 tests: `pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py
  tests/test_v5_planning.py tests/test_v5_l4_two_jobs.py
  tests/test_v5_avgflow_adapter.py tests/test_v5_stereo_filter.py
  tests/test_v5_stereo_postopt.py tests/test_v5_conformer_ensemble.py
  tests/test_v5_thermo_ensemble.py tests/test_v5_l4_real_mocked.py
  tests/test_v5_crest_generation.py
  tests/test_v5_features.py tests/test_v5_ml.py tests/test_v5_m0_integration.py`;
  the M0 demo is `python scripts/v5/m0_demo.py`. CI also runs the V5
  contract/planning subset.

## Verification commands

```bash
python -m py_compile rph_core/v4_orchestrator.py rph_core/steps/refinement/engine.py
python scripts/ci/check_imports.py rph_core
pytest -q tests/test_v4_protocol_contract.py tests/test_v4_checkpoint.py tests/test_v4_stage_calculator.py tests/test_v4_ui.py
```

Real WSL execution follows `docs/WSL_TEST_PLAN_V4.md`. Do not run a large benchmark until the T0–T6 gates in that document pass.
