"""ComputePort v1 -- the six compute commands of the Service control plane (T06).

ComputePort is a **protocol inside the Service control plane**, not a wrapper
around the four existing compute entries (``rph-c run``, the retired ``acp
run``, PES2TS, CCCP).  It never dispatches QC itself, never wraps one entry
around another and has no fallback of any kind: a capability is served by
exactly one provider, looked up in a static table.

What is wired in this first version
-----------------------------------
* ``capabilities`` -- a read-only registry derived from
  :mod:`rph_core.v5.planning.profiles` (levels x job types).  It needs no data
  root and has no side effects.
* ``status`` / ``collect`` -- read-only projections over the service run
  registry, the operation log and the run directory.  ``collect`` returns
  ``relative_path + artifact_id + sha256`` for every artifact and never copies
  file content into the envelope.
* ``submit`` / ``resume`` / ``cancel`` -- go through
  :func:`rph_service.application.execute_command` (the single write entry, rule
  C1) and reuse the existing ``qc.run`` / ``qc.resume`` / ``qc.cancel``
  machinery.  ``submit`` accepts only ``offline-replay`` (a replay of an
  existing run directory) or ``dry_run`` (RPH-C's deterministic dry run).  Both
  run on RPH-C's dry-run executor: no QC process, no launch permit, no
  ``rph-c`` subprocess.  ``real`` is listed in the registry but refused: this
  version has no permit path for it.  A capability names one job type at one
  level; the submitted batch is the *dependency closure* of those jobs (the
  planner's topological order), because the RPH-C runner dispatches a job only
  when its seeds are done in the run directory or present in the same batch.
  ``payload.obligations`` is a caller's literal list and is never expanded.

What is NOT wired
-----------------
* real execution of any kind (``execution_mode: real`` answers exit class 2);
* a second provider (CCCP / PES2TS / legacy ACP) -- the static table has one
  entry and the port never switches;
* cancellation of anything but this process's cooperative jobs (nothing is ever
  killed; ``cancel_requested`` is not ``cancelled``).

Request identity and idempotency
--------------------------------
A request is identified by ``request_id`` plus the canonical SHA-256 digest of
its payload (:data:`DIGEST_ALGORITHM`; sorted keys, compact separators, UTF-8).
The identity lives **on top of the existing operation log** -- there is no
request store:

* ``idempotency_key = compute:<request_id>:<command>:<attempt>`` and the
  ``command_id`` is derived from it, so the service's own accept transaction
  performs the replay / conflict check;
* same request + same payload -> the recorded outcome is returned with
  ``replayed: true``;
* same request + different payload -> ``request_conflict`` (exit class 2);
* a recorded *transient* failure (exit class 4) is the one outcome that is not
  replayed: because nothing was computed, the same request_id re-attempts under
  ``attempt + 1``.

Exit codes (frozen; ``0`` never means the computation or the science passed)
----------------------------------------------------------------------------
===  =======================================================================
0    the command was handled; the computation / science outcome is in ``data``
1    program error (unexpected exception; an ``error_id`` is on stdout, the
     traceback only on stderr)
2    contract / parameter error (bad JSON, unknown command or capability, schema
     violation, request conflict, refused execution mode, unknown run)
3    science validation failed and an automatic retry is forbidden (the
     RPH-C evidence / integrity / recheck verdict)
4    transient external failure: a retry with the same ``request_id`` may
     succeed (data root busy, database locked, admission refused, revision race)
5    retired-writer write forbidden (``rph_core.utils.write_guard.WriteForbidden``;
     the domain CLIs keep their historical exit code 2 and are not touched)
===  =======================================================================

HTTP status (documented mapping, see :func:`http_status_for`): 0 -> 200,
1 -> 500, 2 -> 400 (request conflict 409, unauthenticated 401, forbidden actor
403, unknown run 404), 3 -> 422, 4 -> 503, 5 -> 410.

Envelope: ``schema_version``, ``command``, ``ok``, ``exit_code``,
``error`` {``code``, ``message``, ``retryable``, ``details``}, ``request_id``,
``data``.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from rph_service.application import CommandRequest, execute_command
from rph_service.config import DataRootBusy
from rph_service.errors import CommandError
from rph_service.events import read_events
from rph_service.identity import Actor
from rph_service.jobs import JOB_PROGRESS_EVENT
from rph_service.runs import run_directory, safe_component
from rph_service.util import payload_digest, sha256_hex
from rph_service.write_guard import WriteForbidden

if TYPE_CHECKING:  # pragma: no cover - typing only
    from rph_service.application import ServiceRuntime

__all__ = [
    "ACCEPTED_EXECUTION_MODES",
    "CAPABILITIES_SCHEMA",
    "CAPABILITY_SCHEMA",
    "CANCELLATION_SCHEMA",
    "COLLECTION_SCHEMA",
    "COMMANDS",
    "COMMAND_SPECS",
    "ComputePortError",
    "DEFAULT_WAIT_SECONDS",
    "DIGEST_ALGORITHM",
    "ENVELOPE_SCHEMA",
    "EXECUTION_MODES",
    "EXIT_CODES",
    "EXIT_TABLE",
    "HTTP_STATUS_TABLE",
    "MAX_WAIT_SECONDS",
    "PROTOCOL_VERSION",
    "PROVIDERS",
    "PROVIDER_ID",
    "READ_ONLY_COMMANDS",
    "REQUEST_SCHEMA",
    "STATUS_SCHEMA",
    "SUBMISSION_SCHEMA",
    "RphCProvider",
    "capabilities_document",
    "capability_universe",
    "canonical_digest",
    "declared_capabilities",
    "declared_capability",
    "failure_envelope",
    "handle",
    "http_status_for",
    "protocol_sha256",
    "provider_for",
    "static_routes",
]

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# protocol constants
# --------------------------------------------------------------------------

PROTOCOL_VERSION = "1.0"
PROVIDER_ID = "rph-c"

ENVELOPE_SCHEMA = "rph.compute.envelope.v1"
CAPABILITIES_SCHEMA = "rph.compute.capabilities.v1"
CAPABILITY_SCHEMA = "rph.compute.capability.v1"
REQUEST_SCHEMA = "rph.compute.request.v1"
STATUS_SCHEMA = "rph.compute.status.v1"
SUBMISSION_SCHEMA = "rph.compute.submission.v1"
COLLECTION_SCHEMA = "rph.compute.collection.v1"
CANCELLATION_SCHEMA = "rph.compute.cancellation.v1"

#: Request identity is ``request_id`` + this digest of the canonical payload.
DIGEST_ALGORITHM = "sha256-canonical-json-v1"

COMMANDS = ("capabilities", "collect", "status", "submit", "resume", "cancel")
READ_ONLY_COMMANDS = ("capabilities", "status", "collect")

#: Port execution modes.  ``real`` is *listed* by the registry but refused:
#: ComputePort v1 has no permit path through which a QC program could run.
EXECUTION_MODES = ("offline-replay", "dry_run", "real")
ACCEPTED_EXECUTION_MODES = ("offline-replay", "dry_run")
REAL_MODE_REFUSAL = (
    "execution_mode 'real' is listed but refused: ComputePort v1 has no permit path "
    "for real QC; it only replays run directories and runs RPH-C's deterministic "
    "dry run. Real dispatch stays behind rph-serve, compute_enabled and the "
    "launch-permit brake (rule C5)."
)

#: How long a command waits for its asynchronous job before answering
#: ``pending: true`` (poll ``status``).  ``MAX_WAIT_SECONDS`` bounds the
#: document-level ``wait_seconds`` of an HTTP request so one call cannot hang
#: the thread pool; an explicit ``wait_seconds`` argument (the CLI's
#: ``--timeout``) is only bounded by one day.
DEFAULT_WAIT_SECONDS = 30.0
MAX_WAIT_SECONDS = 300.0
_MAX_EXPLICIT_WAIT_SECONDS = 24 * 3600.0
POLL_SECONDS = 0.05
#: Grace period after a timed-out in-process invocation requested cancellation.
GRACE_SECONDS = 5.0

EXIT_OK = 0
EXIT_PROGRAM_ERROR = 1
EXIT_CONTRACT_ERROR = 2
EXIT_VALIDATION_FAILED = 3
EXIT_TRANSIENT_FAILURE = 4
EXIT_WRITE_FORBIDDEN = 5

#: The frozen exit-code table (also published by ``capabilities``).
EXIT_CODES: Mapping[int, str] = MappingProxyType(
    {
        0: "the command was handled; the computation and science outcome are in data "
        "(exit 0 never means the computation or the science passed)",
        1: "program error: unexpected exception; keep the logs and do not retry automatically",
        2: "contract or parameter error: fix the request (bad JSON, unknown command or "
        "capability, schema violation, request conflict, refused execution mode, unknown run)",
        3: "science validation failed and an automatic retry is forbidden (the RPH-C "
        "evidence / integrity / recheck verdict)",
        4: "transient external failure: a retry with the same request_id may succeed "
        "(data root busy, database locked, admission refused, revision race)",
        5: "retired-writer write forbidden (rph_core.utils.write_guard.WriteForbidden)",
    }
)

#: Command x exit class.  Only the classes listed here are *specified* outcomes
#: of a command; the translation itself is uniform for every command.
EXIT_TABLE: Mapping[str, Mapping[int, str]] = MappingProxyType(
    {
        "capabilities": MappingProxyType(
            {
                0: "registry returned",
                1: "unexpected exception",
                2: "bad request document, unknown command, unsupported protocol version, "
                "unknown capability",
            }
        ),
        "status": MappingProxyType(
            {
                0: "run state returned; validation_state is data (exit 0 never means the "
                "science passed)",
                1: "unexpected exception",
                2: "bad payload or unknown run",
                4: "service state unavailable (database locked)",
            }
        ),
        "collect": MappingProxyType(
            {
                0: "artifact references returned; validation passed or was not evaluated",
                1: "unexpected exception",
                2: "bad payload or unknown run",
                3: "RPH-C evidence / integrity / recheck verdict failed",
                4: "service state unavailable (database locked)",
            }
        ),
        "submit": MappingProxyType(
            {
                0: "request accepted or finished; the run state is in data",
                1: "unexpected exception",
                2: "bad payload, unknown capability, refused execution mode, request "
                "conflict, nothing planned",
                3: "the target run failed validation before anything was dispatched",
                4: "data root busy, run busy, admission refused, revision race, database locked",
                5: "retired-writer write forbidden",
            }
        ),
        "resume": MappingProxyType(
            {
                0: "request accepted or finished; the run state is in data",
                1: "unexpected exception",
                2: "bad payload, unknown capability, refused execution mode, request "
                "conflict, nothing planned",
                3: "the target run failed validation before anything was dispatched",
                4: "data root busy, run busy, admission refused, revision race, database locked",
                5: "retired-writer write forbidden",
            }
        ),
        "cancel": MappingProxyType(
            {
                0: "cancellation request recorded (or nothing was running); "
                "cancel_requested is distinct from the cancelled state",
                1: "unexpected exception",
                2: "bad payload, unknown run, request conflict",
                4: "data root busy, database locked",
                5: "retired-writer write forbidden",
            }
        ),
    }
)

#: Documented exit class -> HTTP status mapping (:func:`http_status_for`).
HTTP_STATUS_TABLE: Mapping[str, object] = MappingProxyType(
    {
        "0": 200,
        "1": 500,
        "2": MappingProxyType(
            {"default": 400, "request_conflict": 409, "unauthenticated": 401, "forbidden_actor": 403, "not_found": 404}
        ),
        "3": 422,
        "4": 503,
        "5": 410,
    }
)
_CLASS_2_HTTP: Mapping[str, int] = MappingProxyType(
    {"request_conflict": 409, "unauthenticated": 401, "forbidden_actor": 403, "not_found": 404}
)

COMMAND_SPECS: Mapping[str, Mapping[str, Any]] = MappingProxyType(
    {
        "capabilities": MappingProxyType(
            {
                "writes": False,
                "requires_runtime": False,
                "request_id": "optional (generated when omitted)",
                "description": "Read-only capability registry derived from the V5 profiles.",
            }
        ),
        "status": MappingProxyType(
            {
                "writes": False,
                "requires_runtime": True,
                "request_id": "optional; the run is payload.run_id, else request_id",
                "description": "Read-only run state, cancel state and RPH-C validation verdict.",
            }
        ),
        "collect": MappingProxyType(
            {
                "writes": False,
                "requires_runtime": True,
                "request_id": "optional; the run is payload.run_id, else request_id",
                "description": "Artifact references (path + id + sha256); never file content.",
            }
        ),
        "submit": MappingProxyType(
            {
                "writes": True,
                "requires_runtime": True,
                "request_id": "required",
                "description": (
                    "offline-replay of an existing run directory or an RPH-C dry run, "
                    "through execute_command (qc.resume / qc.run)."
                ),
            }
        ),
        "resume": MappingProxyType(
            {
                "writes": True,
                "requires_runtime": True,
                "request_id": "optional (generated when omitted)",
                "description": "Continue an existing run through execute_command (qc.resume).",
            }
        ),
        "cancel": MappingProxyType(
            {
                "writes": True,
                "requires_runtime": True,
                "request_id": "optional (generated when omitted)",
                "description": "Cooperative cancellation request through execute_command (qc.cancel).",
            }
        ),
    }
)

#: Run-directory / contract file names the port reads (read-only artifacts).
FILE_QC_ASSET = "qc_asset.v1.json"
FILE_REACTION_GRAPH = "reaction_graph.v1.json"
#: Service command types of the existing machinery the port reuses.
EXECUTION_COMMAND_TYPES = ("qc.run", "qc.resume")
CANCEL_COMMAND_TYPE = "qc.cancel"
#: Keys ``rph_core.v5.planning.runner.run_pending`` requires on every
#: obligation (validated before the accept transaction so a malformed list is
#: a synchronous contract error, never an accepted-then-failed job).
_OBLIGATION_REQUIRED_KEYS = (
    "obligation_id",
    "job_key",
    "level",
    "profile_id",
    "job_type",
    "job_spec",
    "role",
)
_MAX_JSON_ARTIFACT_BYTES = 16 * 1024 * 1024
_MAX_LISTED_ERRORS = 20
_MAX_ASSET_ENTRIES = 500
_DEFAULT_MAX_ARTIFACTS = 2000
_MAX_MAX_ARTIFACTS = 20000

_KEY_PREFIX = "compute:"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CAPABILITY_ID_RE = re.compile(r"^qc\.(?P<job_type>[a-z_]+)@(?P<level>L[1-4])$")

_DOCUMENT_KEYS = frozenset({"command", "request_id", "payload", "wait_seconds"})
_WRITE_PAYLOAD_KEYS = frozenset(
    {
        "capability_id",
        "protocol_version",
        "execution_mode",
        "run_id",
        "run_dir",
        "graph",
        "graph_path",
        "preparation",
        "job_spec",
        "obligations",
        "resources",
        "prior_dirs",
        "project_id",
        "reaction_id",
    }
)
_PAYLOAD_KEYS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "capabilities": frozenset({"protocol_version", "capability_id"}),
        "status": frozenset({"run_id", "recheck"}),
        "collect": frozenset({"run_id", "asset_id", "obligation_id", "job_type", "max_artifacts", "recheck"}),
        "submit": _WRITE_PAYLOAD_KEYS,
        "resume": _WRITE_PAYLOAD_KEYS,
        "cancel": frozenset({"run_id", "reason", "command_ids"}),
    }
)

_SERVICE_ERROR_CONFLICT_CODES = frozenset({"idempotency_conflict", "immutable_field"})
#: ``resource_limit`` details["limit"] values that are transient (retry later).
_TRANSIENT_LIMITS = frozenset({"max_workers", "service_lifecycle", "max_runtime_seconds"})

_IN_FLIGHT = ("accepted", "running")
_TERMINAL_RUN_STATES = ("complete", "partial_failure", "failed", "cancelled", "interrupted")


# --------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------


class ComputePortError(Exception):
    """A port-level failure with a stable code and its frozen exit class."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int,
        details: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = str(code)
        self.message = str(message)
        self.exit_code = int(exit_code)
        self.details = dict(details or {})
        #: Partial result that accompanies an error envelope (never a fake success).
        self.data = dict(data) if data is not None else None

    @property
    def retryable(self) -> bool:
        return self.exit_code == EXIT_TRANSIENT_FAILURE

    def to_body(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


def _invalid(message: str, **details: Any) -> ComputePortError:
    return ComputePortError("invalid_request", message, exit_code=EXIT_CONTRACT_ERROR, details=details)


def _unknown_command(command: Any) -> ComputePortError:
    return ComputePortError(
        "unknown_command",
        f"unknown compute command {command!r}; expected one of {list(COMMANDS)}",
        exit_code=EXIT_CONTRACT_ERROR,
        details={"command": None if not isinstance(command, str) else command, "commands": list(COMMANDS)},
    )


def _unknown_capability(capability_id: Any, **details: Any) -> ComputePortError:
    return ComputePortError(
        "unknown_capability",
        f"unknown capability {capability_id!r} (capability ids look like "
        "'qc.<job_type>@<level>', for example 'qc.geometry_opt@L2')",
        exit_code=EXIT_CONTRACT_ERROR,
        details={"capability_id": capability_id, **details},
    )


def _unsupported_protocol(protocol_version: Any, **details: Any) -> ComputePortError:
    return ComputePortError(
        "unsupported_protocol_version",
        f"protocol_version {protocol_version!r} is not supported; this port speaks "
        f"{PROTOCOL_VERSION!r}",
        exit_code=EXIT_CONTRACT_ERROR,
        details={"protocol_version": protocol_version, "supported": [PROTOCOL_VERSION], **details},
    )


def _conflict(request_id: str, command: str, existing_command_id: Any = None, **details: Any) -> ComputePortError:
    return ComputePortError(
        "request_conflict",
        f"request_id {request_id!r} was already used for a {command!r} command with a "
        "different payload; reuse the original payload to replay its result or use a new "
        "request_id",
        exit_code=EXIT_CONTRACT_ERROR,
        details={"request_id": request_id, "command": command, "existing_command_id": existing_command_id, **details},
    )


def _not_found(message: str, **details: Any) -> ComputePortError:
    return ComputePortError("not_found", message, exit_code=EXIT_CONTRACT_ERROR, details=details)


def _mode_refused(capability_id: str, *, compute_enabled: bool) -> ComputePortError:
    return ComputePortError(
        "execution_mode_refused",
        REAL_MODE_REFUSAL,
        exit_code=EXIT_CONTRACT_ERROR,
        details={
            "execution_mode": "real",
            "capability_id": capability_id,
            "accepted_execution_modes": list(ACCEPTED_EXECUTION_MODES),
            "compute_enabled": bool(compute_enabled),
            "compute_enabled_note": (
                "the repository switch only admits real dispatch through rph-serve "
                "(rule C5); it never opens the ComputePort"
            ),
        },
    )


def _unavailable(reason: str, message: str, **details: Any) -> ComputePortError:
    return ComputePortError(
        "service_unavailable",
        message,
        exit_code=EXIT_TRANSIENT_FAILURE,
        details={"reason": reason, **details},
    )


def _validation_failed(message: str, *, verdict: Mapping[str, Any], data: Mapping[str, Any] | None = None, **details: Any) -> ComputePortError:
    return ComputePortError(
        "validation_failed",
        message,
        exit_code=EXIT_VALIDATION_FAILED,
        details={
            "validation_state": verdict.get("state"),
            "blocking_codes": list(verdict.get("blocking_codes") or ()),
            **details,
        },
        data=data,
    )


def _internal(message: str, **details: Any) -> ComputePortError:
    return ComputePortError(
        "internal_error",
        message,
        exit_code=EXIT_PROGRAM_ERROR,
        details={"error_id": f"err_{uuid.uuid4().hex[:16]}", **details},
    )


def _contract_error_class() -> type[BaseException]:
    """``rph_core.v5.contracts.ContractError`` (lazy: never at service import time)."""

    from rph_core.v5.contracts import ContractError

    return ContractError


def _cause(error: CommandError) -> dict[str, Any]:
    body: dict[str, Any] = {"code": error.code, "message": error.message}
    body.update(error.details)
    return {"cause": body}


def _translate_command_error(error: CommandError) -> ComputePortError:
    """Map a service ``CommandError`` to the port vocabulary and exit class."""

    cause = _cause(error)
    code = str(error.code)
    if code in _SERVICE_ERROR_CONFLICT_CODES:
        return ComputePortError(
            "request_conflict",
            "the request_id is already bound to different command content "
            f"({error.message})",
            exit_code=EXIT_CONTRACT_ERROR,
            details=cause,
        )
    if code == "revision_conflict":
        return ComputePortError(
            "service_unavailable",
            "the run aggregate changed while the command was being accepted; retry "
            f"with the same request_id ({error.message})",
            exit_code=EXIT_TRANSIENT_FAILURE,
            details={"reason": "revision_race", **cause},
        )
    if code == "resource_limit":
        limit = str(error.details.get("limit") or "")
        if limit in _TRANSIENT_LIMITS:
            return ComputePortError(
                "service_unavailable",
                "the service refused the job at admission; retry with the same "
                f"request_id ({error.message})",
                exit_code=EXIT_TRANSIENT_FAILURE,
                details={"reason": f"admission_refused:{limit}", **cause},
            )
        return ComputePortError("invalid_request", error.message, exit_code=EXIT_CONTRACT_ERROR, details=cause)
    if code == "internal_error":
        return _internal(error.message, **cause)
    if code == "provider_unavailable":
        return ComputePortError("service_unavailable", error.message, exit_code=EXIT_TRANSIENT_FAILURE, details=cause)
    # Any other stable service code (unauthenticated, forbidden_actor,
    # disabled_feature, not_found, ...) is a contract-level refusal by
    # construction: its own code is preserved so the caller can branch on it.
    return ComputePortError(code, error.message, exit_code=EXIT_CONTRACT_ERROR, details=cause)


def _translate(error: BaseException) -> ComputePortError:
    """Translate any exception into the port vocabulary (and log the failure)."""

    if isinstance(error, ComputePortError):
        if error.exit_code == EXIT_WRITE_FORBIDDEN:
            logger.error("compute port refused a retired-writer write: %s", error)
        elif error.exit_code == EXIT_PROGRAM_ERROR:
            logger.exception("compute port program error (%s)", error.code)
        elif error.exit_code in (EXIT_TRANSIENT_FAILURE, EXIT_VALIDATION_FAILED):
            logger.warning("compute port: %s", error)
        return error
    if isinstance(error, WriteForbidden):
        port_error = ComputePortError(
            "write_forbidden",
            str(error),
            exit_code=EXIT_WRITE_FORBIDDEN,
            details={
                "path": str(error.path),
                "root": str(error.root),
                "tool": str(error.tool),
                "holder": dict(error.holder),
            },
        )
        logger.error("compute port refused a retired-writer write: %s", port_error)
        return port_error
    if isinstance(error, DataRootBusy):
        return ComputePortError(
            "service_unavailable",
            f"{error} Use the HTTP route of the running service or retry later.",
            exit_code=EXIT_TRANSIENT_FAILURE,
            details={"reason": "data_root_busy", "lock_path": str(error.path), "holder": dict(error.holder)},
        )
    if isinstance(error, CommandError):
        return _translate_command_error(error)
    if isinstance(error, sqlite3.OperationalError):
        message = str(error)
        if "locked" in message or "busy" in message:
            return ComputePortError(
                "service_unavailable",
                f"the service database is busy: {message}",
                exit_code=EXIT_TRANSIENT_FAILURE,
                details={"reason": "database_locked"},
            )
        return _internal(f"service database error: {message}")
    if isinstance(error, _contract_error_class()):
        # A contract error that reached the boundary comes from request
        # processing (graph / artifact rejected by RPH-C).
        return _invalid(f"rejected by the RPH-C contract: {error}")
    logger.exception("compute port program error")
    return _internal(f"{type(error).__name__}: {error}")


def _envelope(
    command: str | None,
    request_id: str | None,
    *,
    data: Mapping[str, Any] | None = None,
    error: ComputePortError | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": ENVELOPE_SCHEMA,
        "command": command,
        "ok": error is None,
        "exit_code": EXIT_OK if error is None else error.exit_code,
        "error": None if error is None else error.to_body(),
        "request_id": request_id,
        "data": None if data is None else dict(data),
    }


def failure_envelope(command: str | None, request_id: str | None, error: BaseException) -> dict[str, Any]:
    """The error envelope for any exception (the single translation point)."""

    port_error = _translate(error)
    return _envelope(command, request_id, data=port_error.data, error=port_error)


def http_status_for(envelope: Mapping[str, Any]) -> int:
    """HTTP status of an envelope: a pure function of ``exit_code`` and ``error.code``."""

    code = int(envelope.get("exit_code") or 0)
    if code == EXIT_OK:
        return 200
    if code == EXIT_PROGRAM_ERROR:
        return 500
    if code == EXIT_CONTRACT_ERROR:
        name = str(((envelope.get("error") or {}).get("code")) or "")
        return _CLASS_2_HTTP.get(name, 400)
    if code == EXIT_VALIDATION_FAILED:
        return 422
    if code == EXIT_TRANSIENT_FAILURE:
        return 503
    if code == EXIT_WRITE_FORBIDDEN:
        return 410
    return 500  # pragma: no cover - defensive: every class is mapped above


# --------------------------------------------------------------------------
# capability ids, static routing and the single provider
# --------------------------------------------------------------------------


def capability_id_for(job_type: str, level: str) -> str:
    """``qc.<job_type>@<level>`` -- one capability per (level, job type)."""

    return f"qc.{job_type}@{level}"


def parse_capability_id(text: Any) -> tuple[str, str] | None:
    match = _CAPABILITY_ID_RE.match(text) if isinstance(text, str) else None
    return (match.group("job_type"), match.group("level")) if match else None


@functools.lru_cache(maxsize=1)
def _levels() -> tuple[str, ...]:
    from rph_core.v5 import contracts

    return tuple(sorted(contracts.LEVELS))


@functools.lru_cache(maxsize=1)
def _job_types() -> tuple[str, ...]:
    from rph_core.v5 import contracts
    from rph_core.v5.planning.profiles import EXPECTED_ARTIFACTS

    return tuple(sorted(set(contracts.JOB_TYPES) | set(EXPECTED_ARTIFACTS)))


@functools.lru_cache(maxsize=1)
def capability_universe() -> frozenset[str]:
    """Every well-formed capability id (V5 levels x job types), without config I/O."""

    return frozenset(capability_id_for(job_type, level) for level in _levels() for job_type in _job_types())


@functools.lru_cache(maxsize=1)
def static_routes() -> Mapping[tuple[str, str], str]:
    """The static routing table: ``(capability_id, protocol_version) -> provider``.

    Every entry names the same single provider.  There is no discovery, no
    ordering and no fallback: an id or a protocol version that is not a key of
    this table is a contract error.
    """

    return MappingProxyType({(cap_id, PROTOCOL_VERSION): PROVIDER_ID for cap_id in capability_universe()})


class Provider:
    """What a ComputePort provider must offer (read + plan + validate + replay)."""

    provider_id = ""

    @property
    def implementation_version(self) -> str:  # pragma: no cover - interface
        raise NotImplementedError

    def profile(self, level: str) -> dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    def plan(self, graph: Mapping[str, Any], level: str) -> list[dict[str, Any]]:  # pragma: no cover - interface
        raise NotImplementedError

    def validate(self, asset_file: Path, graph: Mapping[str, Any] | None = None) -> dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    def verify_integrity(self, asset_file: Path, *, run_dir: Path) -> dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError

    def recheck(self, run_dir: Path, *, graph_path: Path | None = None) -> dict[str, Any]:  # pragma: no cover - interface
        raise NotImplementedError


class RphCProvider(Provider):
    """The single provider: RPH-C's public planning API (:mod:`rph_core.v5.planning.api`).

    Every method is a thin call into that API; the provider owns no logic of
    its own and launches nothing.
    """

    provider_id = PROVIDER_ID

    @staticmethod
    def _api() -> Any:
        import rph_core.v5.planning.api as planning_api

        return planning_api

    @property
    def implementation_version(self) -> str:
        from rph_core.version import __version__

        return str(__version__)

    def profile(self, level: str) -> dict[str, Any]:
        return dict(self._api().load_profile(level))

    def plan(self, graph: Mapping[str, Any], level: str) -> list[dict[str, Any]]:
        return [dict(item) for item in self._api().plan_jobs(graph, self.profile(level))]

    def validate(self, asset_file: Path, graph: Mapping[str, Any] | None = None) -> dict[str, Any]:
        return dict(self._api().validate_assets(Path(asset_file), graph))

    def verify_integrity(self, asset_file: Path, *, run_dir: Path) -> dict[str, Any]:
        return dict(self._api().verify_run_integrity(Path(asset_file), run_dir=Path(run_dir)))

    def recheck(self, run_dir: Path, *, graph_path: Path | None = None) -> dict[str, Any]:
        # Read-only re-judgement of preserved IRC attempts (writes nothing but a
        # temporary staging directory; ``apply`` is always False here).
        from rph_core.v5.planning.recheck import recheck_run

        return dict(recheck_run(Path(run_dir), obligation=None, apply=False, graph_path=graph_path))


#: The provider table.  One entry; the port never switches to another one.
PROVIDERS: Mapping[str, Provider] = MappingProxyType({PROVIDER_ID: RphCProvider()})


def default_provider() -> Provider:
    return PROVIDERS[PROVIDER_ID]


def provider_for(capability_id: str, protocol_version: str = PROTOCOL_VERSION) -> Provider:
    """Resolve exactly one provider from the static table (no fallback).

    An unknown capability or an unsupported protocol version is a contract
    error (exit class 2).
    """

    if capability_id not in capability_universe():
        raise _unknown_capability(capability_id)
    routes = static_routes()
    key = (capability_id, str(protocol_version))
    if key not in routes:
        raise _unsupported_protocol(protocol_version, capability_id=capability_id)
    return PROVIDERS[routes[key]]


# --------------------------------------------------------------------------
# capability registry (derived from rph_core.v5.planning.profiles)
# --------------------------------------------------------------------------


def _job_type_for_spec(spec_name: str) -> str:
    """Spec name -> job type (mirrors the RPH-C planner: bridge SPs are single points)."""

    return "single_point" if spec_name in ("single_point", "single_point_bridge") else spec_name


@dataclass(frozen=True)
class Capability:
    """One declared capability: a job type at one V5 level."""

    capability_id: str
    protocol_version: str
    provider: str
    schema_version: str
    level: str
    profile_id: str
    job_type: str
    job_specs: tuple[str, ...]
    job_spec_options: Mapping[str, Mapping[str, Any]]
    engine: str | None
    execution_modes_accepted: tuple[str, ...]
    execution_modes_refused: tuple[str, ...]
    required_evidence: Mapping[str, Any]
    expected_artifacts: tuple[Mapping[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "capability_id": self.capability_id,
            "protocol_version": self.protocol_version,
            "provider": self.provider,
            "level": self.level,
            "profile_id": self.profile_id,
            "job_type": self.job_type,
            "job_specs": list(self.job_specs),
            "job_spec_options": {name: dict(spec) for name, spec in self.job_spec_options.items()},
            "engine": self.engine,
            "execution_modes": {
                "accepted": list(self.execution_modes_accepted),
                "refused": list(self.execution_modes_refused),
            },
            "required_evidence": dict(self.required_evidence),
            "expected_artifacts": [dict(item) for item in self.expected_artifacts],
        }


def _build_registry() -> tuple[Capability, ...]:
    from rph_core.v5.planning.profiles import EXPECTED_ARTIFACTS

    provider = PROVIDERS[PROVIDER_ID]
    entries: list[Capability] = []
    for level in _levels():
        profile = provider.profile(level)
        jobs = {str(name): dict(spec) for name, spec in (profile.get("jobs") or {}).items()}
        declared: list[str] = []
        for spec_name in profile.get("required_job_types") or ():
            job_type = _job_type_for_spec(str(spec_name))
            if job_type not in declared:
                declared.append(job_type)
        for job_type in sorted(declared):
            specs = tuple(sorted(name for name in jobs if _job_type_for_spec(name) == job_type))
            engines = sorted({str(spec["engine"]) for spec in jobs.values() if spec.get("engine")})
            entries.append(
                Capability(
                    capability_id=capability_id_for(job_type, level),
                    protocol_version=PROTOCOL_VERSION,
                    provider=PROVIDER_ID,
                    schema_version=CAPABILITY_SCHEMA,
                    level=level,
                    profile_id=str(profile.get("profile_id") or ""),
                    job_type=job_type,
                    job_specs=specs,
                    job_spec_options={name: jobs[name] for name in specs},
                    engine=engines[0] if len(engines) == 1 else None,
                    execution_modes_accepted=ACCEPTED_EXECUTION_MODES,
                    execution_modes_refused=tuple(mode for mode in EXECUTION_MODES if mode not in ACCEPTED_EXECUTION_MODES),
                    required_evidence=dict((profile.get("expected_evidence") or {}).get(job_type) or {}),
                    expected_artifacts=tuple(dict(item) for item in EXPECTED_ARTIFACTS.get(job_type, ())),
                )
            )
    return tuple(entries)


@functools.lru_cache(maxsize=1)
def _registry() -> tuple[Capability, ...]:
    return _build_registry()


def declared_capabilities() -> tuple[Capability, ...]:
    """Capabilities the rph-c registry declares for this configuration."""

    try:
        return _registry()
    except ComputePortError:
        raise
    except Exception as error:  # noqa: BLE001 - a broken registry is a program error
        raise _internal(
            f"the rph-c capability registry could not be derived from the V5 profiles: "
            f"{type(error).__name__}: {error}",
            provider=PROVIDER_ID,
        ) from error


def declared_capability(capability_id: str) -> Capability | None:
    for capability in declared_capabilities():
        if capability.capability_id == capability_id:
            return capability
    return None


def _protocol_payload() -> dict[str, Any]:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "provider": PROVIDER_ID,
        "execution_modes": {
            "accepted": list(ACCEPTED_EXECUTION_MODES),
            "refused": [mode for mode in EXECUTION_MODES if mode not in ACCEPTED_EXECUTION_MODES],
        },
        "capabilities": [
            {
                "capability_id": capability.capability_id,
                "level": capability.level,
                "job_type": capability.job_type,
                "job_specs": list(capability.job_specs),
                "job_spec_options": {name: dict(spec) for name, spec in capability.job_spec_options.items()},
                "required_evidence": dict(capability.required_evidence),
                "expected_artifacts": [dict(item) for item in capability.expected_artifacts],
            }
            for capability in declared_capabilities()
        ],
    }


def protocol_sha256() -> str:
    """Digest of the protocol declaration (provider, modes, capabilities, job specs)."""

    return payload_digest(_protocol_payload())


def capabilities_document(
    *,
    protocol_version: str = PROTOCOL_VERSION,
    capability_id: str | None = None,
) -> dict[str, Any]:
    """The read-only capability registry (no data root, no side effects)."""

    if str(protocol_version) != PROTOCOL_VERSION:
        raise _unsupported_protocol(protocol_version)
    capabilities = declared_capabilities()
    selected = capabilities
    if capability_id is not None:
        selected = tuple(item for item in capabilities if item.capability_id == capability_id)
        if not selected:
            raise _unknown_capability(
                capability_id,
                declared=[item.capability_id for item in capabilities],
                reason="well-formed but not declared by the rph-c registry for this configuration",
            )
    return {
        "schema_version": CAPABILITIES_SCHEMA,
        "protocol_version": PROTOCOL_VERSION,
        "provider": PROVIDER_ID,
        "provider_implementation_version": default_provider().implementation_version,
        "digest_algorithm": DIGEST_ALGORITHM,
        "protocol_sha256": protocol_sha256(),
        "protocol_sha256_algorithm": DIGEST_ALGORITHM,
        "commands": [dict(COMMAND_SPECS[name], command=name) for name in COMMANDS],
        "execution_modes": {
            "accepted": list(ACCEPTED_EXECUTION_MODES),
            "refused": [{"mode": mode, "reason": REAL_MODE_REFUSAL} for mode in EXECUTION_MODES if mode not in ACCEPTED_EXECUTION_MODES],
        },
        "exit_codes": {str(code): text for code, text in EXIT_CODES.items()},
        "capability_count": len(selected),
        "capabilities": [capability.to_dict() for capability in selected],
        "sources": {
            "registry": "rph_core.v5.planning.profiles",
            "profile_schema": "v5_profile.v1",
            "levels": list(_levels()),
            "job_types": list(_job_types()),
        },
    }


# --------------------------------------------------------------------------
# request document
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Request:
    command: str
    request_id: str
    supplied_request_id: bool
    payload: dict[str, Any]
    wait_seconds: float | None


def canonical_digest(payload: Any) -> str:
    """SHA-256 over the canonical JSON of ``payload`` (:data:`DIGEST_ALGORITHM`)."""

    try:
        return payload_digest(payload)
    except (TypeError, ValueError) as error:
        raise _invalid(f"payload is not canonical JSON: {error}") from None


def _request_id_value(value: Any, *, command: str) -> str:
    if value is None:
        if command == "submit":
            raise _invalid(
                "request_id is required for submit: it is the idempotency identity of the "
                "compute request (pass it as --request-id or as a top-level request_id)"
            )
        return f"req_{uuid.uuid4().hex[:16]}"
    if not isinstance(value, str) or not _SAFE_ID_RE.match(value):
        raise _invalid(
            "request_id must match ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$ "
            f"(got {value!r})"
        )
    return value


def _parse_document(document: Any) -> _Request:
    if not isinstance(document, Mapping):
        raise _invalid("the compute request must be a JSON object with a 'command' field")
    unknown = sorted(str(key) for key in document if key not in _DOCUMENT_KEYS)
    if unknown:
        raise _invalid(f"unknown compute request fields: {unknown}")
    command = document.get("command")
    if command is None:
        raise _invalid("command is required (one of capabilities, status, collect, submit, resume, cancel)")
    if not isinstance(command, str):
        raise _invalid("command must be a string")
    if command not in COMMANDS:
        raise _unknown_command(command)
    payload = document.get("payload")
    if payload is None:
        payload = {}
    if not isinstance(payload, Mapping):
        raise _invalid("payload must be a JSON object")
    payload = dict(payload)
    inline_id = payload.pop("request_id", None)
    top_id = document.get("request_id")
    if inline_id is not None and top_id is not None and inline_id != top_id:
        raise _invalid("request_id was given twice with different values (top level and payload)")
    request_id = _request_id_value(top_id if top_id is not None else inline_id, command=command)
    wait_value = document.get("wait_seconds")
    wait_seconds: float | None = None
    if wait_value is not None:
        if isinstance(wait_value, bool) or not isinstance(wait_value, (int, float)) or not (0 <= wait_value <= MAX_WAIT_SECONDS):
            raise _invalid(f"wait_seconds must be a number in 0..{MAX_WAIT_SECONDS:g}")
        wait_seconds = float(wait_value)
    return _Request(
        command=command,
        request_id=request_id,
        supplied_request_id=top_id is not None or inline_id is not None,
        payload=payload,
        wait_seconds=wait_seconds,
    )


def _command_hint(document: Any) -> str | None:
    if isinstance(document, Mapping) and isinstance(document.get("command"), str):
        return str(document["command"])
    return None


def _request_id_hint(document: Any) -> str | None:
    if not isinstance(document, Mapping):
        return None
    value = document.get("request_id")
    if value is None and isinstance(document.get("payload"), Mapping):
        value = document["payload"].get("request_id")
    return value if isinstance(value, str) else None


def _check_payload_keys(command: str, payload: Mapping[str, Any]) -> None:
    unknown = sorted(str(key) for key in payload if key not in _PAYLOAD_KEYS[command])
    if unknown:
        raise _invalid(
            f"unknown payload fields for {command!r}: {unknown}; allowed: {sorted(_PAYLOAD_KEYS[command])}"
        )


def _required_str(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"payload.{key} must be a non-empty string")
    return value


def _optional_str(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"payload.{key} must be a non-empty string when provided")
    return value


def _optional_mapping(payload: Mapping[str, Any], key: str) -> dict[str, Any] | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise _invalid(f"payload.{key} must be a JSON object when provided")
    return dict(value)


def _optional_str_list(payload: Mapping[str, Any], key: str) -> list[str] | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _invalid(f"payload.{key} must be a list of non-empty strings when provided")
    if not all(isinstance(item, str) and item.strip() for item in value):
        raise _invalid(f"payload.{key} must be a list of non-empty strings when provided")
    return [str(item) for item in value]


def _optional_bool(payload: Mapping[str, Any], key: str) -> bool:
    value = payload.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise _invalid(f"payload.{key} must be true or false when provided")
    return value


# --------------------------------------------------------------------------
# run context: registry row, operations, state, cancel state, validation
# --------------------------------------------------------------------------


@dataclass
class _RunContext:
    run_id: str
    run_row: dict[str, Any] | None
    operations: list[dict[str, Any]]
    run_dir: Path | None

    @property
    def known(self) -> bool:
        if self.run_row is not None:
            return True
        return any(str(row["command_type"]) in EXECUTION_COMMAND_TYPES + (CANCEL_COMMAND_TYPE,) for row in self.operations)

    @property
    def latest_execution(self) -> dict[str, Any] | None:
        for row in reversed(self.operations):
            if str(row["command_type"]) in EXECUTION_COMMAND_TYPES:
                return row
        return None


def _load_run(runtime: "ServiceRuntime", run_id: str) -> _RunContext:
    rows = runtime.db.query_all(
        "SELECT command_id, command_type, status, idempotency_key, expected_revision,"
        " revision_after, execution_mode, payload_digest, result_json, error_json, event_seq,"
        " created_at, updated_at"
        " FROM operations WHERE aggregate_type = 'run' AND aggregate_id = ? ORDER BY rowid",
        (run_id,),
    )
    run_row = runtime.db.get_run(run_id)
    run_dir = run_directory(runtime, run_row) if run_row is not None else None
    return _RunContext(run_id=run_id, run_row=run_row, operations=rows, run_dir=run_dir)


def _target_run_id(payload: Mapping[str, Any], request: _Request) -> str:
    value = payload.get("run_id")
    if value is None:
        if not request.supplied_request_id:
            raise _invalid(
                "run_id is required when request_id is not supplied (the run is payload.run_id, "
                "else the request_id of the submit that created it)"
            )
        value = request.request_id
    try:
        return safe_component(str(value), kind="run_id")
    except CommandError as error:
        raise _invalid(error.message) from None


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.is_relative_to(root)
    except AttributeError:  # pragma: no cover - Python < 3.9
        return path == root or root in path.parents


def _contained_in(path: Path, root: Path) -> bool:
    """``path`` (resolved) really stays below ``root`` (resolved), or is unknown."""

    try:
        return _inside(path.resolve(), root.resolve())
    except OSError:  # pragma: no cover - unresolvable reference
        return False


def _under_root(runtime: "ServiceRuntime", value: str, *, kind: str) -> Path:
    """Resolve a payload path (relative to the data root) and keep it inside the root."""

    root = runtime.config.data_root.resolve()
    candidate = Path(value).expanduser()
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not _inside(resolved, root):
        raise _invalid(
            f"payload.{kind} must stay under the service data root",
            **{kind: value, "data_root": str(root)},
        )
    return resolved


def _relative_to_root(runtime: "ServiceRuntime", path: Path) -> str | None:
    try:
        resolved = Path(path).resolve()
        return resolved.relative_to(runtime.config.data_root.resolve()).as_posix()
    except (OSError, ValueError):  # pragma: no cover - outside the root
        return None


def _run_state(context: _RunContext) -> str:
    latest = context.latest_execution
    run_status = str(context.run_row["status"]) if context.run_row is not None else None
    if latest is not None and str(latest["status"]) in _IN_FLIGHT:
        return "running"
    if run_status and run_status != "running":
        return run_status
    if latest is not None:
        return "complete" if str(latest["status"]) == "succeeded" else "failed"
    return run_status or "unknown"


def _error_body(row: Mapping[str, Any]) -> dict[str, Any]:
    raw = row.get("error_json")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return {}
    return dict(value) if isinstance(value, dict) else {}


def _result_body(row: Mapping[str, Any]) -> dict[str, Any]:
    raw = row.get("result_json")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return {}
    return dict(value) if isinstance(value, dict) else {}


def _is_transient_failure(body: Mapping[str, Any]) -> bool:
    code = str(body.get("code") or "")
    if code == "resource_limit" and str(body.get("limit") or "") in _TRANSIENT_LIMITS:
        return True
    if code == "provider_unavailable":
        return True
    if code == "internal_error" and "database is locked" in str(body.get("message") or ""):
        return True
    return False


def _cancel_state(runtime: "ServiceRuntime", run_id: str, context: _RunContext) -> tuple[bool, str | None]:
    """When was a cooperative cancellation requested for this run (if ever)?

    Sources, newest first: a live ``job_cancellations`` row, the
    ``job.progress``/``cancel_requested`` event, or a succeeded ``qc.cancel``
    operation whose result requested something.  Nothing here says a process
    was killed: a request only asks the runner to stop between obligations.
    """

    stamps: list[str] = []
    for row in runtime.db.query_all(
        "SELECT requested_at FROM job_cancellations WHERE run_id = ?", (run_id,)
    ):
        if row.get("requested_at"):
            stamps.append(str(row["requested_at"]))
    for record in read_events(runtime.db, stream=f"job:{run_id}", limit=5000):
        if record.event_type != JOB_PROGRESS_EVENT:
            continue
        body = record.payload or {}
        if body.get("stage") == "cancel_requested" and body.get("cancelled_commands"):
            stamps.append(str(record.created_at))
    for row in context.operations:
        if str(row["command_type"]) != CANCEL_COMMAND_TYPE or str(row["status"]) != "succeeded":
            continue
        if _result_body(row).get("cancel_requested"):
            stamps.append(str(row["updated_at"]))
    if not stamps:
        return False, None
    return True, max(stamps)


def _read_json_object(path: Path, *, max_bytes: int = _MAX_JSON_ARTIFACT_BYTES) -> dict[str, Any] | None:
    """Read one bounded JSON object, or ``None`` when absent / unreadable."""

    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return None
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _asset_index(run_dir: Path | None) -> dict[str, Any] | None:
    """Whitelisted view of ``qc_asset.v1.json`` (the RPH-C artifact, read-only)."""

    payload = _read_json_object(run_dir / FILE_QC_ASSET) if run_dir is not None else None
    if payload is None:
        return None
    entries: list[dict[str, Any]] = []
    by_status: dict[str, int] = {}
    job_types: set[str] = set()
    assets = payload.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, Mapping):
            continue
        status = str(asset.get("status") or "")
        by_status[status] = by_status.get(status, 0) + 1
        if asset.get("job_type"):
            job_types.add(str(asset["job_type"]))
        entries.append(
            {
                "asset_id": asset.get("asset_id"),
                "obligation_id": asset.get("obligation_id"),
                "job_type": asset.get("job_type"),
                "status": status,
                "attempt": asset.get("attempt"),
                "execution_mode": asset.get("execution_mode"),
            }
        )
    return {
        "run_id": payload.get("run_id"),
        "profile_id": payload.get("profile_id"),
        "level": payload.get("level"),
        "total": len(entries),
        "by_status": by_status,
        "job_types": sorted(job_types),
        "assets": entries[:_MAX_ASSET_ENTRIES],
    }


