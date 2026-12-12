"""``rph-t`` command layer: import-workbook / fit / evaluate / coverage.

The module is importable (``python -m rph_ml.cli``) and is also what
``bin/rph-t`` delegates to.  Library code never prints; this CLI layer is the
one place allowed to emit human-readable summaries and ``--json`` output.

Exit codes follow the contract: ``0`` success, ``2`` contract/input error,
``3`` partial success (for example a not-estimable fit that still wrote its
diagnostics).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Sequence

from rph_core.v5.contracts import ContractError, write_json
from rph_core.utils.write_guard import WriteForbidden, guard_cli_writes
from rph_ml.api import coverage_report, evaluate, fit_models, import_workbook, link_identity_bridge
from rph_ml.admission import DEFAULT_TRAINING_MODE, TRAINING_MODES

logger = logging.getLogger(__name__)


def _usage_marker(observations_path: Path) -> dict[str, Any] | None:
    """Return the closest ``usage.json`` marker for an observation ledger."""

    for directory in (observations_path.parent, observations_path.parent.parent):
        marker = directory / "usage.json"
        if not marker.is_file():
            continue
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {"trainable": False, "forbid_training": True, "reason": f"unreadable {marker}: {exc}"}
        if isinstance(payload, dict):
            return payload
    return None


def _configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)


def _parse_models(value: str | None) -> tuple[str, ...]:
    if not value:
        return ("B0", "B1", "B2", "B3")
    models = tuple(part.strip() for part in value.split(",") if part.strip())
    if not models:
        raise ContractError("--models must name at least one model")
    return models


def _json_default(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict("records")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, default=_json_default, ensure_ascii=False))
    else:
        print(json.dumps(payload, default=_json_default, ensure_ascii=False, indent=2))


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="print a machine-readable JSON summary")


def _add_admission_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--training-mode",
        choices=TRAINING_MODES,
        default=DEFAULT_TRAINING_MODE,
        help=(
            "rule-A6 training admission mode: 'exploratory' (default; records the "
            "admission decisions but is never real training data) or 'real' "
            "(only admitted rows are trained on)"
        ),
    )
    parser.add_argument(
        "--label-evidence",
        default=None,
        help="optional observation_evidence.v1 / label evidence JSON for rule A6",
    )
    parser.add_argument(
        "--feature-provenance",
        default=None,
        help="optional feature_provenance.v1.json when --features is plain parquet",
    )
    parser.add_argument(
        "--admission-report",
        default=None,
        help="optional output path for admission_report.v1.json",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rph-t", description="ReactionProfileHunter V5 training (Agent T)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    importer = subparsers.add_parser("import-workbook", help="read the source workbook into observations.parquet")
    importer.add_argument("--workbook", required=True, help="source .xlsx workbook")
    importer.add_argument("--out", required=True, help="output directory")
    importer.add_argument("--sheet", default="Sheet1")
    importer.add_argument("--header-row", type=int, default=2)
    _add_common(importer)

    link = subparsers.add_parser(
        "link",
        help="derive identity_bridge.v1 linking reaction-graph entities to observations",
    )
    link.add_argument("--graph", required=True, help="reaction_graph.v1.json")
    link.add_argument("--observations", required=True, help="observations.parquet")
    link.add_argument("--out", required=True, help="output directory")
    _add_common(link)

    fit = subparsers.add_parser("fit", help="fit B0-B3 fold-aware baselines")
    fit.add_argument("--observations", required=True, help="observations.parquet")
    fit.add_argument("--features", required=True, help="F feature bundle directory or parquet")
    fit.add_argument("--out", required=True)
    fit.add_argument("--target", default="yield")
    fit.add_argument("--models", default=None, help="comma separated subset of B0,B1,B2,B3")
    fit.add_argument("--folds", default=None, help="optional existing fold_assignments.parquet")
    fit.add_argument("--bridge", default=None, help="optional identity_bridge.v1.json")
    fit.add_argument(
        "--min-trainable",
        type=int,
        default=3,
        help="minimum trainable rows; lowering it enables the explicit degenerate tiny-n path",
    )
    _add_admission_options(fit)
    _add_common(fit)

    evaluate_parser = subparsers.add_parser("evaluate", help="write evaluation.v1.json")
    evaluate_parser.add_argument("--observations", required=True)
    evaluate_parser.add_argument("--features", required=True)
    evaluate_parser.add_argument("--out", required=True)
    evaluate_parser.add_argument("--target", default="yield")
    evaluate_parser.add_argument("--models", default=None)
    evaluate_parser.add_argument("--folds", default=None)
    evaluate_parser.add_argument("--bridge", default=None, help="optional identity_bridge.v1.json")
    evaluate_parser.add_argument("--min-trainable", type=int, default=3)
    _add_admission_options(evaluate_parser)
    _add_common(evaluate_parser)

    coverage = subparsers.add_parser("coverage", help="write coverage.v1.json")
    coverage.add_argument("--observations", required=True)
    coverage.add_argument("--graph", default=None, help="optional reaction_graph.v1.json")
    coverage.add_argument("--out", required=True)
    coverage.add_argument("--structure-candidates", default=None)
    _add_common(coverage)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one CLI command and return the process exit code."""

    _configure_logging()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        # Rule C-3: refuse to write a data root owned by a live rph-serve.
        guard_cli_writes(args, tool="rph-t")
        if args.command == "import-workbook":
            result = import_workbook(
                Path(args.workbook),
                Path(args.out),
                sheet=args.sheet,
                header_row=args.header_row,
            )
            summary = {
                "command": "import-workbook",
                "observations": int(len(result["observations"])),
                "source": result["source"],
                "artifacts": result["artifacts"],
                "coverage": {
                    "source_rows": result["coverage"]["source_coverage"]["total_source_rows"],
                    "trainable": result["coverage"]["training"]["observations_trainable"],
                },
            }
            _emit(summary, as_json=args.json)
            return 0

        if args.command == "link":
            result = link_identity_bridge(Path(args.graph), Path(args.observations), Path(args.out))
            links = [
                {
                    "entity_id": link["entity_id"],
                    "entity_kind": link["entity_kind"],
                    "status": link["status"],
                    "matched_sides": link.get("matched_sides"),
                    "aliases": [alias.get("value") for alias in link.get("aliases", [])],
                    "observation_ids": link.get("observation_ids", []),
                    "reason": link.get("reason"),
                }
                for link in result["links"]
            ]
            summary = {
                "command": "link",
                "graph_id": result["graph_id"],
                "summary": result["summary"],
                "links": links,
                "artifact": result["artifact"],
            }
            _emit(summary, as_json=args.json)
            return 0

        if args.command == "fit":
            models = _parse_models(args.models)
            observations_path = Path(args.observations)
            marker = _usage_marker(observations_path)
            if marker is not None and (
                marker.get("trainable") is False or marker.get("forbid_training") is True
            ):
                split = marker.get("split") or marker.get("usage") or "held-out"
                print(
                    f"rph-t fit: {observations_path} is marked split={split!r}, "
                    "trainable=false; refusing to train on a held-out split",
                    file=sys.stderr,
                )
                return 2
            result = fit_models(
                Path(args.observations),
                Path(args.features),
                Path(args.out),
                target=args.target,
                models=models,
                folds=Path(args.folds) if args.folds else None,
                bridge=Path(args.bridge) if args.bridge else None,
                min_trainable=args.min_trainable,
                training_mode=args.training_mode,
                label_evidence=Path(args.label_evidence) if args.label_evidence else None,
                feature_provenance=Path(args.feature_provenance) if args.feature_provenance else None,
            )
            admission_path = result.get("artifacts", {}).get("admission_report")
            if args.admission_report:
                payload = result.get("admission_report")
                if payload is not None:
                    write_json(Path(args.admission_report), payload)
                    admission_path = str(args.admission_report)
            feature_report = result.get("feature_report", {}) or {}
            family_columns = feature_report.get("family_columns", {}) or {}
            intrinsic_columns = feature_report.get("intrinsic_columns", []) or []
            summary = {
                "command": "fit",
                "status": result.get("status"),
                "training_mode": result.get("training_mode", args.training_mode),
                "admission": result.get("admission"),
                "admission_report": admission_path,
                "input_provenance": result.get("input_provenance"),
                "n_trainable": result.get("n_trainable"),
                "min_trainable": result.get("min_trainable", args.min_trainable),
                "degenerate_reason": result.get("degenerate_reason"),
                "models": list(result.get("metrics", {}).get("models", {})),
                "fold_fingerprint": result.get("fold_fingerprint"),
                "feature_join": {
                    "n_intrinsic_columns": len(intrinsic_columns),
                    "n_intrinsic_columns_with_values": feature_report.get(
                        "n_intrinsic_columns_with_values"
                    ),
                    "n_condition_columns": len(feature_report.get("condition_columns", []) or []),
                    "by_family": {family: len(columns) for family, columns in family_columns.items()},
                    "intrinsic_status": feature_report.get("intrinsic_status"),
                    "identity_aliases": feature_report.get("identity_aliases"),
                },
                "identity_bridge": result.get("identity_bridge"),
                "oof_rows": int(len(result.get("oof_yield", [])))
                if result.get("oof_yield") is not None
                else 0,
                "artifacts": result.get("artifacts"),
                "missing_reasons": feature_report.get("missing_reasons"),
            }
            _emit(summary, as_json=args.json)
            return 0 if result.get("status") == "ok" else 3

        if args.command == "evaluate":
            models = _parse_models(args.models)
            payload = evaluate(
                Path(args.observations),
                Path(args.features),
                Path(args.out),
                target=args.target,
                models=models,
                folds=Path(args.folds) if args.folds else None,
                bridge=Path(args.bridge) if args.bridge else None,
                min_trainable=args.min_trainable,
                training_mode=args.training_mode,
                label_evidence=Path(args.label_evidence) if args.label_evidence else None,
                feature_provenance=Path(args.feature_provenance) if args.feature_provenance else None,
            )
            admission_path = (payload.get("artifacts") or {}).get("admission_report")
            if args.admission_report:
                from rph_core.v5.contracts import read_json

                admission = read_json(
                    Path(args.out) / "admission_report.v1.json"
                )
                write_json(Path(args.admission_report), admission)
                admission_path = str(args.admission_report)
            summary = {
                "command": "evaluate",
                "status": payload.get("status"),
                "training_mode": payload.get("training_mode", args.training_mode),
                "admission": payload.get("admission"),
                "admission_report": admission_path,
                "n_trainable": payload.get("n_trainable"),
                "degenerate_reason": payload.get("degenerate_reason"),
                "models": list(payload.get("models", {})),
                "fold_fingerprint": payload.get("fold_fingerprint"),
                "ablation_steps": len(payload.get("ablation", {}).get("steps", [])),
                "identity_bridge": payload.get("identity_bridge"),
                "artifact": str(Path(args.out) / "evaluation.v1.json"),
            }
            _emit(summary, as_json=args.json)
            return 0 if payload.get("status") == "ok" else 3

        if args.command == "coverage":
            payload = coverage_report(
                Path(args.observations),
                Path(args.graph) if args.graph else None,
                Path(args.out),
                structure_candidates=Path(args.structure_candidates) if args.structure_candidates else None,
            )
            summary = {
                "command": "coverage",
                "source_rows": payload["source_coverage"]["total_source_rows"],
                "registered_rows": payload["source_coverage"]["registered_source_rows"],
                "mechanism_status": payload["mechanism_completion"]["status"],
                "mechanism_estimated_paths": payload["mechanism_completion"]["estimated_paths"],
                "trainable": payload["training"]["observations_trainable"],
                "substrate_groups": payload["training"]["substrate_groups"],
                "documents": payload["training"]["unique_documents"],
                "artifact": payload.get("artifact"),
            }
            _emit(summary, as_json=args.json)
            return 0
    except WriteForbidden as exc:
        logger.error("%s", exc)
        if args.json:
            print(json.dumps({"command": args.command, "error": "forbidden_writer", "message": str(exc)}))
        return 2
    except ContractError as exc:
        logger.error("contract error: %s", exc)
        if args.json:
            print(json.dumps({"command": args.command, "error": "contract_error", "message": str(exc)}))
        return 2
    except (FileNotFoundError, KeyError, ValueError) as exc:
        logger.error("input error: %s", exc)
        if args.json:
            print(json.dumps({"command": args.command, "error": type(exc).__name__, "message": str(exc)}))
        return 2
    parser.error(f"unhandled command {args.command!r}")
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
