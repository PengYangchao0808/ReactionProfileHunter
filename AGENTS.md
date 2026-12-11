# AGENTS.md — ReactionProfileHunter V4 Coding Guide

## Scope

This repository owns the V4 S0–S4 DFT pipeline (frozen) and the round-3/4 V5-layer backend packages (`rph_e/`, `rph_core/v5/`, `rph_features/`, `rph_ml/`, `rph_service/`). RPH is the only scientific backend; feature extraction and ML training are first-class here (`rph_features/`, `rph_ml/`) instead of the V4-era external `RPH_Postprocess` wrapper. The ACP repository is the only scientific frontend.

**V4 entry points are frozen (plan §14.6, R2-2).** `bin/rph_run`, `scripts/run_*.sh` and `scripts/run_g16_worker.sh` are legacy V4 orchestration entries. They are kept for reproducing past runs only and are **not** the supported way to start new compute; do not extend them. `bin/rph` (the old short alias) was **retired on 2026-12-10**: it imported the V3 `rph_core.orchestrator` module, deleted in the V4 cleanup, so it could never run; use `bin/rph_run` or `python -m rph_core`. New work runs through V5 / RPH-C (`bin/rph-c`, later `bin/rph-flow` / `bin/rph-serve`). Do not describe V4 as "the only supported runtime".

The frozen V4 runtime contract (unchanged, for existing runs) is:

```text
S0 mechanism → S1 CENSO-LITE → S2 PEB → S3 low-level → S4 high-level
```

V3 orchestration, `QCTaskRunner`, Berny/QST2/IRC rescue and S2 pre-optimization are removed and must not be reintroduced.

## Final architecture (round 3/4 close-out)

Six layers; everything except the frozen V4 pipeline is new round-3/4 code. Two
rows were added on 2026-12-10: the Tier-0 kernels (runbook T04) and ComputePort
(runbook T06).

| Layer | Package / entry point | Responsibility |
|---|---|---|
| RPH-E | `rph_e/` (library; consumed by the service, `bin/rph-flow` and tests) | ChemEx Python core moved in: vendored `contracts/v2`, `workspace` (native V2 ingest + journal), `review` (operations / checks / claims), `literature_graph`, `mapping` (white-list `PredictInput` + `record_builder`), `observations` (`Qty` → ML labels) |
| RPH-P | `rph_core/v5/mechanism/`, `bin/rph-p` | mechanism/S0: minimal six-tool pipeline, mapping, `reaction_graph.v1`, section-6.6 auto projection |
| RPH-C | `rph_core/v5/planning/`, `bin/rph-c` | planning/execution: obligations, `qc_asset.v1`, `run_manifest.v1`, `job_state.sqlite`, geometry index, A2/A3 integrity, recheck |
| RPH-F | `rph_features/`, `bin/rph-f` | intrinsic features: registry, fields, profile, `features.v1.json` + parquet tables, feature provenance |
| RPH-ML | `rph_ml/`, `bin/rph-t` | labels/observations, folds, training/evaluation, coverage, `models.v1.json`, A6 admission report |
| RPH Service | `rph_service/`, `bin/rph-serve` | local service: the only writer of research data (`application.execute_command`), FastAPI surface `/api/rph/v1` (including the ComputePort routes), jobs/events/SSE, ingest saga, read-only projections, identity/credentials |
| Tier-0 kernels | `acp_contracts/`, `acp_chem_core/`, `acp_qc_io/` (repository root; distribution projects `packages/acp-*`, schema source `contracts/`) | runbook T04: named canonicalization `acp.canonical-json.v1+sha256` with the legacy crosswalk and hash wrappers; units / geometry / identity / AtomUID maps / atom-map handling; read-only ORCA text parsing with `ParseResult[T]`. Pure -- see "Tier-0 kernels (runbook T04)" below |
| ComputePort | `rph_service/compute_port.py`, `rph_service/compute_cli.py`, `bin/rph-compute`; HTTP `POST /api/rph/v1/compute`, `GET /api/rph/v1/compute/capabilities` | runbook T06: six commands `capabilities` / `status` / `collect` / `submit` / `resume` / `cancel`, `--json` one-line envelope, exit classes 0-5; offline replay and dry run only (`real` refused), always through `execute_command`, one static provider (`rph-c`), idempotent on `request_id` |

Vertical closed loop (round-3 deliverable): `bin/rph-flow`
(`dry-run` \| `real-check` \| `verify`) orchestrates E → P → C → F → ML
in-process for the deterministic dry run and walks the real-compute admission
chain (A2/A3/A4 → `qc.run` → integrity) behind the launch-permit brake.

Entry points and ownership rules:

- Repository scripts (no install required): `bin/rph-p`, `bin/rph-c`,
  `bin/rph-f`, `bin/rph-t`, `bin/rph-serve`, `bin/rph-compute`, `bin/rph-flow`.
  The first six are thin `sys.path` wrappers over the package `main()` functions; `bin/rph-flow`
  is a self-contained orchestration script and is **not** exported as a console
  script.
