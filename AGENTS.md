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
  generation engine is **ETKDGv3 + GFN-FF on CPU** (`engine: etkdg`):
  `AllChem.ETKDGv3` embeds 2000 seeds (`useRandomCoords=True`, no RDKit RMSD
  pruning, `enforceChirality=True`), then every seed is relaxed with
  `xtb --gff --opt tight` in parallel; a **6 kcal GFN-FF preselection** writes
  the four-file contract `raw.xyz`, `accepted.xyz`, `stereo.jsonl` and
  `generation_manifest.json`.  The per-seed GFN-FF scratch tree
  (`gfnff/conf_NNNN/`, ~8 MB/seed) is deleted by the generator itself after
  `raw.xyz` is verified against the manifest; the retained record is the single
  `raw.xyz` (relaxed geometry + `E_GFNFF` per frame) plus the manifest energy
  arrays.  The manifest records `stereo_filtered: false`
  and `stereo_gate: "disabled"`: ETKDG enforces the requested tetrahedral/E/Z
  stereochemistry at embed time, so the profile intentionally runs without the
  AvgFlow raw gate and without the post-opt rejection
  (`v5.levels.L4.jobs.conformer_search.parameters.stereo_gate: false`).  On the
  138–139 atom test substrates 2000 seeds embed in ~8 min and GFN-FF-relax in
  ~5 min; the 6 kcal window kept 265 reactant / 443 product frames.  See
  `docs/V5_L4_ETKDG_WORKFLOW.md`.
  `conformer_search` (CPU) consumes the generation job's `accepted.xyz`
  (no second raw gate), then runs GFN2-xTB **tight** opt -> symmetry-aware dedup
  -> 6 kcal candidates -> **electronic-energy ranking** (`retention_rule:
  electronic_energy_only`): no HF-3c/mRRHO layer, `conformers.xyz` holds the
  retained candidates sorted by `E_GFN2`, and `best_conformer.xyz` is the lowest
  one. The L4 `single_point` that follows is ORCA **r2SCAN-3c** on that
  conformer.  A short 6 kcal window caused by a GFN-FF collapse does not fail
  the job: the generator logs `low_yield`, fills to the lowest
  `fallback_frames: 200` GFN-FF frames, records
  `preselect_fallback: "lowest_n"`, and the CPU GFN2 stage applies the real
  energy window; `conformer_search.stereo.min_accepted` is 200 for that
  fallback (`200–511 low_yield`).  Generation fails only when fewer than 200
  GFN-FF frames exist.
  The **CREST GFN-FF engine stays implemented** behind `engine: crest`
  (iMTD-GC, `--ewin 10`, raw stereo gate) and the **AvgFlow 64M GPU engine**
  behind `engine: avgflow` (adaptive per-round stereo gate,
  `max_raw_conformers=16384`, checkpoint/resume); both keep the same four-file
  contract, and switching is a job-spec change.  There is **no runtime engine
  fallback inside `conformer_search`**; the generation engine is chosen by
  config only. `rph-c run --class gpu|cpu` executes one node's share (the
  default L4 share is all CPU); the other class stays pending. A dry-run
  `conformer_generate` is `skipped`, never a fabricated `done`.
- **L3 can reuse the L4 reactant/product single points.**  The L4 r2SCAN-3c
  SPs for the active species and product already ran on the same geometry and
  protocol that L3 would use; `v5.levels.L3.minimum_jobs: []` trims those two
  duplicate obligations and keeps only the TS SP.  The TS barrier gate then
  falls back to the prior-level single-point energy
  (`executor._ts_barrier_ok` reads the prior `qc_asset.v1.json`), and packaging
  falls back to the L4 SPs for the reaction/barrier reference.  The shipped
  default keeps the three L3 SPs for standalone runs; the test-set campaign
  opts into the trimmed plan.
