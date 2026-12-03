"""``rph-f extract`` command line interface.

Contract (V5 implementation contract, section 3.5)::

    rph-f extract --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> \
                  --out <dir> [--json]

``--assets`` may be repeated to merge one asset file per fidelity level (for
example the L2 electronic-structure assets plus the L4 conformer assets); the
payloads are merged by :func:`rph_features.extract.merge_asset_payloads`.

Exit codes: ``0`` success, ``2`` contract/input error, ``1`` unexpected error.
``--json`` prints a machine-readable summary to stdout; human summaries go to
the logger (stderr).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.v5 import contracts

from rph_features.extract import extract_features, merge_asset_payloads
from rph_features.io import build_feature_index, write_feature_bundle

logger = logging.getLogger("rph_features.cli")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rph-f",
        description="RPH V5 independent feature extraction (F1-F4).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract = subparsers.add_parser(
        "extract", help="extract F1-F4 features from a graph and QC asset index"
    )
    extract.add_argument("--graph", required=True, type=Path, help="reaction_graph.v1.json")
    extract.add_argument(
        "--assets",
        required=True,
        type=Path,
        action="append",
        help="qc_asset.v1.json (repeatable; payloads are merged)",
    )
    extract.add_argument("--out", required=True, type=Path, help="output directory")
    extract.add_argument(
        "--specs",
        type=Path,
        default=None,
        help="optional JSON feature-specification overrides",
    )
    extract.add_argument(
        "--json", action="store_true", help="print a machine-readable summary to stdout"
    )
    return parser


def _read_json_mapping(path: Path, label: str) -> Mapping[str, Any]:
    try:
        payload = contracts.read_json_mapping(path)
    except contracts.ContractError as exc:
        raise contracts.ContractError(f"{label}: {exc}") from exc
    return payload


def _load_specs(path: Path | None) -> Mapping[str, Any] | None:
    if path is None:
        return None
    payload = _read_json_mapping(path, "feature specifications")
    return payload


def _summary(index: Mapping[str, Any], out_dir: Path) -> dict[str, Any]:
    missing = index.get("missing_summary") or {}
    return {
        "status": "ok",
        "schema_version": index.get("schema_version"),
        "feature_version": index.get("feature_version"),
        "profile_id": index.get("profile_id"),
        "graph_id": index.get("graph_id"),
        "qc_calls": index.get("qc_calls", 0),
        "out_dir": str(out_dir),
        "tables": index.get("tables"),
        "table_rows": index.get("table_rows"),
        "missing_total": missing.get("missing_total"),
        "features_total": missing.get("features_total"),
    }


def command_extract(args: argparse.Namespace) -> int:
    graph = _read_json_mapping(args.graph, "reaction graph")
    try:
        contracts.validate_reaction_graph(graph)
    except contracts.ContractError as exc:
        raise contracts.ContractError(f"reaction graph: {exc}") from exc
    asset_paths = [Path(path) for path in args.assets]
    payloads = [_read_json_mapping(path, "qc asset index") for path in asset_paths]
    for payload in payloads:
        if "assets" in payload:
            try:
                contracts.validate_qc_asset(payload)
            except contracts.ContractError as exc:
                raise contracts.ContractError(f"qc asset index: {exc}") from exc
    if len(payloads) == 1:
        assets = payloads[0]
    else:
        assets = merge_asset_payloads(
            payloads,
            source_dirs=[path.resolve().parent for path in asset_paths],
        )
    overrides = _load_specs(args.specs)

    bundle = extract_features(
        graph,
        assets,
        overrides,
        work_dir=asset_paths[0].resolve().parent,
    )
    index = write_feature_bundle(bundle, args.out)
    summary = _summary(index, args.out)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        logger.info(
            "extracted %s features (%s missing, %s QC calls) -> %s",
            summary["features_total"],
            summary["missing_total"],
            summary["qc_calls"],
            args.out,
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.command == "extract":
            return command_extract(args)
    except contracts.ContractError as exc:
        logger.error("contract error: %s", exc)
        return 2
    except OSError as exc:
        logger.error("input/output error: %s", exc)
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        logger.exception("unexpected extraction failure")
        return 1
    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
