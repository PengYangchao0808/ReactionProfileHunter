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
        if _text(obligation.get("job_type")) == "conformer_generate":
            # A dry run cannot fabricate GPU generation.  Writing a ``done``
            # asset with no frames would let downstream code mistake a
            # rehearsal for a finished ensemble; keep the ledger honest.
            return {
                "status": "skipped",
                "error": "dry_run_not_executed",
            }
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


def _supersede_synthetic_assets(assets: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hide dry-run assets once the same job key has a real attempt.

    A dry-run asset is contract-shaped fabricated evidence.  It must never
    satisfy a real job, and once the real job has produced (or attempted) the
    same job key the synthetic entry must not stay ``done`` alongside it: that
    would let a feature reader pick fabricated evidence first.  It is kept in
    the file as ``superseded`` so the audit trail survives.
    """

    by_job_key: dict[str, list[dict[str, Any]]] = {}
    for asset in assets:
        job_key = str(asset.get("job_key") or "")
        if job_key:
            by_job_key.setdefault(job_key, []).append(asset)
    for group in by_job_key.values():
        # A real attempt that failed still supersedes the fabricated evidence:
        # leaving the synthetic entry ``done`` would let a reader treat made-up
        # numbers as the result of a job that actually failed.
        real_attempts = [
            asset
            for asset in group
            if asset.get("synthetic") is False
            and str(asset.get("status")) in {"done", "failed"}
        ]
        synthetic_done = [
            asset
            for asset in group
            if asset.get("synthetic") is not False and str(asset.get("status")) == "done"
        ]
        if not real_attempts or not synthetic_done:
            continue
        real_done = [
            asset for asset in real_attempts if str(asset.get("status")) == "done"
        ]
        target = real_done[-1] if real_done else None
        for asset in synthetic_done:
            evidence = dict(_mapping(asset.get("evidence")))
            if target is not None:
                asset["status"] = "superseded"
                evidence["superseded_by"] = target.get("asset_id")
                evidence["superseded_reason"] = (
                    "synthetic dry-run evidence replaced by a real execution attempt"
                )
            else:
                # The real attempt failed, so there is no done target a
                # superseded entry could point at; demote to failed instead of
                # leaving fabricated evidence readable as a result.
                asset["status"] = "failed"
                evidence["error"] = (
                    "synthetic dry-run evidence replaced by a failed real attempt"
                )
                evidence["superseded_reason"] = (
                    "synthetic dry-run evidence replaced by a failed real attempt"
                )
            asset["evidence"] = evidence
    return list(assets)


def _supersede_older_done_assets(
    assets: Sequence[dict[str, Any]],
    *,
    keep_asset_ids: Sequence[str] = (),
) -> list[tuple[str, str]]:
    """Retire older ``done`` assets once a newer attempt exists for the slot.

    F2 expands *every* ``done`` ``conformer_search`` asset of a species; without
    this, rerunning in the same directory would feed two ensembles (and two
    energy bases) into one feature row.  The newest asset per
    ``(species_id, job_type)`` wins; older ones become ``superseded`` with an
    explicit ``superseded_by`` pointer.
    """

    # ``job_spec`` distinguishes obligations that share a job_type (L2's
    # ``single_point`` vs ``single_point_bridge``); collapsing them would retire
    # a perfectly usable bridge asset.
    slots: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for asset in assets:
        if str(asset.get("status")) != "done":
            continue
        species_id = str(asset.get("species_id") or "")
        job_type = str(asset.get("job_type") or "")
        job_spec = str(asset.get("job_spec") or job_type)
        if not species_id or not job_type:
            continue
        slots.setdefault((species_id, job_type, job_spec), []).append(asset)
    keep = {str(item) for item in keep_asset_ids if item}
    retired: list[tuple[str, str]] = []
    for slot_assets in slots.values():
        if len(slot_assets) < 2:
            continue
        # Prefer the asset produced by this run: created_utc has second
        # resolution, so "newest timestamp" is not reliable for two attempts
        # in the same second.
        real_done = [
            asset for asset in slot_assets if asset.get("synthetic") is False
        ]
        if real_done:
            # A dry run must never retire real evidence: keep the newest real
            # done asset and demote everything else (including a fresh
            # synthetic rehearsal).
            kept = [asset for asset in real_done if str(asset.get("asset_id")) in keep]
            newest = max(
                kept or real_done,
                key=lambda item: (
                    str(item.get("created_utc") or ""),
                    str(item.get("job_key") or ""),
                ),
            )
        else:
            kept = [asset for asset in slot_assets if str(asset.get("asset_id")) in keep]
            newest = kept[0] if kept else max(
                slot_assets,
                key=lambda item: (
                    str(item.get("created_utc") or ""),
                    str(item.get("job_key") or ""),
                ),
            )
        for asset in slot_assets:
            if asset is newest:
                continue
            asset["status"] = "superseded"
            evidence = dict(asset.get("evidence") or {})
            evidence["superseded_by"] = newest.get("asset_id")
            evidence["superseded_reason"] = (
                "newer attempt for the same species/job_type/job_spec replaced this asset"
            )
            asset["evidence"] = evidence
            retired.append(
                (
                    str(asset.get("job_key") or ""),
                    str(newest.get("asset_id") or ""),
                )
            )
    return retired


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
    resource_class: str | None = None,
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
    if isinstance(obligations, (str, bytes)) or not isinstance(obligations, Sequence):
        raise contracts.ContractError(
            "obligations must be a sequence of obligation objects (a mapping is not accepted)"
        )
    obligation_list = [dict(_mapping(item)) for item in _sequence(obligations)]
    seen_job_keys: set[str] = set()
    seen_obligation_ids: set[str] = set()
    for index, obligation in enumerate(obligation_list):
        missing = [key for key in _OBLIGATION_REQUIRED_KEYS if key not in obligation]
        if missing:
            raise contracts.ContractError(
                f"obligation[{index}] is missing required keys: {missing}"
            )
        job_key = _text(obligation.get("job_key"))
        if not job_key:
            raise contracts.ContractError(f"obligation[{index}] has an empty job_key")
        if job_key in seen_job_keys:
            raise contracts.ContractError(
                f"duplicate job_key {job_key!r} at obligations[{index}]"
            )
        seen_job_keys.add(job_key)
        obligation_id = _text(obligation.get("obligation_id"))
        if not obligation_id:
            raise contracts.ContractError(f"obligation[{index}] has an empty obligation_id")
        if obligation_id in seen_obligation_ids:
            raise contracts.ContractError(
                f"duplicate obligation_id {obligation_id!r} at obligations[{index}]"
            )
        seen_obligation_ids.add(obligation_id)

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
    skipped_by_job_key: dict[str, dict[str, Any]] = {}
    for asset in existing_assets:
        if not asset.get("job_key"):
            continue
        status = str(asset.get("status"))
        if status == "done":
            done_by_job_key.setdefault(str(asset["job_key"]), asset)
        elif status == "skipped":
            skipped_by_job_key.setdefault(str(asset["job_key"]), asset)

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
    existing_graph_id = _text(_mapping(existing_payload).get("graph_id"))
    if (
        existing_payload is not None
        and existing_graph_id
        and graph_id
        and existing_graph_id != graph_id
    ):
        raise contracts.ContractError(
            f"run directory {out_dir} already holds graph {existing_graph_id!r}; "
            f"refusing to append graph {graph_id!r} obligations"
        )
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
            resources=resource_plan,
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

    journal_mode = str(
        (resources or {}).get("journal_mode")
        or ((config or {}).get("v5") or {})
        .get("resources", {})
        .get("journal_mode")
        or "WAL"
    )
    store = JobStore(store_path, journal_mode=journal_mode)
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
        "waiting_dependency": 0,
    }
    busy_leases = 0
    requested_class = _text(resource_class).lower()
    executable_ids = {
        str(item["obligation_id"])
        for item in obligation_list
        if not requested_class
        or requested_class in {"all"}
        or (_text(item.get("resource_class")).lower() or "cpu") == requested_class
    }
    done_by_obligation_id = {
        str(asset.get("obligation_id")): asset
        for asset in existing_assets
        if str(asset.get("status")) == "done" and asset.get("obligation_id")
    }
    # Dependency satisfaction also counts an upstream that this executor mode
    # *deliberately skipped* (a dry-run ``conformer_generate`` is recorded
    # ``skipped`` by design).  Inside one batch such an upstream never blocked
    # its dependents -- ``executable_ids`` contains it -- and a dispatcher that
    # calls one obligation at a time (the local service) must see the same
    # semantics, otherwise every dependent of a skipped job waits forever.
    # A failed or missing upstream still blocks.
    settled_by_obligation_id = {
        str(asset.get("obligation_id")): asset
        for asset in [*existing_assets, *new_assets_by_job_key.values()]
        if str(asset.get("status")) in {"done", "skipped"} and asset.get("obligation_id")
    }
    # Topological order means a waiting obligation is always seen before its
    # dependents, so one set is enough to propagate "upstream not executed".
    waiting_ids: set[str] = set()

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
            # A deliberately skipped job keeps its plan position on a resume;
            # appending its prior asset last would reorder the file and break
            # the byte-identical dry-run replay (C-5).
            _append_asset(skipped_by_job_key.get(job_key))
        for asset in existing_assets:
            _append_asset(asset)
        for asset in extra_assets:
            _append_asset(asset)

        final_assets = _supersede_synthetic_assets(final_assets)
        keep_asset_ids = [
            str(asset.get("asset_id"))
            for asset in new_assets_by_job_key.values()
            if str(asset.get("status")) == "done"
            and asset.get("synthetic") is False
            and asset.get("asset_id")
        ]
        for retired_job_key, superseded_by in _supersede_older_done_assets(
            final_assets, keep_asset_ids=keep_asset_ids
        ):
            if retired_job_key:
                store.mark_superseded(
                    retired_job_key,
                    superseded_by=superseded_by or None,
                )
        asset_file = asset_module.build_asset_file(
            run_id=run_id,
            profile_id=profile_id,
            graph_id=graph_id,
            assets=final_assets,
            level=level,
            units=units,
            created_utc=created_utc,
        )
        # Validate before persisting: a builder regression must fail loudly
        # instead of leaving a qc_asset file that the next read rejects.
        contracts.validate_qc_asset(asset_file)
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
                if (
                    prior_done_asset is not None
                    and executor_spec["kind"] == "real"
                    and prior_done_asset.get("synthetic") is True
                ):
                    # A synthetic dry-run asset is fabricated evidence.  The
                    # job key is config-identical, so without this filter a
                    # real run would "reuse" it and never compute anything.
                    prior_done_asset = None
                if prior_done_asset is not None and real_executor is not None:
                    # Re-adopt the reused asset's geometry so dependents that
                    # are executed in this invocation start from it instead of
                    # falling back to a prior-level (or embedded) structure.
                    real_executor.adopt_reused_asset(
                        obligation, prior_done_asset, run_dir=out_dir
                    )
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

                # A job without an explicit class is a CPU QC job; only the
                # GPU generation step opts into ``gpu``.
                obligation_class = _text(obligation.get("resource_class")).lower() or "cpu"
                if (
                    requested_class
                    and requested_class != "all"
                    and obligation_class != requested_class
                ):
                    entry.update(status="skipped", error="resource_class_filtered")
                    counts["skipped"] += 1
                    results.append(entry)
                    continue
                dependency_ids = [str(item) for item in obligation.get("depends_on") or []]
                unmet: list[str] = []
                for dep in dependency_ids:
                    if dep in waiting_ids:
                        unmet.append(dep)
                        continue
                    dep_asset = settled_by_obligation_id.get(dep)
                    if dep_asset is None:
                        if dep not in executable_ids:
                            unmet.append(dep)
                        continue
                    if str(dep_asset.get("status")) == "skipped":
                        # Deliberately not executed in this mode (dry-run
                        # generation / another resource class): the dependents
                        # run, exactly as they do when the whole plan is one
                        # batch.  This is not a reuse: a skipped asset never
                        # satisfies the A3 done gate.
                        continue
                    # A done *real* upstream whose required file vanished is
                    # still not usable: wait instead of running on a missing
                    # seed bank.  Dry-run assets intentionally have no files.
                    if dep_asset.get("synthetic") is not False:
                        continue
                    missing_file = False
                    for file_entry in dep_asset.get("files") or []:
                        if not isinstance(file_entry, Mapping):
                            continue
                        if str(file_entry.get("kind")) not in {
                            "raw_xyz",
                            "opt_xyz",
                            "accepted_xyz",
                            "generation_manifest",
                        }:
                            continue
                        path = Path(str(file_entry.get("path") or ""))
                        if not path.is_absolute():
                            path = out_dir / path
                        if not path.is_file():
                            missing_file = True
                            break
                    if missing_file:
                        unmet.append(dep)
                if unmet:
                    # The upstream job belongs to another resource class and has
                    # not produced its done asset yet: wait instead of running
                    # this job on a silently different input.
                    entry.update(
                        status="waiting_dependency",
                        error="missing_dependency:" + ",".join(unmet),
                    )
                    counts["waiting_dependency"] += 1
                    waiting_ids.add(str(entry.get("obligation_id") or ""))
                    results.append(entry)
                    continue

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

                # A job this executor mode deliberately skipped stays skipped:
                # re-dispatching it on resume would append a second skipped
                # attempt and rewrite the asset file for a run that produced no
                # new evidence (the dry-run replay is byte-identical).
                prior_skipped_asset = skipped_by_job_key.get(job_key)
                if (
                    prior_skipped_asset is not None
                    and executor_spec["kind"] == "dry_run"
                    and contracts.execution_mode_of(prior_skipped_asset) != "real"
                ):
                    entry.update(
                        status="skipped",
                        asset_id=prior_skipped_asset.get("asset_id"),
                        reused=True,
                        error=prior_skipped_asset.get("error"),
                        reuse_reason="prior_skipped_in_this_mode",
                    )
                    counts["skipped"] += 1
                    results.append(entry)
                    continue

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
                    # refinement_manifest_v1 sidecar for F3 validation.  The
                    # saddle classification must come from the same step's
                    # measured frequency job, not from this IRC asset (which
                    # only carries endpoints).
                    asset_module.attach_refinement_manifest(
                        asset,
                        out_dir=out_dir,
                        run_id=run_id,
                        sibling_assets=[
                            *new_assets_by_job_key.values(),
                            *existing_assets,
                        ],
                    )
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
                    work_dir = getattr(real_executor, "work_dir", None)
                    if work_dir is not None:
                        # The asset (with its copied files) is durable now, so
                        # the per-job scratch can go: per-seed GFN-FF trees,
                        # GFN2 opt/conf_*, ORCA *.gbw/*.densities.  Cleanup
                        # never fails a completed job and failed jobs keep
                        # their scratch for diagnosis.
                        try:
                            from rph_core.v5.planning.scratch_cleanup import (
                                prune_job_scratch,
                            )

                            prune_job_scratch(
                                Path(work_dir)
                                / "jobs"
                                / str(obligation.get("obligation_id")),
                                str(obligation.get("job_type") or ""),
                            )
                        except OSError:  # pragma: no cover - best effort
                            logger.debug(
                                "scratch cleanup failed for %s",
                                obligation.get("obligation_id"),
                                exc_info=True,
                            )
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
                    # L4's two-job chain must not let a dependent fall back to
                    # an unrelated geometry (e.g. an RDKit embedding) when its
                    # upstream failed.  Other levels keep their historical
                    # per-job failure isolation.
                    if str(obligation.get("job_type")) in {
                        "conformer_generate",
                        "conformer_search",
                    }:
                        waiting_ids.add(str(obligation.get("obligation_id") or ""))
                results.append(entry)

        # -- final asset ordering (flushed incrementally for resume) --------
        final_assets = _flush_assets()

        # A path-search job that used the PEB fallback is a *done* job with a
        # different actual engine.  Surface that at run level instead of
        # hiding it inside the asset evidence.
        path_search_fallbacks = sum(
            1
            for asset in final_assets
            if str(asset.get("job_type")) == "path_scan"
            and str(asset.get("status")) == "done"
            and bool((asset.get("evidence") or {}).get("path_search_fallback"))
        )
        path_search_done = sum(
            1
            for asset in final_assets
            if str(asset.get("job_type")) == "path_scan"
            and str(asset.get("status")) == "done"
        )

        # A level that requires a TS (L3/L2) can only be complete if a TS job was
        # actually planned.  When every pathway is still unapproved the planner
        # legitimately has no TS to plan, but reporting "complete" for four
        # reference jobs is a silent no-op: the run looks finished while no
        # mechanism exists.  Say so instead.
        pathways = [
            pathway
            for pathway in graph.get("pathways") or []
            if isinstance(pathway, Mapping)
        ]
        approved_pathways = [
            pathway
            for pathway in pathways
            if str(pathway.get("review_status")) == "approved"
        ]
        planned_types = {str(obligation.get("job_type")) for obligation in obligation_list}
        required_types = set(contracts.LEVEL_REQUIRED_JOB_TYPES.get(level, ()))
        incomplete_reason: str | None = None
        if "ts_opt" in required_types and "ts_opt" not in planned_types and pathways:
            incomplete_reason = (
                "no_approved_pathway_with_a_step: "
                f"{len(pathways) - len(approved_pathways)} of {len(pathways)} pathways "
                "are not approved, so no TS job could be planned"
            )

        status = "complete"
        if counts["failed"]:
            status = "partial_failure" if counts["done"] else "failed"
        elif busy_leases:
            status = "partial_failure"
        elif counts["waiting_dependency"]:
            status = "incomplete"
            if incomplete_reason is None:
                incomplete_reason = (
                    "waiting_dependency: "
                    f"{counts['waiting_dependency']} obligation(s)"
                )
        elif incomplete_reason is not None:
            status = "incomplete"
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
            "path_search": {
                "planned": sum(
                    1 for obligation in obligation_list
                    if str(obligation.get("job_type")) == "path_scan"
                ),
                "done": path_search_done,
                "fallbacks": path_search_fallbacks,
            },
            "mechanism": {
                "pathways_total": len(pathways),
                "pathways_approved": len(approved_pathways),
                "pathways_unapproved": len(pathways) - len(approved_pathways),
                "required_job_types": sorted(required_types),
                "planned_job_types": sorted(planned_types),
                "incomplete_reason": incomplete_reason,
            },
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
            "resource_class": requested_class or None,
            "resume": bool(resume),
            "resources": dict(resource_plan),
            "counts": dict(counts),
            "status": status,
            "incomplete_reason": incomplete_reason,
            "mechanism": dict(run_manifest["mechanism"]),
            "path_search": dict(run_manifest["path_search"]),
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
