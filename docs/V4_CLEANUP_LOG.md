# V4 cleanup log

This repository contains only the V4 S0--S4 runtime.  The V3 archive is
maintained outside this worktree and is deliberately not part of the V4
source, test, configuration, or execution surface.

## Removed runtime surfaces

- V3 scheduling, progress display, and legacy checkpoint management.
- `QCTaskRunner`, Berny/QST2/IRC rescue, and the Gau+xTB integration.
- S2 preoptimization, neutral-precursor, and xTB path-search entrypoints.
- Legacy S1 anchor/funnel implementations and V3 S3 `step3_opt`.
- Lewis-acid preoptimization and condition/DR feature aggregation, which are
  outside the V4 DFT-pipeline responsibility.
- Deprecated V3 tests, rescue scripts, root-level experiment runners, and
  Gau+xTB helper sources.

## Retained V4 contract

```text
S0 mechanism -> S1 CENSO-LITE -> S2 PEB -> S3 low-level -> S4 high-level
```

- `irc_valid` remains a nullable result compatibility field; V4 does not
  submit or validate IRC jobs.
- S2 is implemented by `PEBScanner` and its private `PEBScanEngine`.
- Generated QC outputs and the existing V3 output backup are ignored by Git
  and are not deleted by this source cleanup.

## Guard

`tests/test_v4_no_legacy_runtime.py` prevents reintroduction of retired V3
modules and configuration keys into the V4 runtime.

## 2026-12-10 -- CLI/Service dependency split and stale entry retirement

This entry records the P0 of the reviewed ACP V3.0 runbook
(docs/CLI_SERVICE_INDEPENDENCE_2026-12-10.md): architectural decoupling only,
no scientific or runtime behaviour change.

- The rule-C-3 write guard moved from rph_service/write_guard.py to the
  runtime layer: rph_core/utils/write_guard.py (guard) and
  rph_core/utils/service_lock.py (service.lock protocol shared with
  rph_service.config). The four domain CLIs and bin/rph-flow now import
  rph_core.utils.write_guard, so no domain package imports rph_service.
  The old rph_service.write_guard module is a pure re-export forwarder and
  rph_service.config re-exports InstanceLock / lock_is_held / DataRootBusy.
- pyproject.toml now declares per-entry-point dependency profiles (core plus
  cli-f / cli-t / service / v4-legacy / full / test) instead of one 14-package
  runtime set; requirements.txt is generated from it. scipy is no longer a
  direct pin (no first-party import; it stays transitive via scikit-learn),
  pypdfium2 was added to the service profile, and psutil / PyMuPDF / networkx
  remain optional guarded imports.
- bin/rph (old V4 short alias) was retired. It imported the V3 module
  rph_core.orchestrator that no longer exists, so it could never run; the
  caller audit found only historical documentation references (README.zh-CN.md
  entry table, AGENTS history notes), all updated. No script, test, CI entry or
  bin wrapper invoked it. Use bin/rph_run or python -m rph_core.
- bin/rph-flow is deliberately still checkout-only: its dry-run fixtures live
  under tests/, and it is not exported as a console script. Its guard import
  now points at the runtime layer.
- Architecture gates: tests/test_architecture_dependencies.py (dependency
  direction, stdlib-only guard, forwarder purity) and
  tests/test_packaging_manifest.py (pyproject extras vs the real import graph,
  requirements sync, retired bin/rph). Wheel-level acceptance lives in
  tests/tools/wheel_cli_smoke.py.
