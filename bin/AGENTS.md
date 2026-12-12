# bin/AGENTS.md

## OVERVIEW
CLI entry points of the RPH backend. Two groups:

- **Frozen V4 entries** (`rph_run`, `rph_watch`): reproduce past V4 runs only (plan §14.6 / R2-2); do not extend. The old short alias `rph` was retired on 2026-12-10 (it imported the deleted V3 `rph_core.orchestrator`); do not restore it.
- **Round-3/4 entries** (the supported way to start new work): `rph-p`, `rph-c`, `rph-f`, `rph-t`, `rph-serve`, `rph-flow`, and since 2026-12-10 `rph-compute` (ComputePort).

## WHERE TO LOOK (round-3/4 entries)

| Entry | Delegates to | Purpose |
|---|---|---|
| `rph-p` | `rph_core.v5.mechanism.cli:main` | mechanism/S0: mapping, the minimal tool chain, reaction-graph compile/validate, section-6.6 projections |
| `rph-c` | `rph_core.v5.planning.cli:main` | plan / run obligations, recheck, verify run integrity; `--real` dispatch stays behind the launch-permit brake |
| `rph-f` | `rph_features.cli:main` | extract intrinsic features from `qc_asset.v1` assets |
| `rph-t` | `rph_ml.cli:main` | observations/labels, fit/evaluate, coverage, A6 admission report |
| `rph-serve` | `rph_service.cli:main` | local service: `serve` (FastAPI/uvicorn, `/api/rph/v1`; the same app also serves the ComputePort routes `POST /api/rph/v1/compute` and `GET /api/rph/v1/compute/capabilities`), `credential`, `link`, `check`, `command` |
| `rph-flow` | self-contained script (no package module) | R3-6 vertical loop: `dry-run` (E→P→C→F→ML, deterministic, no QC/ZIP), `real-check` (A2/A3/A4 admission → optional `qc.run` → integrity), `verify` |
| `rph-compute` | `rph_service.compute_cli:main` | ComputePort (T06): capabilities / status / collect / submit / resume / cancel; exit classes 0-5; offline replay and dry run only, always through `execute_command` |

Installed form: `pip install -e ".<profile>"` installs the console scripts `rph-p`, `rph-c`, `rph-f`, `rph-t`, `rph-serve`, `rph-compute` (same `main()` functions; `rph-compute`, the sixth, is installed by the `service` profile); the heavy entry points require their dependency profile (`cli-f`, `cli-t`, `service`, see root `AGENTS.md`). `rph-flow` is **checkout-only**: it is a self-contained script with no package module, uses fixtures relative to the checkout, and is not exported as a console script.

## FROZEN V4 ENTRIES (do not extend)

- `rph_run` — V4 pipeline, `rph_core.v4_orchestrator.main()`; `--csv <trusted.csv> --rx-id <id> --output <dir> [--config <yaml>] [--stop-after {s0,s1,s2,s3,s4}] [--log-level <level>]`.
- `rph_watch` — WSL live status viewer, `rph_core.v4_watch.main()`; `--output <run> [--watch]`.

Removed entry: `rph` (old short alias) — retired 2026-12-10. Its only body was
`from rph_core.orchestrator import main`, and that V3 module was deleted long
before; the file could never run. Use `bin/rph_run` or `python -m rph_core`.
`tests/test_packaging_manifest.py` asserts it stays absent.

## CONVENTIONS

- Thin wrappers only: insert the repo root into `sys.path`, call the package `main()`, `raise SystemExit(main())`. Same behavior as `python -m <module>`. `rph-flow` is the one exception: an orchestration script with its own `main()` and no package module.
- `rph-flow` may call only existing public APIs (`rph_e`, `rph_core.v5.*`, `rph_features`, `rph_ml`); it owns no chemistry, no contract logic and no QC launch path.
- Rule C-3: `rph-p`, `rph-c`, `rph-f`, `rph-t` and `rph-flow` call `rph_core.utils.write_guard` in `main()` — a data root owned by a live `rph-serve` is refused (`forbidden_writer`, exit code 2) while temporary development directories stay writable. The guard must never import `rph_service`; `rph_service/write_guard.py` is only a forwarder. On `rph-compute` the same `WriteForbidden` is exit class **5**, not 2.
- No compute entry point lives in `bin/`: every external QC job goes through `rph_core/v5/planning` → `rph_core/utils/qc_jobs.py` under `rph_core/utils/launch_guard.py` permits. `rph-compute` does not change this: it is a protocol front end that never launches a compute job itself (offline replay / dry run only, every state change through `rph_service.application.execute_command`; `real` is refused).

## ANTI-PATTERNS

- Parsing or modifying pipeline config in bin wrappers — `rph_core/v4_orchestrator.py`, `rph_core/utils/config_loader.py` and `config/defaults.yaml` own config resolution.
- Adding step logic, chemistry or side effects here.
- Adding a `subprocess`/QC launch site in `bin/` — it would bypass `launch_guard` and `tests/test_launch_guard.py` fails on unregistered sites.
- Extending the frozen V4 entries (`rph_run`, `rph_watch`), restoring the retired `rph` shim, or reintroducing `rph_core.orchestrator`.