def _run_view(runtime: "ServiceRuntime", context: _RunContext) -> dict[str, Any] | None:
    view: dict[str, Any] = {
        name: context.run_row.get(name)
        for name in ("run_id", "status", "execution_mode", "command_id", "command_type", "project_id", "reaction_id", "created_at", "updated_at")
    }
    view["run_dir"] = None if context.run_dir is None else _relative_to_root(runtime, context.run_dir)
    from rph_service.preparation_compute import RUN_PREFIX

    if context.run_dir is not None and context.run_id.startswith(RUN_PREFIX):
        projection = _read_json_object(context.run_dir / FILE_REACTION_GRAPH)
        if projection and isinstance(projection.get("preparation"), dict):
            view["preparation"] = projection["preparation"]
    # The registry summary is the aggregate the service recorded for the whole
    # run (the RPH-C manifest only describes the last ``run_pending`` batch).
    raw_summary = context.run_row.get("summary_json")
    summary: dict[str, Any] = {}
    if raw_summary:
        try:
            parsed = json.loads(raw_summary)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            parsed = None
        if isinstance(parsed, dict):
            summary = parsed
    if summary:
        view["summary"] = {
            name: summary.get(name)
            for name in ("status", "executor", "profile", "resume", "completed", "total")
            if name in summary
        }
        if isinstance(summary.get("counts"), Mapping):
            view["counts"] = dict(summary["counts"])
    assets = _asset_index(context.run_dir)
    if assets is not None:
        for name in ("level", "profile_id", "job_types"):
            if assets.get(name):
                view[name] = assets[name]
        view["assets"] = {
            "total": assets["total"],
            "by_status": assets["by_status"],
        }
    return view


