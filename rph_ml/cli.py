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

from rph_core.v5.contracts import ContractError
from rph_ml.api import coverage_report, evaluate, fit_models, import_workbook

logger = logging.getLogger(__name__)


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rph-t", description="ReactionProfileHunter V5 training (Agent T)")
    subparsers = parser.add_subparsers(dest="command", required=True)

    importer = subparsers.add_parser("import-workbook", help="read the source workbook into observations.parquet")
    importer.add_argument("--workbook", required=True, help="source .xlsx workbook")
    importer.add_argument("--out", required=True, help="output directory")
    importer.add_argument("--sheet", default="Sheet1")
    importer.add_argument("--header-row", type=int, default=2)
    _add_common(importer)

    fit = subparsers.add_parser("fit", help="fit B0-B3 fold-aware baselines")
    fit.add_argument("--observations", required=True, help="observations.parquet")
    fit.add_argument("--features", required=True, help="F feature bundle directory or parquet")
    fit.add_argument("--out", required=True)
    fit.add_argument("--target", default="yield")
    fit.add_argument("--models", default=None, help="comma separated subset of B0,B1,B2,B3")
    fit.add_argument("--folds", default=None, help="optional existing fold_assignments.parquet")
    _add_common(fit)

    evaluate_parser = subparsers.add_parser("evaluate", help="write evaluation.v1.json")
    evaluate_parser.add_argument("--observations", required=True)
    evaluate_parser.add_argument("--features", required=True)
    evaluate_parser.add_argument("--out", required=True)
    evaluate_parser.add_argument("--target", default="yield")
    evaluate_parser.add_argument("--models", default=None)
    evaluate_parser.add_argument("--folds", default=None)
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

        if args.command == "fit":
            models = _parse_models(args.models)
            result = fit_models(
                Path(args.observations),
                Path(args.features),
                Path(args.out),
                target=args.target,
                models=models,
                folds=Path(args.folds) if args.folds else None,
            )
            summary = {
                "command": "fit",
                "status": result.get("status"),
                "n_trainable": result.get("n_trainable"),
                "models": list(result.get("metrics", {}).get("models", {})),
                "fold_fingerprint": result.get("fold_fingerprint"),
                "artifacts": result.get("artifacts"),
                "missing_reasons": (result.get("feature_report", {}) or {}).get("missing_reasons"),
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
            )
            summary = {
                "command": "evaluate",
                "status": payload.get("status"),
                "n_trainable": payload.get("n_trainable"),
                "models": list(payload.get("models", {})),
                "fold_fingerprint": payload.get("fold_fingerprint"),
                "ablation_steps": len(payload.get("ablation", {}).get("steps", [])),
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