- **L3's default edge seed is `path_scan`, a product-driven reverse SE-GSM**
  (`qc_jobs.run_gsm_search` -> `rph_core/utils/gsm_interface.py`, pyGSM/GFN2-xTB,
  closed-shell singlet). The planner emits it only when
  `v5.levels.<level>.edge_jobs` requests it; the shipped defaults request it for
  L3, while L2 keeps the historical `peb_scan` and opts in per run config with
  `v5.levels.L2.edge_jobs: [path_scan]`. Every pre-V5.1 per-row
  `run_config.yaml` has no such key, so re-planning an in-flight calculation
  keeps `peb_scan` at both levels. The new `v5.pathway` block supplies the search budget and
  `fallback: peb`; `jobs.peb_scan` is copied into `parameters.peb_fallback`, so
  both the primary and fallback protocol enter the job key. An open-shell /
  multi-fragment product or missing drive is recorded as
  `gsm_unsupported_spin` / its reason and falls back to PEB, never disguised as
  "GSM failed"; fallback assets record `engine_actual: peb` and the run
  summary reports `path_search.fallbacks`, and `rph-c plan` warns when pyGSM
  cannot resolve. pyGSM node work is serial (string growth and node
  optimisation run one node at a time), so its xTB threads follow the job's
  requested core count: `v5.pathway.gsm.threads: 0` resolves to
  `resources.cores_per_worker` (10 for the LSF `-n 10` batch) and sets both
  `OMP_NUM_THREADS` and pyGSM's `-nproc`; `mp_cores` is the separate
  coordinate-basis pool knob and stays at 1. A positive `threads` value is
  honoured but capped at the allocation. The returned `TSnode_0.xyz` is a candidate (`validated_ts:
  false`) until OptTS/Freq accepts it. pyGSM resolves through
  `executables.gsm` / `GSM_PATH` / PATH; the host-local install lives in
  `.v5_local/tools/pygsm-venv` (numpy<2, setuptools<81, `-xyz_output_format
  multixyz`; see `docs/V5_GSM_INSTALL.md`). After installing it,
  `rph-c plan --recompute search` re-keys only the path edge and its TS chain.
