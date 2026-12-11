"""``rph-compute`` -- the ComputePort command line (six commands, exit codes 0-5).

The CLI is a thin argv adapter over :mod:`rph_service.compute_port`: it calls
the **same** public function the HTTP route calls
(:func:`rph_service.compute_port.handle`), in-process.  It has no request
store of its own (request identity lives in the service operation log) and
never starts another CLI or a subprocess.

Discipline
----------
* ``--json`` prints exactly ONE line (the envelope) to stdout; every log line,
  diagnostic and traceback goes to stderr.  Without ``--json`` the same
  envelope is printed as human-readable text on stdout.  A usage error (unknown
  command or option) is class 2 and is printed the same way, also when the real
  process calls ``main()`` without arguments.  The two conventional exceptions
  are ``--help`` and ``--version``: argparse prints its own text and exits 0.
* Exit codes are the ComputePort classes: ``0`` command handled (never "the
  science passed"), ``1`` program error, ``2`` contract / parameter error,
  ``3`` science validation failed (retry forbidden), ``4`` transient external
  failure (retry with the same request_id), ``5`` retired-writer write
  forbidden.
* A write command (``submit`` / ``resume`` / ``cancel``) runs as a short-lived
  single writer: it must own the data-root instance lock (rule C1).  While a
  live ``rph-serve`` owns the data root the port answers exit ``4`` and the
  caller uses ``POST /api/rph/v1/compute`` instead.  ``status`` / ``collect``
  are read-only and open the service state without the lock; ``capabilities``
  needs no data root at all.
* The actor comes from a credential (``--token``, rule C3); a missing or invalid
  token is exit ``2`` (``unauthenticated``), never a fabricated subject.  The
  credential is checked **before** a write command takes the lock, and a data
  root without service state is refused without being created (create the
  state with ``rph-serve credential create``).
* Taking the lock of a data root whose previous writer died runs the rule-C-5
  restart recovery first: commands the dead process left ``accepted`` /
  ``running`` are recorded ``failed`` / ``interrupted`` and are never
  re-executed (logged on stderr; a later ``status`` shows the state).
* Without ``--data-root`` / ``--config`` the configured default data root is
  used (as ``rph-serve`` does); a write command names it on stderr.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rph_service import SERVICE_VERSION
from rph_service import compute_port
from rph_service.compute_port import ComputePortError
from rph_service.config import ServiceConfig, ServiceConfigError, load_config

__all__ = ["build_parser", "main"]

LOGGER = logging.getLogger("rph_service.compute_cli")

#: Default wait budget of one in-process write command (seconds).  When it
#: expires the CLI requests a cooperative cancellation, because an in-process
#: invocation cannot leave a job running behind it.
DEFAULT_TIMEOUT_SECONDS = 600.0

#: payload key -> argparse destination of the explicit ``submit`` / ``resume``
#: payload options (mutually exclusive with ``--payload``).
_PAYLOAD_OPTIONS: Mapping[str, str] = {
    "capability_id": "capability_id",
    "protocol_version": "protocol_version",
    "execution_mode": "execution_mode",
    "graph": "graph",
    "graph_path": "graph_path",
    "run_dir": "run_dir",
    "run_id": "run_id",
    "job_spec": "job_spec",
    "obligations": "obligations",
    "resources": "resources",
    "prior_dirs": "prior_dir",
    "project_id": "project_id",
    "reaction_id": "reaction_id",
}


class _ArgumentError(Exception):
    """argparse-level usage error (reported as exit class 2, with an envelope)."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # noqa: D401 - argparse hook
        raise _ArgumentError(message)


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------


def _add_common(parser: argparse.ArgumentParser) -> None:
    """Options accepted before or after the subcommand.

    ``default=SUPPRESS`` keeps a subparser from overwriting a value the main
    parser already parsed (``rph-compute --json status`` and
    ``rph-compute status --json`` are the same invocation).
    """

    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print exactly one envelope line on stdout (logs go to stderr)",
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=argparse.SUPPRESS,
        help="service data root (default: the repository service configuration)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=argparse.SUPPRESS,
        help="service TOML file (default: config/service.toml when present)",
    )
    parser.add_argument(
        "--token",
        default=argparse.SUPPRESS,
        help=(
            "agent/human bearer token (create one with `rph-serve credential create`); "
            "write --token=<value> when the token starts with '-'"
        ),
    )


