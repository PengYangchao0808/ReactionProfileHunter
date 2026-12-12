"""``rph-f`` command line interface.

Contract (V5 implementation contract, section 3.5)::

    rph-f extract --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> \
                  --out <dir> [--integrity-report <integrity_report.v1.json>] [--json]
    rph-f profile --graph ... --assets ... --out <dir> [--json]
    rph-f fields  --assets ... [--out <dir>] [--json]
    rph-f descriptor --features <bundle dir> [--out <file.json>] [--json]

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
from rph_core.utils.write_guard import WriteForbidden, guard_cli_writes

from rph_features.descriptor import build_descriptor_table
from rph_features.extract import extract_features, merge_asset_payloads
from rph_features.fields import build_field_asset_manifest, write_field_asset_manifest
from rph_features.io import read_feature_bundle, write_feature_bundle
from rph_features.profile import build_energy_profile, write_energy_profile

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
        "--integrity-report",
        type=Path,
        default=None,
        help="optional integrity_report.v1.json used by the rule-A5 gate (A7)",
    )
    extract.add_argument(
        "--specs",
        type=Path,
        default=None,
        help="optional JSON feature-specification overrides",
    )
    extract.add_argument(
        "--json", action="store_true", help="print a machine-readable summary to stdout"
    )

    profile = subparsers.add_parser(
        "profile", help="write energy_profile.v1.json (Delta E = sum nu_i E_i, section 8.5)"
    )
    profile.add_argument("--graph", required=True, type=Path)
    profile.add_argument("--assets", required=True, type=Path, action="append")
    profile.add_argument("--out", required=True, type=Path)
    profile.add_argument("--integrity-report", type=Path, default=None)
    profile.add_argument("--json", action="store_true")

    fields = subparsers.add_parser(
        "fields", help="index declared field artifacts (field_asset_manifest.v1, section 8.2)"
    )
    fields.add_argument("--assets", required=True, type=Path, action="append")
    fields.add_argument("--out", type=Path, default=None, help="optional output directory")
    fields.add_argument("--integrity-report", type=Path, default=None)
    fields.add_argument("--json", action="store_true")

    descriptor = subparsers.add_parser(
        "descriptor", help="build the read-only descriptor_table.v1 projection (D-025)"
    )
    descriptor.add_argument("--features", required=True, type=Path, help="feature bundle directory")
    descriptor.add_argument("--out", type=Path, default=None)
    descriptor.add_argument("--json", action="store_true")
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


def _load_asset_bundle(
    asset_paths: Sequence[Path],
    integrity_path: Path | None,
) -> tuple[Mapping[str, Any], Any]:
    """Read one or more asset indexes and merge them (with their integrity)."""

    payloads = [_read_json_mapping(path, "qc asset index") for path in asset_paths]
    integrity: Any = integrity_path
    for payload in payloads:
        if "assets" in payload:
            try:
                contracts.validate_qc_asset(payload)
            except contracts.ContractError as exc:
                raise contracts.ContractError(f"qc asset index: {exc}") from exc
    if len(payloads) == 1:
        assets = dict(payloads[0])
        if integrity is not None:
            assets["integrity"] = str(integrity) if isinstance(integrity, Path) else integrity
        return assets, integrity
    assets = merge_asset_payloads(
        payloads,
        source_dirs=[path.resolve().parent for path in asset_paths],
    )
    if integrity is not None:
        assets = dict(assets)
        assets["integrity"] = str(integrity) if isinstance(integrity, Path) else integrity
    return assets, integrity


def _asset_context(assets: Mapping[str, Any], work_dir: Path):
    from rph_features import sources

    return sources.normalize_asset_index(assets, work_dir=work_dir)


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
        "execution_modes": index.get("execution_modes"),
        "provenance_file": index.get("provenance_file"),
        "missing_total": missing.get("missing_total"),
        "features_total": missing.get("features_total"),
    }


def command_extract(args: argparse.Namespace) -> int:
    graph = _read_json_mapping(args.graph, "reaction graph")
    try:
        contracts.validate_reaction_graph(graph)
    except contracts.ContractError as exc:
        raise contracts.ContractError(f"reaction graph: {exc}") from exc
    assets, integrity = _load_asset_bundle(
        [Path(path) for path in args.assets], args.integrity_report
    )
    overrides = _load_specs(args.specs)

    bundle = extract_features(
        graph,
        assets,
        overrides,
        work_dir=Path(args.assets[0]).resolve().parent,
        integrity=integrity,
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


def command_profile(args: argparse.Namespace) -> int:
    graph = _read_json_mapping(args.graph, "reaction graph")
    contracts.validate_reaction_graph(graph)
    assets, integrity = _load_asset_bundle(
        [Path(path) for path in args.assets], args.integrity_report
    )
    ctx = _asset_context(assets, Path(args.assets[0]).resolve().parent)
    payload = build_energy_profile(graph, ctx)
    path = write_energy_profile(payload, args.out)
    summary = {
        "status": "ok",
        "schema_version": payload["schema_version"],
        "graph_id": payload.get("graph_id"),
        "points": len(payload["points"]),
        "pathways": len(payload["pathways"]),
        "comparisons": len(payload["comparisons"]),
        "ok_points": sum(1 for point in payload["points"] if point["status"] == "ok"),
        "artifact": str(path),
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        logger.info("energy profile -> %s (%s points)", path, summary["points"])
    return 0


def command_fields(args: argparse.Namespace) -> int:
    assets, _integrity = _load_asset_bundle(
        [Path(path) for path in args.assets], args.integrity_report
    )
    ctx = _asset_context(assets, Path(args.assets[0]).resolve().parent)
    payload = build_field_asset_manifest(ctx)
    artifact = None
    if args.out is not None:
        artifact = str(write_field_asset_manifest(payload, args.out))
    summary = {
        "status": "ok",
        "schema_version": payload["schema_version"],
        "entries": payload["summary"]["entries"],
        "available": payload["summary"]["available"],
        "excluded_assets": payload["summary"]["excluded_assets"],
        "artifact": artifact,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        logger.info("field asset manifest: %s entries", summary["entries"])
    return 0


def command_descriptor(args: argparse.Namespace) -> int:
    bundle = read_feature_bundle(args.features)
    payload = build_descriptor_table(bundle)
    artifact = None
    if args.out is not None:
        contracts.write_json(Path(args.out), payload)
        artifact = str(args.out)
    summary = {
        "status": "ok",
        "schema_version": payload["schema_version"],
        "feature_version": payload.get("feature_version"),
        "entities": len(payload["entities"]),
        "entries": len(payload["entries"]),
        "artifact": artifact,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        logger.info("descriptor table: %s entries", summary["entries"])
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        # Rule C-3: refuse to write a data root owned by a live rph-serve.
        guard_cli_writes(args, tool="rph-f")
        if args.command == "extract":
            return command_extract(args)
        if args.command == "profile":
            return command_profile(args)
        if args.command == "fields":
            return command_fields(args)
        if args.command == "descriptor":
            return command_descriptor(args)
    except WriteForbidden as exc:
        print(f"rph-f: {exc}", file=sys.stderr)
        return 2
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
