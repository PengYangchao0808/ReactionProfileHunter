"""``rph-p`` command line interface for the V5 Agent P workstream.

Usage (matches ``docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`` section 3.5)::

    rph-p compile --candidates <structure_candidates.v1.json> \\
                  --edits <approved_edits.v1.json> \\
                  --template "[3+2]" --out <dir> [--json]

Exit codes: ``0`` success, ``2`` contract/input error.  Library code never
prints; only this CLI layer emits human-readable summaries (``print`` is the
allowed CLI exception documented in the repository AGENTS.md).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism import api

logger = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rph-p",
        description="ReactionProfileHunter V5 stage-1 Agent P (chemistry definition / S0)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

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
        help="compile structure candidates + approved edits into reaction_graph.v1.json",
    )
    compile_parser.add_argument(
        "--candidates",
        required=True,
        help="path to structure_candidates.v1.json",
    )
    compile_parser.add_argument(
        "--edits",
        required=True,
        help="path to approved_edits.v1.json",
    )
    compile_parser.add_argument(
        "--template",
        default="[3+2]",
        help="mechanism template name from config/mechanism_templates.yaml",
    )
    compile_parser.add_argument(
        "--out",
        required=True,
        help="output directory for reaction_graph.v1.json",
    )
    compile_parser.add_argument(
        "--revision",
        type=int,
        default=1,
        help="reaction graph revision (default: 1)",
    )
    compile_parser.add_argument(
        "--json",
        action="store_true",
        help="print a machine-readable summary to stdout",
    )
    compile_parser.set_defaults(handler=_run_compile)
    return parser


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


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point used by ``bin/rph-p`` and ``python -m ...mechanism.cli``."""

    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = getattr(args, "handler", None)
    if handler is not None:
        return int(handler(args))
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess/CLI
    raise SystemExit(main())