- Installed form: `pip install -e .` exposes the console scripts `rph-p`,
  `rph-c`, `rph-f`, `rph-t`, `rph-serve`, `rph-compute` (the sixth, added
  2026-12-10; `rph-serve` and `rph-compute` need `.[service]`); the heavy
  entry points need their dependency profile (`.[cli-f]`, `.[cli-t]`,
  `.[service]`, see Packaging / installation below). `bin/rph-flow` is a checkout-only script and is not
  exported.
- The service is started with `bin/rph-serve serve`; credential/link/check/
  command sub-commands are listed by `bin/rph-serve --help`.
- Rule C-3: the four domain CLIs **and** `bin/rph-flow` refuse to write a data
  root owned by a live `rph-serve` (`forbidden_writer`, exit code 2; on
  ComputePort's `rph-compute` the same `WriteForbidden` is exit class 5);
  temporary development directories stay writable. The check lives in the runtime layer
  (`rph_core/utils/write_guard.py`, probe in
  `rph_core/utils/service_lock.py`) so the domain packages never import
  `rph_service`; `rph_service/write_guard.py` is a compatibility forwarder.
- The only writer of research data is `rph_service.application.execute_command`
  (rule C1). Do not add a compute entry point beside `rph-c`'s `run_pending` /
  launch-permit path. `rph-compute` (ComputePort) is not such an entry point: it
  is a protocol front end that goes through `execute_command`, refuses `real`
  and never launches a compute job itself.

## Launch permits (compute brake)

Every external QC / post-processing launch is gated by `rph_core/utils/launch_guard.py`: launch sites call `require_launch_permit(site, kind)` immediately before starting `subprocess`; an absent, mismatched-kind or unregistered-site permit raises `LaunchForbidden`.

- `qc` permits are minted only in `rph_core/v5/planning/executor.py` by `RealExecutor.execute`, only while it really dispatches an obligation (never on dry-run / skeleton / reuse paths).
- `postprocess` permits are minted only by the field generators of round 3 (nothing mints one in round 2).
- `mint_qc_permit` / `mint_postprocess_permit` are defined **only** in `launch_guard.py`. Never add an environment-variable, global-switch, "test mode" or empty-site bypass, and never mint a permit anywhere else.
- The site registry is `launch_guard.EXPECTED_LAUNCH_SITES`, enforced by `tests/test_launch_guard.py` (negative case D-5), which also fails on any unregistered `subprocess` call site.
- `rph_core/utils/notify.py` is notification, not compute: it is exempt from permits.

## Tier-0 kernels (runbook T04)

`acp_contracts`, `acp_chem_core` and `acp_qc_io` are import packages at the
repository root (next to `rph_core`, `rph_e`, `rph_features`, `rph_ml`,
`rph_service`), so a plain checkout imports them without installation. Their
distribution projects are `packages/acp-contracts`, `packages/acp-chem-core` and
`packages/acp-qc-io`; the cross-language schema source is `contracts/`. They
hold **moved** existing pure functions (no new chemistry, no re-hashing); module
and function names are listed in `packages/<name>/README.md`.

- `acp_contracts`: named canonicalization `acp.canonical-json.v1+sha256`, the
  data-driven legacy ID/status crosswalk, generated Pydantic models, and named
  wrappers that reproduce the three LEGACY algorithms (JCS / V5 canonical /
  service sorted JSON). Existing ids and digests are never re-hashed.
- `acp_chem_core`: units (CODATA 2018), 3D geometry (Kabsch with
  `allow_reflection=False` as the default), six-level identity (`charge=None` /
  `multiplicity=None` stays `None`), the reversible AtomUID <-> source position
  <-> XYZ map, pure atom-map handling. RDKit is imported only in
  `acp_chem_core.topology`.
- `acp_qc_io`: read-only ORCA text parsing. Every parser returns a
  `ParseResult[T]` (`parse_state` complete / partial / failed, `source_sha256`,
  diagnostics, termination evidence); a truncated or missing section never yields
  a fake `0.0` / `None` success; thermochemistry requires an explicit
  `ThermoProtocol`; the parser never issues a scientific verdict.

Layering and purity rules (the root gate `tests/test_kernel_layering.py` parses
every kernel module with `ast`; each kernel's own purity test under
`packages/<name>/tests` adds the logging, network and file-IO checks):

- A domain package (`rph_core`, `rph_e`, `rph_features`, `rph_ml`,
  `rph_service`) may import a kernel; a kernel **never** imports an `rph_*`
  package.
- Kernel-to-kernel edges only `acp_chem_core -> acp_contracts` and
  `acp_qc_io -> acp_contracts` / `acp_chem_core`, and only when a real public
  symbol is imported; the kernel declares that edge in its own `pyproject.toml`.
  `acp_contracts` imports neither of the other two kernels.
- No `subprocess`, `sqlite3`, `argparse` / `click`, `os.environ`, `print()`,
  network or relative-parent (`../../`) paths in a kernel; `rdkit` only under
  `acp_chem_core.topology`.
- `None` means unknown: no default (`0`, `1`, `0.0`) may replace a missing value.
- A kernel module must also fit the install profile of the entry point that
  reaches it (for example the Pydantic models of `acp_contracts` are not part of
  the base profile); `tests/test_packaging_manifest.py` walks that import graph.
- The kernels' own suites live in `packages/<name>/tests` and are run separately
  (`python -m pytest -q packages/acp-qc-io/tests`); the root suite collects only
  the layering gate.

## Authoritative locations

| Concern | Location |
|---|---|
| Pipeline orchestration and resume | `rph_core/v4_orchestrator.py`, `rph_core/utils/v4_checkpoint.py` |
| Single source of configuration | `config/defaults.yaml` |
| S1 runtime | `rph_core/steps/conformer_search/censo_lite.py`, `censo_lite_runtime.py` |
| S1 torsion deduplication | `rph_core/steps/conformer_search/torsion_signature.py`, `deduplicator.py` |
| S0 SMARTS mechanism validation | `rph_core/steps/step2_retro/smarts_matcher.py` (not imported by any entry point as of 2026-12-10 — redundancy ledger DEAD-06; decision pending) |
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
  `rph_core/utils/qc_jobs.py` (ORCA/CREST/xTB) and records real energies, frequencies
  and file hashes; starting geometries come from
  `rph_core/v5/planning/geometry.py` (RDKit embed, map-number -> XYZ order) and
  prior-level `geometry_index.json` files.
- The research workbook and its derivatives are **never committed** (public repo):
  local products go to `.v5_local/`; tests use synthetic fixtures only.
- V5 tests: `pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py
  tests/test_v5_planning.py tests/test_v5_features.py tests/test_v5_ml.py
  tests/test_v5_m0_integration.py`; the M0 demo is `python scripts/v5/m0_demo.py`.

## Packaging / installation

Packaging metadata is `pyproject.toml` (setuptools; task R3-7). The installable
distribution is `reaction-profile-hunter` and ships the five importable packages
(`rph_core`, `rph_e`, `rph_features`, `rph_ml`, `rph_service`) and bundles the
three Tier-0 kernels (`acp_contracts`, `acp_chem_core`, `acp_qc_io`) from the same
single source -- `packages/acp-*` are their own distribution projects (wheel
verified; a standalone kernel sdist is not supported); `rph_benchmark/`
is repository-internal and not packaged.

- **Dependency profiles (CLI independence, 2026-12-10).** `[project].dependencies`
  is the shared core (`numpy`, `rdkit`, `networkx`, `pydantic`, `pyyaml`, `rich`); per-entry-point sets
  live in extras: `cli-f` (`pandas`, `pyarrow`), `cli-t` (`pandas`, `pyarrow`,
  `scikit-learn`, `openpyxl`), `service` (FastAPI stack, `pypdfium2`, plus the
  F/ML group the command workers import), `v4-legacy` (`pydantic`, `matplotlib`) and
  `full` (the complete pre-split runtime set). `tests/test_packaging_manifest.py`
  walks the real import graph of every console script and fails when an import
  is not covered by its declared profile.
- `requirements.txt` is generated from `pyproject.toml` (base + `[full]` +
  `[test]`) and compared entry-by-entry by that same test; edit
  `pyproject.toml`, never the generated list.
- Supported install: `pip install -e ".[<profile>]"` from this checkout. V4/V5
  configuration is resolved relative to the source tree
  (`rph_core/utils/config_loader.py`), so the checkout stays the execution
  location; installed CLIs accept explicit `--config` paths.
- `[project.scripts]` exposes thin wrappers over existing `main()` functions:
  `rph-p`, `rph-c`, `rph-f`, `rph-t`, `rph-serve`, `rph-compute` (added
  2026-12-10, exit classes 0-5, needs `.[service]`). The frozen V4 entries
  (`bin/rph_run`, `bin/rph_watch`) are not exported.
- Frozen artefacts read via `Path(__file__)` are declared in
  `[tool.setuptools.package-data]` and `MANIFEST.in`: `rph_e/contracts/v2/**`,
  `rph_e/schemas/*.json`, `rph_core/v5/mechanism/minimal/rules/*.yaml`. Add new
  data files in both places.

## Verification commands

```bash
python -m py_compile rph_core/v4_orchestrator.py rph_core/steps/refinement/engine.py
python scripts/ci/check_imports.py rph_core
pytest -q tests/test_architecture_dependencies.py tests/test_packaging_manifest.py tests/test_rph_service_guard.py
pytest -q tests/test_kernel_layering.py
pytest -q tests/test_v4_protocol_contract.py tests/test_v4_checkpoint.py tests/test_v4_stage_calculator.py tests/test_v4_ui.py
```

Real WSL execution follows `docs/WSL_TEST_PLAN_V4.md`. Do not run a large benchmark until the T0–T6 gates in that document pass.
