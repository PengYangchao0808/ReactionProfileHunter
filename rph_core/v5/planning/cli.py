"""``rph-c`` CLI: plan / run / resume for the V5 planning workstream.

Thin argparse wrapper over :mod:`rph_core.v5.planning.api`.  Exit codes follow
the V5 contract: ``0`` success, ``2`` contract/input error, ``3`` partial
failure (at least one obligation failed or could not be admitted).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rph_core.utils.config_loader import load_config
from rph_core.v5 import contracts
from rph_core.v5.planning import api
from rph_core.v5.planning import recheck as recheck_module
from rph_core.v5.planning.obligations import OBLIGATIONS_SCHEMA, job_type_counts
from rph_core.utils.write_guard import WriteForbidden, guard_cli_writes, guard_write_path
from rph_core.v5.planning.store import JobStore

EXIT_OK = 0
EXIT_INPUT_ERROR = 2
EXIT_PARTIAL_FAILURE = 3


def _read_graph(path: str) -> dict[str, Any]:
    graph = contracts.read_json_mapping(Path(path))
    contracts.validate_reaction_graph(graph)
    return graph


def _read_obligations(path: str) -> list[dict[str, Any]]:
    payload = contracts.read_json(Path(path))
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, Mapping):
        items = payload.get("obligations")
    else:
        raise contracts.ContractError(
            "obligations file must contain a JSON array or an object with 'obligations'"
        )
    if not isinstance(items, list):
        raise contracts.ContractError("obligations file has no 'obligations' array")
    obligations: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise contracts.ContractError(
                f"obligations[{index}] must be an object, got {type(item).__name__}"
            )
        obligations.append(dict(item))
    return obligations


def _read_resources(value: str | None) -> dict[str, Any]:
    if not value:
        return {}
    candidate = Path(value)
    if candidate.exists():
        payload = contracts.read_json(candidate)
    else:
        try:
            payload = json.loads(value)
        except json.JSONDecodeError as exc:
            raise contracts.ContractError(f"--resources is neither a file nor JSON: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise contracts.ContractError("--resources must resolve to a JSON object")
    return dict(payload)


def _parse_executables(values: Sequence[str]) -> dict[str, str]:
    """Parse repeated ``NAME=PATH`` options into an executable mapping."""

    executables: dict[str, str] = {}
    for value in values:
        name, separator, path = str(value).partition("=")
        if not separator or not name.strip() or not path.strip():
            raise contracts.ContractError(
                f"--executable expects NAME=PATH, got {value!r}"
            )
        executables[name.strip()] = path.strip()
    return executables


def _load_profile_config(config_path: str | None) -> Mapping[str, Any]:
    return load_config(Path(config_path) if config_path else None)


def _emit(summary: Mapping[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
        return
    command = summary.get("command")
    if command == "plan":
        print(
            f"plan: {summary['obligations']} obligations "
            f"({summary['level']}, {summary['profile_id']}) -> {summary['out']}"
        )
        for job_type, count in summary.get("job_type_counts", {}).items():
            print(f"  {job_type:<18} {count}")
        return
    if command == "recheck":
        print(
            f"recheck: {summary.get('status')} | run={summary.get('run_dir')} | "
            f"checked={summary.get('checked', 0)} "
            f"recoverable={len(summary.get('recoverable', []))} "
            f"applied={len(summary.get('applied', []))}"
        )
        for item in summary.get("recoverable", []):
            print(
                f"  recoverable: {item.get('obligation_id')} "
                f"attempt={item.get('irc_attempt')} "
                f"forward={item.get('forward')} reverse={item.get('reverse')} "
                f"identity_ok={item.get('identity_ok')} "
                f"match_kind={item.get('match_kind')} "
                f"new_asset={item.get('new_asset_id')}"
            )
        for item in summary.get("unrecoverable", []):
            print(f"  unrecoverable: {item.get('obligation_id')}: {item.get('reason')}")
        if summary.get("backup"):
            print(f"  backup: {summary['backup']}")
        return
    if command == "cleanup":
        print(
            f"cleanup: jobs={summary.get('count', 0)} "
            f"freed={summary.get('removed_bytes', 0) / 2**20:.1f} MiB "
            f"| run={summary.get('run_dir')}"
        )
        return
    counts = summary.get("counts", {})
    path_search = summary.get("path_search") or {}
    fallback_note = (
        f" path_fallback={path_search.get('fallbacks')}"
        if int(path_search.get("fallbacks") or 0)
        else ""
    )
    print(
        f"{command}: {summary.get('status')} | "
        f"done={counts.get('done', 0)} failed={counts.get('failed', 0)} "
        f"skipped={counts.get('skipped', 0)} reused={counts.get('reused', 0)}"
        f"{fallback_note} | out={summary.get('out_dir')}"
    )
    for failure in summary.get("failures", []):
        print(f"  failed: {failure.get('job_type')} {failure.get('job_key')}: {failure.get('error')}")


def _cmd_plan(args: argparse.Namespace) -> int:
    graph = _read_graph(args.graph)
    config = _load_profile_config(args.config)
    profile = api.load_profile(args.level, config=config)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    recompute = getattr(args, "recompute", None)
    epochs: dict[str, int] = {}
    journal_mode = str(
        ((config.get("v5") or {}).get("resources") or {}).get("journal_mode")
        or "WAL"
    )
    store_path = out_dir / contracts.FILE_JOB_STORE
    # Persisted recompute epochs are part of the plan input, not a side effect
    # of the flag.  A later plain ``plan`` must keep the bumped keys; reading
    # them only when --recompute is present silently un-salts the previous
    # generation and lets the next run reuse stale assets.
    if recompute or store_path.is_file():
        store = JobStore(store_path, journal_mode=journal_mode)
        store.connect()
        try:
            epochs = {
                scope: int(store.get_meta(f"recompute_epoch:{scope}", "0") or 0)
                for scope in ("generate", "search", "thermo", "all")
            }
            if recompute:
                epochs[recompute] = epochs.get(recompute, 0) + 1
                for scope, value in epochs.items():
                    store.set_meta(f"recompute_epoch:{scope}", str(value))
                # Legacy single counter for readers that only ask "did anything move".
                store.set_meta("recompute_epoch", str(max(epochs.values())))
        finally:
            store.close()
    obligations = api.plan_jobs(
        graph,
        profile,
        recompute_epochs=epochs or None,
    )
    if any(str(item.get("job_type")) == "path_scan" for item in obligations):
        from rph_core.utils.gsm_interface import resolve_gsm_executable

        executable, _library_path = resolve_gsm_executable(config)
        if executable is None:
            print(
                "rph-c: warning: this plan contains path_scan (reverse SE-GSM) but "
                "no pyGSM executable resolves; real runs will record "
                "gsm_unavailable and use the configured PEB fallback. Set "
                "executables.gsm.path or GSM_PATH to run the string search.",
                file=sys.stderr,
            )
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": OBLIGATIONS_SCHEMA,
        "graph_id": graph.get("graph_id"),
        "graph_content_hash": graph.get("content_hash")
        or f"sha256:{contracts.content_hash(graph)}",
        "level": profile["level"],
        "profile_id": profile["profile_id"],
        "obligations": obligations,
    }
    contracts.write_json(out_dir / "obligations.json", payload)
    summary = {
        "command": "plan",
        "out": str(out_dir),
        "obligations_file": str(out_dir / "obligations.json"),
        "graph_id": graph.get("graph_id"),
        "level": profile["level"],
        "profile_id": profile["profile_id"],
        "obligations": len(obligations),
        "job_type_counts": job_type_counts(obligations),
        "recompute": recompute,
        "recompute_epoch": max(epochs.values()) if epochs else 0,
        "recompute_epochs": epochs,
    }
    _emit(summary, as_json=bool(args.json))
    return EXIT_OK


def _run_common(args: argparse.Namespace, *, resume: bool) -> int:
    graph = _read_graph(args.graph)
    obligations = _read_obligations(args.obligations)
    resources = _read_resources(args.resources)
    # Dry-run is the default (and matches the help text): without an explicit
    # --real the CLI must never claim to have executed anything.  --real selects
    # the executable-validating skeleton, which needs at least one
    # --executable NAME=PATH mapping to be usable.
    use_real = bool(getattr(args, "real", False))
    executables = _parse_executables(getattr(args, "executable", None) or [])
    if use_real:
        executor: dict[str, Any] = {"kind": "qc"}
    elif executables:
        executor = {"kind": "real_skeleton", "executables": executables}
    else:
        executor = {"kind": "dry_run"}
    config = _load_profile_config(getattr(args, "config", None))
    prior_dirs = [Path(item) for item in (getattr(args, "prior", None) or [])]
    result = api.run_pending(
        obligations,
        resources,
        out_dir=Path(args.out),
        graph=graph,
        executor=executor,
        resume=resume,
        config=config,
        prior_dirs=prior_dirs,
        resource_class=getattr(args, "resource_class", None),
    )
    summary = dict(result)
    summary["command"] = "resume" if resume else "run"
    _emit(summary, as_json=bool(args.json))
    if result.get("status") == "complete":
        return EXIT_OK
    return EXIT_PARTIAL_FAILURE


def _cmd_run(args: argparse.Namespace) -> int:
    return _run_common(args, resume=bool(getattr(args, "resume", False)))


def _cmd_resume(args: argparse.Namespace) -> int:
    return _run_common(args, resume=True)


def _cmd_cleanup(args: argparse.Namespace) -> int:
    from rph_core.v5.planning import scratch_cleanup

    summary = scratch_cleanup.prune_run_scratch(Path(args.run))
    summary["command"] = "cleanup"
    _emit(summary, as_json=bool(args.json))
    return EXIT_OK


def _cmd_recheck(args: argparse.Namespace) -> int:
    summary = recheck_module.recheck_run(
        Path(args.run),
        obligation=args.obligation,
        apply=bool(args.apply),
        graph_path=args.graph,
    )
    _emit(summary, as_json=bool(args.json))
    if summary.get("status") in {"dry_run", "applied", "nothing_to_recheck"}:
        return EXIT_OK
    return EXIT_PARTIAL_FAILURE


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--graph", required=True, help="reaction_graph.v1.json")
    parser.add_argument("--obligations", required=True, help="obligations.json from 'plan'")
    parser.add_argument("--out", required=True, help="output run directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="dry-run executor (the default; kept for explicitness)",
    )
    parser.add_argument(
        "--real",
        action="store_true",
        help=(
            "dispatch every obligation to real QC through rph_core.utils.qc_jobs "
            "(ORCA/CREST/xTB); uses RDKit-embedded starting geometries and "
            "prior-level geometry indexes"
        ),
    )
    parser.add_argument(
        "--prior",
        action="append",
        metavar="DIR",
        help=(
            "a previously completed level directory (contains geometry_index.json) "
            "whose optimized geometries seed this run; repeatable (e.g. L3 then L2)"
        ),
    )
    parser.add_argument(
        "--executable",
        action="append",
        metavar="NAME=PATH",
        help="declare an engine executable for the --real skeleton (repeatable)",
    )
    parser.add_argument(
        "--resources",
        default=None,
        help="resources JSON file or inline JSON object",
    )
    parser.add_argument(
        "--class",
        dest="resource_class",
        choices=("gpu", "cpu", "all"),
        default=None,
        help=(
            "only execute obligations whose resource_class matches "
            "(gpu|cpu|all); the other class stays pending for its own node"
        ),
    )
    parser.add_argument("--json", action="store_true", help="print machine-readable summary")
    parser.add_argument("--config", default=None, help="alternate defaults.yaml path")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rph-c",
        description="ReactionProfileHunter V5 planning/execution (Agent C)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="expand a reaction graph into obligations")
    plan_parser.add_argument("--graph", required=True, help="reaction_graph.v1.json")
    plan_parser.add_argument(
        "--level",
        required=True,
        choices=list(contracts.LEVELS),
        help="V5 theory level",
    )
    plan_parser.add_argument("--out", required=True, help="output directory")
    plan_parser.add_argument(
        "--recompute",
        choices=("generate", "search", "thermo", "all"),
        default=None,
        help=(
            "re-plan with a bumped epoch so the selected layer (and only it) "
            "gets a new job key; 'search' covers the L4 conformer search and the "
            "L2-L3 path/edge seed; writes the epoch into job_state.sqlite"
        ),
    )
    plan_parser.add_argument("--json", action="store_true", help="print machine-readable summary")
    plan_parser.add_argument("--config", default=None, help="alternate defaults.yaml path")
    plan_parser.set_defaults(handler=_cmd_plan)

    run_parser = subparsers.add_parser("run", help="execute pending obligations (dry-run default)")
    _add_run_arguments(run_parser)
    run_parser.add_argument(
        "--resume",
        action="store_true",
        help="reuse completed jobs and retry only pending/failed ones",
    )
    run_parser.set_defaults(handler=_cmd_run)

    resume_parser = subparsers.add_parser(
        "resume", help="resume a previous run directory (implies --resume)"
    )
    _add_run_arguments(resume_parser)
    resume_parser.set_defaults(handler=_cmd_resume)

    recheck_parser = subparsers.add_parser(
        "recheck",
        help="re-judge failed IRC assets from the ORCA artifacts preserved in a run directory",
    )
    recheck_parser.add_argument(
        "--run", required=True, help="run directory containing qc_asset.v1.json"
    )
    recheck_parser.add_argument(
        "--obligation", default=None, help="only recheck this obligation id"
    )
    recheck_write = recheck_parser.add_mutually_exclusive_group()
    recheck_write.add_argument(
        "--apply",
        action="store_true",
        help="write the rechecked asset file (default: dry run, writes nothing)",
    )
    recheck_write.add_argument(
        "--dry-run",
        action="store_true",
        help="only report what would change (the default; kept for explicitness)",
    )
    recheck_parser.add_argument(
        "--graph",
        default=None,
        help="reaction_graph.v1.json (auto-discovered next to the run directory by default)",
    )
    recheck_parser.add_argument("--json", action="store_true", help="print machine-readable summary")
    recheck_parser.set_defaults(handler=_cmd_recheck)

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        help=(
            "prune disposable QC scratch in a finished run directory "
            "(per-seed GFN-FF trees, GFN2 opt/conf_*, ORCA *.gbw/*.densities)"
        ),
    )
    cleanup_parser.add_argument(
        "--run", required=True, help="run directory containing work/jobs"
    )
    cleanup_parser.add_argument("--json", action="store_true", help="print machine-readable summary")
    cleanup_parser.set_defaults(handler=_cmd_cleanup)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        # Rule C-3: a live rph-serve owns its data root; this CLI only writes
        # temporary development directories.
        guard_cli_writes(args, tool="rph-c")
        if bool(getattr(args, "apply", False)) and getattr(args, "run", None):
            # ``recheck --apply`` rewrites the assets of the input run directory.
            guard_write_path(args.run, tool="rph-c", what="--run (--apply)")
        return int(args.handler(args))
    except WriteForbidden as exc:
        print(f"rph-c: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    except contracts.ContractError as exc:
        print(f"rph-c: contract error: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"rph-c: error: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
