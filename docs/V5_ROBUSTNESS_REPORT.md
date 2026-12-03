# V5 Planning/Execution Robustness Report — row_039 pre-batch audit

**Auditor:** pipeline-auditor (independent teammate)
**Date:** 2026-12-03 (Asia/Shanghai)
**Repository:** `/home/xieningke/RPH`
**Audit window:** `git HEAD a09e849` + the Lead's in-flight working-tree changes. The audit was run live while the Lead fixed the reported defects, so the report records two snapshots:

- **Snapshot A (audit start):** `a09e849` + only the `RealExecutor.adopt_reused_asset` change. Findings BUG-1 … BUG-12 were reproduced here.
- **Snapshot B (final, 2026-12-03T04:45Z):** the Lead's fix batch applied in the working tree (uncommitted at report time: `rph_core/v5/planning/{runner,executor,recheck,cli}.py`). All high/medium blockers found in this audit are fixed and verified; five low/medium items remain open (BUG-12 level/profile half, BUG-4/5/6/7).

**Scope:** V5 planning/execution only — `rph_core/v5/planning/{runner,store,executor,recheck,obligations,assets,profiles,cli}.py`, `rph_core/v5/contracts.py`, `bin/rph-c`, and the fresh `row_039` plans/graph.
**Constraints honoured:** no ORCA/CREST/xTB launch; no read/write of `.v5_local/row039/runs/` or `.v5_local/row039/plan_*` (plans read-only); all experiments in tmp dirs or `.v5_local/row039/robustness/`.

---

## 1. Verdict