def _add_target(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--request-id", default=None, help="identity of this compute request")
    parser.add_argument(
        "--run-id",
        default=None,
        help="target run (default: the run named by --request-id)",
    )


def _add_recheck(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--recheck",
        action="store_true",
        help="also report the read-only RPH-C IRC recheck verdict",
    )


def _add_write(parser: argparse.ArgumentParser) -> None:
    _add_target(parser)
    parser.add_argument(
        "--payload",
        type=Path,
        default=None,
        help="JSON file holding the whole payload (exclusive with the explicit options)",
    )
    parser.add_argument("--capability-id", default=None, help="e.g. qc.geometry_opt@L2")
    parser.add_argument(
        "--protocol-version",
        default=None,
        help=f"ComputePort protocol version (default {compute_port.PROTOCOL_VERSION})",
    )
    parser.add_argument("--execution-mode", default=None, help="offline-replay or dry_run")
    parser.add_argument("--graph", type=Path, default=None, help="local reaction_graph.v1 JSON file")
    parser.add_argument("--graph-path", default=None, help="reaction graph path relative to the data root")
    parser.add_argument("--run-dir", default=None, help="run directory relative to the data root")
    parser.add_argument("--job-spec", default=None, help="restrict to one job spec of the capability")
    parser.add_argument("--obligations", type=Path, default=None, help="local JSON file with explicit obligations")
    parser.add_argument("--resources", default=None, help="resource plan as a JSON object")
    parser.add_argument(
        "--prior-dir",
        action="append",
        default=None,
        help="upstream level directory relative to the data root (repeatable)",
    )
    parser.add_argument("--project-id", default=None)
    parser.add_argument("--reaction-id", default=None)
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="seconds to wait for the job (default 600); expiry requests a cooperative cancellation",
    )


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    _add_common(common)
    parser = _ArgumentParser(
        prog="rph-compute",
        description=(
            "ComputePort: the six compute commands of the RPH Service control plane "
            "(capabilities, status, collect, submit, resume, cancel). Offline replay and "
            "dry run only -- never real QC."
        ),
        epilog=(
            "A write command authenticates first (--token), then takes the data-root "
            "instance lock; on a root whose previous writer died it records the "
            "interrupted commands as failed (rule C-5, nothing is re-executed). "
            "--json prints exactly one envelope line on stdout, also for a usage error."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"rph-compute {SERVICE_VERSION} (ComputePort protocol {compute_port.PROTOCOL_VERSION})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    capabilities = subparsers.add_parser(
        "capabilities", parents=[common], help="read-only capability registry (no data root needed)"
    )
    capabilities.add_argument("--protocol-version", default=None)
    capabilities.add_argument("--capability-id", default=None, help="return one capability entry")

    status = subparsers.add_parser(
        "status", parents=[common], help="read-only run state, cancel state and validation verdict"
    )
    _add_target(status)
    _add_recheck(status)

    collect = subparsers.add_parser(
        "collect", parents=[common], help="artifact references (path + id + sha256; never content)"
    )
    _add_target(collect)
    _add_recheck(collect)
    collect.add_argument("--asset-id", default=None, help="only the files of one asset")
    collect.add_argument("--obligation-id", default=None, help="only the files of one obligation")
    collect.add_argument("--job-type", default=None, help="only the files of one job type")
    collect.add_argument("--max-artifacts", type=int, default=None, help="bound the artifact list")

    submit = subparsers.add_parser(
        "submit", parents=[common], help="offline-replay of a run directory or an RPH-C dry run"
    )
    _add_write(submit)

    resume = subparsers.add_parser(
        "resume", parents=[common], help="continue an existing run (done attempts are reused)"
    )
    _add_write(resume)

    cancel = subparsers.add_parser(
        "cancel", parents=[common], help="request a cooperative cancellation (nothing is killed)"
    )
    _add_target(cancel)
    cancel.add_argument("--reason", default=None, help="why the cancellation is requested")
    cancel.add_argument(
        "--command-id",
        action="append",
        default=None,
        help="explicit service command id to cancel (repeatable)",
    )
    cancel.add_argument("--timeout", type=float, default=60.0, help="seconds to wait (default 60)")
    return parser


# --------------------------------------------------------------------------
# document helpers
# --------------------------------------------------------------------------


def _invalid(message: str) -> ComputePortError:
    return ComputePortError("invalid_request", message, exit_code=compute_port.EXIT_CONTRACT_ERROR)


def _read_json_file(path: Path, *, label: str, expect: type) -> Any:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as error:
        raise _invalid(f"cannot read {label} {path}: {error}") from None
    except ValueError as error:
        raise _invalid(f"{label} {path} is not valid JSON: {error}") from None
    if not isinstance(value, expect):
        raise _invalid(f"{label} {path} must contain a JSON {'object' if expect is dict else 'array'}")
    return value


def _submit_payload(args: argparse.Namespace) -> dict[str, Any]:
    payload_file = getattr(args, "payload", None)
    given = {
        key: getattr(args, dest, None)
        for key, dest in _PAYLOAD_OPTIONS.items()
        if getattr(args, dest, None) is not None
    }
    if payload_file is not None:
        if given:
            raise _invalid(
                f"--payload cannot be combined with the explicit payload options ({sorted(given)})"
            )
        return dict(_read_json_file(payload_file, label="--payload", expect=dict))
    payload = dict(given)
    if "graph" in payload:
        payload["graph"] = _read_json_file(Path(payload["graph"]), label="--graph", expect=dict)
    if "obligations" in payload:
        payload["obligations"] = _read_json_file(Path(payload["obligations"]), label="--obligations", expect=list)
    if "resources" in payload:
        try:
            payload["resources"] = json.loads(payload["resources"])
        except ValueError as error:
            raise _invalid(f"--resources is not valid JSON: {error}") from None
    return payload


def _document(args: argparse.Namespace) -> dict[str, Any]:
    command = str(args.command)
    payload: dict[str, Any] = {}
    if command == "capabilities":
        for name in ("protocol_version", "capability_id"):
            value = getattr(args, name, None)
            if value is not None:
                payload[name] = value
    elif command == "status":
        payload = _target_payload(args)
        if getattr(args, "recheck", False):
            payload["recheck"] = True
    elif command == "collect":
        payload = _target_payload(args)
        for name in ("asset_id", "obligation_id", "job_type", "max_artifacts"):
            value = getattr(args, name, None)
            if value is not None:
                payload[name] = value
        if getattr(args, "recheck", False):
            payload["recheck"] = True
    elif command in ("submit", "resume"):
        payload = _submit_payload(args)
    else:  # cancel
        payload = _target_payload(args)
        reason = getattr(args, "reason", None)
        if reason is not None:
            payload["reason"] = reason
        command_ids = getattr(args, "command_id", None)
        if command_ids:
            payload["command_ids"] = list(command_ids)
    document: dict[str, Any] = {"command": command}
    request_id = getattr(args, "request_id", None)
    if request_id is not None:
        document["request_id"] = request_id
    if payload:
        document["payload"] = payload
    return document


def _target_payload(args: argparse.Namespace) -> dict[str, Any]:
    run_id = getattr(args, "run_id", None)
    return {"run_id": run_id} if run_id is not None else {}


# --------------------------------------------------------------------------
# runtime + output
# --------------------------------------------------------------------------


def _load_service_config(args: argparse.Namespace) -> ServiceConfig:
    try:
        return load_config(
            config_path=getattr(args, "config", None),
            data_root=getattr(args, "data_root", None),
        )
    except ServiceConfigError as error:
        raise _invalid(f"service configuration error: {error}") from None


def _open_runtime(args: argparse.Namespace):
    """Open the service state **without** the instance lock and without recovery.

    A data root that has no service state is refused and never created: a
    token cannot exist there, so no command has any business creating it (the
    service state is created by ``rph-serve credential create``).  This first
    runtime only authenticates; a write command then reopens the root as the
    lock-owning single writer.
    """

    from rph_service.application import ServiceRuntime

    config = _load_service_config(args)
    if not config.db_path.is_file():
        raise ComputePortError(
            "not_found",
            f"data root {config.data_root} has no service state (no {config.db_path.name}); "
            "nothing was created. Create the service state first, e.g. "
            "`rph-serve credential create --kind agent --actor-id <id> --data-root <root>`",
            exit_code=compute_port.EXIT_CONTRACT_ERROR,
            details={"data_root": str(config.data_root)},
        )
    return ServiceRuntime.open(config, acquire_lock=False)


def _authenticator(runtime: Any, token: str | None) -> Callable[[], Any]:
    def authenticate() -> Any:
        if not token:
            raise ComputePortError(
                "unauthenticated",
                "--token is required: the actor comes from a credential (rule C3); create one "
                "with `rph-serve credential create --kind agent --actor-id <id>`",
                exit_code=compute_port.EXIT_CONTRACT_ERROR,
            )
        actor = runtime.identity.resolve_bearer(token)
        if actor is None:
            raise ComputePortError(
                "unauthenticated",
                "the bearer token is invalid, revoked or expired",
                exit_code=compute_port.EXIT_CONTRACT_ERROR,
            )
        return actor

    return authenticate


def _install_stderr_logging() -> Callable[[], None]:
    """Route library / port warnings and tracebacks to stderr for this invocation.

    Handlers are added to the package loggers and removed again afterwards, so
    an in-process caller (tests, an embedding host) keeps its own logging setup.
    """

    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.WARNING)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    targets = [
        logging.getLogger(name) for name in ("rph_service", "rph_core", "rph_e", "rph_features", "rph_ml")
    ]
    for target in targets:
        target.addHandler(handler)

    def remove() -> None:
        for target in targets:
            target.removeHandler(handler)

    return remove


