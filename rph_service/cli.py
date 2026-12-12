"""``rph-serve`` command line: serve | credential | link | check.

``rph-serve serve``
    Acquire the data-root instance lock (rule C1), print a **one-time human login
    link** (rule C3), then run the local API with uvicorn on ``127.0.0.1``.

``rph-serve credential create|list|revoke``
    Administrative credential commands.  ``create`` prints an agent token exactly
    once; the server stores only its sha256.  These short commands do not take
    the service instance lock (they are not a second writer of research data).

``rph-serve link``
    Issue another one-time human login link (e.g. after the 10-minute link
    expired while the service kept running).

``rph-serve check``
    Print the resolved configuration, data-root lock status and event head --
    a read-only diagnostic.

``rph-serve command submit --file command.json``
    Submit a ``CommandRequest`` document to the **running** service over its
    local HTTP API.  The CLI is a client of ``POST /api/rph/v1/commands`` (it
    never opens the service database as a second writer), so it reaches exactly
    the same ``execute_command`` entry as ACP, DSH and MCP.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from rph_service import SERVICE_VERSION
from rph_service.config import (
    DataRootBusy,
    InstanceLock,
    ServiceConfig,
    ServiceConfigError,
    load_config,
)
from rph_service.errors import ServiceError
from rph_service.identity import IdentityService

__all__ = ["build_parser", "main"]


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=None, help="service TOML file")
    parser.add_argument("--data-root", type=Path, default=None, help="override [service].data_root")


def _add_bind(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default=None, help="loopback host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="HTTP port (default 8770)")


def _add_limits(parser: argparse.ArgumentParser) -> None:
    """The three simple upper bounds of plan section 10.2 (non-negative)."""

    parser.add_argument(
        "--max-workers",
        type=int,
        default=None,
        help="maximum concurrent asynchronous compute jobs (default 1)",
    )
    parser.add_argument(
        "--max-cores",
        type=int,
        default=None,
        help="maximum QC cores across running jobs (default 32)",
    )
    parser.add_argument(
        "--max-runtime-seconds",
        type=int,
        default=None,
        help="cooperative wall-clock budget of one job (default 3600)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rph-serve",
        description=(
            "RPH local service: the only writer of research data (rule C). "
            "Run `rph-serve serve` and open the one-time human login link it prints."
        ),
    )
    parser.add_argument("--version", action="version", version=f"rph-serve {SERVICE_VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve = subparsers.add_parser("serve", help="start the local API (uvicorn)")
    _add_common(serve)
    _add_bind(serve)
    _add_limits(serve)
    serve.add_argument("--human-actor", default="human", help="actor id of the primary human")
    serve.add_argument("--link-ttl-seconds", type=int, default=None, help="one-time link TTL")
    serve.add_argument(
        "--static-root",
        type=Path,
        default=None,
        help=(
            "optional ACP static build directory mounted at '/' (HTML+assets); "
            "off by default and never changes the /api/rph/v1 prefix"
        ),
    )
    serve.add_argument("--log-level", default="info", choices=("critical", "error", "warning", "info", "debug"))

    credential = subparsers.add_parser("credential", help="create/list/revoke credentials")
    credential_sub = credential.add_subparsers(dest="credential_command", required=True)
    create = credential_sub.add_parser("create", help="create a credential and print its token once")
    _add_common(create)
    create.add_argument("--kind", choices=("agent", "human"), default="agent")
    create.add_argument("--actor-id", required=True)
    create.add_argument("--display-name", default=None)
    credential_sub.add_parser("list", help="list credentials (never tokens)")
    listing = credential_sub.choices["list"]
    _add_common(listing)
    listing.add_argument("--include-revoked", action="store_true")
    revoke = credential_sub.add_parser("revoke", help="revoke a credential")
    _add_common(revoke)
    revoke.add_argument("--credential-id", required=True)

    link = subparsers.add_parser("link", help="issue another one-time human login link")
    _add_common(link)
    _add_bind(link)
    link.add_argument("--human-actor", default="human")

    check = subparsers.add_parser("check", help="show the resolved configuration and lock status")
    _add_common(check)
    _add_bind(check)
    check.add_argument("--static-root", type=Path, default=None, help="override [service].static_root")

    command = subparsers.add_parser("command", help="submit a command through the running service")
    command_sub = command.add_subparsers(dest="command_command", required=True)
    submit = command_sub.add_parser("submit", help="POST a CommandRequest JSON document")
    _add_common(submit)
    _add_bind(submit)
    submit.add_argument("--file", type=Path, required=True, help="CommandRequest JSON document")
    submit.add_argument("--url", default=None, help="service base URL (default: configured host:port)")
    submit.add_argument("--token", default=None, help="agent/human bearer token")
    submit.add_argument("--timeout", type=float, default=60.0)
    return parser


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _config_from_args(args: argparse.Namespace) -> ServiceConfig:
    kwargs: dict[str, Any] = {
        "config_path": args.config,
        "data_root": args.data_root,
    }
    for name in ("host", "port"):
        value = getattr(args, name, None)
        if value is not None:
            kwargs[name] = value
    for name in ("max_workers", "max_cores", "max_runtime_seconds"):
        value = getattr(args, name, None)
        if value is not None:
            kwargs[name] = value
    static_root = getattr(args, "static_root", None)
    if static_root is not None:
        kwargs["static_root"] = static_root
    return load_config(**kwargs)


def _login_url(config: ServiceConfig, nonce: str) -> str:
    host = config.host if config.host in ("127.0.0.1", "localhost", "::1") else "127.0.0.1"
    return f"http://{host}:{config.port}/link#{nonce}"


def _print_login_link(config: ServiceConfig, identity: IdentityService, *, actor_id: str) -> str:
    bootstrap = identity.bootstrap_human(actor_id=actor_id)
    link = bootstrap["link"]
    url = _login_url(config, link["nonce"])
    print("=" * 78)
    print("RPH local service -- one-time human login link")
    print("  open in a browser on this machine (single use):")
    print(f"  {url}")
    print(f"  valid until {link['expires_at']} (expires after one use)")
    print("=" * 78, flush=True)
    return url


def _credential_row(identity: IdentityService, credential_id: str) -> bool:
    try:
        return identity.get_credential(credential_id) is not None
    except Exception:  # pragma: no cover - defensive
        return False


# --------------------------------------------------------------------------
# subcommands
# --------------------------------------------------------------------------


def cmd_serve(args: argparse.Namespace) -> int:
    from rph_service.api import create_app
    from rph_service.application import ServiceRuntime

    config = _config_from_args(args)
    if args.link_ttl_seconds is not None:
        config = dataclasses.replace(config, link_ttl_seconds=args.link_ttl_seconds)
    runtime = ServiceRuntime.open(config)  # acquires the C1 instance lock
    try:
        _print_login_link(config, runtime.identity, actor_id=args.human_actor)
        app = create_app(runtime=runtime)
        import uvicorn

        uvicorn.run(app, host=config.host, port=config.port, log_level=args.log_level)
    finally:
        runtime.close()
    return 0


def cmd_credential_create(args: argparse.Namespace) -> int:
    from rph_service.application import ServiceRuntime

    config = _config_from_args(args)
    runtime = ServiceRuntime.open(config, acquire_lock=False)
    try:
        public, token = runtime.identity.create_credential(
            kind=args.kind,
            actor_id=args.actor_id,
            display_name=args.display_name,
        )
    finally:
        runtime.close()
    print("=" * 78)
    print(f"created {public['kind']} credential for actor {public['actor_id']!r}")
    print(f"  credential_id: {public['credential_id']}")
    print(f"  token (shown once, stored only as sha256):")
    print(f"  {token}")
    if public["kind"] == "agent":
        print("  use it as: Authorization: Bearer <token>")
    print("=" * 78)
    return 0


def cmd_credential_list(args: argparse.Namespace) -> int:
    from rph_service.application import ServiceRuntime

    config = _config_from_args(args)
    runtime = ServiceRuntime.open(config, acquire_lock=False)
    try:
        rows = runtime.identity.list_credentials(include_revoked=args.include_revoked)
    finally:
        runtime.close()
    if not rows:
        print("no credentials")
        return 0
    for row in rows:
        print(
            f"{row['credential_id']}  kind={row['kind']:<5} actor={row['actor_id']:<24} "
            f"issued={row['issued_at']} revoked={row['revoked_at'] or '-'}"
        )
    return 0


def cmd_credential_revoke(args: argparse.Namespace) -> int:
    from rph_service.application import ServiceRuntime

    config = _config_from_args(args)
    runtime = ServiceRuntime.open(config, acquire_lock=False)
    try:
        if not _credential_row(runtime.identity, args.credential_id):
            print(f"error: credential {args.credential_id!r} does not exist", file=sys.stderr)
            return 1
        revoked = runtime.identity.revoke_credential(args.credential_id)
    finally:
        runtime.close()
    if not revoked:
        print(f"error: credential {args.credential_id!r} was already revoked", file=sys.stderr)
        return 1
    print(f"revoked credential {args.credential_id}")
    return 0


def cmd_link(args: argparse.Namespace) -> int:
    from rph_service.application import ServiceRuntime

    config = _config_from_args(args)
    runtime = ServiceRuntime.open(config, acquire_lock=False)
    try:
        _print_login_link(config, runtime.identity, actor_id=args.human_actor)
    finally:
        runtime.close()
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    config = _config_from_args(args)
    print(f"rph-serve {SERVICE_VERSION}")
    print(f"data_root:      {config.data_root}")
    print(f"database:       {config.db_path} ({'present' if config.db_path.is_file() else 'absent'})")
    print(f"workspace_root: {config.workspace_root}")
    print(f"host:port:      {config.host}:{config.port}")
    print(f"compute_enabled: {config.compute_enabled}")
    print(
        "static_root:    "
        + (
            f"{config.static_root} ({'present' if config.static_root and config.static_root.is_dir() else 'missing'})"
            if config.static_root is not None
            else "disabled (no ACP static mount)"
        )
    )
    print(
        "limits:         "
        f"max_workers={config.max_workers} max_cores={config.max_cores} "
        f"max_runtime_seconds={config.max_runtime_seconds}"
    )
    if not config.lock_path.exists():
        print("instance lock:  free (data root never started)")
    else:
        probe = InstanceLock(config.lock_path)
        try:
            probe.acquire()
        except DataRootBusy as error:
            print(f"instance lock:  HELD ({error})")
        else:
            print("instance lock:  free")
        finally:
            probe.release()
    if config.db_path.is_file():
        from rph_service.store import ServiceDB

        db = ServiceDB.open(config.db_path)
        try:
            operations = db.query_one("SELECT COUNT(*) AS n FROM operations")
            events = db.query_one("SELECT COALESCE(MAX(seq), 0) AS head FROM events")
            print(f"operations:     {operations['n'] if operations else 0}")
            print(f"event head:     {events['head'] if events else 0}")
        finally:
            db.close()
    return 0


def cmd_command_submit(args: argparse.Namespace) -> int:
    """Submit a CommandRequest document to the running service over HTTP."""

    try:
        # ``utf-8-sig`` tolerates the BOM that Windows editors/tools often add.
        document = json.loads(Path(args.file).read_text(encoding="utf-8-sig"))
    except OSError as error:
        print(f"rph-serve: cannot read {args.file}: {error}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as error:
        print(f"rph-serve: {args.file} is not valid JSON: {error}", file=sys.stderr)
        return 2
    if not isinstance(document, dict):
        print("rph-serve: the command document must be a JSON object", file=sys.stderr)
        return 2
    if args.url:
        base_url = args.url
    else:
        config = _config_from_args(args)
        base_url = f"http://{config.host}:{config.port}"
    endpoint = base_url.rstrip("/") + "/api/rph/v1/commands"
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(document, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    if args.token:
        request.add_header("Authorization", f"Bearer {args.token}")
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            print(f"rph-serve: HTTP {error.code} from the service", file=sys.stderr)
            return 1
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return 1
    except (urllib.error.URLError, OSError) as error:
        print(f"rph-serve: cannot reach the service at {endpoint}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(body, indent=2, ensure_ascii=False))
    return 0 if isinstance(body, dict) and body.get("ok") else 1


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------

_COMMANDS = {
    "serve": cmd_serve,
    "link": cmd_link,
    "check": cmd_check,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "credential":
            action = args.credential_command
            if action == "create":
                return cmd_credential_create(args)
            if action == "list":
                return cmd_credential_list(args)
            if action == "revoke":
                return cmd_credential_revoke(args)
            parser.error(f"unknown credential command {action!r}")
        if args.command == "command":
            if args.command_command == "submit":
                return cmd_command_submit(args)
            parser.error(f"unknown command subcommand {args.command_command!r}")
        handler = _COMMANDS.get(args.command)
        if handler is None:  # pragma: no cover - argparse enforces choices
            parser.error(f"unknown command {args.command!r}")
        return handler(args)
    except ServiceConfigError as error:
        print(f"rph-serve: configuration error: {error}", file=sys.stderr)
        return 2
    except DataRootBusy as error:
        print(f"rph-serve: {error}", file=sys.stderr)
        return 1
    except ServiceError as error:
        print(f"rph-serve: {error.code}: {error.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover - interactive shutdown
        print("rph-serve: interrupted", file=sys.stderr)
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