def _summarize_report(report: Mapping[str, Any]) -> dict[str, Any]:
    errors = [dict(item) for item in report.get("errors") or [] if isinstance(item, Mapping)]
    warnings = [dict(item) for item in report.get("warnings") or [] if isinstance(item, Mapping)]
    view: dict[str, Any] = {
        "schema_version": report.get("schema_version"),
        "ok": bool(report.get("ok")),
        "checked": report.get("checked"),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors[:_MAX_LISTED_ERRORS],
    }
    if isinstance(report.get("summary"), Mapping):
        view["summary"] = dict(report["summary"])
    return view


def _validation(provider: Provider, run_dir: Path | None, *, state: str, recheck: bool = False) -> dict[str, Any]:
    """The RPH-C verdict of a run directory: evidence, integrity and (optional) recheck.

    ``not_evaluated`` is reported honestly (no asset file, or the run is still
    executing); it is never turned into ``passed``.
    """

    verdict: dict[str, Any] = {
        "state": "not_evaluated",
        "reason": None,
        "evidence": None,
        "integrity": None,
        "recheck": None,
        "blocking_codes": [],
    }
    if run_dir is None:
        verdict["reason"] = "run_directory_unknown"
        return verdict
    asset_file = run_dir / FILE_QC_ASSET
    if not asset_file.is_file():
        verdict["reason"] = "no_asset_file"
        return verdict
    if state in _IN_FLIGHT:
        verdict["reason"] = "run_is_executing"
        return verdict
    if state not in _TERMINAL_RUN_STATES:  # pragma: no cover - defensive: unknown state
        verdict["reason"] = "run_not_terminal"
        return verdict
    contract_error = _contract_error_class()
    graph = _read_json_object(run_dir / FILE_REACTION_GRAPH)
    try:
        evidence = provider.validate(asset_file, graph)
    except contract_error as error:
        evidence = {
            "schema_version": "qc_asset_validation.v1",
            "ok": False,
            "checked": 0,
            "errors": [{"code": "asset_contract", "asset_id": None, "message": str(error)}],
            "warnings": [],
            "summary": {},
        }
    integrity = provider.verify_integrity(asset_file, run_dir=run_dir)
    verdict["evidence"] = _summarize_report(evidence)
    verdict["integrity"] = _summarize_report(integrity)
    codes: list[str] = []
    for part in (verdict["evidence"], verdict["integrity"]):
        for item in part["errors"]:
            code = str(item.get("code") or "")
            if code and code not in codes:
                codes.append(code)
    failed = not verdict["evidence"]["ok"] or not verdict["integrity"]["ok"]
    if recheck:
        try:
            report = provider.recheck(run_dir)
        except contract_error as error:
            verdict["recheck"] = {"status": "not_evaluated", "reason": str(error), "apply": False}
        else:
            verdict["recheck"] = {
                "schema_version": report.get("schema_version"),
                "status": report.get("status"),
                "checked": report.get("checked"),
                "recoverable": len(report.get("recoverable") or []),
                "unrecoverable": len(report.get("unrecoverable") or []),
                "apply": False,
            }
            if str(report.get("status")) == "no_recoverable_irc_asset":
                failed = True
                if "irc_unrecoverable" not in codes:
                    codes.append("irc_unrecoverable")
    verdict["blocking_codes"] = codes[:_MAX_LISTED_ERRORS]
    verdict["state"] = "failed" if failed else "passed"
    return verdict


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _file_artifact(runtime: "ServiceRuntime", path: Path, *, artifact_id: str, source: str, kind: str) -> dict[str, Any]:
    size: int | None = None
    file_sha256: str | None = None
    try:
        size = path.stat().st_size
        file_sha256 = _sha256_file(path)
    except OSError:
        # Present but unreadable right now: report the fact, never a made-up hash.
        size = None
    return {
        "artifact_id": artifact_id,
        "relative_path": _relative_to_root(runtime, path),
        "sha256": file_sha256,
        "size_bytes": size,
        "kind": kind,
        "source": source,
    }


