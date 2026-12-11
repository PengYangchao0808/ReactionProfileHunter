"""Command registry: the only command-type -> implementation mapping.

The first batch wraps the stable Python APIs inventoried in recon section 1.2
(project/literature via RPH-E, planning/execution dry-run and feature extraction
via the V5 public APIs).  A command that is registered but **not wired yet**
raises ``disabled_feature`` instead of pretending success (risk R5).

R4-1b adds the asynchronous commands (section 10.5): ``qc.run`` (including real
dispatch through the A4-gated ``RealExecutor``), ``qc.resume``, ``qc.cancel``,
``qc.recheck``, ``features.extract``, ``fields.request``, ``ml.fit`` and
``ml.evaluate``.  Their handlers are *job runners* executed by
:class:`rph_service.jobs.JobManager`; the command is accepted immediately and
progress is published as ``job.progress`` events.  ``validate_payload`` runs
**before** the accept transaction so a malformed payload is a synchronous
``invalid_payload`` rather than an accepted-then-failed job.

R4-1c adds the ingest saga commands (section 10.6): ``ingest.prepare``,
``ingest.verify`` and ``ingest.publish`` (synchronous, ``ingest`` aggregate).
The raw part bytes arrive through ``PUT /uploads/{upload_id}/{part}`` and are
staged privately before ``ingest.publish`` registers the content-addressed
publication.

Permission matrix (section 10.4)
--------------------------------
* ``literature.verify`` / ``literature.reject`` and
  ``mechanism.approve`` / ``mechanism.reject`` are human-only and additionally
  require the actor to be listed in the project's ``trusted_reviewers``;
* everything else is allowed to humans **and** agents.

The role check happens before the "is the feature wired" check, so an agent that
tries a human-only command always gets ``forbidden_actor`` (C-6), never a hint
about implementation status.

Real execution is gated by the repository config switch ``compute_enabled``
(rule C5 / negative case C-8); when it is enabled, ``qc.run`` with
``execution_mode=real`` dispatches through the V5 ``executor={"kind": "qc"}``
path, which keeps the rule-A4 identity gate and the launch-permit brake intact.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping

from rph_service.errors import CommandError, cancelled, disabled_feature, invalid_payload
from rph_service.identity import AGENT, HUMAN, Actor
from rph_service.jobs import COMPUTE_LANE, CONTROL_LANE
from rph_service.preparation import AGGREGATE_TYPE as PREPARATION_AGGREGATE
from rph_service.preparation import BATCH_AGGREGATE_TYPE as PREPARATION_BATCH_AGGREGATE
from rph_service.preparation import handle_batch as handle_preparation_batch
from rph_service.preparation import handle_compile as handle_preparation_compile
from rph_service.preparation import handle_expand as handle_preparation_expand
from rph_service.preparation import handle_import as handle_preparation_import

if TYPE_CHECKING:  # pragma: no cover - typing only (avoids an import cycle)
    from rph_service.application import CommandRequest, ServiceRuntime
    from rph_service.jobs import JobContext

logger = logging.getLogger(__name__)

__all__ = [
    "COMMANDS",
    "CommandContext",
    "CommandSpec",
    "HUMAN_AGENT",
    "HUMAN_ONLY",
    "command_types",
    "get_spec",
]

HUMAN_AGENT = frozenset({HUMAN, AGENT})
HUMAN_ONLY = frozenset({HUMAN})

Handler = Callable[["CommandContext", dict[str, Any]], dict[str, Any]]
JobRunner = Callable[["JobContext", dict[str, Any]], dict[str, Any]]
PayloadValidator = Callable[["ServiceRuntime", "CommandRequest"], None]


@dataclass(frozen=True)
class CommandContext:
    """Everything a handler needs: the runtime, the accepted command, the actor."""

    runtime: "ServiceRuntime"
    command: "CommandRequest"
    actor: Actor


@dataclass(frozen=True)
class CommandSpec:
    command_type: str
    aggregate_type: str
    payload_schema: str
    allowed_kinds: frozenset[str]
    handler: Handler | None = None
    revision_policy: str = "service"  # "service" = CAS aggregate revision; "passthrough" = RPH-E CAS
    requires_trusted_reviewer: bool = False
    disabled_reason: str | None = None
    description: str = ""
    # -- R4-1b asynchronous execution (section 10.5) ----------------------
    async_mode: bool = False
    lane: str = COMPUTE_LANE
    job_runner: JobRunner | None = None
    validate_payload: PayloadValidator | None = None
    requested_cores: Callable[[Mapping[str, Any]], int] | None = None
    registers_run: bool = False
    serializes_aggregate: bool = False


# --------------------------------------------------------------------------
# payload helpers
# --------------------------------------------------------------------------


def _payload_str(payload: Mapping[str, Any], key: str, *, default: str | None = None) -> str:
    value = payload.get(key, default)
    if not isinstance(value, str) or not value:
        raise invalid_payload(f"payload.{key} must be a non-empty string")
    return value


def _payload_optional_str(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid_payload(f"payload.{key} must be a string when provided")
    return value


def _project_id(ctx: "CommandContext", payload: Mapping[str, Any]) -> str:
    project_id = payload.get("project_id", ctx.command.aggregate_id)
    if not isinstance(project_id, str) or not project_id:
        raise invalid_payload("project_id is required")
    if project_id != ctx.command.aggregate_id:
        raise invalid_payload(
            "payload.project_id must equal the command aggregate_id for a project command"
        )
    return project_id


def _resolve_under_root(runtime: "ServiceRuntime", value: str | Path, *, kind: str) -> Path:
    """A payload path must stay inside the service-held data root."""

    root = runtime.config.data_root.resolve()
    candidate = Path(value).expanduser()
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    try:
        inside = resolved.is_relative_to(root)
    except AttributeError:  # pragma: no cover - Python < 3.9
        inside = root == resolved or root in resolved.parents
    if not inside:
        raise invalid_payload(f"payload.{kind} must stay under the service data root ({root})")
    return resolved


def _load_graph(runtime: "ServiceRuntime", payload: Mapping[str, Any]) -> dict[str, Any]:
    graph = payload.get("graph")
    if isinstance(graph, Mapping):
        return dict(graph)
    if isinstance(graph, (str, Path)):
        path = _resolve_under_root(runtime, graph, kind="graph")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise invalid_payload(f"cannot read payload.graph from {path}: {error}") from None
        if not isinstance(value, dict):
            raise invalid_payload(f"payload.graph file {path} must contain a JSON object")
        return value
    raise invalid_payload("payload.graph must be a JSON object or a path under the data root")


def _profile_id(payload: Mapping[str, Any]) -> str:
    profile = payload.get("profile", payload.get("level"))
    if not isinstance(profile, str) or not profile:
        raise invalid_payload("payload.profile (a V5 level such as 'L2') is required")
    return profile


# --------------------------------------------------------------------------
# lazy imports of the stable workstream APIs (never at service import time)
# --------------------------------------------------------------------------


def _planning_api() -> Any:
    import rph_core.v5.planning.api as planning_api

    return planning_api


def _features_api() -> Any:
    import rph_features.api as features_api

    return features_api


def _ml_api() -> Any:
    import rph_ml.api as ml_api

    return ml_api


# --------------------------------------------------------------------------
# project commands (service-owned aggregate revision, rule C2)
# --------------------------------------------------------------------------


def handle_project_create(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    project_id = _project_id(ctx, payload)
    title = _payload_optional_str(payload, "title")
    description = _payload_optional_str(payload, "description") or ""
    project = ctx.runtime.workspace.ensure_project(
        project_id,
        title=title or project_id,
        description=description,
    )
    return {"project": project}


def handle_project_configure(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    """Service-local project configuration (trusted reviewers, default reaction type).

    Kept in the service database instead of extending the frozen V2
    ``project.json`` contract (decision D-020: any contract change is reported,
    not made silently by this slice).
    """

    project_id = _project_id(ctx, payload)
    if ctx.runtime.workspace.read_project(project_id) is None:
        raise CommandError("not_found", f"project {project_id!r} does not exist")
    existing = ctx.runtime.project_config(project_id)
    updated = dict(existing)

    if "trusted_reviewers" in payload:
        reviewers = payload["trusted_reviewers"]
        if not isinstance(reviewers, list) or not all(
            isinstance(item, str) and item for item in reviewers
        ):
            raise invalid_payload("payload.trusted_reviewers must be a list of non-empty actor ids")
        deduped: list[str] = []
        for reviewer in reviewers:
            if reviewer not in deduped:
                deduped.append(reviewer)
        updated["trusted_reviewers"] = deduped

    if "default_reaction_type" in payload:
        reaction_type = payload["default_reaction_type"]
        if reaction_type is not None and (not isinstance(reaction_type, str) or not reaction_type):
            raise invalid_payload("payload.default_reaction_type must be a non-empty string or null")
        updated["default_reaction_type"] = reaction_type

    if len(updated) == len(existing) and updated == existing:
        # No effective change; still a successful, versioned command.
        return {"project_id": project_id, "config": existing, "changed": False}

    ctx.runtime.db.put_project_config(project_id, updated)
    return {"project_id": project_id, "config": updated, "changed": True}


# --------------------------------------------------------------------------
# literature commands (pass-through to RPH-E; actor is injected, never in body)
# --------------------------------------------------------------------------

_REVIEW_REQUIRED = (
    "project_id",
    "paper_id",
    "reaction_id",
    "client_op_id",
    "claim_id",
    "expected_version",
    "operation",
)

#: Operations an agent may submit through ``literature.patch``.  ``verify`` and
#: ``reject`` are deliberately excluded: otherwise an agent could smuggle a
#: human-only decision through the draft command.
_PATCH_OPERATION_KINDS = frozenset({"edit", "flag", "undo", "adopt_proposal", "set_template"})


def _literature_aggregate_id(payload: Mapping[str, Any]) -> str:
    project_id = _payload_str(payload, "project_id")
    paper_id = _payload_str(payload, "paper_id")
    return f"{project_id}/{paper_id}"


def _review_handler(expected_operation_kind: str | None) -> Handler:
    """Build the handler for one literature command type."""

    def handler(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
        missing = [field for field in _REVIEW_REQUIRED if field not in payload]
        if missing:
            raise invalid_payload(f"literature command is missing required fields: {missing}")
        operation = payload["operation"]
        if not isinstance(operation, Mapping):
            raise invalid_payload("payload.operation must be an object")
        kind = operation.get("kind")
        expected_aggregate = _literature_aggregate_id(payload)
        if ctx.command.aggregate_type != "paper" or ctx.command.aggregate_id != expected_aggregate:
            raise invalid_payload(
                "a literature command must use aggregate_type='paper' and "
                "aggregate_id='<project_id>/<paper_id>'"
            )
        if expected_operation_kind == "patch":
            if kind not in _PATCH_OPERATION_KINDS:
                raise invalid_payload(
                    f"literature.patch may not submit an operation of kind {kind!r}; "
                    "human decisions use literature.verify / literature.reject"
                )
        elif kind != expected_operation_kind:
            raise invalid_payload(
                f"literature command '{ctx.command.command_type}' requires operation.kind="
                f"{expected_operation_kind!r} (got {kind!r})"
            )
        review_command = {field: payload[field] for field in _REVIEW_REQUIRED}
        # Lazy import: the service remains importable if RPH-E is being migrated
        # by another workstream, and the E layer stays the review authority.
        from rph_e.review.commands import apply_review_command

        acknowledgement = apply_review_command(
            ctx.runtime.workspace,
            review_command,
            claims=ctx.runtime.claims,
            actor={"actor_id": ctx.actor.actor_id, "display_name": ctx.actor.display_name},
        )
        event = acknowledgement.get("event") or {}
        return {
            "event_id": event.get("event_id"),
            "seq": acknowledgement.get("seq"),
            "next_version": event.get("next_version"),
        }

    return handler


def handle_literature_claim(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    """Acquire/resume the RPH-E paper claim lease through the single write entry.

    Section 10.3 lists ``POST /reactions/{rid}/claim``; the claim itself is the
    RPH-E concurrency lease (TASKBOOK 3.3: one paper, TTL 120 s, process-local by
    design -- ``rph_e.review.claims``).  This command is the only service route
    that mutates the lease: the accept transaction records the operation + event
    (rule C1/C2) and the handler then acquires the claim for the authenticated
    actor.  A claim held by another actor answers ``claim_held`` (HTTP 423).
    """

    project_id = _payload_str(payload, "project_id")
    paper_id = _payload_str(payload, "paper_id")
    reaction_id = _payload_str(payload, "reaction_id")
    expected_aggregate = f"{project_id}/{paper_id}"
    if ctx.command.aggregate_type != "paper" or ctx.command.aggregate_id != expected_aggregate:
        raise invalid_payload(
            "a claim command must use aggregate_type='paper' and "
            "aggregate_id='<project_id>/<paper_id>'"
        )
    from rph_e.workspace import decode_reaction_id

    try:
        parts = decode_reaction_id(reaction_id)
    except ValueError as error:
        raise invalid_payload(f"payload.reaction_id is not canonical: {error}") from None
    if parts["project_id"] != project_id or parts["paper_id"] != paper_id:
        raise invalid_payload(
            "payload.reaction_id does not belong to payload.project_id/paper_id"
        )
    try:
        state = ctx.runtime.workspace.paper_state(
            {"project_id": project_id, "paper_id": paper_id}
        )
    except Exception:  # noqa: BLE001 - a missing/corrupt paper is a clean 404
        raise CommandError(
            "not_found",
            f"paper {paper_id!r} does not exist in project {project_id!r}",
            details={"reason_code": "paper_not_found", "project_id": project_id, "paper_id": paper_id},
        ) from None
    if state.paper is None:
        raise CommandError(
            "not_found",
            f"paper {paper_id!r} does not exist in project {project_id!r}",
            details={"reason_code": "paper_not_found", "project_id": project_id, "paper_id": paper_id},
        )
    if reaction_id not in state.reactions:
        raise CommandError(
            "not_found",
            f"reaction {reaction_id!r} does not exist on paper {paper_id!r}",
            details={
                "reason_code": "reaction_not_found",
                "project_id": project_id,
                "paper_id": paper_id,
                "reaction_id": reaction_id,
            },
        )
    claim = ctx.runtime.claims.acquire(
        {"project_id": project_id, "paper_id": paper_id}, ctx.actor.actor_id
    )
    return {
        "claim": claim,
        "claim_id": claim.get("claim_id"),
        "project_id": project_id,
        "paper_id": paper_id,
        "reaction_id": reaction_id,
    }


# --------------------------------------------------------------------------
# ingest saga (R4-1c, section 10.6)
# --------------------------------------------------------------------------
#
# The three saga steps are ordinary synchronous commands on the ``ingest``
# aggregate, so they reach the same ``execute_command`` write entry as every
# other write (rule C1).  The aggregate revision is the saga cursor: prepare
# creates it, verify/publish advance it, and ``GET /uploads/{upload_id}``
# exposes it so a client can resume after a crash.  The raw part bytes arrive
# through ``PUT /uploads/{upload_id}/{part}``, which writes **only** the private
# staging area (never research data); the publication itself happens inside
# ``ingest.publish`` and is registered by its one database transaction.


def _ingest_module() -> Any:
    import rph_service.ingest as ingest_module

    return ingest_module


def _ingest_upload_id(ctx: "CommandContext") -> str:
    if ctx.command.aggregate_type != "ingest" or not ctx.command.aggregate_id:
        raise invalid_payload(
            "an ingest command must use aggregate_type='ingest' and aggregate_id=<upload_id>"
        )
    return str(ctx.command.aggregate_id)


def handle_ingest_prepare(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _ingest_module().prepare(
        ctx.runtime, upload_id=_ingest_upload_id(ctx), payload=payload
    )


def handle_ingest_verify(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _ingest_module().verify(ctx.runtime, upload_id=_ingest_upload_id(ctx))


def handle_ingest_publish(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _ingest_module().publish(ctx.runtime, upload_id=_ingest_upload_id(ctx))


# --------------------------------------------------------------------------
# planning command (synchronous: deterministic planning, no compute)
# --------------------------------------------------------------------------


def handle_qc_plan(ctx: "CommandContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    planning = _planning_api()
    graph = _load_graph(ctx.runtime, payload)
    profile_id = _profile_id(payload)
    profile = planning.load_profile(profile_id)
    obligations = planning.plan_jobs(graph, profile)
    if not isinstance(obligations, list):
        raise CommandError("internal_error", "plan_jobs returned a non-list obligations value")
    return {
        "aggregate_id": ctx.command.aggregate_id,
        "profile": profile_id,
        "obligation_count": len(obligations),
        "obligations": obligations,
    }


# --------------------------------------------------------------------------
# shared async-job helpers (R4-1b)
# --------------------------------------------------------------------------

#: Commands that represent one QC run in the ``runs`` read model.
_RUN_COMMAND_TYPES = ("qc.run", "qc.resume")
#: Commands ``qc.cancel`` may target (every long-running asynchronous command).
_CANCELLABLE_COMMAND_TYPES = (
    "qc.run",
    "qc.resume",
    "qc.recheck",
    "features.extract",
    "fields.request",
    "ml.fit",
    "ml.evaluate",
)


def _run_out_dir(runtime: "ServiceRuntime", payload: Mapping[str, Any], *, run_id: str) -> Path:
    """The run directory of a QC command (one directory per run aggregate).

    Keying the directory by the run aggregate (not by the command id) is what
    makes ``qc.resume`` after a restart continue the *same* run: the V5 job
    ledger (``job_state.sqlite``) and the R3-4 ``attempt-<n>`` directories live
    there, so already ``done`` obligations are reused instead of recomputed
    (negative case C-5).
    """

    requested = payload.get("out_dir")
    if requested is not None:
        path = _resolve_under_root(runtime, _payload_str(payload, "out_dir"), kind="out_dir")
    else:
        path = runtime.config.runs_dir / str(run_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _persist_run_graph(run_dir: Path, graph: Mapping[str, Any]) -> Path | None:
    """Record the input ``reaction_graph.v1`` as a first-class run artifact.

    R4-1d's read-only second-layer projections (``GET /reactions/{rid}/mechanism``,
    ``.../structures/{sid}``) read the projected graph from the run directory.  A
    service ``qc.run`` receives the graph as a JSON payload rather than a file, so
    the run directory records a deterministic copy.  The copy is written only when
    its parsed content differs: a resume/replay must not rewrite run artifacts
    (rule C2 byte-stability; a failed write never fails the command -- the
    projection endpoints then simply report ``mechanism_graph_missing``).
    """

    try:
        from rph_core.v5 import contracts
    except Exception:  # pragma: no cover - broken environment
        logger.warning("cannot persist the run graph: rph_core.v5.contracts is unavailable")
        return None
    try:
        payload = json.loads(contracts.canonical_json(dict(graph)))
    except (TypeError, ValueError) as error:
        logger.warning("cannot persist a non-JSON reaction graph: %s", error)
        return None
    target = Path(run_dir) / contracts.FILE_REACTION_GRAPH
    try:
        if target.is_file():
            try:
                existing = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                existing = None
            if existing == payload:
                return target
        contracts.write_json(target, payload)
        return target
    except Exception:  # noqa: BLE001 - a projection artifact must never fail the run
        logger.warning("could not persist the run graph to %s", target, exc_info=True)
        return None


def _prior_dirs(runtime: "ServiceRuntime", payload: Mapping[str, Any]) -> list[Path]:
    """Optional upstream level directories (L2 -> L3 -> L1 geometry chaining)."""

    values = payload.get("prior_dirs")
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        raise invalid_payload("payload.prior_dirs must be a list when provided")
    resolved: list[Path] = []
    for value in values:
        if not isinstance(value, str) or not value:
            raise invalid_payload("payload.prior_dirs entries must be non-empty strings")
        path = _resolve_under_root(runtime, value, kind="prior_dirs")
        if not path.is_dir():
            raise invalid_payload(f"payload.prior_dirs entry does not exist: {path}")
        resolved.append(path)
    return resolved


def _normalise_obligations(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        raise invalid_payload("planned obligations must be a list")
    obligations: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise invalid_payload(f"obligation[{index}] must be an object")
        obligations.append(dict(item))
    return obligations


def _run_status(totals: Mapping[str, int]) -> str:
    if int(totals.get("failed") or 0):
        return "partial_failure" if int(totals.get("done") or 0) else "failed"
    return "complete"


def _register_run(
    runtime: "ServiceRuntime",
    *,
    command: "CommandRequest",
    run_dir: Path,
    status: str,
    project_id: Any = None,
    reaction_id: Any = None,
    summary: Mapping[str, Any] | None = None,
) -> None:
    """Record/refresh the metadata row behind ``GET /runs/{run_id}``."""

    summary_json = (
        json.dumps(dict(summary), ensure_ascii=False, sort_keys=True) if summary is not None else None
    )
    with runtime.db.transaction() as conn:
        runtime.db.upsert_run(
            conn,
            run_id=str(command.aggregate_id),
            command_id=str(command.command_id),
            command_type=str(command.command_type),
            execution_mode=str(command.execution_mode),
            run_dir=str(run_dir),
            status=str(status),
            project_id=_payload_optional_str({"project_id": project_id}, "project_id"),
            reaction_id=_payload_optional_str({"reaction_id": reaction_id}, "reaction_id"),
            summary_json=summary_json,
        )


def _finish_run(
    runtime: "ServiceRuntime",
    run_id: str,
    *,
    status: str,
    summary: Mapping[str, Any] | None = None,
) -> None:
    summary_json = (
        json.dumps(dict(summary), ensure_ascii=False, sort_keys=True) if summary is not None else None
    )
    with runtime.db.transaction() as conn:
        runtime.db.update_run(conn, str(run_id), status=str(status), summary_json=summary_json)


# --------------------------------------------------------------------------
# qc.run / qc.resume (asynchronous; real dispatch keeps the A4 gate + permits)
# --------------------------------------------------------------------------


def _run_qc_job(ctx: "JobContext", payload: Mapping[str, Any], *, resume: bool) -> dict[str, Any]:
    runtime = ctx.runtime
    planning = _planning_api()
    graph = _load_graph(runtime, payload)
    profile_id = _profile_id(payload)
    ctx.emit_progress(stage="planning", profile=profile_id)
    profile = planning.load_profile(profile_id)
    obligations = payload.get("obligations")
    if obligations is None:
        obligations = planning.plan_jobs(graph, profile)
    obligation_list = _normalise_obligations(obligations)
    resources = planning.resolve_resources(payload.get("resources"))
    out_dir = _run_out_dir(runtime, payload, run_id=ctx.run_id)
    # Record the input graph next to the run artifacts so the read-only R4-1d
    # projections (mechanism/structures) have a projected source (see helper).
    _persist_run_graph(out_dir, graph)
    prior_dirs = _prior_dirs(runtime, payload)
    executor_kind = "qc" if ctx.execution_mode == "real" else "dry_run"
    executor = {"kind": executor_kind}
    planning_config: Mapping[str, Any] | None = None
    if executor_kind == "qc":
        from rph_core.utils.config_loader import load_config

        planning_config = load_config(None)
    _register_run(
        runtime,
        command=ctx.command,
        run_dir=out_dir,
        status="running",
        project_id=payload.get("project_id"),
        reaction_id=payload.get("reaction_id"),
    )
    ctx.emit_progress(
        stage="planned",
        total=len(obligation_list),
        profile=profile_id,
        out_dir=str(out_dir),
        executor=executor_kind,
        resume=bool(resume),
    )
    totals = {"done": 0, "failed": 0, "skipped": 0, "reused": 0, "executed": 0}
    completed = 0
    for obligation in obligation_list:
        ctx.check_runtime_budget()
        if ctx.cancel_requested():
            summary = {
                "counts": dict(totals),
                "executor": executor_kind,
                "profile": profile_id,
                "resume": bool(resume),
                "completed": completed,
                "total": len(obligation_list),
                "cancelled": True,
            }
            _finish_run(runtime, ctx.run_id, status="cancelled", summary=summary)
            ctx.emit_progress(
                stage="cancelled",
                completed=completed,
                total=len(obligation_list),
                counts=dict(totals),
            )
            raise cancelled(
                "the job was cancelled cooperatively; the obligation in flight was allowed to finish",
                run_id=ctx.run_id,
                completed=completed,
                total=len(obligation_list),
                counts=dict(totals),
            )
        batch_summary = planning.run_pending(
            [obligation],
            resources,
            out_dir=out_dir,
            graph=graph,
            executor=executor,
            resume=resume,
            config=planning_config,
            prior_dirs=tuple(prior_dirs),
        )
        counts = batch_summary.get("counts") if isinstance(batch_summary, Mapping) else {}
        if isinstance(counts, Mapping):
            for key in totals:
                totals[key] += int(counts.get(key) or 0)
        completed += 1
        ctx.emit_progress(
            stage="obligation_done",
            obligation_id=obligation.get("obligation_id"),
            job_type=obligation.get("job_type"),
            obligation_status=batch_summary.get("status") if isinstance(batch_summary, Mapping) else None,
            completed=completed,
            total=len(obligation_list),
            counts=dict(totals),
        )
    final_status = _run_status(totals)
    summary = {
        "counts": dict(totals),
        "executor": executor_kind,
        "profile": profile_id,
        "resume": bool(resume),
        "completed": completed,
        "total": len(obligation_list),
        "status": final_status,
    }
    _finish_run(runtime, ctx.run_id, status=final_status, summary=summary)
    ctx.emit_progress(
        stage="completed",
        status=final_status,
        completed=completed,
        total=len(obligation_list),
        counts=dict(totals),
    )
    return {
        "run_id": ctx.run_id,
        "out_dir": str(out_dir),
        "profile": profile_id,
        "executor": executor_kind,
        "counts": totals,
        "status": final_status,
        "completed": completed,
        "total": len(obligation_list),
        "resume": bool(resume),
    }


def _run_qc_run_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _run_qc_job(ctx, payload, resume=False)


def _run_qc_resume_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _run_qc_job(ctx, payload, resume=True)


def _run_qc_recheck_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    runtime = ctx.runtime
    run_dir = _resolve_under_root(runtime, _payload_str(payload, "run_dir"), kind="run_dir")
    graph_path = payload.get("graph_path")
    resolved_graph: Path | None = None
    if graph_path is not None:
        resolved_graph = _resolve_under_root(
            runtime, _payload_str(payload, "graph_path"), kind="graph_path"
        )
    ctx.emit_progress(stage="rechecking", run_dir=str(run_dir))
    from rph_core.v5.planning.recheck import recheck_run

    report = recheck_run(
        run_dir,
        obligation=_payload_optional_str(payload, "obligation_id"),
        apply=False,
        graph_path=resolved_graph,
    )
    status = report.get("status") if isinstance(report, Mapping) else None
    ctx.emit_progress(stage="completed", run_dir=str(run_dir), status=status)
    return {"run_dir": str(run_dir), "report": report}


# --------------------------------------------------------------------------
# qc.cancel (control lane: never queued behind the job it cancels)
# --------------------------------------------------------------------------


def _run_qc_cancel_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    runtime = ctx.runtime
    run_id = ctx.run_id
    targets: list[str] = []
    explicit = payload.get("command_ids")
    if explicit is not None:
        if not isinstance(explicit, (list, tuple)) or not all(
            isinstance(item, str) and item for item in explicit
        ):
            raise invalid_payload("payload.command_ids must be a list of non-empty strings")
        targets.extend(str(item) for item in explicit)
    placeholders = ", ".join("?" for _ in _CANCELLABLE_COMMAND_TYPES)
    rows = runtime.db.query_all(
        f"SELECT command_id, command_type, status FROM operations"
        f" WHERE aggregate_id = ? AND status IN ('accepted', 'running')"
        f" AND command_type IN ({placeholders})"
        f" ORDER BY created_at, command_id",
        (str(run_id), *_CANCELLABLE_COMMAND_TYPES),
    )
    for row in rows:
        command_id = str(row["command_id"])
        if command_id != ctx.job_id and command_id not in targets:
            targets.append(command_id)
    requested: list[str] = []
    for command_id in targets:
        runtime.jobs.request_cancel(command_id, persist=True)
        requested.append(command_id)
    ctx.emit_progress(
        stage="cancel_requested",
        run_id=run_id,
        cancelled_commands=requested,
        requested=bool(requested),
    )
    return {
        "run_id": run_id,
        "cancel_requested": bool(requested),
        "cancelled_commands": requested,
        "note": (
            "cancellation is cooperative: the running obligation is allowed to finish and no "
            "subsequent obligation is dispatched (the runner/lease owns the job; nothing is killed)"
        ),
    }


# --------------------------------------------------------------------------
# features / fields / ML asynchronous jobs
# --------------------------------------------------------------------------


def _run_features_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    runtime = ctx.runtime
    features = _features_api()
    graph = _load_graph(runtime, payload)
    asset_index = payload.get("asset_index")
    if asset_index is None:
        asset_index = {}
    specs = payload.get("feature_specs")
    if specs is not None and not isinstance(specs, Mapping):
        raise invalid_payload("payload.feature_specs must be an object when provided")
    work_dir: str | None = None
    if payload.get("work_dir") is not None:
        work_dir = str(
            _resolve_under_root(runtime, _payload_str(payload, "work_dir"), kind="work_dir")
        )
    ctx.emit_progress(stage="extracting", work_dir=work_dir)
    bundle = features.extract_features(graph, asset_index, specs, work_dir=work_dir)
    if not isinstance(bundle, Mapping):
        raise CommandError("internal_error", "extract_features returned a non-object bundle")
    ctx.emit_progress(stage="completed", artifact=work_dir)
    return {"bundle": dict(bundle)}


def _run_fields_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:  # noqa: ARG001
    """Field-asset generation -- deferred until the generation path is wired.

    The command surface is asynchronous (accepted immediately).  R3-5 landed the
    read-only ``field_asset_manifest.v1`` builder, but its *generation* path
    requires an active ``postprocess`` launch permit plus a generator that the
    service would have to provide (MultiwFN runner wiring); that is R4-3/R4-5
    work, so the job fails with ``disabled_feature`` instead of fabricating a
    manifest or minting a permit outside the launch guard.
    """

    ctx.emit_progress(stage="checking_capability")
    try:
        import rph_features.fields as _fields_module  # noqa: F401
    except ImportError:
        raise disabled_feature(
            "field assets (rph_features.fields, R3-5) are not available in this build; the command "
            "was accepted but no field manifest can be produced"
        ) from None
    raise disabled_feature(
        "rph_features.fields is present, but the service has no field-generation adapter yet: the "
        "generator needs an approved postprocess permit and MultiwFN wiring (R4-3/R4-5). Deferred "
        "in the R4-1b report instead of minting a permit or faking a manifest."
    )


def _ml_options(runtime: "ServiceRuntime", payload: Mapping[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for key in (
        "target",
        "models",
        "folds",
        "n_splits",
        "seed",
        "alpha",
        "bridge",
        "aliases",
        "min_trainable",
    ):
        if key not in payload:
            continue
        value = payload[key]
        if key in {"folds", "bridge"} and isinstance(value, str):
            value = str(_resolve_under_root(runtime, value, kind=key))
        options[key] = value
    return options


def _ml_out_dir(runtime: "ServiceRuntime", payload: Mapping[str, Any], *, command: "CommandRequest") -> Path:
    requested = payload.get("out_dir")
    if requested is not None:
        path = _resolve_under_root(runtime, _payload_str(payload, "out_dir"), kind="out_dir")
    else:
        path = runtime.config.data_root / "ml" / str(command.aggregate_id) / str(command.command_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _run_ml_job(ctx: "JobContext", payload: Mapping[str, Any], *, operation: str) -> dict[str, Any]:
    runtime = ctx.runtime
    ml = _ml_api()
    observations = _resolve_under_root(
        runtime, _payload_str(payload, "observations"), kind="observations"
    )
    features_value = payload.get("features")
    features: Any = None
    if features_value is not None:
        if isinstance(features_value, str):
            features = str(_resolve_under_root(runtime, features_value, kind="features"))
        elif isinstance(features_value, Mapping):
            features = dict(features_value)
        else:
            raise invalid_payload("payload.features must be a path under the data root or an object")
    out_dir = _ml_out_dir(runtime, payload, command=ctx.command)
    options = _ml_options(runtime, payload)
    ctx.emit_progress(stage="started", operation=operation, out_dir=str(out_dir))
    if operation == "fit":
        result = ml.fit_models(observations, features, out_dir, **options)
    elif operation == "evaluate":
        result = ml.evaluate(observations, features, out_dir, **options)
    else:  # pragma: no cover - registry invariant
        raise CommandError("internal_error", f"unknown ML operation {operation!r}")
    if not isinstance(result, Mapping):
        raise CommandError("internal_error", f"rph_ml.api.{operation} returned a non-object result")
    ctx.emit_progress(
        stage="completed",
        operation=operation,
        out_dir=str(out_dir),
        status=result.get("status"),
    )
    return {"operation": operation, "out_dir": str(out_dir), "result": dict(result)}


def _run_ml_fit_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _run_ml_job(ctx, payload, operation="fit")


def _run_ml_evaluate_job(ctx: "JobContext", payload: Mapping[str, Any]) -> dict[str, Any]:
    return _run_ml_job(ctx, payload, operation="evaluate")


# --------------------------------------------------------------------------
# synchronous pre-accept payload validation for asynchronous commands
# --------------------------------------------------------------------------


def _validate_qc_run_payload(runtime: "ServiceRuntime", request: "CommandRequest") -> None:
    payload = request.payload
    if payload.get("graph") is None:
        raise invalid_payload("payload.graph is required for a qc run")
    _load_graph(runtime, payload)
    _profile_id(payload)
    obligations = payload.get("obligations")
    if obligations is not None:
        _normalise_obligations(obligations)
    if payload.get("out_dir") is not None:
        _resolve_under_root(runtime, _payload_str(payload, "out_dir"), kind="out_dir")
    _prior_dirs(runtime, payload)


def _validate_qc_recheck_payload(runtime: "ServiceRuntime", request: "CommandRequest") -> None:
    payload = request.payload
    _resolve_under_root(runtime, _payload_str(payload, "run_dir"), kind="run_dir")
    if payload.get("graph_path") is not None:
        _resolve_under_root(runtime, _payload_str(payload, "graph_path"), kind="graph_path")


def _validate_features_payload(runtime: "ServiceRuntime", request: "CommandRequest") -> None:
    payload = request.payload
    if payload.get("graph") is None:
        raise invalid_payload("payload.graph is required for feature extraction")
    _load_graph(runtime, payload)
    if payload.get("work_dir") is not None:
        _resolve_under_root(runtime, _payload_str(payload, "work_dir"), kind="work_dir")
    specs = payload.get("feature_specs")
    if specs is not None and not isinstance(specs, Mapping):
        raise invalid_payload("payload.feature_specs must be an object when provided")


def _validate_fields_payload(runtime: "ServiceRuntime", request: "CommandRequest") -> None:  # noqa: ARG001
    payload = request.payload
    reaction_id = payload.get("reaction_id")
    if reaction_id is not None and str(reaction_id) != str(request.aggregate_id):
        raise invalid_payload("payload.reaction_id must equal the command aggregate_id")


def _validate_ml_payload(runtime: "ServiceRuntime", request: "CommandRequest") -> None:
    payload = request.payload
    observations = _resolve_under_root(
        runtime, _payload_str(payload, "observations"), kind="observations"
    )
    if not observations.exists():
        raise invalid_payload(f"payload.observations does not exist: {observations}")
    features = payload.get("features")
    if isinstance(features, str) and features:
        resolved = _resolve_under_root(runtime, features, kind="features")
        if not resolved.exists():
            raise invalid_payload(f"payload.features does not exist: {resolved}")
    if payload.get("out_dir") is not None:
        _resolve_under_root(runtime, _payload_str(payload, "out_dir"), kind="out_dir")
    for key in ("folds", "bridge"):
        if isinstance(payload.get(key), str) and payload.get(key):
            _resolve_under_root(runtime, payload[key], kind=key)


def _qc_requested_cores(payload: Mapping[str, Any]) -> int:
    """Requested QC cores of a run, from the same resource plan the runner uses."""

    try:
        plan = _planning_api().resolve_resources(payload.get("resources"))
    except Exception:  # noqa: BLE001 - admission falls back to a single core
        return 1
    workers = int(plan.get("effective_workers") or 1)
    per_worker = int(plan.get("cores_per_worker") or 1)
    return max(1, workers * per_worker)


# --------------------------------------------------------------------------
# registry
# --------------------------------------------------------------------------


def _spec(
    command_type: str,
    aggregate_type: str,
    *,
    kinds: frozenset[str] = HUMAN_AGENT,
    handler: Handler | None = None,
    revision_policy: str = "service",
    trusted_reviewer: bool = False,
    disabled_reason: str | None = None,
    description: str = "",
    async_mode: bool = False,
    lane: str = COMPUTE_LANE,
    job_runner: JobRunner | None = None,
    validate_payload: PayloadValidator | None = None,
    requested_cores: Callable[[Mapping[str, Any]], int] | None = None,
    registers_run: bool = False,
    serializes_aggregate: bool = False,
) -> CommandSpec:
    return CommandSpec(
        command_type=command_type,
        aggregate_type=aggregate_type,
        payload_schema=f"rph.command.{command_type}.v1",
        allowed_kinds=kinds,
        handler=handler,
        revision_policy=revision_policy,
        requires_trusted_reviewer=trusted_reviewer,
        disabled_reason=disabled_reason,
        description=description,
        async_mode=async_mode,
        lane=lane,
        job_runner=job_runner,
        validate_payload=validate_payload,
        requested_cores=requested_cores,
        registers_run=registers_run,
        serializes_aggregate=serializes_aggregate,
    )


COMMANDS: dict[str, CommandSpec] = {
    spec.command_type: spec
    for spec in (
        _spec(
            "project.create",
            "project",
            handler=handle_project_create,
            description="Create the workspace project (RPH-E ensure_project).",
        ),
        _spec(
            "project.configure",
            "project",
            kinds=HUMAN_ONLY,
            handler=handle_project_configure,
            description="Service-local project configuration, e.g. trusted reviewers.",
        ),
        _spec(
            "literature.patch",
            "paper",
            handler=_review_handler("patch"),
            revision_policy="passthrough",
            description="Draft edit/flag/undo; never a human decision (RPH-E apply_review_command).",
        ),
        _spec(
            "literature.verify",
            "paper",
            kinds=HUMAN_ONLY,
            handler=_review_handler("verify"),
            revision_policy="passthrough",
            trusted_reviewer=True,
            description="Human verification signature (trusted reviewers only).",
        ),
        _spec(
            "literature.reject",
            "paper",
            kinds=HUMAN_ONLY,
            handler=_review_handler("reject"),
            revision_policy="passthrough",
            trusted_reviewer=True,
            description="Human rejection signature (trusted reviewers only).",
        ),
        _spec(
            "literature.claim",
            "paper",
            handler=handle_literature_claim,
            revision_policy="service",
            description=(
                "Acquire/resume the RPH-E paper claim lease (section 10.3); the accept "
                "transaction records the operation + event, a foreign live claim is 423 claim_held."
            ),
        ),
        _spec(
            "ingest.prepare",
            "ingest",
            handler=handle_ingest_prepare,
            description=(
                "Ingest saga step 1: allocate the private staging directory and declare the "
                "part manifest (section 10.6)."
            ),
        ),
        _spec(
            "ingest.verify",
            "ingest",
            handler=handle_ingest_verify,
            description=(
                "Ingest saga step 2: assemble + hash the staged parts once; a mismatch "
                "compensates the upload and publishes nothing (negative case I-3)."
            ),
        ),
        _spec(
            "ingest.publish",
            "ingest",
            handler=handle_ingest_publish,
            description=(
                "Ingest saga step 3: write the verified bytes to their content-addressed "
                "destination and register the publication in one transaction."
            ),
        ),
        _spec(
            "preparation.compile",
            PREPARATION_AGGREGATE,
            handler=handle_preparation_compile,
            serializes_aggregate=True,
            description="Compile a verified RPH-E reaction and publish a Preparation graph.",
        ),
        _spec(
            "preparation.expand",
            PREPARATION_AGGREGATE,
            handler=handle_preparation_expand,
            serializes_aggregate=True,
            description="Validate a proposal against the current Preparation graph and publish its revision.",
        ),
        _spec(
            "preparation.batch",
            PREPARATION_BATCH_AGGREGATE,
            handler=handle_preparation_batch,
            serializes_aggregate=True,
            description="Compile a batch of verified reactions through preparation.compile.",
        ),
        _spec(
            "preparation.import",
            PREPARATION_AGGREGATE,
            handler=handle_preparation_import,
            serializes_aggregate=True,
            description="Validate and publish a Preparation manifest and graph from the existing artifact ingest.",
        ),
        _spec(
            "literature.import",
            "paper",
            disabled_reason=(
                "superseded by the ingest saga (section 10.6): submit ingest.prepare, PUT the "
                "part bytes, then ingest.verify and ingest.publish"
            ),
            description="Native V2 ingest; the byte path now uses the ingest saga commands.",
        ),
        _spec(
            "batch.import",
            "project",
            disabled_reason="workbook import runs as an asynchronous job in R4-1b",
            description="Workbook -> observations import, deferred.",
        ),
        _spec(
            "mechanism.enumerate",
            "project",
            disabled_reason="the RPH-P bridge needs the R3-2 PredictInput projection",
            description="Enumerate/compile the reaction graph, deferred.",
        ),
        _spec(
            "mechanism.regenerate",
            "reaction",
            disabled_reason="graph regeneration needs the R3-2 PredictInput projection",
        ),
        _spec(
            "mechanism.edit",
            "reaction",
            disabled_reason="graph editing needs the R3-2 PredictInput projection",
        ),
        _spec(
            "mechanism.approve",
            "reaction",
            kinds=HUMAN_ONLY,
            trusted_reviewer=True,
            disabled_reason="mechanism review status (decision D-013) has no approve command yet",
            description="Human mechanism approval (future D-013 command).",
        ),
        _spec(
            "mechanism.reject",
            "reaction",
            kinds=HUMAN_ONLY,
            trusted_reviewer=True,
            disabled_reason="mechanism review status (decision D-013) has no reject command yet",
        ),
        _spec(
            "qc.plan",
            "run",
            handler=handle_qc_plan,
            description="Deterministic obligation planning (no compute).",
        ),
        _spec(
            "qc.run",
            "run",
            async_mode=True,
            job_runner=_run_qc_run_job,
            validate_payload=_validate_qc_run_payload,
            requested_cores=_qc_requested_cores,
            registers_run=True,
            description=(
                "Asynchronous obligation execution: deterministic dry-run, or real dispatch "
                "through the A4-gated RealExecutor when compute_enabled=true."
            ),
        ),
        _spec(
            "qc.resume",
            "run",
            async_mode=True,
            job_runner=_run_qc_resume_job,
            validate_payload=_validate_qc_run_payload,
            requested_cores=_qc_requested_cores,
            registers_run=True,
            description="Asynchronous resume of a QC run (done obligations are reused).",
        ),
        _spec(
            "qc.recheck",
            "run",
            async_mode=True,
            job_runner=_run_qc_recheck_job,
            validate_payload=_validate_qc_recheck_payload,
            description="Read-only asset recheck (rph_core.v5.planning.recheck), asynchronous.",
        ),
        _spec(
            "qc.cancel",
            "run",
            async_mode=True,
            lane=CONTROL_LANE,
            handler=None,
            job_runner=_run_qc_cancel_job,
            description=(
                "Write cooperative cancellation requests for the running job(s) of a run "
                "(never kills a process; the runner/lease semantics own the job)."
            ),
        ),
        _spec(
            "features.extract",
            "run",
            async_mode=True,
            job_runner=_run_features_job,
            validate_payload=_validate_features_payload,
            description="Asynchronous intrinsic feature extraction (rph_features.api).",
        ),
        _spec(
            "fields.request",
            "reaction",
            async_mode=True,
            job_runner=_run_fields_job,
            validate_payload=_validate_fields_payload,
            description=(
                "Asynchronous field-asset request; the R3-5 field generator interface is not "
                "frozen for service use yet (the command fails with disabled_feature)."
            ),
        ),
        _spec(
            "ml.fit",
            "project",
            async_mode=True,
            job_runner=_run_ml_fit_job,
            validate_payload=_validate_ml_payload,
            description="Asynchronous fold-aware ML fit (rph_ml.api.fit_models).",
        ),
        _spec(
            "ml.evaluate",
            "project",
            async_mode=True,
            job_runner=_run_ml_evaluate_job,
            validate_payload=_validate_ml_payload,
            description="Asynchronous ML evaluation (rph_ml.api.evaluate).",
        ),
        _spec(
            "ml.coverage",
            "project",
            disabled_reason=(
                "ml.coverage is not part of R4-1b (only ml.fit/ml.evaluate are wired "
                "asynchronous jobs); it stays disabled rather than faking a run"
            ),
        ),
    )
}


def get_spec(command_type: str) -> CommandSpec | None:
    return COMMANDS.get(command_type)


def command_types() -> list[str]:
    return sorted(COMMANDS)
