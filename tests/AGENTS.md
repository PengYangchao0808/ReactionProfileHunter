# tests/AGENTS.md

## OVERVIEW
Flat-layout test files + `conftest.py`; no `__init__.py`; `test_cli_contract_regression_support.py` is a pytest-free engine that pytest collects although it defines no tests; all QC calls mocked — no real ORCA/xTB/CREST binaries required.

## WHERE TO LOOK

| Task | Location | Notes |
|------|----------|-------|
| V3 reintroduction guard | `test_v4_no_legacy_runtime.py` | `FORBIDDEN_MODULES` (25 paths) + `FORBIDDEN_CONFIG_KEYS` (4 keys); the live enforcement of root AGENTS.md anti-patterns |
| V4 protocol contract | `test_v4_protocol_contract.py` | Legacy protocol rejection, output schema validation |
| Checkpoint/resume | `test_v4_checkpoint.py` | Hash-validated stage resume via `pipeline.state` |
| Stage engine | `test_v4_stage_calculator.py` | S3/S4 dispatch contract (legacy test name; tests the refinement engine surface) |
| UI rendering | `test_v4_ui.py` | Rich console, dashboard, ui_adapter normalization |
| Refinement passes | `test_refinement_pass{0,1,2,3}_*.py`, `test_refinement_engine_phase1.py`, `test_refinement_rescue_only.py` | 6 files covering preflight → primary → rescue → canonical |
| S2 PEB | `test_s2_*.py` (7 files) | PEB contract, intermediate selection, profile figures, ORCA GFN2 workflow |
| S0 / S1 | `test_s0_record_restore.py`, `test_v4_s0_context.py`, `test_v4_s1_full.py` | Mechanism record loading, S1 CENSO-LITE full flow |
| Run identity / provenance | `test_run_id_propagation.py`, `test_provenance.py` | Per-run identity in manifests and status snapshots |
| Stale/interrupted recovery | `test_stale_recovery.py`, `test_status_pid_heartbeat.py`, `test_superseded_archive.py`, `test_v4_artifact_reconciler.py` | Heartbeat-based stale detection, archive-before-replace |
| ORCA specifics | `test_orca6_normal_modes.py`, `test_orca_irc.py`, `test_orca_optimization_monitor.py`, `test_v4_orca_convergence.py`, `test_v4_frequency_job.py`, `test_qc_hessian_rendering.py`, `test_orca_failure_classifier` (via resource resolution) | ORCA interface parsing, convergence, frequency validation |
| Launch permits / CCCP isolation | `test_launch_guard.py`, `test_no_cccp_dependency.py` | D-5 registered-site scan; D-6 no `cccp` dependency |
| RPH-E contracts/workspace/review/mapping | `test_rph_e_*.py` (6 files) | Vendored `contracts/v2` parity, native V2 ingest, review commands/claims, `PredictInput` whitelist + declarations |
| RPH-C identity/integrity/flow | `test_v5_identity_guards.py`, `test_v5_integrity.py`, `test_rph_flow.py` | Rule A4 null identity, A2/A3 integrity, `bin/rph-flow` E→P→C→F→ML closure + C-3 write guard |
| RPH-F / RPH-ML | `test_rph_features_*.py` (5), `test_rph_ml_*.py` (2) | Registry/fields/profile, A5 real-data gate, A6 admission, B-3/B-4 label isolation |
| RPH service (rule C) | `test_rph_service_*.py` (10 files; the two `test_rph_service_compute_port*.py` files have their own row) | Single write entry, idempotency/CAS, ingest saga, C-3 `write_guard` (canonical runtime implementation + service forwarder), identity, static mounts, projections (all `tmp_path`; no real server required) |
| CLI independence / architecture | `test_architecture_dependencies.py`, `test_packaging_manifest.py` | G05 dependency direction (no `rph_service` import from domain packages), stdlib-only runtime guard, pyproject extras vs the real import graph of every console script, requirements <-> pyproject sync, retired `bin/rph` |
| Frozen CLI contract (old arguments / exit codes / failure paths) | `test_cli_contract_regression.py`, `test_cli_contract_regression_support.py`, `fixtures/cli_contract/contract.v1.json` | 105 cases x 8 entries replayed through `subprocess` from an empty cwd; A/B frozen against the preimage on 2026-12-10; `forbidden_writer` exit 2 with zero side effects; two seeded `rph-flow/*force-*` cases assert that `--force` with invalid input leaves a previous run byte-identical; `rph-c/run-dry-run-sample` is frozen since 2026-12-11 (the per-process `run_id` is redacted as `<RUN_ID>`; the case chains `rph-c/plan-sample` through `requires` in the same `{RUN}`); the stderr noise filter is anchored to the two dependency formats, so a CLI-owned `Warning:` line is never dropped and the stream `kind` follows the filtered text (re-freeze records in the golden's `deliberate_changes`) |
| Kernel layering gate (Tier-0 kernels, runbook T04) | `test_kernel_layering.py` | `ast` scan of `acp_contracts` / `acp_chem_core` / `acp_qc_io`: a kernel never imports `rph_*`; kernel-to-kernel edges only `acp_chem_core -> acp_contracts` and `acp_qc_io -> acp_contracts` / `acp_chem_core`, each declared in the kernel's `pyproject.toml`; purity (no `subprocess`, `sqlite3`, `argparse`, `click`, `os.environ`, `print()`); `rdkit` only under `acp_chem_core.topology`; kernels import from a plain checkout; the root distribution bundles them. The kernels' own suites live in `packages/<name>/tests` (run separately, not collected by the root suite). In the CI gate since 2026-12-10 (pure `ast` checks plus the plain-checkout import) |
| ComputePort (runbook T06) | `test_rph_service_compute_port.py`, `test_rph_service_compute_port_negative.py` (2 files) | Six commands through `rph_service.compute_port.handle` and `compute_cli.main`: frozen exit-class / HTTP tables, static routing, `submit` through `execute_command`, replay / conflict on `request_id`, `real` refused, `--json` single line + clean stderr, HTTP routes; the negative file covers exit classes 1-5 incl. `WriteForbidden` -> 5. `rph-compute` is not part of the frozen CLI contract yet (`NOT_FROZEN_ENTRIES` in `test_cli_contract_regression.py`) |

## CONVENTIONS

- **sys.path hack**: `conftest.py` inserts repo root into `sys.path`. Packaging metadata now exists (`pyproject.toml`, task R3-7), but the tests still run from a plain checkout without `pip install -e .`; an editable install only makes the console scripts available.
- **Flat layout**: no `tests/__init__.py`, no test subpackages. All `test_*.py` files sit at top level; `tests/tools/` holds non-collected acceptance harnesses (for example `wheel_cli_smoke.py`, which builds the wheel, installs it into throwaway venvs per dependency profile and exercises the C-3 write guard from the installed artifact; with `--contract` it also replays the frozen CLI contract against the installed console scripts).
- **Mocked QC**: integration tests mock `qc_interface.py` / `orca_interface.py` / `xtb_runner.py`; no real binaries needed. Do not add tests that shell out to real ORCA/xTB.
- **Naming**: `test_v4_*.py` = V4 contract/architecture tests (CI-relevant). `test_v5_*.py` / `test_rph_*.py` = V5-layer units. `test_refinement_pass{N}_*.py` = per-pass refinement DAG tests.
- **Fixtures**: `tests/rph_p_fixtures/` holds the frozen RPH-P records (`record_*_predict/explain.json`, graph fixtures, `null_identity/`); `tests/v5_fixtures/` holds V5 contract fixtures. `tests/fixtures/cli_contract/contract.v1.json` is the only frozen fixture file under `tests/fixtures/` (the golden CLI contract; re-freeze, never hand-edit). `tests/data/` does not exist — synthesize every other fixture in-code via `tmp_path`.

## CI GATE vs FULL SUITE

CI (`.github/workflows/ci.yml`) has two jobs:

1. `v4-contract` (Python 3.11 + 3.12) runs the architecture/packaging/
   kernel-layering gates, **4 V4 contract files**, and the **V5 contract and
   planning subset** (19 files listed in the workflow's "Run V5 contract and
   planning tests" step):
```
pytest -q tests/test_architecture_dependencies.py tests/test_packaging_manifest.py tests/test_kernel_layering.py tests/test_rph_service_guard.py
pytest -q tests/test_v4_protocol_contract.py tests/test_v4_checkpoint.py tests/test_v4_stage_calculator.py tests/test_v4_ui.py
pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py ... tests/test_v5_ml.py
```
2. `preparation-v2` (Python 3.12) builds the standalone Preparation and kernel
   wheels, runs the installed `rph-p` smoke outside the checkout and the
   scientific contract suites (`packages/rph-preparation/tests`,
   `tests/test_rph_service_preparation.py`, `packages/acp-contracts/tests`).
The CI wheel-import step also imports `acp_contracts`, `acp_chem_core` and `acp_qc_io` to prove the root distribution bundles the kernels. The rest of the suite (V4 hardening + all V5/RPH-E/F/ML/service suites, the ComputePort tests, the frozen CLI contract regression and the kernels' own suites) never runs in CI; the contract regression is frozen on Windows / CPython 3.12 only. Run the full suite locally from the repo root:
```
pytest -q tests/
```
On Windows without `psutil`, always deselect the process-killer test (see NOTES):
```
pytest -q --deselect tests/test_stale_recovery.py::test_is_pid_alive_current_and_missing_pid
```

## ANTI-PATTERNS

- **Do not** add tests that require real ORCA/xTB/CREST binaries — mock the QC interfaces.
- **Do not** import V3 modules listed in `test_v4_no_legacy_runtime.py::FORBIDDEN_MODULES` — CI fails on any such import.
- **Do not** create `tests/deprecated_v3/` or `tests/deprecated/` — both are referenced in `pytest.ini` `norecursedirs` but neither exists; the dirs were removed with V3.
- **Do not** trust `scripts/AGENTS.md` references to `tests/test_imports_*.py` smoke tests — those files do not exist.
- **Do not** add `__init__.py` to `tests/` — flat layout is intentional; adding one changes pytest collection semantics.

## NOTES

- `pytest.ini`: `testpaths=tests`, `norecursedirs=tests/deprecated tests/deprecated_v3` (stale — neither dir exists, currently a no-op).
- **Process-killer test**: `test_stale_recovery.py::test_is_pid_alive_current_and_missing_pid` terminates the pytest process on Windows when `psutil` is not installed — `rph_core/utils/stale_recovery.py::is_pid_alive` falls back to `os.kill(pid, 0)`, which is `TerminateProcess` on Windows (the RPH venv has no `psutil`). Deselect it locally; do not weaken the test.
- **Environment baseline** (not regressions): `test_v5_recheck.py` has 3 failures on this host because the non-ASCII user-profile temp path breaks RDKit XYZ reads, and `test_status_pid_heartbeat.py` needs a real ORCA binary. Both are documented in `_plan_state/02_BASELINE.md`.
- Python matrix: CI pins 3.11 + 3.12. Tests rely on f-strings, `pathlib`, `dataclasses` — 3.8+ compatible in practice.
- `tests/__pycache__/` shows compiled artifacts across pytest 7.4.4, 8.3.4, 9.1.1 — multiple pytest versions work.
- The legacy test name `test_v4_stage_calculator.py` predates the refinement-engine refactor; it now tests the S3/S4 dispatch surface (alias engines + FidelityProfile), not a `stage_calculator.py` file (which is deleted).