def _artifacts(runtime: "ServiceRuntime", run_id: str, run_dir: Path, payload: Mapping[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Every artifact of a run as a reference: path + id + sha256, never content."""

    asset_filter = _optional_str(payload, "asset_id")
    obligation_filter = _optional_str(payload, "obligation_id")
    job_type_filter = _optional_str(payload, "job_type")
    max_artifacts = _DEFAULT_MAX_ARTIFACTS
    raw_limit = payload.get("max_artifacts")
    if raw_limit is not None:
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not (1 <= raw_limit <= _MAX_MAX_ARTIFACTS):
            raise _invalid(f"payload.max_artifacts must be an integer in 1..{_MAX_MAX_ARTIFACTS}")
        max_artifacts = int(raw_limit)
    items: list[dict[str, Any]] = []
    if asset_filter is None and obligation_filter is None and job_type_filter is None:
        try:
            top_level = sorted((entry for entry in run_dir.iterdir() if entry.is_file()), key=lambda entry: entry.name)
        except OSError:  # pragma: no cover - unreadable run directory
            top_level = []
        for entry in top_level:
            relative = entry.relative_to(run_dir).as_posix()
            items.append(
                _file_artifact(
                    runtime,
                    entry,
                    artifact_id=f"run:{run_id}:{relative}",
                    source="run",
                    kind="run_file",
                )
            )
    asset_payload = _read_json_object(run_dir / FILE_QC_ASSET) or {}
    assets = asset_payload.get("assets")
    for asset in assets if isinstance(assets, list) else []:
        if not isinstance(asset, Mapping):
            continue
        if asset_filter is not None and str(asset.get("asset_id")) != asset_filter:
            continue
        if obligation_filter is not None and str(asset.get("obligation_id")) != obligation_filter:
            continue
        if job_type_filter is not None and str(asset.get("job_type")) != job_type_filter:
            continue
        files = asset.get("files")
        for entry in files if isinstance(files, list) else []:
            if not isinstance(entry, Mapping):
                continue
            asset_path = str(entry.get("path") or "").replace("\\", "/")
            pure = PurePosixPath(asset_path)
            if not asset_path or pure.is_absolute() or ".." in pure.parts or any(":" in part for part in pure.parts):
                continue
            path = run_dir.joinpath(*pure.parts)
            if not _contained_in(path, run_dir):
                # A tampered reference must never make the port probe or hash a
                # file outside the run directory.
                continue
            present = path.is_file()
            item = _file_artifact(
                runtime,
                path,
                artifact_id=f"{asset.get('asset_id')}:{asset_path}",
                source="asset",
                kind=str(entry.get("kind") or ""),
            )
            item.update(
                {
                    "asset_path": asset_path,
                    "recorded_sha256": entry.get("sha256"),
                    "present": present,
                    "role": entry.get("role"),
                    "asset_id": asset.get("asset_id"),
                    "obligation_id": asset.get("obligation_id"),
                    "job_type": asset.get("job_type"),
                    "asset_status": asset.get("status"),
                    "execution_mode": asset.get("execution_mode"),
                }
            )
            if not present:
                item["sha256"] = None
                item["size_bytes"] = None
            items.append(item)
    if len(items) > max_artifacts:
        return items[:max_artifacts], True
    return items, False


# --------------------------------------------------------------------------
# mutation engine: request identity on top of the operation log
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Mutation:
    command_id: str
    attempt: int
    replayed: bool
    row: dict[str, Any] | None  # terminal operation row, or None while pending


def _request_rows(runtime: "ServiceRuntime", request_id: str, command: str) -> list[dict[str, Any]]:
    """The operation-log rows of one (request_id, command), by attempt."""

    lower = f"{_KEY_PREFIX}{request_id}:"
    upper = f"{_KEY_PREFIX}{request_id};"
    rows = runtime.db.query_all(
        "SELECT command_id, status, idempotency_key, expected_revision, payload_digest, error_json"
        " FROM operations WHERE idempotency_key >= ? AND idempotency_key < ?",
        (lower, upper),
    )
    found: list[dict[str, Any]] = []
    for row in rows:
        suffix = str(row["idempotency_key"])[len(lower):]
        row_command, _, attempt_text = suffix.rpartition(":")
        if row_command != command or not attempt_text.isdigit():
            continue
        found.append({**row, "attempt": int(attempt_text)})
    found.sort(key=lambda item: int(item["attempt"]))
    return found


def _resolve_attempt(rows: Sequence[Mapping[str, Any]], *, digest: str, request_id: str, command: str) -> tuple[int, int | None]:
    """``(attempt, stored_expected_revision)``: replay, re-attempt or fresh.

    ``stored_expected_revision`` is ``None`` for a fresh attempt / re-attempt
    (the current aggregate revision is used) and the recorded value for a
    replay (the service checks immutable fields).
    """

    if not rows:
        return 0, None
    latest = rows[-1]
    if str(latest["status"]) == "failed" and _is_transient_failure(_error_body(latest)):
        if str(latest["payload_digest"]) != digest:
            raise _conflict(request_id, command, latest["command_id"])
        return int(latest["attempt"]) + 1, None
    return int(latest["attempt"]), int(latest["expected_revision"])


def _await_operation(runtime: "ServiceRuntime", command_id: str, *, wait: bool, seconds: float) -> dict[str, Any] | None:
    """The terminal operation row, or ``None`` when still pending after ``seconds``."""

    if not wait:
        seconds = 0.0
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        row = runtime.db.get_operation(command_id)
        if row is not None and str(row["status"]) not in _IN_FLIGHT:
            return row
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        time.sleep(min(POLL_SECONDS, remaining))


def _execute_mutation(
    runtime: "ServiceRuntime",
    request: _Request,
    actor: Actor,
    *,
    command_type: str,
    run_id: str,
    service_payload: Mapping[str, Any],
    payload_schema: str,
    busy_check: bool,
    wait: bool,
    wait_seconds: float,
) -> _Mutation:
    """Send one port command through ``execute_command`` and wait for its outcome."""

    command = request.command
    digest = payload_digest(service_payload)
    rows = _request_rows(runtime, request.request_id, command)
    own_in_flight = bool(rows) and str(rows[-1]["status"]) in _IN_FLIGHT
    if busy_check and not own_in_flight:
        context = _load_run(runtime, run_id)
        latest = context.latest_execution
        if latest is not None and str(latest["status"]) in _IN_FLIGHT:
            raise _unavailable(
                "run_busy",
                f"run {run_id!r} is still executing; retry with the same request_id once it "
                "is finished or cancel it first",
                run_id=run_id,
                command_id=latest["command_id"],
            )
    attempt, stored_revision = _resolve_attempt(rows, digest=digest, request_id=request.request_id, command=command)
    key = f"{_KEY_PREFIX}{request.request_id}:{command}:{attempt}"
    command_id = "cp_" + sha256_hex(key.encode("utf-8"))[:32]
    revision = stored_revision if stored_revision is not None else runtime.db.current_revision("run", run_id)
    document = CommandRequest(
        command_id=command_id,
        command_type=command_type,
        aggregate_type="run",
        aggregate_id=run_id,
        expected_revision=revision,
        idempotency_key=key,
        # Service-level execution mode: the deterministic dry-run executor.
        # The port never submits ``real`` to the service.
        execution_mode="dry_run",
        payload=dict(service_payload),
        payload_schema=payload_schema,
        payload_digest=digest,
    )
    # A request whose latest attempt is a recorded, non-transient failure is a
    # replay.  The service's accept transaction repeats its own same-content
    # check and then re-raises that recorded failure; it is answered below from
    # the stored row so the replay says exactly what the first answer said.
    replaying_failure = (
        bool(rows)
        and stored_revision is not None
        and str(rows[-1]["status"]) == "failed"
        and str(rows[-1]["command_id"]) == command_id
    )
    try:
        result = execute_command(document, runtime=runtime, actor=actor)
    except CommandError as error:
        if str(error.code) in _SERVICE_ERROR_CONFLICT_CODES:
            # The service's own accept transaction detected that this request_id
            # is already bound to different content.
            existing = rows[-1]["command_id"] if rows else None
            raise _conflict(request.request_id, command, existing, **_cause(error)) from None
        if replaying_failure:
            stored = runtime.db.get_operation(command_id)
            if (
                stored is not None
                and str(stored["status"]) == "failed"
                and str(_error_body(stored).get("code") or "") == str(error.code)
            ):
                return _Mutation(command_id=command_id, attempt=attempt, replayed=True, row=stored)
        raise
    row = _await_operation(runtime, result.command_id, wait=wait, seconds=wait_seconds)
    return _Mutation(command_id=result.command_id, attempt=attempt, replayed=bool(result.replayed), row=row)


def _port_identity(key: Any) -> tuple[str, int] | None:
    """``(port command, attempt)`` of an operation-log idempotency key, if any."""

    text = str(key or "")
    if not text.startswith(_KEY_PREFIX):
        return None
    head, _, attempt_text = text[len(_KEY_PREFIX):].rpartition(":")
    _, _, port_command = head.rpartition(":")
    if port_command in COMMANDS and attempt_text.isdigit():
        return port_command, int(attempt_text)
    return None


def _command_view(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    view: dict[str, Any] = {
        "command_id": row["command_id"],
        "command_type": row["command_type"],
        "status": row["status"],
        "execution_mode": row.get("execution_mode"),
        "expected_revision": row.get("expected_revision"),
        "event_seq": row.get("event_seq"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }
    identity = _port_identity(row.get("idempotency_key"))
    if identity is not None:
        view["command"], view["attempt"] = identity
    return view


def _common_state(runtime: "ServiceRuntime", context: _RunContext) -> dict[str, Any]:
    cancel_requested, cancel_requested_at = _cancel_state(runtime, context.run_id, context)
    return {
        "run_id": context.run_id,
        "state": _run_state(context),
        "run": _run_view(runtime, context) if context.run_row is not None else None,
        "cancel_requested": cancel_requested,
        "cancel_requested_at": cancel_requested_at,
    }


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def _list_commands(context: _RunContext) -> list[dict[str, Any]]:
    """The run's execution / cancellation operations, oldest first."""

    views: list[dict[str, Any]] = []
    for row in context.operations:
        if str(row["command_type"]) not in EXECUTION_COMMAND_TYPES + (CANCEL_COMMAND_TYPE,):
            continue
        view = _command_view(row)
        assert view is not None  # noqa: S101 - the row is a mapping
        views.append(view)
    return views


def _known_run(runtime: "ServiceRuntime", run_id: str) -> _RunContext:
    context = _load_run(runtime, run_id)
    if not context.known:
        raise _not_found(f"run {run_id!r} does not exist", run_id=run_id)
    return context


def _status(runtime: "ServiceRuntime", request: _Request, payload: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _target_run_id(payload, request)
    context = _known_run(runtime, run_id)
    state = _run_state(context)
    verdict = _validation(
        default_provider(),
        context.run_dir,
        state=state,
        recheck=_optional_bool(payload, "recheck"),
    )
    assets = _asset_index(context.run_dir)
    data = {
        "schema_version": STATUS_SCHEMA,
        "protocol_version": PROTOCOL_VERSION,
        "provider": PROVIDER_ID,
        "read_only": True,
        "replayed": False,
        **_common_state(runtime, context),
        "execution": _command_view(context.latest_execution),
        "commands": _list_commands(context),
        "assets": assets["assets"] if assets is not None else [],
        "validation_state": verdict["state"],
        "validation": verdict,
    }
    return data


def _collect(runtime: "ServiceRuntime", request: _Request, payload: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _target_run_id(payload, request)
    context = _known_run(runtime, run_id)
    run_dir = context.run_dir
    if run_dir is None:
        raise _not_found(
            f"run {run_id!r} has no recorded run directory to collect from",
            run_id=run_id,
        )
    state = _run_state(context)
    artifacts, truncated = _artifacts(runtime, run_id, run_dir, payload)
    verdict = _validation(default_provider(), run_dir, state=state, recheck=_optional_bool(payload, "recheck"))
    data = {
        "schema_version": COLLECTION_SCHEMA,
        "protocol_version": PROTOCOL_VERSION,
        "provider": PROVIDER_ID,
        "read_only": True,
        "replayed": False,
        "run_id": run_id,
        "state": state,
        "run_dir": _relative_to_root(runtime, run_dir),
        "content_included": False,
        "artifact_count": len(artifacts),
        "truncated": truncated,
        "artifacts": artifacts,
        "validation_state": verdict["state"],
        "validation": verdict,
        "note": (
            "artifacts are passed by reference (relative_path + artifact_id + sha256); no "
            "file content is copied into this envelope"
        ),
    }
    if verdict["state"] == "failed":
        raise _validation_failed(
            f"the RPH-C validation of run {run_id!r} failed; the artifacts are listed for "
            "analysis and an automatic retry is forbidden",
            verdict=verdict,
            data=data,
            run_id=run_id,
        )
    return data


def _read_graph_file(path: Path, *, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise _invalid(f"cannot read {label} {path}: {error}") from None
    except ValueError as error:
        raise _invalid(f"{label} {path} is not valid JSON: {error}") from None
    if not isinstance(value, dict):
        raise _invalid(f"{label} {path} must contain a JSON object")
    return value


def _load_graph(runtime: "ServiceRuntime", payload: Mapping[str, Any], run_dir: Path) -> dict[str, Any]:
    inline = payload.get("graph")
    if inline is not None:
        if not isinstance(inline, Mapping):
            raise _invalid("payload.graph must be a JSON object (a reaction_graph.v1 document)")
        return dict(inline)
    reference = _optional_str(payload, "graph_path")
    if reference is not None:
        path = _under_root(runtime, reference, kind="graph_path")
        if not path.is_file():
            raise _not_found(
                f"payload.graph_path does not exist: {_relative_to_root(runtime, path) or reference}"
            )
        return _read_graph_file(path, label="payload.graph_path")
    recorded = run_dir / FILE_REACTION_GRAPH
    if recorded.is_file():
        return _read_graph_file(recorded, label="the recorded reaction_graph.v1.json")
    raise _invalid(
        "payload.graph (object) or payload.graph_path is required: no reaction_graph.v1.json "
        "is recorded in the run directory"
    )


def _dependency_closure(
    selected: Sequence[Mapping[str, Any]],
    planned: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return *selected* plus its transitive upstream obligations (rule A3).

    A capability names one job type at one level, but that job is only
    dispatchable when its upstream obligations are either already done in the
    run directory or present in the same submitted batch (the runner's
    dependency gate).  Submitting the bare job type made ``qc.ts_opt@L2`` and
    ``qc.irc@L2`` succeed with zero dispatched obligations -- a silent no-op.
    Pulling the closed upstream set into one deterministic batch (the planner's
    topological order is preserved) makes such a capability a real request;
    an explicit ``payload.obligations`` list is a caller's literal instruction
    and is never expanded.
    """

    by_id = {
        str(item.get("obligation_id")): item
        for item in planned
        if isinstance(item, Mapping) and item.get("obligation_id")
    }
    keep = {
        str(item.get("obligation_id"))
        for item in selected
        if isinstance(item, Mapping) and item.get("obligation_id")
    }
    stack = list(keep)
    while stack:
        current = by_id.get(stack.pop())
        if current is None:
            continue
        for dependency in current.get("depends_on") or []:
            dependency_id = str(dependency)
            if dependency_id in by_id and dependency_id not in keep:
                keep.add(dependency_id)
                stack.append(dependency_id)
    return [
        dict(item)
        for item in planned
        if isinstance(item, Mapping) and str(item.get("obligation_id")) in keep
    ]


def _explicit_obligations(value: Any, capability: Capability) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _invalid("payload.obligations must be a list of obligation objects when provided")
    obligations: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise _invalid(f"payload.obligations[{index}] must be an object")
        missing = [key for key in _OBLIGATION_REQUIRED_KEYS if key not in item]
        if missing:
            raise _invalid(f"payload.obligations[{index}] is missing required keys: {missing}")
        if str(item.get("job_type")) != capability.job_type or str(item.get("level")) != capability.level:
            raise _invalid(
                f"payload.obligations[{index}] is a {item.get('job_type')!r}/{item.get('level')!r} job "
                f"but capability {capability.capability_id!r} is {capability.job_type!r}@{capability.level!r}"
            )
        obligations.append(dict(item))
    return obligations


def _resolve_run_dir(
    runtime: "ServiceRuntime",
    request: _Request,
    payload: Mapping[str, Any],
    *,
    run_id: str,
    mode: str,
    resume: bool,
    context: _RunContext,
) -> Path:
    requested = _optional_str(payload, "run_dir")
    if requested is not None:
        run_dir = _under_root(runtime, requested, kind="run_dir")
        relative = _relative_to_root(runtime, run_dir) or requested
    elif context.run_dir is not None:
        run_dir = context.run_dir
        relative = _relative_to_root(runtime, run_dir)
    else:
        run_dir = runtime.config.runs_dir / run_id
        relative = _relative_to_root(runtime, run_dir)
    needs_assets = mode == "offline-replay" or resume
    if not needs_assets:
        return run_dir
    if requested is None and not resume:
        raise _invalid(
            "payload.run_dir is required for offline-replay: it names the existing run "
            "directory to replay"
        )
    if not (run_dir / FILE_QC_ASSET).is_file():
        raise _not_found(
            f"no run directory with a {FILE_QC_ASSET} to replay at {relative!r}",
            run_id=run_id,
            run_dir=relative,
        )
    return run_dir


def _replays_recorded_attempt(runtime: "ServiceRuntime", request_id: str, command: str) -> bool:
    """True when this request's latest attempt cannot dispatch anything.

    That is the case when the latest attempt is terminal and not transient (the
    service replays its recorded outcome, or refuses different content with a
    conflict) or is still this request's own job in flight.
    """

    rows = _request_rows(runtime, request_id, command)
    if not rows:
        return False
    status = str(rows[-1]["status"])
    if status == "succeeded" or status in _IN_FLIGHT:
        return True
    return status == "failed" and not _is_transient_failure(_error_body(rows[-1]))


def _submit(runtime: "ServiceRuntime", request: _Request, actor: Actor, *, resume: bool, wait: bool, wait_seconds: float, cancel_on_timeout: bool) -> dict[str, Any]:
    command = request.command
    payload = request.payload
    capability_id = _required_str(payload, "capability_id")
    protocol_version = payload.get("protocol_version", PROTOCOL_VERSION)
    if not isinstance(protocol_version, str):
        raise _invalid("payload.protocol_version must be a string when provided")
    # Static routing: exactly one provider, or a contract error.  No fallback.
    provider = provider_for(capability_id, protocol_version)
    capability = declared_capability(capability_id)
    if capability is None:
        raise _unknown_capability(
            capability_id,
            reason="well-formed but not declared by the rph-c registry for this configuration",
        )
    mode = payload.get("execution_mode", "offline-replay" if resume else None)
    if mode is None:
        raise _invalid(
            "payload.execution_mode is required for submit (offline-replay or dry_run)"
        )
    if not isinstance(mode, str):
        raise _invalid("payload.execution_mode must be a string")
    if mode not in ACCEPTED_EXECUTION_MODES:
        if mode == "real":
            raise _mode_refused(capability_id, compute_enabled=runtime.config.compute_enabled)
        raise _invalid(
            f"payload.execution_mode must be one of {list(ACCEPTED_EXECUTION_MODES)}",
            execution_mode=mode,
        )
    preparation = None
    if "preparation" in payload:
        from rph_service.preparation_compute import CAPABILITY_ID, PreparationMinimum

        if capability_id != CAPABILITY_ID or mode != ("offline-replay" if resume else "dry_run"):
            raise _invalid(f"Preparation minima require {CAPABILITY_ID}, with dry_run submit or offline-replay resume")
        conflicts = set(payload) & {"graph", "graph_path", "obligations", "run_dir", "project_id", "reaction_id"}
        if conflicts:
            raise _invalid(f"payload.preparation derives these fields: {sorted(conflicts)}")
        preparation = PreparationMinimum.from_payload(payload["preparation"])
        run_id = preparation.run_id
        if payload.get("run_id") not in (None, run_id):
            raise _invalid("payload.run_id differs from the selected Preparation minimum's run", run_id=run_id)
    else:
        run_id = _target_run_id(payload, request)
    context = _load_run(runtime, run_id)
    run_dir = _resolve_run_dir(runtime, request, payload, run_id=run_id, mode=mode, resume=resume, context=context)
    # A replay / resume never touches a run whose recorded verdict is a science
    # failure: the assets are preserved for analysis and no retry is attempted.
    # The check only guards attempts that can dispatch: a replay (the latest
    # attempt of this request is already terminal, or still its own in flight)
    # dispatches nothing -- the service replays the recorded outcome or refuses
    # the conflicting content -- and answers with the recorded outcome.
    if not _replays_recorded_attempt(runtime, request.request_id, command) and (run_dir / FILE_QC_ASSET).is_file():
        verdict = _validation(provider, run_dir, state="complete", recheck=True)
        if verdict["state"] == "failed":
            raise _validation_failed(
                f"run {run_id!r} failed the RPH-C validation; {command} dispatched nothing "
                "and an automatic retry is forbidden",
                verdict=verdict,
                run_id=run_id,
                capability_id=capability_id,
            )
    provenance = None
    if preparation is None:
        graph = _load_graph(runtime, payload, run_dir)
    else:
        graph, provenance = preparation.project(runtime)
    job_spec = _optional_str(payload, "job_spec")
    if job_spec is not None and job_spec not in capability.job_specs:
        raise _invalid(
            f"payload.job_spec {job_spec!r} is not one of the job specs of {capability_id!r}",
            job_specs=list(capability.job_specs),
        )
    explicit = payload.get("obligations")
    if explicit is not None:
        obligations = _explicit_obligations(explicit, capability)
    else:
        contract_error = _contract_error_class()
        try:
            planned = provider.plan(graph, capability.level)
        except (ComputePortError, WriteForbidden, DataRootBusy, CommandError):
            raise
        except contract_error as error:
            raise _invalid(f"the reaction graph was rejected by RPH-C: {error}") from None
        except Exception as error:  # noqa: BLE001 - a failing provider is a program error
            raise _internal(
                f"provider {provider.provider_id} failed to plan {capability_id}: "
                f"{type(error).__name__}: {error}",
                provider=provider.provider_id,
                capability_id=capability_id,
            ) from error
        selected = [
            dict(item)
            for item in planned
            if isinstance(item, Mapping)
            and str(item.get("job_type")) == capability.job_type
            and (job_spec is None or str(item.get("job_spec")) == job_spec)
        ]
        # A capability is a job type, not a whole plan: include the upstream
        # closure so the runner's dependency gate can actually dispatch it.
        obligations = _dependency_closure(selected, planned)
        if not obligations:
            raise _invalid(
                "the capability plans no obligations for this graph (nothing would be computed)",
                capability_id=capability_id,
                planned=len(planned),
            )
    digest = canonical_digest(payload)
    service_payload: dict[str, Any] = {
        "graph": graph,
        "profile": capability.level,
        "obligations": obligations,
        "out_dir": _relative_to_root(runtime, run_dir),
        "compute_port": {
            "schema_version": REQUEST_SCHEMA,
            "protocol_version": protocol_version,
            "request_id": request.request_id,
            "command": command,
            "capability_id": capability_id,
            "execution_mode": mode,
            "payload_digest": digest,
            "payload": payload,
        },
    }
    resources = _optional_mapping(payload, "resources")
    if resources is not None:
        service_payload["resources"] = resources
    prior_dirs = _optional_str_list(payload, "prior_dirs")
    if prior_dirs is not None:
        service_payload["prior_dirs"] = [
            _relative_to_root(runtime, _under_root(runtime, value, kind="prior_dirs")) or value
            for value in prior_dirs
        ]
    for key in ("project_id", "reaction_id"):
        value = _optional_str(payload, key)
        if value is not None:
            service_payload[key] = value
    if preparation is not None:
        service_payload["project_id"] = preparation.scope.project_id
        service_payload["reaction_id"] = preparation.scope.reaction_id
        service_payload["compute_port"]["preparation"] = provenance
    command_type = "qc.resume" if (resume or mode == "offline-replay") else "qc.run"
    mutation = _execute_mutation(
        runtime,
        request,
        actor,
        command_type=command_type,
        run_id=run_id,
        service_payload=service_payload,
        payload_schema=REQUEST_SCHEMA,
        busy_check=True,
        wait=wait,
        wait_seconds=wait_seconds,
    )
    timed_out = False
    if mutation.row is None and cancel_on_timeout and wait:
        # An in-process invocation cannot leave a job running behind it: issue
        # a real cooperative cancellation request (the same ``qc.cancel``
        # machinery, recorded like any cancel) and report the state it reaches.
        timed_out = True
        _cancel(
            runtime,
            _Request(
                command="cancel",
                request_id=f"{request.request_id}.timeout",
                supplied_request_id=True,
                payload={"run_id": run_id, "reason": "the in-process wait budget expired"},
                wait_seconds=None,
            ),
            actor,
            wait=True,
            wait_seconds=GRACE_SECONDS,
        )
        mutation = _Mutation(
            command_id=mutation.command_id,
            attempt=mutation.attempt,
            replayed=mutation.replayed,
            row=_await_operation(runtime, mutation.command_id, wait=True, seconds=GRACE_SECONDS),
        )
    context = _load_run(runtime, run_id)
    state_data: dict[str, Any] = {
        "schema_version": SUBMISSION_SCHEMA,
        "protocol_version": PROTOCOL_VERSION,
        "provider": provider.provider_id,
        "capability_id": capability_id,
        "level": capability.level,
        "job_type": capability.job_type,
        "execution_mode": mode,
        "service_command": command_type,
        "request": {"payload_digest": digest, "digest_algorithm": DIGEST_ALGORITHM},
        "replayed": mutation.replayed,
        "attempt": mutation.attempt,
        "timed_out": timed_out,
        "pending": mutation.row is None,
        **_common_state(runtime, context),
        "command": _command_view(mutation.row)
        or {"command": command, "attempt": mutation.attempt, "command_id": mutation.command_id, "status": "running"},
        "poll": None,
    }
    if provenance is not None:
        state_data["preparation"] = provenance
    row = mutation.row
    if row is None:
        state_data["poll"] = {"command": "status", "payload": {"run_id": run_id}}
        state_data["validation_state"] = "not_evaluated"
        state_data["validation"] = {"state": "not_evaluated", "reason": "run_is_executing", "blocking_codes": []}
        if timed_out:
            state_data["note"] = (
                "the wait budget expired; a cooperative cancellation was requested and the "
                "job was still running when this invocation had to return"
            )
        return state_data
    if str(row["status"]) == "failed":
        body = _error_body(row)
        code = str(body.get("code") or "internal_error")
        if code in ("cancelled", "interrupted"):
            # A terminal run state, not a protocol error: the command reports it
            # (a replay reports the recorded outcome, unchanged).
            state_data["outcome_error"] = body
            verdict = _validation(provider, context.run_dir, state=state_data["state"])
            state_data["validation_state"] = verdict["state"]
            state_data["validation"] = verdict
            if code == "interrupted":
                state_data["note"] = (
                    "a service restart interrupted this job and it was not re-executed "
                    "(rule C-5); resume the run with a new request_id"
                )
            return state_data
        details = {key: value for key, value in body.items() if key not in ("code", "message")}
        port_error = _translate_command_error(
            CommandError(code, str(body.get("message") or "the job failed"), details=details)
        )
        # The error envelope still carries what happened to the run.
        port_error.data = state_data
        raise port_error from None
    result = _result_body(row)
    counts = result.get("counts") if isinstance(result.get("counts"), Mapping) else {}
    state_data["counts"] = dict(counts)
    state_data["result"] = {name: result.get(name) for name in ("run_id", "profile", "executor", "status", "completed", "total", "resume") if name in result}
    verdict = _validation(provider, context.run_dir, state=state_data["state"])
    state_data["validation_state"] = verdict["state"]
    state_data["validation"] = verdict
    if verdict["state"] == "failed" and not mutation.replayed:
        # A replay answers with the recorded outcome; the current verdict is
        # still reported as data so the caller sees that the run changed.
        raise _validation_failed(
            f"run {run_id!r} finished but failed the RPH-C validation; an automatic retry "
            "is forbidden",
            verdict=verdict,
            data=state_data,
            run_id=run_id,
            capability_id=capability_id,
        )
    return state_data


def _cancel(runtime: "ServiceRuntime", request: _Request, actor: Actor, *, wait: bool, wait_seconds: float) -> dict[str, Any]:
    payload = request.payload
    run_id = _target_run_id(payload, request)
    context = _known_run(runtime, run_id)
    reason = _optional_str(payload, "reason")
    if reason is not None and len(reason) > 512:
        raise _invalid("payload.reason must be at most 512 characters")
    command_ids = _optional_str_list(payload, "command_ids")
    service_payload: dict[str, Any] = {
        "compute_port": {
            "schema_version": REQUEST_SCHEMA,
            "protocol_version": PROTOCOL_VERSION,
            "request_id": request.request_id,
            "command": request.command,
            "payload_digest": canonical_digest(payload),
            "payload": payload,
        },
        "reason": reason,
        "command_ids": command_ids,
    }
    mutation = _execute_mutation(
        runtime,
        request,
        actor,
        command_type=CANCEL_COMMAND_TYPE,
        run_id=run_id,
        service_payload=service_payload,
        payload_schema="rph.compute.cancel.v1",
        busy_check=False,
        wait=wait,
        wait_seconds=wait_seconds,
    )
    context = _load_run(runtime, run_id)
    data: dict[str, Any] = {
        "schema_version": CANCELLATION_SCHEMA,
        "protocol_version": PROTOCOL_VERSION,
        "provider": PROVIDER_ID,
        "replayed": mutation.replayed,
        "attempt": mutation.attempt,
        "pending": mutation.row is None,
        **_common_state(runtime, context),
        "command": _command_view(mutation.row),
        "requested": None,
        "cancelled_commands": [],
        "in_flight_may_complete": True,
        "note": (
            "cancellation is cooperative: the running obligation is allowed to finish and no "
            "subsequent obligation is dispatched; cancel_requested is not cancelled and "
            "nothing is killed"
        ),
    }
    if mutation.row is None:
        data["poll"] = {"command": "status", "payload": {"run_id": run_id}}
        return data
    if str(mutation.row["status"]) == "failed":
        body = _error_body(mutation.row)
        details = {key: value for key, value in body.items() if key not in ("code", "message")}
        port_error = _translate_command_error(
            CommandError(
                str(body.get("code") or "internal_error"),
                str(body.get("message") or "the cancellation request failed"),
                details=details,
            )
        )
        port_error.data = data
        raise port_error from None
    result = _result_body(mutation.row)
    data["requested"] = bool(result.get("cancel_requested"))
    data["cancelled_commands"] = [str(item) for item in result.get("cancelled_commands") or []]
    return data


# --------------------------------------------------------------------------
# the one entry point (CLI and HTTP route call the same function)
# --------------------------------------------------------------------------


def _authenticate(actor: Any) -> Actor:
    resolved = actor() if callable(actor) else actor
    if not isinstance(resolved, Actor) or not resolved.actor_id:
        raise ComputePortError(
            "unauthenticated",
            "an authenticated actor is required at the compute boundary (rule C3)",
            exit_code=EXIT_CONTRACT_ERROR,
        )
    return resolved


def _dispatch(
    runtime: "ServiceRuntime | None",
    request: _Request,
    *,
    actor: Any,
    wait: bool,
    wait_seconds: float | None,
    cancel_on_timeout: bool,
) -> dict[str, Any]:
    command = request.command
    payload = request.payload
    if runtime is not None:
        # Behind a live service every route needs a credential (rule C3), the
        # read-only registry included; the bare CLI reads only the repository
        # configuration and passes no runtime for ``capabilities``.
        resolved_actor = _authenticate(actor)
    if command == "capabilities":
        _check_payload_keys(command, payload)
        document = capabilities_document(
            protocol_version=payload.get("protocol_version", PROTOCOL_VERSION),
            capability_id=_optional_str(payload, "capability_id"),
        )
        return _envelope(command, request.request_id, data=document)
    if runtime is None:
        raise _internal(f"command {command!r} needs a service runtime")
    _check_payload_keys(command, payload)
    seconds = request.wait_seconds if request.wait_seconds is not None else DEFAULT_WAIT_SECONDS
    if wait_seconds is not None:
        seconds = max(0.0, min(float(wait_seconds), _MAX_EXPLICIT_WAIT_SECONDS))
    if command == "status":
        return _envelope(command, request.request_id, data=_status(runtime, request, payload))
    if command == "collect":
        return _envelope(command, request.request_id, data=_collect(runtime, request, payload))
    if command in ("submit", "resume"):
        data = _submit(
            runtime,
            request,
            resolved_actor,
            resume=command == "resume",
            wait=wait,
            wait_seconds=seconds,
            cancel_on_timeout=cancel_on_timeout,
        )
        return _envelope(command, request.request_id, data=data)
    data = _cancel(runtime, request, resolved_actor, wait=wait, wait_seconds=seconds)
    return _envelope(command, request.request_id, data=data)


def handle(
    runtime: "ServiceRuntime | None",
    document: Any,
    *,
    actor: Any = None,
    wait: bool = True,
    wait_seconds: float | None = None,
    cancel_on_timeout: bool = False,
) -> dict[str, Any]:
    """Execute one ComputePort request and return its envelope (never raises).

    ``runtime`` is required for every command but ``capabilities``.  ``actor``
    is the authenticated :class:`~rph_service.identity.Actor` or a zero-argument
    callable that resolves it (the HTTP route passes its credential lookup, so
    an authentication failure is reported in the same envelope).
    """

    request: _Request | None = None
    try:
        request = _parse_document(document)
        return _dispatch(
            runtime,
            request,
            actor=actor,
            wait=wait,
            wait_seconds=wait_seconds,
            cancel_on_timeout=cancel_on_timeout,
        )
    except Exception as error:  # noqa: BLE001 - the port boundary answers with an envelope
        command = request.command if request is not None else _command_hint(document)
        request_id = request.request_id if request is not None else _request_id_hint(document)
        return failure_envelope(command, request_id, error)
