"""``rph-p`` command line interface for the V5 Agent P workstream.

Legacy interface (``docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`` section 3.5)::

    rph-p map --candidates <structure_candidates.v1.json> --template "[3+2]" --out <dir>
    rph-p compile --candidates <...> --edits <approved_edits.v1.json> --out <dir>

RPH-P Minimal V1.0 adds six deterministic tool subcommands plus a batch
``run`` (see ``docs/RPH_P_Minimal_V1_Parallel_Development_and_Acceptance.md``)::

    rph-p inspect   record.json --mode predict [--out <dir>]
    rph-p transform record.json --mode explain --rule nitrone_condensation [--inspection <f>]
    rph-p identify  species_candidates.json --mode predict [--out <dir>]
    rph-p dissipation bundle.json [--out <dir>]
    rph-p compile   --minimal bundle.json [--out <dir>]
    rph-p validate  reaction_graph.json [--out <dir>]
    rph-p run       dataset.json --mode explain --output <dir>
    rph-p export-acp --batch <run-dir> [--predict-batch <run-dir>] [--geometry-root <dir>] --out <dir>

Exit codes: ``0`` success, ``2`` contract/input error, ``3`` partial batch
(with per-record artifacts still written).  Library code never prints; only
this CLI layer emits human-readable summaries (the documented exception).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism import api
from rph_core.v5.mechanism.minimal import api as minimal_api
from rph_core.v5.mechanism.minimal import models as minimal_models
from rph_core.utils.write_guard import WriteForbidden, guard_cli_writes, guard_write_path

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rph-p",
        description="ReactionProfileHunter V5 stage-1 Agent P (chemistry definition / S0)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # -- legacy mapping tools ------------------------------------------------
    map_parser = subparsers.add_parser(
        "map",
        help="map unmapped structure candidates onto a template and emit approved_edits.v1",
    )
    map_parser.add_argument("--candidates", required=True, help="structure_candidates.v1.json")
    map_parser.add_argument("--template", default="[3+2]", help="mechanism template name")
    map_parser.add_argument("--out", required=True, help="output directory")
    map_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="map at most N rows (debugging aid)",
    )
    map_parser.add_argument(
        "--time-limit",
        type=float,
        default=12.0,
        help="per-row wall-clock search budget in seconds (default: 12)",
    )
    map_parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    map_parser.set_defaults(handler=_run_map)

    compile_parser = subparsers.add_parser(
        "compile",
        help=(
            "compile curated edits into reaction_graph.v1.json "
            "(legacy --candidates/--edits) or a Minimal bundle into a completed graph (--minimal)"
        ),
    )
    compile_parser.add_argument(
        "--candidates",
        default=None,
        help="path to structure_candidates.v1.json (legacy mode)",
    )
    compile_parser.add_argument(
        "--edits",
        default=None,
        help="path to approved_edits.v1.json (legacy mode)",
    )
    compile_parser.add_argument(
        "--template",
        default="[3+2]",
        help="mechanism template name from config/mechanism_templates.yaml",
    )
    compile_parser.add_argument(
        "--minimal",
        default=None,
        metavar="BUNDLE.json",
        help="Minimal compile bundle: {core_graph, dissipation, species_candidates}",
    )
    compile_parser.add_argument("--out", required=True, help="output directory")
    compile_parser.add_argument("--revision", type=int, default=1, help="legacy graph revision")
    compile_parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    compile_parser.set_defaults(handler=_run_compile)

    # -- Minimal tools -------------------------------------------------------
    inspect_parser = subparsers.add_parser(
        "inspect", help="diagnose one structure record (Minimal V1.0)"
    )
    inspect_parser.add_argument("record", help="rph_p_record.v1 JSON (or source record JSON)")
    inspect_parser.add_argument("--mode", choices=minimal_models.MODES, default="predict")
    inspect_parser.add_argument("--out", default=None, help="output directory")
    inspect_parser.add_argument("--json", action="store_true")
    inspect_parser.set_defaults(handler=_run_inspect)

    transform_parser = subparsers.add_parser(
        "transform", help="reconstruct active species and core candidates (Minimal V1.0)"
    )
    transform_parser.add_argument("record", help="rph_p_record.v1 JSON")
    transform_parser.add_argument("--mode", choices=minimal_models.MODES, default="predict")
    transform_parser.add_argument("--rule", default=None, help="recovery rule id to force")
    transform_parser.add_argument("--inspection", default=None, help="pre-computed inspection.json")
    transform_parser.add_argument("--out", default=None, help="output directory")
    transform_parser.add_argument("--json", action="store_true")
    transform_parser.set_defaults(handler=_run_transform)

    identify_parser = subparsers.add_parser(
        "identify", help="enumerate core reaction paths (Minimal V1.0)"
    )
    identify_parser.add_argument("species_candidates", help="species_candidates.json")
    identify_parser.add_argument("--mode", choices=minimal_models.MODES, default="predict")
    identify_parser.add_argument("--out", default=None, help="output directory")
    identify_parser.add_argument("--json", action="store_true")
    identify_parser.set_defaults(handler=_run_identify)

    dissipation_parser = subparsers.add_parser(
        "dissipation", help="enumerate first-order peripheral dissipation channels"
    )
    dissipation_parser.add_argument(
        "bundle",
        help="JSON: {core_graph, inspection?, species_candidates?} with paths or inline objects",
    )
    dissipation_parser.add_argument("--out", default=None, help="output directory")
    dissipation_parser.add_argument("--json", action="store_true")
    dissipation_parser.set_defaults(handler=_run_dissipation)

    validate_parser = subparsers.add_parser(
        "validate", help="independently replay and audit a core/completed graph"
    )
    validate_parser.add_argument("graph", help="core_graph.json or reaction_graph.json")
    validate_parser.add_argument("--out", default=None, help="output directory")
    validate_parser.add_argument("--json", action="store_true")
    validate_parser.set_defaults(handler=_run_validate)

    run_parser = subparsers.add_parser(
        "run", help="run the six Minimal tools over a batch dataset"
    )
    run_parser.add_argument("dataset", help="JSON: {records: [...]} or a list of records")
    run_parser.add_argument("--mode", choices=minimal_models.MODES, default="predict")
    run_parser.add_argument("--rule", default=None, help="recovery rule id to force")
    run_parser.add_argument("--output", required=True, help="output directory")
    run_parser.add_argument("--json", action="store_true")
    run_parser.set_defaults(handler=_run_minimal_batch)

    acp_parser = subparsers.add_parser(
        "export-acp",
        help="export a neutral rphp.acp-snapshot.v1 for the ACP molecule workspace",
    )
    acp_parser.add_argument("--batch", required=True, type=Path, help="EXPLAIN batch run directory")
    acp_parser.add_argument(
        "--predict-batch", type=Path, default=None, help="optional PREDICT batch run directory"
    )
    acp_parser.add_argument(
        "--geometry-root",
        type=Path,
        default=None,
        help="optional directory holding <record>/work/geometry/species/<id>/start.xyz assets",
    )
    acp_parser.add_argument("--out", required=True, type=Path, help="snapshot output directory")
    acp_parser.set_defaults(handler=_run_export_acp)
    return parser


# ---------------------------------------------------------------------------
# legacy handlers
# ---------------------------------------------------------------------------


def _run_map(args: argparse.Namespace) -> int:
    try:
        candidates = api.load_candidates(Path(args.candidates))
        outcomes = api.map_structure_rows(
            candidates,
            template=args.template,
            limit=args.limit,
            time_limit_s=args.time_limit,
        )
        edits = api.build_approved_edits(candidates, template=args.template, outcomes=outcomes)
        report = api.build_mapping_report(candidates, template=args.template, outcomes=outcomes)
    except contracts.ContractError as exc:
        print(f"rph-p map: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p map: input error: {exc}", file=sys.stderr)
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    edits_path = out_dir / "approved_edits.v1.json"
    report_path = out_dir / "mapping_report.v1.json"
    contracts.write_json(edits_path, edits)
    contracts.write_json(report_path, report)

    summary = {
        "command": "map",
        "template": args.template,
        "candidates": str(args.candidates),
        "out": str(out_dir),
        "edits_file": str(edits_path),
        "report_file": str(report_path),
        "summary": report["summary"],
        "edits": len(edits["edits"]),
        "review_rows": [
            {"source_row_id": row["source_row_id"], "status": row["status"], "reason": row["reason"]}
            for row in report["rows"]
            if not row["promotable"]
        ],
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        counts = report["summary"]
        print(
            f"map ({args.template}): {counts['rows']} rows -> "
            f"{counts['promotable']} promotable / {counts['rows'] - counts['promotable']} review"
        )
        print(
            "  ok {ok} | ambiguous {ambiguous} | template_mismatch {template_mismatch} | "
            "no_mapping {no_mapping} | timeout {search_timeout} | "
            "stoichiometry {stoichiometry_mismatch} | invalid {invalid}".format(**counts)
        )
        print(f"  edits : {edits_path}")
        print(f"  report: {report_path}")
    return 0 if summary["summary"]["rows"] == summary["summary"]["promotable"] else 3


def _run_compile(args: argparse.Namespace) -> int:
    if args.minimal:
        return _run_minimal_compile(args)
    if not args.candidates or not args.edits:
        print(
            "rph-p compile: either --minimal <bundle.json> or both --candidates and --edits are required",
            file=sys.stderr,
        )
        return 2
    try:
        candidates = api.load_candidates(Path(args.candidates))
        edits = api.load_approved_edits(Path(args.edits))
        graph = api.compile_graph(candidates, edits, args.template, revision=args.revision)
        output_path = api.write_graph(graph, Path(args.out))
    except contracts.ContractError as exc:
        print(f"rph-p compile: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p compile: input error: {exc}", file=sys.stderr)
        return 2

    summary = _summary(graph, output_path)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_human_summary(summary)
    return 0


def _summary(graph: dict[str, Any], output_path: Path) -> dict[str, Any]:
    review = graph.get("review") or {}
    return {
        "schema_version": graph.get("schema_version"),
        "graph_id": graph.get("graph_id"),
        "content_hash": graph.get("content_hash"),
        "revision": graph.get("revision"),
        "reaction_type": graph.get("reaction_type"),
        "template": graph.get("template"),
        "output": str(output_path),
        "source_rows": list((graph.get("source") or {}).get("rows") or []),
        "counts": {
            "species": len(graph.get("species") or []),
            "steps": len(graph.get("steps") or []),
            "pathways": len(graph.get("pathways") or []),
            "unresolved": len(review.get("unresolved") or []),
            "divergent_pairs": len(review.get("divergent_pairs") or []),
            "pending_branches": len(review.get("pending_branches") or []),
        },
        "pathways": [
            {
                "pathway_id": pathway.get("pathway_id"),
                "kind": pathway.get("kind"),
                "product_species_id": pathway.get("product_species_id"),
            }
            for pathway in graph.get("pathways") or []
        ],
        "review": review,
    }


def _print_human_summary(summary: dict[str, Any]) -> None:
    counts = summary["counts"]
    print(f"compiled {summary['graph_id']} ({summary['reaction_type']})")
    print(f"  content_hash: {summary['content_hash']}")
    print(
        "  species/steps/pathways: "
        f"{counts['species']}/{counts['steps']}/{counts['pathways']} "
        f"(rows: {len(summary['source_rows'])})"
    )
    print(
        "  review: "
        f"{counts['unresolved']} unresolved, {counts['divergent_pairs']} divergent, "
        f"{counts['pending_branches']} pending"
    )
    for pathway in summary["pathways"]:
        print(
            f"  pathway {pathway['pathway_id']} [{pathway['kind']}] -> "
            f"{pathway['product_species_id']}"
        )
    print(f"  output: {summary['output']}")


# ---------------------------------------------------------------------------
# Minimal handlers
# ---------------------------------------------------------------------------


def _minimal_out(args: argparse.Namespace, kind: str, source: Path) -> Path:
    if args.out:
        return Path(args.out)
    names = {
        "inspection": models_name("FILE_INSPECTION"),
        "species_candidates": models_name("FILE_SPECIES_CANDIDATES"),
        "core_graph": models_name("FILE_CORE_GRAPH"),
        "dissipation": models_name("FILE_DISSIPATION"),
        "completed_graph": models_name("FILE_COMPLETED_GRAPH"),
        "validation": models_name("FILE_VALIDATION"),
    }
    target = source.parent / names[kind]
    # Rule C-3: even a defaulted output (next to the input record) must not land
    # inside a data root owned by a running rph-serve.
    guard_write_path(target, tool="rph-p", what="default output")
    return target


def models_name(attribute: str) -> str:
    return str(getattr(minimal_models, attribute))


def _emit(args: argparse.Namespace, summary: Mapping[str, Any]) -> None:
    if args.json:
        print(json.dumps(dict(summary), ensure_ascii=False, indent=2))
    else:
        for key, value in summary.items():
            print(f"{key}: {value}")


def _write_minimal(kind: str, payload: Mapping[str, Any], target: Path) -> Path:
    if target.suffix.lower() == ".json":
        minimal_models.validate_payload(kind, payload)
        target.parent.mkdir(parents=True, exist_ok=True)
        contracts.write_json(target, dict(payload))
        return target
    return minimal_api.write_artifact(kind, payload, target)


def _run_inspect(args: argparse.Namespace) -> int:
    try:
        payload = minimal_api.inspect_reaction(Path(args.record), mode=args.mode)
    except contracts.ContractError as exc:
        print(f"rph-p inspect: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p inspect: input error: {exc}", file=sys.stderr)
        return 2
    target = _minimal_out(args, "inspection", Path(args.record))
    path = _write_minimal("inspection", payload, target)
    _emit(
        args,
        {
            "command": "inspect",
            "status": payload["status"],
            "missing": [item.get("code") for item in payload.get("missing") or []],
            "candidate_rule_ids": payload.get("candidate_rule_ids") or [],
            "output": str(path),
        },
    )
    return 0 if payload["status"] in ("READY", "NEEDS_COMPLETION") else 3


def _run_transform(args: argparse.Namespace) -> int:
    try:
        inspection: Mapping[str, Any] | None = None
        if args.inspection:
            inspection = minimal_api.load_payload(Path(args.inspection))
        payload = minimal_api.transform_species(
            Path(args.record), inspection, mode=args.mode, rule_id=args.rule
        )
    except contracts.ContractError as exc:
        print(f"rph-p transform: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p transform: input error: {exc}", file=sys.stderr)
        return 2
    target = _minimal_out(args, "species_candidates", Path(args.record))
    path = _write_minimal("species_candidates", payload, target)
    _emit(
        args,
        {
            "command": "transform",
            "status": payload["status"],
            "activation_mode": payload["activation_mode"],
            "candidates": len(payload.get("candidates") or []),
            "rule_id": (payload.get("recovery") or {}).get("rule_id"),
            "output": str(path),
        },
    )
    return 0 if payload["status"] in ("READY", "NEEDS_COMPLETION") else 3


def _run_identify(args: argparse.Namespace) -> int:
    try:
        payload = minimal_api.identify_center(Path(args.species_candidates), mode=args.mode)
    except contracts.ContractError as exc:
        print(f"rph-p identify: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p identify: input error: {exc}", file=sys.stderr)
        return 2
    target = _minimal_out(args, "core_graph", Path(args.species_candidates))
    path = _write_minimal("core_graph", payload, target)
    _emit(
        args,
        {
            "command": "identify",
            "status": payload["status"],
            "graph_id": payload["graph_id"],
            "core_graph_hash": payload["core_graph_hash"],
            "paths": len(payload.get("pathways") or []),
            "products": sorted(
                {str(item["product_species_id"]) for item in payload.get("pathways") or []}
            ),
            "output": str(path),
        },
    )
    return 0 if payload["status"] == "READY" else 3


def _load_bundle(path: Path) -> dict[str, Any]:
    bundle = dict(contracts.read_json_mapping(path))
    for key in ("core_graph", "inspection", "species_candidates", "dissipation", "record"):
        value = bundle.get(key)
        if isinstance(value, str):
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = path.parent / candidate
            bundle[key] = dict(contracts.read_json_mapping(candidate))
    return bundle


def _run_dissipation(args: argparse.Namespace) -> int:
    try:
        bundle = _load_bundle(Path(args.bundle))
        if "core_graph" not in bundle:
            raise contracts.ContractError("dissipation bundle is missing 'core_graph'")
        payload = minimal_api.enumerate_dissipation(
            bundle["core_graph"],
            bundle.get("inspection"),
            bundle.get("species_candidates"),
        )
    except contracts.ContractError as exc:
        print(f"rph-p dissipation: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p dissipation: input error: {exc}", file=sys.stderr)
        return 2
    target = _minimal_out(args, "dissipation", Path(args.bundle))
    path = _write_minimal("dissipation", payload, target)
    _emit(
        args,
        {
            "command": "dissipation",
            "status": payload["status"],
            "edges": len(payload.get("edges") or []),
            "output": str(path),
        },
    )
    return 0 if payload["status"] in ("READY", "NEEDS_COMPLETION") else 3


def _run_minimal_compile(args: argparse.Namespace) -> int:
    try:
        bundle = _load_bundle(Path(args.minimal))
        if "core_graph" not in bundle:
            raise contracts.ContractError("compile bundle is missing 'core_graph'")
        payload = minimal_api.compile_graph(
            bundle["core_graph"],
            bundle.get("dissipation"),
            bundle.get("species_candidates"),
        )
    except contracts.ContractError as exc:
        print(f"rph-p compile: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p compile: input error: {exc}", file=sys.stderr)
        return 2
    target = _minimal_out(args, "completed_graph", Path(args.minimal))
    path = _write_minimal("completed_graph", payload, target)
    _emit(
        args,
        {
            "command": "compile",
            "mode": "minimal",
            "status": payload["status"],
            "graph_id": payload["graph_id"],
            "completed_graph_hash": payload["completed_graph_hash"],
            "paths": len((payload.get("core_graph") or {}).get("pathways") or []),
            "output": str(path),
        },
    )
    return 0 if payload["status"] == "READY" else 3


def _run_validate(args: argparse.Namespace) -> int:
    try:
        payload = minimal_api.validate_reaction(Path(args.graph))
    except contracts.ContractError as exc:
        print(f"rph-p validate: contract error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"rph-p validate: input error: {exc}", file=sys.stderr)
        return 2
    target = _minimal_out(args, "validation", Path(args.graph))
    path = _write_minimal("validation", payload, target)
    _emit(
        args,
        {
            "command": "validate",
            "status": payload["status"],
            "valid": payload["valid"],
            "checks": len(payload.get("checks") or []),
            "errors": len(payload.get("errors") or []),
            "output": str(path),
        },
    )
    return 0 if payload["valid"] else 3


def _load_dataset(path: Path) -> list[dict[str, Any]]:
    payload = contracts.read_json(path)
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, Mapping):
        records = payload.get("records") or []
    else:
        raise contracts.ContractError(f"{path} must contain a record list or {{'records': [...]}}")
    return [dict(item) for item in records if isinstance(item, Mapping)]


def _run_minimal_batch(args: argparse.Namespace) -> int:
    output = Path(args.output)
    try:
        records = _load_dataset(Path(args.dataset))
    except contracts.ContractError as exc:
        print(f"rph-p run: input error: {exc}", file=sys.stderr)
        return 2
    summary_rows: list[dict[str, Any]] = []
    failures = 0
    for record in records:
        record_id = str(record.get("record_id") or f"record_{len(summary_rows):03d}")
        try:
            result = minimal_api.run_record(
                record, mode=args.mode, out_dir=output / record_id, rule_id=args.rule
            )
        except contracts.ContractError as exc:
            failures += 1
            summary_rows.append({"record_id": record_id, "status": "INVALID", "error": str(exc)})
            unresolved_path = output / record_id / models_name("FILE_UNRESOLVED")
            unresolved_path.parent.mkdir(parents=True, exist_ok=True)
            unresolved_path.write_text(
                json.dumps({"record_id": record_id, "error": str(exc)}, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            continue
        except (OSError, ValueError) as exc:
            failures += 1
            summary_rows.append({"record_id": record_id, "status": "INVALID", "error": str(exc)})
            continue
        if result["status"] != "READY":
            failures += 1
        projection = result.get("projection") or {}
        summary_rows.append(
            {
                "record_id": record_id,
                "status": result["status"],
                "paths": len((result["artifacts"].get("core_graph") or {}).get("pathways") or []),
                "valid": bool(result["validation"].get("valid")),
                "unresolved": len(result["unresolved"]),
                "projection": str(projection.get("status") or "unresolved"),
                "reaction_graph_id": projection.get("graph_id"),
            }
        )
    summary = {
        "command": "run",
        "mode": args.mode,
        "records": len(records),
        "ready": sum(1 for row in summary_rows if row["status"] == "READY"),
        "projections": sum(
            1 for row in summary_rows if row.get("projection") == "projected"
        ),
        "failures": failures,
        "output": str(output),
        "rows": summary_rows,
    }
    output.mkdir(parents=True, exist_ok=True)
    contracts.write_json(output / "run_summary.json", summary)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"run ({args.mode}): {summary['records']} records -> "
            f"{summary['ready']} READY / {sum(1 for row in summary_rows if row['status'] != 'READY')} not READY / "
            f"{summary['projections']} projected"
        )
        for row in summary_rows:
            print(f"  {row['record_id']}: {row['status']} {row.get('error') or ''}".rstrip())
        print(f"  output: {output}")
    return 0 if failures == 0 else 3


# ---------------------------------------------------------------------------
# ACP snapshot export
# ---------------------------------------------------------------------------


def _run_export_acp(args: argparse.Namespace) -> int:
    from rph_core.v5.mechanism.minimal.acp_snapshot import export_snapshot, export_summary

    try:
        snapshot = export_snapshot(
            args.batch,
            args.out,
            predict_batch=args.predict_batch,
            geometry_root=args.geometry_root,
        )
    except (OSError, ValueError, contracts.ContractError) as exc:
        print(f"rph-p export-acp: {exc}", file=sys.stderr)
        return 2
    summary = export_summary(snapshot)
    counts = summary["status_counts"]
    print(
        f"export-acp ({snapshot['source']['mode']}): {summary['records']} records -> "
        f"{summary['systems']} systems, {summary['geometries']} geometries"
    )
    print(
        "  status: "
        + " | ".join(f"{status} {counts.get(status, 0)}" for status in ("READY", "REVIEW_REQUIRED", "UNSUPPORTED"))
    )
    print("  families: " + ", ".join(f"{key} {value}" for key, value in summary["families"].items()))
    print(f"  snapshot: {(Path(args.out) / 'snapshot.json').resolve()}")
    return 0


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point used by ``bin/rph-p`` and ``python -m ...mechanism.cli``."""

    arguments = list(sys.argv[1:] if argv is None else argv)
    command = next((arg for arg in arguments if not arg.startswith("-")), None)
    options = {arg.split("=", 1)[0] for arg in arguments if arg.startswith("--")}
    use_v2 = (
        command in {"capabilities", "sites", "apply", "verify"}
        or command == "run" and "--input" in options
        or command == "inspect" and "--graph" in options
    )
    if use_v2:
        from rph_core.utils.write_guard import guard_write_path
        from rph_preparation.cli import main as preparation_main

        return preparation_main(arguments, write_guard=lambda path: guard_write_path(path, tool="rph-p"))

    parser = build_parser()
    args = parser.parse_args(arguments)
    handler = getattr(args, "handler", None)
    if handler is not None:
        try:
            # Rule C-3: refuse to write a data root owned by a live rph-serve.
            guard_cli_writes(args, tool="rph-p")
            return int(handler(args))
        except WriteForbidden as exc:
            print(f"rph-p: {exc}", file=sys.stderr)
            return 2
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess/CLI
    raise SystemExit(main())