def _short(value: Any, limit: int = 160) -> str:
    text = json.dumps(value, ensure_ascii=True, sort_keys=True)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _human(envelope: Mapping[str, Any]) -> str:
    data = envelope.get("data") or {}
    error = envelope.get("error")
    lines = [
        f"rph-compute {envelope.get('command') or '-'}  request {envelope.get('request_id') or '-'}  "
        f"exit {envelope.get('exit_code')}"
    ]
    if error:
        lines.append(f"  error: {error['code']}: {error['message']}")
        lines.append(f"  retryable: {error['retryable']}")
        for key, value in sorted((error.get("details") or {}).items()):
            if key != "cause":
                lines.append(f"  {key}: {_short(value)}")
    command = envelope.get("command")
    if command == "capabilities" and isinstance(data.get("capabilities"), list):
        lines.append(
            f"  protocol {data.get('protocol_version')}  provider {data.get('provider')}  "
            f"capabilities {data.get('capability_count')}  protocol_sha256 {data.get('protocol_sha256')}"
        )
        for capability in data["capabilities"]:
            lines.append(
                f"  {capability['capability_id']:<28} profile {capability['profile_id']}  "
                f"job_specs {','.join(capability['job_specs'])}  "
                f"modes {','.join(capability['execution_modes']['accepted'])}"
            )
    elif command == "collect" and isinstance(data.get("artifacts"), list):
        lines.append(
            f"  state {data.get('state')}  artifacts {data.get('artifact_count')}"
            f"{' (truncated)' if data.get('truncated') else ''}  "
            f"validation {data.get('validation_state')}  content_included {data.get('content_included')}"
        )
        for artifact in data["artifacts"][:50]:
            lines.append(
                f"  {artifact['relative_path']}  {artifact['artifact_id']}  "
                f"sha256 {artifact.get('sha256') or '-'}"
            )
        if len(data["artifacts"]) > 50:
            lines.append(f"  ... {len(data['artifacts']) - 50} more")
    else:
        for key, value in data.items():
            if key == "validation" and isinstance(value, Mapping):
                lines.append(f"  {key}: {_short(value.get('state'))}")
            elif isinstance(value, (Mapping, list)):
                lines.append(f"  {key}: {_short(value)}")
            else:
                lines.append(f"  {key}: {value}")
    return "\n".join(lines) + "\n"