| item | result |
|---|---|
| Dry-run scenario harness (final working tree) | **16 / 21 pass**, 5 residual failures (all low/medium) |
| New pytest module `tests/test_v5_recompute_robustness.py` | **33 passed, 1 xfailed** (row_039 data present); 32 passed, 1 skipped, 1 xfailed on the synthetic-graph fallback |
| Existing V5 suite (at audit start) | 164 passed (167 after the Lead's first test additions) |
| Combined V5 suite + new module (final) | **207 passed, 1 xfailed** |
| Findings | 11 bugs + 1 observation. **Fixed and verified:** BUG-1, BUG-2, BUG-3, BUG-8, BUG-13, BUG-14, and the graph-scope half of BUG-12. **Open:** BUG-12 (level/profile scoping), BUG-4, BUG-5, BUG-6, BUG-7, OBS-1 |

**Pre-batch gate:** the deterministic planning/execution mechanics pass (plan determinism, gas phase, idempotent resume, failure isolation, bounded retries, done-asset preservation, lease-busy isolation, CLI exit codes, corrupt-input rejection, recheck dry-run/apply, geometry-index preservation). The release blocker found during the audit (BUG-1: a real run silently reusing dry-run assets) is fixed and verified. The remaining open items are operator-discipline/concurrency/auditability issues that do **not** block the current single-process `row_039` L4→L1 recompute, but should be tracked (see §8).

> The Lead's separately-owned known issue (reused done assets not re-adopted into `outputs_by_obligation`) was **not** duplicated here; §6 records that the in-flight fix was verified end-to-end.

---

## 2. Method

1. Read the whole planning/execution surface (≈6.3 kLOC) before testing.
2. Re-planned `row_039` L4/L2 with the CLI into temp dirs and compared bytes, job keys, dependency order, solvent/phase.
3. Exercised `run_pending` through the deterministic `dry_run` executor, with failures injected through the documented Python-API fields `fail_job_keys` / `fail_job_types` / `fail_obligation_ids`.
4. Exercised the real-executor code path **without QC**: `RealExecutor.execute` was monkeypatched with a recorder that returns a `JobOutcome` and never calls `qc_jobs`/ORCA. This is the only way the reuse/adoption logic was probed.
5. Hand-crafted a `qc_asset.v1.json` + fake ORCA IRC artefacts (`*.out`, `*_IRC_F.xyz`, `*_IRC_B.xyz`) to test `rph-c recheck` dry-run and `--apply` without a QC process.
6. Re-ran the harness and the pytest module after each Lead fix; fixed-bug scenarios were converted from `xfail` to normal regression tests.

Artifacts:

- `tests/test_v5_recompute_robustness.py` — 34 tests (33 pass, 1 xfail for the remaining BUG-12 half).
- `.v5_local/row039/robustness/run_robustness_experiments.py` — the 21-scenario harness.
- `.v5_local/row039/robustness/summary.json` / `summary.md` / `logs/*.log` — evidence table and raw observations.
- `docs/V5_ROBUSTNESS_REPORT.md` — this report.

Reproduce:

```bash
.venv/bin/python -m pytest -q tests/test_v5_recompute_robustness.py
.venv/bin/python .v5_local/row039/robustness/run_robustness_experiments.py
# synthetic-graph fallback (public checkout / no .v5_local):
RPH_ROBUSTNESS_GRAPH=tests/v5_fixtures/planning/synthetic_graph.json \
  .venv/bin/python -m pytest -q tests/test_v5_recompute_robustness.py
```

---

## 3. Scenario results (final working tree)

`PASS` = current behaviour matches the contract. `FAIL` = open defect; the bug id links to §5.

| # | scenario | expected | observed (final) | verdict | severity | minimal repro |
|---|---|---|---|---|---|---|
| 1 | plan determinism L4/L2 | re-plan to two temp dirs byte-identical; matches fresh `plan_L4/plan_L2` | L4 n=4, L2 n=14; bytes identical; stored plans match exactly | **PASS** | — | `rph-c plan --graph .v5_local/row039/graph/reaction_graph.v1.json --level L2 --out /tmp/a` twice, `diff` |
| 2 | plan invariants L4–L1 | no duplicate `job_key`; deps topological; `solvent==""`; `reference_phase=="gas"` | all levels clean (4/6/14/9 obligations) | **PASS** | — | harness `scenario_plan_invariants` |
| 3 | resume idempotency | 2nd identical dry run reuses all done assets, executes none; `qc_asset.v1.json` byte-identical; ledger consistent | reused=14, executed=0, bytes identical, ledger↔asset ids consistent, evidence valid | **PASS** | — | run L2 twice; compare `qc_asset.v1.json` |
| 4 | failure isolation + bounded retries | injected failure → `partial_failure`; later jobs still execute; retries stop at `max_attempts=2` | 13 done / 1 failed; all later jobs done; ledger attempts=2; two failed `job_attempts` rows | **PASS** | — | `run_pending(..., executor={"kind":"dry_run","fail_job_keys":[ts_key]}, resources={"max_attempts":2})` |
| 5 | failed retry preserves done asset | done asset and ledger stay authoritative; failure recorded as attempt 2 (`preserved_asset_id`) | done asset kept; failed asset attempt 2 added; ledger `done`; attempts `[done, failed]`; resume reuses | **PASS** | — | complete a run, rerun with `fail_obligation_ids=[ts_ob]` |
| 6 | interrupted run resumable | subset run + failed retry → done assets survive; full resume reuses everything | 4/4 prefix assets survive; resume reused=14, executed=0 | **PASS** | — | run obligations[:4], then full list with one injected failure, then resume |
| 7 | lease busy isolation | second owner refused; runner skips/isolates; owner row untouched | acquire A=True, B=False; run `partial_failure`, entry `skipped/lease_busy`; row stays `running/owner-A`, attempts=1 | **PASS** | — | pre-acquire `JobStore.acquire(owner="owner-A")`, then `run_pending` |
| 8 | CLI exit codes | complete→0, partial→3, contract/input error→2, no traceback | 0 / 3 / 2 / 2 / 2; corrupt file unchanged; no ledger created on error | **PASS** | — | `rph-c run …` with (a) clean plan, (b) busy lease, (c) malformed graph/obligations, (d) corrupt asset |
| 9 | recheck dry run + apply | dry run byte-identical; apply backs up before rewriting and supersedes the failed asset | dry run: status `dry_run`, bytes identical, no writes; apply: backup byte-identical, new attempt 2 done, old `superseded`, evidence ok | **PASS** | — | hand-crafted failed-IRC run dir (see `_write_recheck_fixture`) |
| 10 | `geometry_index.json` on resume | rebuilt from reused file-backed assets, not truncated | resumed `kind="qc"` run: reused=14, executed=0, no QC dispatch; index = species×2 + ts×1 | **PASS** | — | dry-run, materialize declared files, resume with `{"kind":"qc"}` |
| 11 | FIX-1 real run after dry-run | real run must not reuse synthetic assets | status=failed (recorder), reused=0, executed=14, 28 real dispatch calls, no synthetic left `done` | **PASS** | — | dry-run L2 into D; `run_pending(..., executor={"kind":"qc"})` |
| 12 | FIX-2 malformed obligations entries | contract error, exit 2 | exit=2, no run dir created | **PASS** | — | `rph-c run --obligations <[1,2,3]> --out D` |
| 13 | FIX-3 duplicate `job_key` | rejected before mutation | `ContractError: duplicate job_key …`; run dir not created | **PASS** | — | `run_pending([dict(obs[0]), dict(obs[0])], ...)` |
| 14 | FIX-8 invalid output asset | rejected before writing | `ContractError: unknown job_type 'frobnicate'`; nothing persisted | **PASS** | — | copy an obligation, set `job_type="frobnicate"`, run |
| 15 | FIX-13 synthetic evidence after failed real attempt | no synthetic asset stays `done` once a real attempt exists | synthetic_done=0, synthetic_superseded=14 | **PASS** | — | dry-run complete; real-kind run with a failing recorder |
| 16 | FIX-14 recheck on real first-attempt asset | real asset without `attempt` field rechecks to attempt 2 without id collision | status=applied, attempt=2, unique asset ids | **PASS** | — | failed IRC asset with attempt-1 id and no `attempt` field → `recheck --apply` |
| 17 | BUG-12 residual level/profile scoping | an out_dir is scoped to one level/profile/run | same-graph L4→L2 append accepted: `status=complete`, levels `{L2:14, L4:4}` | **FAIL** | medium | L4 dry-run then L2 dry-run (same graph) into the same `--out` |
| 18 | BUG-5 lease expiry | live job keeps its lease; stale lease recoverable only when dead | expired lease stolen (`owner-B` acquires while `owner-A` still `running`) | **FAIL** | medium | acquire A, force `lease_expires_utc` into the past, acquire B → True |
| 19 | BUG-6 lease fencing | completion from a stale owner is rejected | late `mark_done(owner-A)` overwrites `owner-B`'s asset id | **FAIL** | low-medium | acquire A, expire, acquire B, `mark_done(B)`, `mark_done(A)` |
| 20 | BUG-7 attempt audit trail | every `job_attempts.asset_id` exists in `qc_asset.v1.json` | attempt 1 of a retried failure references an asset id that is never written | **FAIL** | low | inject failing `ts_opt` with `max_attempts=2` |
| 21 | BUG-4 `--resume` semantics | per CLI help, a plain run should not silently reuse everything | `resume=False` → reused=14, executed=0; flag has no effect | **FAIL** | low | run once, run again without `--resume` |

Additional pytest-only checks (all pass, covered by the module rather than the harness):

- corrupt/partial `qc_asset.v1.json`: invalid JSON, wrong schema, missing `assets`, `assets` not a list, duplicate `asset_id` → `ContractError` before any mutation (file bytes unchanged, no ledger created).
- malformed obligations missing required keys → `ContractError` before the run dir is created.
- `rph-c recheck` without `--apply` leaves `qc_asset.v1.json` byte-identical and exits 0; no backup, no asset writes.
- mixed-graph out dir (`graph_id` mismatch) → `ContractError` (the fixed half of BUG-12).
- real run after a dry-run dispatches every job (no synthetic reuse).
- `geometry_index.json` is rebuilt from file-backed reused assets.

---

## 4. Positive findings (now regression-tested)

- **Planning is pure and deterministic.** `plan_jobs` never touches the filesystem/QC; two CLI `plan` runs are byte-identical, and the fresh L4/L2 plans equal the stored `plan_L4/plan_L2/obligations.json` exactly. Job keys are 64-hex SHA-256 over an auditable cache key; no duplicates; dependencies are topological; all four levels are gas phase (`solvent==""`, `reference_phase=="gas"`).
- **Dry-run resume is genuinely idempotent.** A second identical run reuses all 14 L2 obligations, executes nothing, and leaves `qc_asset.v1.json` **byte-identical** (run id/created_utc preserved, deterministic asset ids). Ledger statuses and asset ids are consistent.
- **Failure isolation is real.** One injected failure never aborts the batch; later jobs execute; retries stop exactly at `v5.resources.max_attempts` (2), with two `job_attempts` rows.
- **Usable-output preservation works.** A failed retry of a done job keeps the done asset/ledger row authoritative, records the failure as attempt 2 with `preserved_asset_id`, and a later resume reuses the preserved asset. This covers both the "failed retry" and "interrupted run" scenarios.
- **Lease-busy isolation works** for the non-expired case: the second owner is refused, the runner records `skipped/lease_busy`, and never touches the first owner's row.
- **CLI exit codes are correct** for complete (0), partial failure (3), and malformed graph/obligations/corrupt asset (2, clean one-line message, no traceback). Corrupt inputs are rejected **before** the ledger/asset file is created or mutated.
- **`rph-c recheck` is safe by default.** Dry run never mutates `qc_asset.v1.json` and writes nothing into the run dir; `--apply` copies a byte-identical backup before the atomic rewrite, appends a done attempt+1 asset, marks the old failed asset `superseded`, and the result passes evidence validation.
- **The Lead's adoption fix is effective** for file-backed real assets: a resumed `kind="qc"` run rebuilt `geometry_index.json` with the expected species/ts keys instead of truncating it (see §6).

---

## 5. Bugs (file:line, severity, observed vs expected, minimal repro)

Status legend: **FIXED** = verified in the final working tree (regression test passes); **OPEN** = still reproducible.

### BUG-1 — a real run silently reused synthetic dry-run assets — **HIGH — FIXED**

- **Original location:** `rph_core/v5/planning/runner.py:396` (`if prior_done_asset is not None and not injected:`), reuse branch; the executor kind was not part of `job_key` (`obligations.py:265-300`).
- **Expected:** a `kind="qc"` (real) run must not treat a `synthetic: true` dry-run asset as completed QC.
- **Observed (Snapshot A):** dry-run L2 into `D`, then `run_pending(..., out_dir=D, executor={"kind":"qc"}, resume=True)` → `status=complete`, `reused=14`, `executed=0`, zero `RealExecutor.execute` calls, every asset still `synthetic: true`. A forgotten `--real` (or an earlier dry-run in the same output dir) made the "real" run a silent no-op with fabricated evidence, and `write_geometry_index()` then truncated `geometry_index.json` to `[]`.
- **Fix in final tree:** `runner.py:449-457` sets `prior_done_asset = None` when `executor_spec["kind"] == "real"` and the asset is synthetic; `_supersede_synthetic_assets` (`runner.py:173-213`, called at `runner.py:425`) also hides synthetic `done` assets once a real attempt exists. Verified: real dispatch happens, no synthetic asset stays `done`.
- **Minimal repro:** scenario 11 / `test_real_run_does_not_reuse_synthetic_dry_run_assets`.

### BUG-2 — CLI silently dropped malformed obligations entries → exit 0 empty run — **MEDIUM — FIXED**

- **Original location:** `rph_core/v5/planning/cli.py:46` (`return [dict(item) for item in items if isinstance(item, Mapping)]`).
- **Expected:** a non-mapping entry in the obligations array is a contract error → exit 2.
- **Observed (Snapshot A):** `{"obligations": [1, 2, 3]}` → `rph-c run` exited **0**, wrote `job_state.sqlite` + `qc_asset.v1.json` with `assets: []` + `run_manifest status=complete`.
- **Fix in final tree:** `cli.py:44-52` raises `ContractError` per non-mapping entry; `runner.py:239-241` also rejects a non-sequence obligations argument.
- **Minimal repro:** scenario 12 / `test_cli_rejects_non_mapping_obligations_entries`.

### BUG-3 — duplicate `job_key` double-executed and overwrote the first asset — **MEDIUM — FIXED**

- **Original location:** `runner.py:196-202` (only required keys validated), `runner.py:495-501` / `533-538` (`new_assets_by_job_key[job_key] = asset` overwrite), `_flush_assets` dedupe by `asset_id`.
- **Expected:** duplicate `job_key`/`obligation_id` is a contract error before any mutation.
- **Observed (Snapshot A):** `[dict(obs[0]), dict(obs[0])]` → `counts.done=2`, `executed=2`, ledger attempts=2 (both `done`), final `qc_asset.v1.json` only the attempt-2 asset; the attempt-1 asset was orphaned.
- **Fix in final tree:** `runner.py:243-266` rejects empty/duplicate `job_key` and `obligation_id` before `out_dir.mkdir`.
- **Minimal repro:** scenario 13 / `test_duplicate_job_key_is_rejected`.

### BUG-8 — `run_pending` wrote `qc_asset.v1.json` without contract validation — **MEDIUM — FIXED**

- **Original location:** `runner.py:326-360` (`_flush_assets` → `contracts.write_json`), reads of an existing file were validated (`runner.py:211-212`) but writes were not.
- **Expected:** an obligation that would produce an invalid asset (`unknown job_type`/`level`/`role`) is rejected before writing.
- **Observed (Snapshot A):** obligation copy with `job_type="frobnicate"` → run reported `complete` (exit 0), wrote a `qc_asset.v1.json` that `api.read_assets` then rejected with `asset[0] has unknown job_type 'frobnicate'`.
- **Fix in final tree:** `runner.py:435-438` validates the assembled asset file before every flush.
- **Minimal repro:** scenario 14 / `test_unknown_job_type_is_rejected_before_writing`.

### BUG-12 — one `out_dir` was not scoped to one level/profile/run — **MEDIUM — PARTIALLY FIXED**

- **Original location:** `runner.py:209-248` (existing payload read; `run_id`/`profile_id` preserved; existing assets appended with no scope check).
- **Expected:** an output directory is scoped to one level/profile/run; a mismatch is rejected before mutation.
- **Observed (Snapshot A):** L4 dry-run then L2 dry-run into the same dir → one `qc_asset.v1.json` with 18 assets at levels `{L2: 14, L4: 4}`, L4 `run_id`, `status=complete`.
- **Fix in final tree (partial):** `runner.py:309-319` rejects a different `graph_id` (verified). **Still open:** a different `level`/`profile_id` with the same graph is accepted (scenario 17).
- **Minimal repro:** scenario 17 / `test_mixing_levels_in_one_out_dir_is_rejected` (xfail); the fixed half is `test_mixing_graphs_in_one_out_dir_is_rejected`.

### BUG-13 — synthetic evidence stayed `done` after a failed real attempt — **LOW-MEDIUM — FIXED**

- **Original location:** `runner.py:173-201` — `_supersede_synthetic_assets` only superseded synthetic `done` when a real **done** asset existed for the same job key.
- **Expected:** once a real attempt exists (even a failed one), fabricated evidence must not stay `done`.
- **Observed (intermediate tree):** dry-run complete, then real-kind run with a failing recorder → 14 synthetic `done` assets remained next to 14 real `failed` assets.
- **Fix in final tree:** `runner.py:173-213` groups by `job_key` and supersedes synthetic `done` when any real `done` **or** `failed` attempt exists.
- **Minimal repro:** scenario 15 / `test_synthetic_asset_is_superseded_even_when_the_real_attempt_fails`.

### BUG-14 — `recheck --apply` failed on a real first-attempt IRC asset — **MEDIUM — FIXED**

- **Original location:** `rph_core/v5/planning/executor.py:1319-1355` (`build_real_asset` took `attempt` but did not store it); `recheck.py:204-219` (`_attempt_number` then returned 1 for a first-attempt asset), `recheck.py:561-568` (append new asset).
- **Expected:** a real failed IRC asset (deterministic attempt-1 `asset_id`, no `attempt` field) rechecks to attempt 2 without an id collision.
- **Observed (intermediate tree):** dry run reported `attempt=1, new_asset_id == old asset_id`; `--apply` raised `ContractError: duplicate asset_id`.
- **Fix in final tree:** `executor.py:1389` records `"attempt": int(attempt)` in real assets; `recheck.py` now derives the correct next attempt.
- **Minimal repro:** scenario 16 / `test_recheck_apply_handles_a_real_first_attempt_asset`.

### BUG-4 — `resume` is a dead parameter; no force-recompute path — **LOW — OPEN**

- **Location:** `runner.py:222` (parameter), `runner.py:683` (echoed in the summary); no other use. CLI help at `cli.py:280-284` promises "reuse completed jobs and retry only pending/failed ones", but that happens on every run.
- **Expected (per CLI help):** a run without `--resume` should not silently reuse every done asset; there should be a way to force a recompute.
- **Observed:** after a complete run, `resume=False` still reuses 14/14 assets (`executed=0`). `--resume` and plain `run` are indistinguishable.
- **Minimal repro:** scenario 21.
- **Suggested fix:** document unconditional idempotent reuse and drop `--resume`, or honour it; at minimum expose `--force`.

### BUG-5 — lease has no renewal/heartbeat; a live long job's lease expires and can be stolen — **MEDIUM — OPEN**

- **Location:** `runner.py:554` (acquire once per attempt; never renewed), `rph_core/v5/planning/store.py:233-255` (expired lease treated as free), `config/defaults.yaml:834` (`lease_seconds: 900`).
- **Expected:** a job that is still executing keeps its single-writer lease.
- **Observed:** after the lease expires, a second owner acquires the same `job_key` while the first owner is still `running` (deterministic store-level repro). `v5.resources.lease_seconds` is 15 min, while real `ts_opt` (OptTS + calculated Hessian, `max_cycles>=200`) and frequency jobs can run for hours (`timeout_seconds: 864000`, `config/defaults.yaml:832`).
- **Impact:** only when two runners target the same run dir (operator restart while the first is alive, or a future parallel runner). The current single-process sequential recompute is safe; a stale lease from a killed process is correctly recoverable.
- **Minimal repro:** scenario 18 / `test_expired_lease_is_recoverable`.
- **Suggested fix:** renew the lease while a job runs (heartbeat/periodic `UPDATE … lease_expires_utc`), or set `lease_seconds` comfortably above the maximum job timeout.

### BUG-6 — completion writes are not lease-fenced — **LOW-MEDIUM — OPEN**

- **Location:** `store.py:283-297` (`mark_done`), `store.py:299-313` (`mark_skipped`), `store.py:315-347` (`mark_failed`) — all `WHERE job_key = ?` with no `lease_owner` guard; `owner` is discarded.
- **Expected:** a completion from an owner that no longer holds the lease must not overwrite a newer owner's row.
- **Observed:** acquire A → expire → acquire B → `mark_done(B)` → `mark_done(A)` leaves `asset_id="qc_owner_A_late"`, silently replacing B's result.
- **Minimal repro:** scenario 19 (`scenario_bug_lease_fencing`).
- **Suggested fix:** `AND lease_owner = ?` (and status/attempt fencing) on the completion `UPDATE`; treat a lost lease as a failed/aborted attempt.

### BUG-7 — `job_attempts` references asset ids that are never written — **LOW — OPEN**

- **Location:** `runner.py:565` records `asset_id_for(job_key, attempt=attempt)` for every failed retry, but only the final failed attempt gets an asset entry.
- **Expected:** every `asset_id` recorded in the ledger exists in `qc_asset.v1.json`.
- **Observed:** failing `ts_opt` with `max_attempts=2` → `job_attempts` = `[(1,'failed',qc_722257e79ca9), (2,'failed',qc_3611fe3bae7d)]`; `qc_722257e79ca9` is not in the asset file.
- **Minimal repro:** scenario 20.
- **Suggested fix:** write a failed asset per attempt, or record `asset_id=None` for superseded intermediate attempts.

### Observation OBS-1 — a preserved-done failed retry still reports `status=complete` / exit 0 — **LOW — OPEN**

When a retry of a done job fails, `failures` is populated and a failed asset is written, but `counts.failed` stays 0 and the run status is `complete` (CLI exit 0). This is arguably correct (the canonical asset is still usable), but a batch orchestrator cannot see the degradation from the exit code alone. Consider a distinct `degraded` status or a CLI warning when `failures` is non-empty while the exit code is 0.

---

## 6. Known/adjacent issue (Lead's in-flight fix) — verified, not duplicated

The Lead's separate bug — *on resume, reused done assets are not re-adopted into `RealExecutor.outputs_by_obligation`, so a downstream SP/frequency/IRC can fall back to a prior-level geometry* — was intentionally not re-tested. Two adjacent observations from this audit:

1. **The `adopt_reused_asset` fix works for file-backed assets.** Scenario 10 simulated a real run (all declared asset files materialised, `synthetic: false`), wrote a sentinel `geometry_index.json`, and resumed with `executor={"kind":"qc"}`: `reused=14`, `executed=0`, zero QC dispatches, and the index was rebuilt to `species(sp_row_039_1, sp_row_039_product) + ts(st_row_039_cycloaddition)` instead of being truncated. On unmodified HEAD `a09e849`, `write_geometry_index()` serialises only `outputs_by_key`, so a resume that executes nothing would overwrite `geometry_index.json` with `entries: []`; the fix also closes that cross-level cache loss for real assets.
2. **Synthetic assets no longer defeat the fix** after BUG-1/BUG-13: a real run now ignores synthetic done assets and supersedes them once a real attempt exists.

---

## 7. Residual risks / not covered

- **No real QC was launched** (by design). The handlers in `executor.py` (`_run_geometry_opt`, `_run_ts_opt`, `_run_frequency`, `_run_irc`, `_run_peb_scan`, `_run_conformer_search`) and their `qc_jobs` routing are outside this audit; their correctness is covered by the separate real-run recompute and the Lead's fix.
- **Process-level concurrency** was modelled with two `JobStore` connections, not two OS processes; SQLite WAL serialisation makes the acquire race deterministic, but BUG-5/BUG-6 are the relevant gaps for true concurrent runners.
- **Corrupt `job_state.sqlite`** (truncated DB, schema drift, WAL replay) was not exercised; only contract-level inputs were.
- **Large/real obligation sets** (the full batch, multiple rows) were not loaded; planning determinism was checked on row_039 and the 42-obligation synthetic L2.
- The audit ran against a live working tree; the Lead's fixes were uncommitted at report time. If they change further, re-run the harness and the new test module.

---

## 8. Recommendations (ordered)

1. **Commit the current fix batch** (`runner.py`, `executor.py`, `recheck.py`, `cli.py` + tests) so the fixes are no longer only in the working tree.
2. **Finish BUG-12** (medium): also compare `level`/`profile_id` when an existing asset file is present (or require an explicit append/fresh-dir workflow). This is the only medium-severity open item.
3. **Harden concurrency** (low-medium): lease heartbeat or a lease longer than the job timeout (BUG-5); fence completion writes by `lease_owner` (BUG-6).
4. **Clean up audit semantics** (low): BUG-4 (`--resume`/force), BUG-7 (attempt asset ids), OBS-1 (degraded status).

---

## 9. Verification

```bash
# New module (row_039 data present -> full path; synthetic fallback is automatic otherwise)
.venv/bin/python -m pytest -q tests/test_v5_recompute_robustness.py
# -> 33 passed, 1 xfailed

# Existing V5 suite + new module (final working tree)
.venv/bin/python -m pytest -q tests/test_v5_contracts.py tests/test_v5_mechanism.py \
  tests/test_v5_planning.py tests/test_v5_features.py tests/test_v5_ml.py \
  tests/test_v5_m0_integration.py tests/test_v5_recompute_robustness.py
# -> 207 passed, 1 xfailed

# Synthetic-graph fallback (no .v5_local data)
RPH_ROBUSTNESS_GRAPH=tests/v5_fixtures/planning/synthetic_graph.json \
  .venv/bin/python -m pytest -q tests/test_v5_recompute_robustness.py
# -> 32 passed, 1 skipped, 1 xfailed

# Scenario harness (writes only under .v5_local/row039/robustness/)
.venv/bin/python .v5_local/row039/robustness/run_robustness_experiments.py
# -> 16 passed, 5 failed (the open items above); summary.json / summary.md / logs/
```

---

## 10. Lead addendum (2026-12-03, after the row_039 peak rerun)

The audit above is the CPU-free snapshot. During the real row_039 rerun the Lead found
and fixed three additional pipeline-level issues; these are now the **batch defaults**,
not row_039 overrides:

1. **TS seed policy is `energy_peak` by default** (`config/defaults.yaml`,
   `v5.planning.select.ts_seed_policy`). The knee-shift selector is retained as an
   optional A/B mode (`knee_shift`) but is off by default. Reason: on row_039 the
   knee-shift frame (frame 7) put OptTS in a flat, multi-imaginary region (initial
   Hessian had 7 imaginary modes; the raw frame did not converge at cycle 60; the
   L3-prior refinement gave a soft -59.9 cm⁻¹ mode and a ~6.5 kcal barrier). The PES
   peak frame (frame 9) gave -432.8 cm⁻¹, a 30.5 kcal gas-phase barrier, IRC
   forward/backward = product/reactant, and forming distances 2.275/2.275 Å — the
   same concerted saddle as the previous CPCM reference. The botched attempt and the
   peak rerun are both archived under `.v5_local/row039/runs/` and documented in
   `.v5_local/row039/recompute_notes.md`.

2. **Standalone TS frequency reuse.** `ts_opt` is `OptTS + Freq` and already carries the
   analytic spectrum; the separate `frequency` obligation now reuses it (evidence
   `reused_from=ts_opt`, wall 0.0 s) instead of recomputing the same Hessian. A
   geometry-identity guard (`ts_geometries`) forces a real recompute when the
   frequency obligation's input is not the `ts_opt` optimized geometry. Verified on
   L3 (real asset, 0.0 s, same -413.58 cm⁻¹) and L2 (0.0 s, same -432.78 cm⁻¹).

3. **Level geometry priority corrected.** In a level that does refine minima
   (L2/L1), the current-level optimized geometry now wins over the prior level,
   and the embedded RDKit `start.xyz` is never published as the species key. A
   level that does not refine minima (L3) publishes the prior geometry it actually
   used. This keeps `--prior` chains from silently downgrading to an RDKit guess
   (the L3 index previously recorded `start.xyz` while the SPs ran on L4 geometry).

4. **TS start rule for batch:** a level with its own PEB scan uses that scan's
   selected frame (the peak); only a level without a scan (L1) uses the previous
   level's refined TS. The executor records `ts_start_geometry` on every `ts_opt`
   asset so the rule is auditable.

Verification: full V5 suite + robustness module = **221 passed, 1 xfailed**;
`row_039` L4/L3/L2 audit = 0 issues; L4+L3+L2 features = 37/41 with only the four
genuine chemistry gaps (reactant-side forming bond order, product pre-organisation
zero-hits, two F4 no-competition paths).

Residual open items from §5 (lease heartbeat/fencing, cross-level out_dir scoping,
dead `--resume`, dangling `job_attempts` asset ids) are unchanged and do not block the
single-process row_039 recompute.
