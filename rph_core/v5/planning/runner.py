"""``run_pending`` -- the V5 obligation executor.

The default executor is **dry-run**: it never starts ORCA, CREST or xTB.  It
builds the deterministic ``qc_asset.v1`` entries, writes the SQLite ledger and
returns a machine-readable result summary.  The real executor is a skeleton
that only checks that the configured engine executable exists; it deliberately
does not launch any process during stage 1.

Guarantees:

* idempotency -- a ``job_key`` already ``done`` is reused, never recomputed;
* single-writer lease -- one runner owns a ``job_key`` at a time; a busy lease
  isolates that job instead of corrupting output;
* retries -- failed attempts are retried up to the configured limit and every
  attempt is recorded in ``job_attempts``;
* failure isolation -- one failed obligation never aborts the remaining batch;
* usable-output preservation -- a failed retry can never replace a done asset
  (the done asset and ledger row are preserved; ``superseded`` expresses the
  higher-level failure in the asset file);
* resource admission -- batch width comes from total cores/memory and
  per-worker demand from ``config/defaults.yaml`` ``v5.resources``.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rph_core.v5 import contracts
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning import integrity as integrity_module
from rph_core.v5.planning.assets import _sequence
from rph_core.v5.planning.profiles import resolve_resources
from rph_core.v5.planning.store import JobStore

logger = logging.getLogger(__name__)

RUN_MANIFEST_SCHEMA = "run_manifest.v1"
EXECUTOR_KINDS = ("dry_run", "real", "real_skeleton", "qc")

_OBLIGATION_REQUIRED_KEYS = (
    "obligation_id",
    "job_key",
    "level",
    "profile_id",
    "job_type",
    "job_spec",
    "role",
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _resolve_executor(executor: Mapping[str, Any] | None) -> dict[str, Any]:
    spec = dict(_mapping(executor))
    kind = _text(spec.get("kind"), "dry_run").lower()
    if kind not in EXECUTOR_KINDS:
        raise contracts.ContractError(
            f"unsupported executor kind {kind!r}; expected one of {list(EXECUTOR_KINDS)}"
        )
    # ``qc`` is the explicit real-execution kind; ``real``/``real_skeleton``
    # keep the legacy "validate the executable and skip" behaviour so existing
    # callers and tests never launch a QC binary by accident.
    if kind == "dry_run":
        normalized = "dry_run"
    elif kind == "qc":
        normalized = "real"
    else:
        normalized = "real_skeleton"
    return {
        "kind": normalized,
        "requested_kind": kind,
        "fail_job_keys": {str(item) for item in _sequence(spec.get("fail_job_keys"))},
        "fail_job_types": {str(item) for item in _sequence(spec.get("fail_job_types"))},
        "fail_obligation_ids": {
            str(item) for item in _sequence(spec.get("fail_obligation_ids"))
        },
        "executables": {
            str(key): str(value)
            for key, value in _mapping(spec.get("executables")).items()
        },
    }


def _is_injected_failure(
    obligation: Mapping[str, Any], executor: Mapping[str, Any]
) -> bool:
    return (
        str(obligation.get("job_key")) in executor["fail_job_keys"]
        or str(obligation.get("job_type")) in executor["fail_job_types"]
        or str(obligation.get("obligation_id")) in executor["fail_obligation_ids"]
    )


def _execute_skeleton(
    obligation: Mapping[str, Any], executor: Mapping[str, Any]
) -> dict[str, Any]:
    """Execute one obligation; dry-run/skeleton never launch a process."""

    if _is_injected_failure(obligation, executor):
        return {
            "status": "failed",
            "error": (
                "injected dry-run failure for "
                f"{obligation.get('job_type')} job {obligation.get('job_key')}"
            ),
        }
    if executor["kind"] == "dry_run":
        return {"status": "done"}
    engine = _text(obligation.get("engine"))
    executable = _text(executor["executables"].get(engine))
    if not executable:
        return {
            "status": "failed",
            "error": (
                f"executable_not_configured:{engine or 'unknown'}"
                " (real executor skeleton validates executables only)"
            ),
        }
    if not Path(executable).exists():
        return {
            "status": "failed",
            "error": f"executable_not_found:{engine}:{executable}",
        }
    return {
        "status": "skipped",
        "error": None,
        "skeleton": True,
        "executable": executable,
    }


def _failure_entry(
    obligation: Mapping[str, Any],
    *,
    status: str,
    error: str | None,
    preserved_asset_id: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "obligation_id": obligation.get("obligation_id"),
        "job_key": obligation.get("job_key"),
        "level": obligation.get("level"),
        "profile_id": obligation.get("profile_id"),
        "job_type": obligation.get("job_type"),
        "species_id": obligation.get("species_id"),
        "step_id": obligation.get("step_id"),
        "pathway_id": obligation.get("pathway_id"),
        "status": status,
        "error": error,
    }
    if preserved_asset_id:
        entry["preserved_asset_id"] = preserved_asset_id
    if reason:
        entry["reason"] = reason
    return entry


def run_pending(
    obligations: Sequence[Mapping[str, Any]],
    resources: Mapping[str, Any] | None,
    *,
    out_dir: Path,
    graph: Mapping[str, Any],
    executor: Mapping[str, Any] | None = None,
    resume: bool = False,
    config: Mapping[str, Any] | None = None,
    prior_dirs: Sequence[Path] = (),
) -> dict[str, Any]:
    """Execute ``obligations`` (dry-run by default) and return a run summary.

    ``executor={"kind": "real"}`` dispatches every obligation through the V4 QC
    boundary (:mod:`rph_core.utils.qc_jobs`) using
    :class:`rph_core.v5.planning.executor.RealExecutor`; ``prior_dirs`` point at
    previously completed level directories whose ``geometry_index.json`` seeds
    the starting geometries (L3 -> L2 -> L1 refinement).
    """

    if not isinstance(graph, Mapping):
        raise contracts.ContractError("graph must be a mapping")
    contracts.validate_reaction_graph(graph)
    obligation_list = [dict(_mapping(item)) for item in _sequence(obligations)]
    for index, obligation in enumerate(obligation_list):
        missing = [key for key in _OBLIGATION_REQUIRED_KEYS if key not in obligation]
        if missing:
            raise contracts.ContractError(
                f"obligation[{index}] is missing required keys: {missing}"
            )

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_path = out_dir / contracts.FILE_QC_ASSET
    store_path = out_dir / contracts.FILE_JOB_STORE

    existing_payload: dict[str, Any] | None = None
    if asset_path.exists():
        existing_payload = contracts.read_json_mapping(asset_path)
        contracts.validate_qc_asset(existing_payload)
    existing_assets = [
        dict(_mapping(asset)) for asset in _sequence(_mapping(existing_payload).get("assets"))
    ]
    existing_by_id = {
        str(asset.get("asset_id")): asset
        for asset in existing_assets
        if asset.get("asset_id")
    }
    done_by_job_key: dict[str, dict[str, Any]] = {}
    for asset in existing_assets:
        if str(asset.get("status")) == "done" and asset.get("job_key"):
            done_by_job_key.setdefault(str(asset["job_key"]), asset)

    run_id = _text(_mapping(existing_payload).get("run_id")) or contracts.new_run_id("v5")
    created_utc = _text(_mapping(existing_payload).get("created_utc")) or contracts.utc_now_iso()
    profile_id = next(
        (
            _text(obligation.get("profile_id"))
            for obligation in obligation_list
            if _text(obligation.get("profile_id"))
        ),
        _text(_mapping(existing_payload).get("profile_id")) or "v5_unspecified",
    )
    level = next(
        (
            _text(obligation.get("level"))
            for obligation in obligation_list
            if _text(obligation.get("level"))
        ),
        _text(_mapping(existing_payload).get("level")) or None,
    )
    graph_id = _text(graph.get("graph_id")) or None
    units = dict(_mapping(_mapping(existing_payload).get("units"))) or {
        "energy": contracts.UNITS["energy_hartree"],
        "distance": contracts.UNITS["distance_angstrom"],
    }
    resource_plan = resolve_resources(resources)
    executor_spec = _resolve_executor(executor)
    real_executor = None
    #: Rule-A4 refusal class of the real executor (D-019); set with the import.
    identity_unresolved_error: type[Exception] = contracts.ContractError
    if executor_spec["kind"] == "real":
        from rph_core.v5.planning.executor import (
            IdentityUnresolved,
            RealExecutor,
            build_real_asset,
        )

        identity_unresolved_error = IdentityUnresolved

        if config is None:
            from rph_core.utils.config_loader import load_config

            config = load_config(None)
        real_executor = RealExecutor(
            graph=graph,
            config=config,
            run_dir=out_dir,
            prior_dirs=prior_dirs,
            run_id=run_id,
        )

    def _run_one(obligation: Mapping[str, Any], attempt: int) -> dict[str, Any]:
        if _is_injected_failure(obligation, executor_spec):
            return {
                "status": "failed",
                "error": f"injected failure for {obligation.get('job_type')} job {obligation.get('job_key')}",
            }
        if real_executor is not None:
            try:
                outcome = real_executor.execute(
                    obligation, run_id=run_id, attempt=attempt
                )
            except identity_unresolved_error as exc:
                # Rule A4 is a planning-level refusal (D-019/D-037): the
                # obligation is recorded failed with the structured reason, the
                # batch continues, and this attempt is not retried or dispatched.
                logger.warning(
                    "obligation %s refused by rule A4: %s",
                    obligation.get("obligation_id"),
                    exc,
                )
                return {
                    "status": "failed",
                    "error": f"identity_unresolved: {exc}",
                    "reason": "identity_unresolved",
                    "no_retry": True,
                }
            return {"status": outcome.status, "error": outcome.error, "outcome": outcome}
        return _execute_skeleton(obligation, executor_spec)

    def _build_asset(
        obligation: Mapping[str, Any],
        *,
        status: str,
        error: str | None,
        attempt: int,
        outcome: Any = None,
    ) -> dict[str, Any] | None:
        if real_executor is not None and outcome is not None and status in {"done", "failed"}:
            asset_id = asset_module.asset_id_for(str(obligation["job_key"]), attempt=attempt)
            return build_real_asset(
                obligation=obligation,
                graph=graph,
                run_id=run_id,
                attempt=attempt,
                outcome=outcome,
                out_dir=out_dir,
                asset_id=asset_id,
                upstream_assets=_upstream_assets(obligation),
            )
        if real_executor is not None:
            # No real attempt happened (a planning-level refusal or an injected
            # failure): record a skeleton-mode entry -- it carries no computed
            # data and must never be mistaken for a real asset (rule A2/D-015).
            return asset_module.build_asset(
                obligation,
                graph=graph,
                run_id=run_id,
                attempt=attempt,
                status=status,
                error=error,
                synthetic=False,
            )
        return asset_module.build_asset(
            obligation,
            graph=graph,
            run_id=run_id,
            attempt=attempt,
            status=status,
            error=error,
            synthetic=synthetic_assets,
        )
    synthetic_assets = executor_spec["kind"] == "dry_run"
    owner = f"rph5-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    max_attempts = int(resource_plan["max_attempts"])
    lease_seconds = int(resource_plan["lease_seconds"])

    store = JobStore(store_path)
    store.connect()
    new_assets_by_job_key: dict[str, dict[str, Any]] = {}
    extra_assets: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    counts = {
        "obligations": len(obligation_list),
        "done": 0,
        "failed": 0,
        "skipped": 0,
        "reused": 0,
        "executed": 0,
    }
    busy_leases = 0

    def _flush_assets() -> list[dict[str, Any]]:
        """Write the current asset file (also used mid-run so a restart can reuse)."""

        final_assets: list[dict[str, Any]] = []
        emitted: set[str] = set()

        def _append_asset(candidate: Mapping[str, Any] | None) -> None:
            if not isinstance(candidate, Mapping):
                return
            asset_id = _text(candidate.get("asset_id"))
            if not asset_id or asset_id in emitted:
                return
            emitted.add(asset_id)
            final_assets.append(dict(candidate))

        for obligation in obligation_list:
            job_key = str(obligation["job_key"])
            _append_asset(new_assets_by_job_key.get(job_key))
            _append_asset(done_by_job_key.get(job_key))
        for asset in existing_assets:
            _append_asset(asset)
        for asset in extra_assets:
            _append_asset(asset)

        asset_file = asset_module.build_asset_file(
            run_id=run_id,
            profile_id=profile_id,
            graph_id=graph_id,
            assets=final_assets,
            level=level,
            units=units,
            created_utc=created_utc,
        )
        contracts.write_json(asset_path, asset_file)
        return final_assets

    # -- reuse gate (rule A3 + A7; decisions D-016/D-017) ------------------
    def _asset_index_by_obligation() -> dict[str, Mapping[str, Any]]:
        index: dict[str, Mapping[str, Any]] = {}
        for asset in [*existing_assets, *new_assets_by_job_key.values()]:
            obligation_id = _text(asset.get("obligation_id"))
            if obligation_id:
                index[obligation_id] = asset
        return index

    def _upstream_assets(obligation: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Deterministic upstream asset references of one obligation (rule A3)."""

        index = _asset_index_by_obligation()
        references: list[dict[str, Any]] = []
        for dependency in obligation.get("depends_on") or []:
            dependency_id = str(dependency)
            asset = index.get(dependency_id)
            references.append(
                {
                    "obligation_id": dependency_id,
                    "asset_id": None if asset is None else asset.get("asset_id"),
                    "output_digest": None if asset is None else asset.get("output_digest"),
                }
            )
        return references

    def _preview_input_fingerprint(obligation: Mapping[str, Any]) -> str | None:
        """Recompute the input fingerprint a real dispatch would record.

        Uses the executor's pre-dispatch input resolution (no QC launch).  When
        the input geometry is not knowable before dispatch the fingerprint is
        ``None`` and the runner refuses reuse (fail-closed).
        """

        if real_executor is None:
            return None
        resolver = getattr(real_executor, "preview_input_geometry", None)
        if not callable(resolver):
            return None
        try:
            geometry = resolver(obligation)
        except Exception:  # noqa: BLE001 - unknown input means "not reusable"
            logger.debug("preview input resolution failed", exc_info=True)
            return None
        if geometry is None:
            return None
        try:
            geometry_sha = contracts.sha256_file(Path(geometry))
        except OSError:
            return None
        return integrity_module.input_fingerprint(
            obligation,
            input_geometry_sha256=geometry_sha,
            upstream_assets=_upstream_assets(obligation),
        )

    def _reuse_allowed(
        obligation: Mapping[str, Any], prior_asset: Mapping[str, Any] | None
    ) -> tuple[bool, str]:
        """Decide whether a previously done asset satisfies the job.

        A real request reuses a record only when all three conditions hold:
        ``execution_mode == "real"``, the rule-A3 input fingerprint is unchanged
        and the run-time integrity review passes.  A dry-run request may also
        reuse a dry-run record (the deterministic re-run is byte-identical) --
        but a real record still wins.
        """

        if prior_asset is None:
            return False, "no_prior_asset"
        mode = contracts.execution_mode_of(prior_asset)
        if executor_spec["kind"] == "dry_run":
            if mode in {"real", "dry_run"}:
                return True, f"prior_execution_mode_{mode}"
            if mode == contracts.LEGACY_EXECUTION_MODE:
                # A historical dry-run asset has no execution_mode but was
                # synthetic; it still satisfies a dry-run request so re-running
                # an old deterministic run does not duplicate its assets.
                return contracts.synthetic_flag(prior_asset), "legacy_synthetic_asset"
            return False, f"prior_execution_mode_{mode}"
        if executor_spec["kind"] == "real":
            expected = _preview_input_fingerprint(obligation)
            reusable, report = integrity_module.asset_is_reusable(
                prior_asset, run_dir=out_dir, expected_fingerprint=expected
            )
            reason = _text(report.get("reuse_reason")) or (
                "reusable" if reusable else "not_reusable"
            )
            return reusable, reason
        return False, f"executor_{executor_spec['kind']}"

    def _supersede_prior(
        prior_asset: Mapping[str, Any] | None, new_asset_id: str, *, reason: str
    ) -> None:
        """Mark a no-longer-matching done asset as superseded by a new attempt.

        Negative case A-2: the same ``job_key`` can be re-executed when the
        input fingerprint changed.  The old asset must not stay ``done`` (two
        done assets for one job would corrupt downstream selection); it is kept
        for provenance with ``superseded_by`` pointing at the new attempt.
        """

        if not isinstance(prior_asset, dict):
            return
        prior_asset["status"] = "superseded"
        prior_asset["superseded_by"] = new_asset_id
        evidence = dict(_mapping(prior_asset.get("evidence")))
        evidence["superseded_by"] = new_asset_id
        evidence["superseded_reason"] = reason
        prior_asset["evidence"] = evidence

    try:
        width = max(1, int(resource_plan["effective_workers"]))
        for start in range(0, len(obligation_list), width):
            for obligation in obligation_list[start : start + width]:
                job_key = str(obligation["job_key"])
                store.ensure(obligation, max_attempts=max_attempts)
                row = store.get(job_key) or {}
                prior_done_asset = done_by_job_key.get(job_key)
                injected = _is_injected_failure(obligation, executor_spec)
                entry: dict[str, Any] = {
                    "obligation_id": obligation.get("obligation_id"),
                    "job_key": job_key,
                    "level": obligation.get("level"),
                    "profile_id": obligation.get("profile_id"),
                    "job_type": obligation.get("job_type"),
                    "species_id": obligation.get("species_id"),
                    "step_id": obligation.get("step_id"),
                    "pathway_id": obligation.get("pathway_id"),
                    "status": "pending",
                    "asset_id": None,
                    "reused": False,
                    "error": None,
                    "attempts": int(row.get("attempts") or 0),
                }

                # Idempotency / reuse gate (rule A3 + A7): a previously done
                # asset satisfies the job only when the three reuse conditions
                # hold (execution_mode real, unchanged input fingerprint and a
                # passing integrity review).  A dry-run record may satisfy a
                # dry-run request; a real request never reuses synthetic data.
                stale_prior_asset: Mapping[str, Any] | None = None
                if prior_done_asset is not None and not injected:
                    reusable, reuse_reason = _reuse_allowed(obligation, prior_done_asset)
                    if reusable:
                        entry.update(
                            status="done",
                            asset_id=prior_done_asset.get("asset_id"),
                            reused=True,
                            reuse_reason=reuse_reason,
                        )
                        counts["reused"] += 1
                        counts["done"] += 1
                        results.append(entry)
                        continue
                    # The recorded output does not describe this request any
                    # more (negative case A-2): it is superseded by the new
                    # attempt instead of silently satisfying it.
                    stale_prior_asset = prior_done_asset
                    entry["reuse_rejected_reason"] = reuse_reason

                # A failed retry must never replace usable output: attempt,
                # record the failure and keep the previously done asset.
                if prior_done_asset is not None and injected:
                    total_attempts = int(row.get("attempts") or 0)
                    if not store.acquire(job_key, owner=owner, lease_seconds=lease_seconds):
                        busy_leases += 1
                        entry.update(status="skipped", error="lease_busy")
                        counts["skipped"] += 1
                        results.append(entry)
                        continue
                    total_attempts += 1
                    outcome = _run_one(obligation, total_attempts)
                    error = outcome.get("error") or "execution failure"
                    failure_asset = _build_asset(
                        obligation,
                        status="failed",
                        error=error,
                        attempt=total_attempts,
                        outcome=outcome.get("outcome"),
                    )
                    extra_assets.append(failure_asset)
                    store.record_attempt(
                        job_key,
                        status="failed",
                        asset_id=failure_asset["asset_id"],
                        error=error,
                    )
                    store.mark_failed(
                        job_key,
                        error=error,
                        owner=owner,
                        preserve_asset_id=str(prior_done_asset.get("asset_id")),
                    )
                    failures.append(
                        _failure_entry(
                            obligation,
                            status="failed",
                            error=error,
                            preserved_asset_id=str(prior_done_asset.get("asset_id")),
                        )
                    )
                    entry.update(
                        status="done",
                        asset_id=prior_done_asset.get("asset_id"),
                        reused=True,
                        error=error,
                        attempts=total_attempts,
                    )
                    entry["last_attempt_status"] = "failed"
                    counts["reused"] += 1
                    counts["done"] += 1
                    counts["executed"] += 1
                    results.append(entry)
                    continue

                # Fresh execution with bounded retries.
                outcome: dict[str, Any] | None = None
                attempt = int(row.get("attempts") or 0)
                for retry_index in range(max_attempts):
                    if not store.acquire(job_key, owner=owner, lease_seconds=lease_seconds):
                        outcome = {"status": "skipped", "error": "lease_busy"}
                        break
                    attempt += 1
                    outcome = _run_one(obligation, attempt)
                    if outcome["status"] in {"done", "skipped"} or outcome.get("no_retry"):
                        break
                    error = outcome.get("error") or "dry-run failure"
                    store.record_attempt(
                        job_key,
                        status="failed",
                        asset_id=asset_module.asset_id_for(job_key, attempt=attempt),
                        error=error,
                    )
                    store.release(job_key, owner=owner)
                if outcome is None:
                    outcome = {"status": "failed", "error": "no execution attempt was made"}
                if outcome.get("no_retry") and outcome["status"] == "failed":
                    # Rule A4 refusal (D-037): exactly one failed record, no retry.
                    store.record_attempt(
                        job_key,
                        status="failed",
                        asset_id=asset_module.asset_id_for(job_key, attempt=attempt),
                        error=outcome.get("error"),
                    )
                    store.release(job_key, owner=owner)

                if outcome["status"] == "done":
                    asset = _build_asset(
                        obligation,
                        status="done",
                        error=None,
                        attempt=attempt,
                        outcome=outcome.get("outcome"),
                    )
                    # TS assets also get a deterministic minimal
                    # refinement_manifest_v1 sidecar for F3 validation.
                    asset_module.attach_refinement_manifest(asset, out_dir=out_dir)
                    store.mark_done(job_key, asset_id=asset["asset_id"], owner=owner)
                    store.record_attempt(
                        job_key, status="done", asset_id=asset["asset_id"]
                    )
                    if stale_prior_asset is not None:
                        _supersede_prior(
                            stale_prior_asset,
                            str(asset["asset_id"]),
                            reason="re-executed: " + str(entry.get("reuse_rejected_reason") or "reuse refused"),
                        )
                    new_assets_by_job_key[job_key] = asset
                    _flush_assets()
                    entry.update(status="done", asset_id=asset["asset_id"], attempts=attempt)
                    counts["done"] += 1
                    counts["executed"] += 1
                elif outcome.get("error") == "lease_busy":
                    # Another runner owns this job: isolate, never touch its row.
                    busy_leases += 1
                    entry.update(status="skipped", error="lease_busy", attempts=attempt)
                    counts["skipped"] += 1
                elif outcome["status"] == "skipped":
                    error = outcome.get("error") or "executor skeleton did not run"
                    asset = _build_asset(
                        obligation,
                        status="skipped",
                        error=error,
                        attempt=attempt,
                        outcome=outcome.get("outcome"),
                    )
                    store.mark_skipped(job_key, error=error, owner=owner)
                    store.record_attempt(
                        job_key, status="skipped", asset_id=asset["asset_id"], error=error
                    )
                    new_assets_by_job_key[job_key] = asset
                    _flush_assets()
                    entry.update(status="skipped", asset_id=asset["asset_id"], error=error, attempts=attempt)
                    counts["skipped"] += 1
                else:
                    error = outcome.get("error") or "execution failure"
                    asset = _build_asset(
                        obligation,
                        status="failed",
                        error=error,
                        attempt=attempt,
                        outcome=outcome.get("outcome"),
                    )
                    store.mark_failed(job_key, error=error, owner=owner)
                    # The failed attempts (including this last one) were already
                    # recorded inside the retry loop above.
                    if asset is not None:
                        new_assets_by_job_key[job_key] = asset
                    _flush_assets()
                    failures.append(
                        _failure_entry(
                            obligation,
                            status="failed",
                            error=error,
                            reason=_text(outcome.get("reason")) or None,
                        )
                    )
                    entry.update(
                        status="failed",
                        asset_id=None if asset is None else asset.get("asset_id"),
                        error=error,
                        attempts=attempt,
                        reason=_text(outcome.get("reason")) or None,
                    )
                    counts["failed"] += 1
                    counts["executed"] += 1
                results.append(entry)

        # -- final asset ordering (flushed incrementally for resume) --------
        final_assets = _flush_assets()

        status = "complete"
        if counts["failed"]:
            status = "partial_failure" if counts["done"] else "failed"
        elif busy_leases:
            status = "partial_failure"
        run_manifest = {
            "schema_version": RUN_MANIFEST_SCHEMA,
            "run_id": run_id,
            "graph_id": graph_id,
            "level": level,
            "profile_id": profile_id,
            "executor": executor_spec["kind"],
            "resources": dict(resource_plan),
            "counts": dict(counts),
            "status": status,
            "obligations": results,
            "failures": failures,
            "assets": [
                {
                    "asset_id": asset.get("asset_id"),
                    "job_key": asset.get("job_key"),
                    "job_type": asset.get("job_type"),
                    "species_id": asset.get("species_id"),
                    "step_id": asset.get("step_id"),
                    "status": asset.get("status"),
                }
                for asset in final_assets
            ],
            "created_utc": created_utc,
        }
        contracts.write_json(out_dir / contracts.FILE_RUN_MANIFEST, run_manifest)
        if real_executor is not None:
            real_executor.write_geometry_index()

        return {
            "schema_version": contracts.SCHEMA_JOB_STATE,
            "run_id": run_id,
            "graph_id": graph_id,
            "level": level,
            "profile_id": profile_id,
            "out_dir": str(out_dir),
            "asset_file": str(asset_path),
            "job_store": str(store_path),
            "run_manifest": str(out_dir / contracts.FILE_RUN_MANIFEST),
            "executor": executor_spec["kind"],
            "dry_run": executor_spec["kind"] == "dry_run",
            "resume": bool(resume),
            "resources": dict(resource_plan),
            "counts": dict(counts),
            "status": status,
            "failures": failures,
            "obligations": results,
        }
    finally:
        store.close()


__all__ = [
    "EXECUTOR_KINDS",
    "RUN_MANIFEST_SCHEMA",
    "run_pending",
]