def _write(text: str) -> None:
    """Write the report to stdout; an unsupported console code page never breaks it."""

    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:  # pragma: no cover - redirected legacy code page
        encoding = sys.stdout.encoding or "utf-8"
        sys.stdout.write(text.encode(encoding, errors="replace").decode(encoding))
    sys.stdout.flush()


def _emit(envelope: Mapping[str, Any], *, json_mode: bool) -> None:
    if json_mode:
        # ASCII-only JSON: safe on any console code page, exactly one line.
        _write(json.dumps(envelope, ensure_ascii=True, separators=(",", ":")) + "\n")
    else:
        _write(_human(envelope))


def _wants_json(argv: Sequence[str] | None) -> bool:
    # ``argv is None`` means "the real process": every entry point (``python
    # -m``, ``bin/rph-compute``, the console script) calls ``main()`` without
    # arguments, so the mode of a *usage* error -- where argparse never built a
    # namespace -- has to come from ``sys.argv``.
    return bool(argv) and "--json" in list(argv)


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------


def _uses_default_data_root(args: argparse.Namespace) -> bool:
    """Neither ``--data-root`` nor ``--config`` was given: the root is the configured default."""

    return getattr(args, "data_root", None) is None and getattr(args, "config", None) is None


def _run(args: argparse.Namespace) -> dict[str, Any]:
    from rph_service.application import ServiceRuntime

    command = str(args.command)
    write = command in ("submit", "resume", "cancel")
    # The document is built (and its local files read) before anything is
    # opened, so an invalid invocation never creates or locks a data root.
    document = _document(args)
    if command == "submit" and document.get("request_id") is None and "request_id" not in document.get("payload", {}):
        raise _invalid(
            "--request-id is required for submit: it is the idempotency identity of the "
            "compute request"
        )
    if command == "capabilities":
        # No data root, no lock, no database: the registry is a pure declaration.
        return compute_port.handle(None, document, wait_seconds=0.0)
    runtime = _open_runtime(args)
    try:
        # The credential is checked first, on the lock-free runtime: a rejected
        # token never takes the data-root lock and never triggers the rule-C-5
        # restart recovery of a write command.
        actor = _authenticator(runtime, getattr(args, "token", None))()
        if write:
            config = runtime.config
            runtime.close()
            if _uses_default_data_root(args):
                # The resolved root is never left implicit for a write: name it.
                LOGGER.warning(
                    "rph-compute %s: no --data-root given; using the default data root %s",
                    command,
                    config.data_root,
                )
            runtime = ServiceRuntime.open(config)  # the C1 instance lock + restart recovery
        return compute_port.handle(
            runtime,
            document,
            actor=actor,
            wait=True,
            wait_seconds=float(getattr(args, "timeout", DEFAULT_TIMEOUT_SECONDS)),
            cancel_on_timeout=write,
        )
    finally:
        # ``close`` is idempotent, so this also covers a failed reopen above.
        runtime.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Run one ``rph-compute`` invocation and return the ComputePort exit code."""

    json_mode = _wants_json(list(sys.argv[1:]) if argv is None else argv)
    command: str | None = None
    request_id: str | None = None
    # Attached for the whole invocation (also for a usage error) and removed
    # again afterwards, so every diagnostic reaches stderr in a real process
    # while an in-process caller keeps its own logging setup.
    remove_handler = _install_stderr_logging()
    try:
        try:
            args = build_parser().parse_args(argv)
        except _ArgumentError as error:
            envelope = compute_port.failure_envelope(
                None,
                None,
                _invalid(f"{error}; run `rph-compute --help` for the usage"),
            )
        else:
            json_mode = bool(getattr(args, "json", False))
            command = str(args.command)
            request_id = getattr(args, "request_id", None)
            try:
                envelope = _run(args)
            except Exception as error:  # noqa: BLE001 - the boundary answers with an envelope
                envelope = compute_port.failure_envelope(command, request_id, error)
        code = int(envelope["exit_code"])
        if code != compute_port.EXIT_OK:
            error = envelope.get("error") or {}
            LOGGER.warning(
                "rph-compute %s failed: exit %d %s: %s (error id %s)",
                envelope.get("command"),
                code,
                error.get("code"),
                error.get("message"),
                (error.get("details") or {}).get("error_id", "-"),
            )
    finally:
        remove_handler()
    _emit(envelope, json_mode=json_mode)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