- **ORCA XTB2 OptTS uses the embedded xtb's OpenMP threads.**  `XTB1`/`XTB2`
  are explicit `semiempirical_xtb` profiles in `MethodRegistry` (the executor
  maps `gfn2-xtb` to `XTB2`).  The ORCA runtime env caps DFT ranks at one math
  thread but lets the semiempirical family use `OMP_THREAD_LIMIT = nprocs`;
  without this the embedded xtb reported `omp threads: 1` and OptTS ran serial
  despite `%pal nprocs 10`.  PEB scan passes `cores_per_worker` into its
  `SurfaceScanSpec` so `%pal` matches the LSF allocation (it previously inherited
  V4's 20-rank default and oversubscribed a 10-core job).  External xTB ensemble
  jobs stay one thread per frame with `workers = total_cores`.
- **L4 frame optimization has a CREST `-mdopt` backend.**  Set
  `v5.levels.L4.jobs.conformer_search.parameters.relaxation.engine: crest` to
  optimize the accepted ensemble in one CREST process
  (`-mdopt -gfn2 -opt tight -T <cores>`); the output is mapped back in input
  order and the V5 stereo/dedup/6 kcal/ranking stages still run.  The default is
  `xtb` (one 1-thread process per frame); the 50-frame, 4-core benchmark showed
  11.7% faster wall time for CREST vs four xtb workers, ~5% at 10 cores.
- **Both OptTS levels default to a calculated starting Hessian.**
  `v5.levels.{L3,L2}.jobs.ts_opt.initial_hessian: calculate` renders
  `%geom Calc_Hess true` through `QCJobSpec.initial_hessian`.  The 2026-12
  re-run showed the batch's failing OptTS attempts **already ran with
  `Calc_Hess`**: the failures were seed-limited, and the two problem saddles
  only converged to a single imaginary mode when a better seed (pyGSM, or the
  prior-level B97-3c TS geometry) was combined with the Hessian; the same
  starts without it stopped at a minimum or a partial/soft mode.  Legacy plans
  without the key keep the historical Calc_Hess fallback for TS tasks, and an
  explicit `initial_hessian: model` overrides it.  The value is part of the job
  key, so changing it re-keys the OptTS chain (and its dependents) but not the
  reference jobs.  L1 keeps the model Hessian (a DFT starting Hessian is
  expensive and L1 is not in the batch); set it explicitly there when needed.
- **An invalid reverse-SE-GSM seed retries from the PEB peak with calc_all.**
  When the `ts_opt` dependency seed came from `path_scan` and the saddle gates
  reject it (`v5.planning.ts_retry.on_invalid_path_seed: true`), the executor
  runs the level's `jobs.peb_scan` spec on demand, takes its energy maximum and
  retries one OptTS with `initial_hessian: calculate`, `recalc_hessian: 1`
  (ORCA `%geom Calc_Hess true` + `Recalc_Hess 1`, i.e. calc_all) and
  `max_cycles: 100` (`%geom MaxIter 100`).  The calibration also carries
  damping: `step: prfo`, `trust: -0.1` (fixed trust radius), `max_step: 0.1`
  and `hess_min_ev: 0.01` (P-RFO soft-mode floor).  ORCA 6.1.1 has no GDIIS
  keyword (`Step` only accepts qn/rfo/prfo); `Trust`/`MaxStep` alone do not
  bind when the step is already below them, while `HESS_MinEV` is what damps
  the soft mode that kept the row_052 step at 0.0066 au.  With this setting
  the row_052 PEB retry converged in 23 cycles (`HURRAY`, "gradient
  overachieved / reasonable displacements") with one imaginary mode
  (-332.31 cm^-1) and energy -81.2702607 Ha.  The retry is skipped when the
  path seed was already a PEB fallback, and a config without `ts_retry` keeps
  the historical frame-sweep/prior-TS chain.  The attempt is recorded under
  `ts_seed_fallback.policy = "gsm_invalid_peb_calcall"`.
- The research workbook and its derivatives are **never committed** (public repo):
  local products go to `.v5_local/`; tests use synthetic fixtures only.
- V5 tests: `pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py
  tests/test_v5_planning.py tests/test_v5_l4_two_jobs.py
  tests/test_v5_avgflow_adapter.py tests/test_v5_stereo_filter.py
  tests/test_v5_stereo_postopt.py tests/test_v5_conformer_ensemble.py
  tests/test_v5_thermo_ensemble.py tests/test_v5_l4_real_mocked.py
  tests/test_v5_etkdg_generation.py
  tests/test_v5_crest_generation.py tests/test_v5_path_search.py
  tests/test_v5_features.py tests/test_v5_ml.py tests/test_v5_m0_integration.py`;
  the M0 demo is `python scripts/v5/m0_demo.py`. CI also runs the V5
  contract/planning subset.

## Local calculation storage (.v5_local)

Research products never enter the public repo; local products live under
`.v5_local/`.  **Stage-run calculation trees** (`runs/`, `_pre_fallback/`,
pilot/benchmark outputs) **are kept in exactly one tree** so storage can be
counted and packaged without walking every campaign:

```text
.v5_local/calculations/<split>/<campaign>/<relative path>   # split = train | test
.v5_local/<campaign>/<relative path> -> calculations/...    # relative symlink (legacy)
```

- New V5 runs write to
  `.v5_local/calculations/<split>/<campaign>/rows/<row>/runs/<level>`
  (`split = train | test`); the campaign directory keeps only `inputs/`,
  `graph/`, `plan_*/`, scripts and `logs/`.  Training-set calculations from the
  older batches were grouped under `calculations/train/` (batch2_20261204,
  row039, recompute_20261203); the held-out test-set campaigns live under
  `calculations/test/`.
- Historical run trees were migrated on 2026-12-11 and their old paths are
  relative symlinks, so recorded absolute paths inside run manifests still
  resolve.  Do not create new calculation output outside `calculations/`.
- `package_20261209/` is a frozen deliverable and keeps its original layout.
- Accounting: `du -sh .v5_local/calculations`,
  `du -sh .v5_local/calculations/train`, `du -sh .v5_local/calculations/test`,
  or `scripts/calc_usage.py --campaign <campaign>` from the test-set campaign.
- Storage policy for the ETKDG L4 generator: the per-seed GFN-FF scratch tree
  (`gfnff/conf_NNNN/`, ~8 MB/seed) is deleted by the generator itself after
  `raw.xyz` is verified against the manifest; the retained record is the single
  `raw.xyz` (relaxed geometry + `E_GFNFF` per frame) plus the manifest energies.
- Scratch pruning is part of the workflow, not a manual step:
  `rph_core/v5/planning/scratch_cleanup.py::prune_job_scratch` runs in the
  runner after every job's asset is built and flushed (per-seed GFN-FF trees,
  GFN2 `opt/conf_*`, ORCA `*.gbw`/`*.densities`), while failed jobs keep their
  scratch for diagnosis.  `rph-c cleanup --run <dir>` applies the same policy to
  runs produced before the hook existed.

## Verification commands

```bash
python -m py_compile rph_core/v4_orchestrator.py rph_core/steps/refinement/engine.py
python scripts/ci/check_imports.py rph_core
pytest -q tests/test_v4_protocol_contract.py tests/test_v4_checkpoint.py tests/test_v4_stage_calculator.py tests/test_v4_ui.py
```

Real WSL execution follows `docs/WSL_TEST_PLAN_V4.md`. Do not run a large benchmark until the T0–T6 gates in that document pass.
