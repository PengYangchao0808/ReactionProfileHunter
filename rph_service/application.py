"""``execute_command`` -- the single write entry for RPH research data.

Rule C1: ACP, CLI, DSH, MCP and future ``rph-flow`` call
:func:`execute_command`; nothing else in the service writes research state.
Rule C2: each command is accepted in one short SQLite transaction that

1. checks ``command_id`` immutability,
2. checks the unique ``idempotency_key`` and binds it to the payload digest,
3. applies the ``expected_revision`` compare-and-set on the aggregate,
4. inserts the operation log row and the ``command.accepted`` event.

Only **after** that commit does the handler run (no transaction is open while a
long computation runs -- negative case C-4).  The result is published in a second
short transaction (``command.succeeded`` / ``command.failed`` + status update).

The actor is a **required keyword argument**: rule C3 / decision D-010 make the
authenticated credential the only source of the subject, and the request body has
no actor field.  ``rph_service.api`` resolves it from the session cookie or the
agent bearer token before calling this function; the CLI/DSH integrations must do
the same.  This is the one intentionally narrowed signature versus the design's
single line (``expected_revision``/``actor`` must come from somewhere), and it is
recorded in the R4-1a report.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Mapping

from rph_service import events as events_module
from rph_service import jobs as jobs_module
from rph_service.commands import COMMANDS, CommandContext, CommandSpec
from rph_service.config import InstanceLock, ServiceConfig, load_config, validate_data_root_side
from rph_service.errors import (
    CommandError,
    disabled_feature,
    forbidden_actor,
    invalid_payload,
    unauthenticated,
)
from rph_service.events import EventBus
from rph_service.identity import Actor, IdentityService
from rph_service.store import ServiceDB, query_one
from rph_service.util import payload_digest

__all__ = [
    "CommandRequest",
    "CommandResult",
    "EXECUTION_MODES",
    "ServiceRuntime",
    "execute_command",
    "map_handler_error",
    "payload_digest",
    "publish_failure",
    "publish_success",
]

logger = logging.getLogger(__name__)

EXECUTION_MODES = ("dry_run", "real", "skeleton")
_COMMAND_STATUSES = ("accepted", "running", "succeeded", "failed")

#: Fields that may never change for a given ``command_id`` (negative case C-2 /
#: ``immutable_field``).
_IMMUTABLE_FIELDS = (
    "command_type",
    "aggregate_type",
    "aggregate_id",
    "expected_revision",
    "idempotency_key",
    "payload_schema",
    "payload_digest",
    "execution_mode",
)

_KNOWN_REQUEST_FIELDS = frozenset(
    {
        "command_id",
        "command_type",
        "aggregate_type",
        "aggregate_id",
        "expected_revision",
        "idempotency_key",
        "execution_mode",
        "payload",
        "payload_schema",
        "payload_digest",
        # Rule C3: a body `actor` is ignored, never trusted.  Accepting the key
        # makes the ignoring explicit and testable instead of a 422 surprise.
        "actor",
    }
)


# --------------------------------------------------------------------------
# request / result documents (section 10.2)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandRequest:
    """One command request; the body never carries the actor (rule C3)."""

    command_id: str
    command_type: str
    aggregate_type: str
    aggregate_id: str
    expected_revision: int
    idempotency_key: str
    execution_mode: str
    payload: dict[str, Any]
    payload_schema: str
    payload_digest: str

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "CommandRequest":
        """Validate a wire command and canonicalise its payload digest.

        ``payload_digest`` may be omitted; when supplied it must match the
        canonical sha256 of ``payload`` (a mismatch is ``invalid_payload``).
        Any body ``actor`` is dropped (rule C3).
        """

        if not isinstance(data, Mapping):
            raise invalid_payload("CommandRequest must be a JSON object")
        unknown = set(data) - _KNOWN_REQUEST_FIELDS
        if unknown:
            raise invalid_payload(f"unknown CommandRequest fields: {sorted(unknown)}")
        body = dict(data)
        body.pop("actor", None)  # ignored by design, never read

        command_id = _require_text(body, "command_id")
        command_type = _require_text(body, "command_type")
        aggregate_type = _require_text(body, "aggregate_type")
        aggregate_id = _require_text(body, "aggregate_id")
        idempotency_key = _require_text(body, "idempotency_key")
        expected_revision = body.get("expected_revision")
        if (
            not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or expected_revision < 0
        ):
            raise invalid_payload("expected_revision must be an integer >= 0")
        execution_mode = body.get("execution_mode", "dry_run")
        if execution_mode not in EXECUTION_MODES:
            raise invalid_payload(f"execution_mode must be one of {list(EXECUTION_MODES)}")
        payload = body.get("payload", {})
        if payload is None:
            payload = {}
        if not isinstance(payload, Mapping):
            raise invalid_payload("payload must be a JSON object")
        payload_dict = dict(payload)
        if isinstance(payload_dict.get("actor"), (dict, str)):
            # A payload-level actor is inert data; it is never promoted to the
            # authenticated subject.  The credential remains the only identity.
            pass
        payload_schema = body.get("payload_schema") or f"rph.command.{command_type}.v1"
        if not isinstance(payload_schema, str) or not payload_schema:
            raise invalid_payload("payload_schema must be a non-empty string")
        computed_digest = payload_digest(payload_dict)
        provided_digest = body.get("payload_digest")
        if provided_digest is not None:
            if not isinstance(provided_digest, str) or not provided_digest:
                raise invalid_payload("payload_digest must be a non-empty string when provided")
            if provided_digest.strip().lower() != computed_digest:
                raise invalid_payload(
                    "payload_digest does not match the canonical digest of payload",
                    expected=computed_digest,
                )
        return cls(
            command_id=command_id,
            command_type=command_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            expected_revision=expected_revision,
            idempotency_key=idempotency_key,
            execution_mode=execution_mode,
            payload=payload_dict,
            payload_schema=payload_schema,
            payload_digest=computed_digest,
        )

    @property
    def content_signature(self) -> tuple[Any, ...]:
        """The immutable content bound to one ``command_id`` / idempotency key."""

        return tuple(getattr(self, name) for name in _IMMUTABLE_FIELDS)

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "command_type": self.command_type,
            "aggregate_type": self.aggregate_type,
            "aggregate_id": self.aggregate_id,
            "expected_revision": self.expected_revision,
            "idempotency_key": self.idempotency_key,
            "execution_mode": self.execution_mode,
            "payload": self.payload,
            "payload_schema": self.payload_schema,
            "payload_digest": self.payload_digest,
        }


@dataclass(frozen=True)
class CommandResult:
    """The accepted/succeeded command outcome returned to the caller."""

    command_id: str
    command_type: str
    status: str
    aggregate_type: str
    aggregate_id: str
    revision: int
    result: dict[str, Any] = field(default_factory=dict)
    event_seq: int | None = None
    replayed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "command_type": self.command_type,
            "status": self.status,
            "aggregate_type": self.aggregate_type,
            "aggregate_id": self.aggregate_id,
            "revision": self.revision,
            "result": self.result,
            "event_seq": self.event_seq,
            "replayed": self.replayed,
        }


def _require_text(body: Mapping[str, Any], key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise invalid_payload(f"{key} must be a non-empty string")
    return value


@dataclass(frozen=True)
class _Accepted:
    revision_after: int
    event_seq: int


# --------------------------------------------------------------------------
# runtime composition root
# --------------------------------------------------------------------------


class ServiceRuntime:
    """Composition root: config + database + identity + workspace + events + jobs.

    ``rph_service.api.create_app`` and ``rph_service.cli`` construct one runtime
    per process.  RPH-E (workspace, review claims) is imported lazily so this
    module stays importable while the E migration is in flight.

    Opening a runtime that owns the data-root instance lock also runs the
    rule-C-5 restart recovery (:func:`rph_service.jobs.recover`): commands that a
    previous process left ``accepted``/``running`` are recorded ``failed`` with
    the ``interrupted`` code and are never re-executed.  The same startup hook
    then resumes the ingest saga (:func:`rph_service.ingest.recover`): rows left
    ``publishing`` are completed idempotently and expired ``prepared`` staging is
    removed (section 10.6).
    """

    def __init__(
        self,
        config: ServiceConfig,
        db: ServiceDB,
        identity: IdentityService,
        bus: EventBus,
        lock: InstanceLock | None,
        jobs: jobs_module.JobManager | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.identity = identity
        self.bus = bus
        self._lock = lock
        self.jobs = jobs if jobs is not None else jobs_module.JobManager(self)
        self.recovery: dict[str, Any] | None = None
        self._workspace: Any = None
        self._claims: Any = None

    # -- lifecycle ---------------------------------------------------------
    @classmethod
    def open(
        cls,
        config: ServiceConfig | None = None,
        *,
        acquire_lock: bool = True,
        config_path: Any = None,
        recover: bool = True,
    ) -> "ServiceRuntime":
        """Open the service state for a data root.

        ``acquire_lock`` is ``False`` only for short administrative CLI commands
        (credential/link creation) that never execute a command; ``rph-serve``
        and the API always hold the exclusive instance lock (rule C1).  Only the
        lock-owning process performs restart recovery -- an administrative CLI
        must never mark the live service's running jobs as interrupted.
        """

        resolved = config if config is not None else load_config(config_path=config_path)
        validate_data_root_side(resolved.data_root)
        resolved.ensure_directories()
        lock = InstanceLock(resolved.lock_path).acquire() if acquire_lock else None
        try:
            db = ServiceDB.open(resolved.db_path)
        except BaseException:
            if lock is not None:
                lock.release()
            raise
        runtime = cls(resolved, db, IdentityService(db, resolved), EventBus(), lock)
        if acquire_lock and recover:
            try:
                runtime.recovery = jobs_module.recover(runtime)
                # Section 10.6: after the rule-C-5 operation recovery, resume the
                # ingest saga (finish ``publishing`` rows, expire stale ``prepared``
                # staging).  Idempotent by content addressing, so it never creates a
                # second object (negative case I-2).
                from rph_service import ingest as ingest_module

                runtime.recovery["ingest"] = ingest_module.recover(runtime)
            except BaseException:
                runtime.close()
                raise
        return runtime

    def close(self) -> None:
        self.jobs.close()
        self.bus.close()
        self.db.close()
        if self._lock is not None:
            self._lock.release()

    def __enter__(self) -> "ServiceRuntime":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- lazy collaborators ------------------------------------------------
    @property
    def workspace(self) -> Any:
        if self._workspace is None:
            from rph_e.workspace import open_workspace

            self._workspace = open_workspace(self.config.workspace_root)
        return self._workspace

    @property
    def claims(self) -> Any:
        if self._claims is None:
            from rph_e.review.claims import ClaimStore

            self._claims = ClaimStore()
        return self._claims

    def project_config(self, project_id: str) -> dict[str, Any]:
        return self.db.get_project_config(project_id)

    # -- the one write entrance -------------------------------------------
    def execute_command(
        self,
        command: CommandRequest | Mapping[str, Any],
        *,
        actor: Actor,
    ) -> CommandResult:
        return execute_command(command, runtime=self, actor=actor)


# --------------------------------------------------------------------------
# the single write entry (rule C1)
# --------------------------------------------------------------------------


def execute_command(
    command: CommandRequest | Mapping[str, Any],
    *,
    runtime: ServiceRuntime,
    actor: Actor,
) -> CommandResult:
    """Validate, authorise, CAS/idempotency-check, dispatch and record one command."""

    request = command if isinstance(command, CommandRequest) else CommandRequest.from_mapping(command)
    spec = COMMANDS.get(request.command_type)
    if spec is None:
        raise disabled_feature(
            f"unknown command type {request.command_type!r}; see GET /api/rph/v1/commands",
            command_type=request.command_type,
        )
    if spec.aggregate_type != request.aggregate_type:
        raise invalid_payload(
            f"command '{request.command_type}' operates on aggregate_type "
            f"{spec.aggregate_type!r} (got {request.aggregate_type!r})"
        )
    _authorize(runtime, request, spec, actor)
    if spec.handler is None and not spec.async_mode:
        raise disabled_feature(
            spec.disabled_reason or f"command '{request.command_type}' is not implemented yet",
            command_type=request.command_type,
        )
    if spec.async_mode:
        if spec.job_runner is None:  # pragma: no cover - registry invariant
            raise disabled_feature(
                f"command '{request.command_type}' declares asynchronous execution but has no job runner",
                command_type=request.command_type,
            )
        if spec.validate_payload is not None:
            # Fail fast *before* the accept transaction: a malformed payload is a
            # 400 for the caller, not an accepted-then-failed job (section 10.5).
            spec.validate_payload(runtime, request)
    if spec.revision_policy == "passthrough":
        if request.payload.get("expected_version") != request.expected_revision:
            raise invalid_payload(
                "expected_revision must equal payload.expected_version for a pass-through command"
            )
    accepted = _accept(runtime, request, spec, actor)
    if isinstance(accepted, CommandResult):
        return accepted
    runtime.bus.publish(accepted.event_seq)
    if spec.async_mode:
        return _submit_async(runtime, request, spec, actor, accepted)
    return _dispatch_and_publish(runtime, request, spec, actor, accepted)


def _authorize(
    runtime: ServiceRuntime,
    request: CommandRequest,
    spec: CommandSpec,
    actor: Actor,
) -> None:
    if not isinstance(actor, Actor) or not actor.actor_id:
        raise unauthenticated("an explicit authenticated actor is required at the command boundary")
    if actor.kind not in spec.allowed_kinds:
        raise forbidden_actor(
            f"credential kind '{actor.kind}' may not run '{request.command_type}'",
            command_type=request.command_type,
            actor_id=actor.actor_id,
        )
    if spec.requires_trusted_reviewer:
        project_id = request.payload.get("project_id")
        if not isinstance(project_id, str) or not project_id:
            raise invalid_payload(
                f"'{request.command_type}' needs payload.project_id for the trusted-reviewer check"
            )
        trusted = runtime.project_config(project_id).get("trusted_reviewers") or []
        if actor.actor_id not in trusted:
            raise forbidden_actor(
                f"actor '{actor.actor_id}' is not a trusted reviewer for project '{project_id}'",
                command_type=request.command_type,
                actor_id=actor.actor_id,
                project_id=project_id,
            )
    if request.execution_mode == "real" and not runtime.config.compute_enabled:
        # Rule C5 / negative case C-8: the switch is the repository config file,
        # never an environment variable.
        raise disabled_feature(
            "real execution is disabled: compute_enabled=false in the service configuration "
            "(rule C5 / C-8)",
            command_type=request.command_type,
        )


def _stream_for(request: CommandRequest) -> str:
    return f"{request.aggregate_type}:{request.aggregate_id}"


def _accept(
    runtime: ServiceRuntime,
    request: CommandRequest,
    spec: CommandSpec,
    actor: Actor,
) -> CommandResult | _Accepted:
    """The accept transaction: immutability, idempotency, revision CAS, log + event."""

    db = runtime.db
    with db.transaction() as conn:
        existing = query_one(conn, "SELECT * FROM operations WHERE command_id = ?", (request.command_id,))
        if existing is not None:
            return _replay_command_id(existing, request)
        existing_key = query_one(
            conn,
            "SELECT * FROM operations WHERE idempotency_key = ?",
            (request.idempotency_key,),
        )
        if existing_key is not None:
            if not _same_content(existing_key, request):
                raise CommandError(
                    "idempotency_conflict",
                    "idempotency_key was already used with different command content",
                    details={
                        "idempotency_key": request.idempotency_key,
                        "command_id": existing_key["command_id"],
                    },
                )
            return _replay_operation(existing_key)
        current_revision = db.get_revision(conn, request.aggregate_type, request.aggregate_id)
        if spec.serializes_aggregate:
            pending = query_one(
                conn,
                """SELECT command_id FROM operations
                   WHERE aggregate_type = ? AND aggregate_id = ? AND status IN ('accepted', 'running')
                   LIMIT 1""",
                (request.aggregate_type, request.aggregate_id),
            )
            if pending is not None:
                raise CommandError(
                    "revision_conflict", "a previous command is still publishing this aggregate",
                    details={"command_id": pending["command_id"], "current_revision": current_revision},
                )
        if spec.revision_policy == "service":
            if request.expected_revision != current_revision:
                raise CommandError(
                    "revision_conflict",
                    f"expected revision {request.expected_revision} but the aggregate is at "
                    f"{current_revision}",
                    details={
                        "current_revision": current_revision,
                        "expected_revision": request.expected_revision,
                        "aggregate_type": request.aggregate_type,
                        "aggregate_id": request.aggregate_id,
                    },
                )
            revision_after = current_revision + 1
            db.set_revision(
                conn, request.aggregate_type, request.aggregate_id, revision_after, request.command_id
            )
        else:
            revision_after = current_revision
        db.insert_operation(
            conn,
            command=request,
            actor=actor,
            status="accepted",
            revision_after=revision_after,
        )
        event = events_module.append_event(
            conn,
            stream=_stream_for(request),
            aggregate_type=request.aggregate_type,
            aggregate_id=request.aggregate_id,
            event_type="command.accepted",
            command_id=request.command_id,
            actor_id=actor.actor_id,
            actor_kind=actor.kind,
            payload={
                "command_type": request.command_type,
                "execution_mode": request.execution_mode,
                "payload_schema": request.payload_schema,
                "payload_digest": request.payload_digest,
                "expected_revision": request.expected_revision,
            },
        )
        db.set_operation_event_seq(conn, request.command_id, event.seq)
    return _Accepted(revision_after=revision_after, event_seq=event.seq)


def _same_content(row: Mapping[str, Any], request: CommandRequest) -> bool:
    for name in _IMMUTABLE_FIELDS:
        stored = row[name]
        incoming = getattr(request, name)
        if stored != incoming:
            return False
    return True


def _replay_command_id(row: Mapping[str, Any], request: CommandRequest) -> CommandResult:
    if not _same_content(row, request):
        changed = [name for name in _IMMUTABLE_FIELDS if row[name] != getattr(request, name)]
        raise CommandError(
            "immutable_field",
            "command_id was already used with different immutable content",
            details={"command_id": request.command_id, "immutable_fields": changed},
        )
    return _replay_operation(row)


def _replay_operation(row: Mapping[str, Any]) -> CommandResult:
    status = row["status"]
    result: dict[str, Any] = {}
    if status == "succeeded":
        try:
            raw = json.loads(row["result_json"] or "{}")
        except json.JSONDecodeError:  # pragma: no cover - defensive
            raw = {}
        if isinstance(raw, dict):
            result = raw
    elif status in ("accepted", "running"):
        result = {}
    else:  # failed: a retry with the same key observes the same failure
        try:
            error = json.loads(row["error_json"] or "{}")
        except json.JSONDecodeError:  # pragma: no cover - defensive
            error = {}
        code = error.get("code") or "internal_error"
        message = error.get("message") or "the original command failed"
        details = {key: value for key, value in error.items() if key not in ("code", "message")}
        raise CommandError(code, message, details=details)
    return CommandResult(
        command_id=row["command_id"],
        command_type=row["command_type"],
        status=status,
        aggregate_type=row["aggregate_type"],
        aggregate_id=row["aggregate_id"],
        revision=int(row["revision_after"]),
        result=result,
        event_seq=int(row["event_seq"]) if row["event_seq"] is not None else None,
        replayed=True,
    )


def map_handler_error(error: Exception) -> CommandError:
    """Map any handler/job exception to a stable ``CommandError`` code."""

    if isinstance(error, CommandError):
        return error
    try:  # RPH-E errors keep their stable code/status on the service boundary
        from rph_e.review.errors import ReviewError

        is_review_error = isinstance(error, ReviewError)
    except Exception:  # pragma: no cover - only if the E package is unavailable
        is_review_error = False
    if is_review_error:
        body = error.to_body()  # type: ignore[attr-defined]
        code = str(body.pop("code", "unsupported"))
        message = str(body.pop("message", "review command failed"))
        return CommandError(code, message, status=getattr(error, "status", None), details=body)
    logger.exception("command handler raised an unexpected error")
    return CommandError(
        "internal_error",
        f"command handler failed: {type(error).__name__}: {error}",
    )


def _json_default(value: Any) -> Any:
    """Best-effort result serialisation (numpy/pandas scalars become strings)."""

    try:
        return value.item()  # numpy scalar
    except Exception:  # noqa: BLE001 - fall through to str
        return str(value)


def publish_failure(
    runtime: ServiceRuntime,
    request: CommandRequest,
    error: CommandError,
    actor: Actor,
) -> None:
    """Commit the ``command.failed`` event + operation status (short transaction)."""

    try:
        with runtime.db.transaction() as conn:
            event = events_module.append_event(
                conn,
                stream=_stream_for(request),
                aggregate_type=request.aggregate_type,
                aggregate_id=request.aggregate_id,
                event_type="command.failed",
                command_id=request.command_id,
                actor_id=actor.actor_id,
                actor_kind=actor.kind,
                payload={
                    "command_type": request.command_type,
                    "error": {"code": error.code, "message": error.message},
                },
            )
            runtime.db.finish_operation(
                conn,
                request.command_id,
                status="failed",
                error_json=json.dumps(error.to_body(), ensure_ascii=False, sort_keys=True),
                event_seq=event.seq,
            )
        runtime.bus.publish(event.seq)
    except Exception:  # pragma: no cover - never mask the handler failure
        logger.exception("failed to record a command failure for %s", request.command_id)


def publish_success(
    runtime: ServiceRuntime,
    *,
    request: CommandRequest,
    actor: Actor,
    revision_after: int,
    result: Mapping[str, Any],
) -> CommandResult:
    """Commit the ``command.succeeded`` event + result (short transaction)."""

    payload = dict(result)
    result_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=_json_default)
    with runtime.db.transaction() as conn:
        event = events_module.append_event(
            conn,
            stream=_stream_for(request),
            aggregate_type=request.aggregate_type,
            aggregate_id=request.aggregate_id,
            event_type="command.succeeded",
            command_id=request.command_id,
            actor_id=actor.actor_id,
            actor_kind=actor.kind,
            payload={
                "command_type": request.command_type,
                "status": "succeeded",
                "revision": revision_after,
            },
        )
        runtime.db.finish_operation(
            conn,
            request.command_id,
            status="succeeded",
            result_json=result_json,
            event_seq=event.seq,
        )
    runtime.bus.publish(event.seq)
    return CommandResult(
        command_id=request.command_id,
        command_type=request.command_type,
        status="succeeded",
        aggregate_type=request.aggregate_type,
        aggregate_id=request.aggregate_id,
        revision=revision_after,
        result=payload,
        event_seq=event.seq,
    )


# --------------------------------------------------------------------------
# asynchronous dispatch (section 10.5; rule C2/C4/C5)
# --------------------------------------------------------------------------


def _accepted_result(request: CommandRequest, accepted: _Accepted) -> CommandResult:
    """The immediate ``accepted`` answer of an asynchronous command."""

    return CommandResult(
        command_id=request.command_id,
        command_type=request.command_type,
        status="accepted",
        aggregate_type=request.aggregate_type,
        aggregate_id=request.aggregate_id,
        revision=accepted.revision_after,
        result={
            "job_id": request.command_id,
            "status": "accepted",
            "accepted_event_seq": accepted.event_seq,
            "poll": f"/api/rph/v1/commands/{request.command_id}",
            "events": f"/api/rph/v1/events?stream=job:{request.aggregate_id}",
            "note": (
                "the command was accepted; progress is published as job.progress events and the "
                "outcome as command.succeeded / command.failed (section 10.5)"
            ),
        },
        event_seq=accepted.event_seq,
    )


def _mark_run_failed(runtime: ServiceRuntime, request: CommandRequest, spec: CommandSpec) -> None:
    """Mark the run registry row ``failed`` when a QC job dies unexpectedly.

    A runner that already recorded a terminal outcome (``cancelled``) keeps it:
    the registry status is only advanced from ``running`` to ``failed``.
    """

    if not spec.registers_run or str(request.aggregate_type) != "run":
        return
    try:
        with runtime.db.transaction() as conn:
            row = runtime.db.get_run(str(request.aggregate_id))
            if row is not None and str(row["status"]) == "running":
                runtime.db.update_run(conn, str(request.aggregate_id), status="failed")
    except Exception:  # pragma: no cover - registry is read-model only
        logger.warning("could not mark run %s failed", request.aggregate_id, exc_info=True)


def _submit_async(
    runtime: ServiceRuntime,
    request: CommandRequest,
    spec: CommandSpec,
    actor: Actor,
    accepted: _Accepted,
) -> CommandResult:
    """Hand an accepted command to the worker layer and return ``accepted``."""

    def on_success(job: Any, result: dict[str, Any]) -> None:
        publish_success(
            runtime,
            request=request,
            actor=actor,
            revision_after=accepted.revision_after,
            result=result,
        )

    def on_failure(job: Any, error: CommandError) -> None:
        publish_failure(runtime, request, error, actor)
        _mark_run_failed(runtime, request, spec)

    cores = 1
    if spec.requested_cores is not None:
        try:
            cores = max(1, int(spec.requested_cores(dict(request.payload))))
        except Exception:  # noqa: BLE001 - admission falls back to one core
            cores = 1
    try:
        runtime.jobs.submit(
            request,
            spec,
            actor,
            revision_after=accepted.revision_after,
            on_success=on_success,
            on_failure=on_failure,
            cores=cores,
        )
    except CommandError as error:
        # Admission refusal (resource_limit): the operation is recorded failed and
        # the caller sees the error instead of an accepted job that never runs.
        publish_failure(runtime, request, error, actor)
        raise
    except Exception as error:  # pragma: no cover - thread creation failure etc.
        mapped = map_handler_error(error)
        publish_failure(runtime, request, mapped, actor)
        raise mapped from None
    return _accepted_result(request, accepted)


def _dispatch_and_publish(
    runtime: ServiceRuntime,
    request: CommandRequest,
    spec: CommandSpec,
    actor: Actor,
    accepted: _Accepted,
) -> CommandResult:
    """Run a synchronous handler **outside any transaction** (C-4), then publish."""

    context = CommandContext(runtime=runtime, command=request, actor=actor)
    try:
        assert spec.handler is not None
        raw_result = spec.handler(context, dict(request.payload))
        if raw_result is None:
            raw_result = {}
        if not isinstance(raw_result, Mapping):
            raise CommandError("internal_error", "command handler returned a non-object result")
        result = dict(raw_result)
    except Exception as error:
        mapped = map_handler_error(error)
        publish_failure(runtime, request, mapped, actor)
        raise mapped from None
    return publish_success(
        runtime,
        request=request,
        actor=actor,
        revision_after=accepted.revision_after,
        result=result,
    )
