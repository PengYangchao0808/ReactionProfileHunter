#!/usr/bin/env python
"""Rebuild ``refinement_manifest_v1`` sidecars from the run's own evidence.

Why this exists
---------------
A TS asset gets a minimal refinement-manifest sidecar so downstream feature
extraction can validate the geometry hash, theory profile and two-endpoint
identity.  The sidecar rides on the **IRC** asset (the one that carries
``irc_endpoints``), but the Hessian lives on the sibling ``ts_opt`` /
``frequency`` asset of the same step.  Older writers classified the saddle from
the IRC evidence alone, which never has a frequency block, so every real run
was written as ``minimum`` with zero imaginary modes and F3 rejected it as
``ts_evidence_invalid``.  A second, rarer case left a *dry-run* sidecar
(``fidelity: v5_stage1_dry_run``) attached to a real asset.

This script re-derives each sidecar from the asset file with the fixed
``refinement_manifest_payload`` (sibling frequency evidence included) and
refreshes the recorded ``files[].sha256``.  It is idempotent: a correct sidecar
is reported as ``unchanged``.

Usage
-----
    # dry-run (default): show what would change, write nothing
    .venv/bin/python scripts/v5/repair_refinement_manifests.py \
        --run-root .v5_local/batch2_20261204/row_006/runs

    # apply, keeping the original files under a backup dir
    .venv/bin/python scripts/v5/repair_refinement_manifests.py \
        --run-root .v5_local/batch2_20261204/row_006/runs --apply \
        --backup-dir .v5_local/analysis_20261209/repair_backup/row_006

``--run-root`` is scanned for ``L*/qc_asset.v1.json``; ``--asset-file`` can be
passed instead (repeatable) for a single level.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from rph_core.v5.planning import assets as asset_module  # noqa: E402
from rph_core.v5.contracts import read_json_mapping, validate_qc_asset, write_json  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _discover(asset_files: Sequence[Path], run_root: Path | None) -> list[Path]:
    found = [Path(item) for item in asset_files]
    if run_root is not None:
        found.extend(sorted(Path(run_root).glob("L*/qc_asset.v1.json")))
    unique: list[Path] = []
    seen: set[Path] = set()
    for path in found:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return unique


def _backup(path: Path, backup_dir: Path) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / path.name
    if not target.exists():
        shutil.copy2(path, target)


def repair_asset_file(
    asset_file: Path, *, apply: bool, backup_dir: Path | None
) -> list[dict[str, Any]]:
    """Rebuild every refinement sidecar in one ``qc_asset.v1.json``."""

    payload = read_json_mapping(asset_file)
    validate_qc_asset(payload)
    assets = list(payload.get("assets") or [])
    base_dir = asset_file.parent
    report: list[dict[str, Any]] = []
    changed = False

    for asset in assets:
        evidence = dict(asset.get("evidence") or {})
        relative = evidence.get("refinement_manifest")
        if not relative:
            continue
        asset_id = str(asset.get("asset_id"))
        manifest_path = base_dir / str(relative)
        old_payload = read_json_mapping(manifest_path) if manifest_path.exists() else None
        new_payload = asset_module.refinement_manifest_payload(
            asset,
            run_id=asset.get("run_id"),
            frequency_evidence=asset_module.select_ts_frequency_evidence(asset, assets),
        )
        if new_payload is None:
            report.append(
                {
                    "asset_id": asset_id,
                    "manifest": str(manifest_path),
                    "status": "skipped_no_payload",
                }
            )
            continue
        if old_payload == new_payload:
            report.append({"asset_id": asset_id, "manifest": str(manifest_path), "status": "unchanged"})
            continue

        old_structure = (old_payload or {}).get("structures") or [{}]
        new_structure = new_payload.get("structures") or [{}]
        report.append(
            {
                "asset_id": asset_id,
                "manifest": str(manifest_path),
                "status": "would_rebuild" if not apply else "rebuilt",
                "old_fidelity": (old_payload or {}).get("fidelity"),
                "new_fidelity": new_payload.get("fidelity"),
                "old_class": (old_structure[0].get("ts_classification") or {}).get(
                    "stationary_point_class"
                ),
                "new_class": (new_structure[0].get("ts_classification") or {}).get(
                    "stationary_point_class"
                ),
                "old_imag": (old_structure[0].get("ts_classification") or {}).get(
                    "imaginary_mode_count"
                ),
                "new_imag": (new_structure[0].get("ts_classification") or {}).get(
                    "imaginary_mode_count"
                ),
            }
        )
        if not apply:
            continue

        if backup_dir is not None:
            _backup(asset_file, backup_dir)
            if manifest_path.exists():
                _backup(manifest_path, backup_dir)
        write_json(manifest_path, new_payload)
        files = [dict(item) for item in asset.get("files") or []]
        for entry in files:
            if entry.get("kind") == "refinement_manifest" and entry.get("path") == relative:
                entry["sha256"] = _sha256(manifest_path)
        asset["files"] = files
        changed = True

    if apply and changed:
        payload["assets"] = assets
        validate_qc_asset(payload)
        write_json(asset_file, payload)
    return report


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-root", type=Path, default=None, help="run dir scanned for L*/qc_asset.v1.json")
    parser.add_argument("--asset-file", type=Path, action="append", default=[], help="explicit qc_asset.v1.json (repeatable)")
    parser.add_argument("--apply", action="store_true", help="write the repaired sidecars (default: dry run)")
    parser.add_argument("--backup-dir", type=Path, default=None, help="where to copy originals before rewriting")
    args = parser.parse_args(list(argv) if argv is not None else None)

    files = _discover(args.asset_file, args.run_root)
    if not files:
        parser.error("no asset file found; pass --run-root or --asset-file")
    rows: list[dict[str, Any]] = []
    for asset_file in files:
        for entry in repair_asset_file(
            asset_file,
            apply=args.apply,
            backup_dir=args.backup_dir,
        ):
            entry["asset_file"] = str(asset_file)
            rows.append(entry)

    header = f"{'status':16s} {'asset_file':52s} {'asset_id':18s} {'class':26s} {'fidelity':30s} imag"
    print(header)
    print("-" * len(header))
    for row in rows:
        class_text = (
            f"{row.get('old_class')} -> {row.get('new_class')}"
            if row.get("old_class") is not None
            else str(row.get("new_class"))
        )
        fidelity_text = (
            f"{row.get('old_fidelity')} -> {row.get('new_fidelity')}"
            if row.get("old_fidelity") is not None
            else str(row.get("new_fidelity"))
        )
        imag_text = (
            f"{row.get('old_imag')} -> {row.get('new_imag')}"
            if row.get("old_imag") is not None
            else str(row.get("new_imag"))
        )
        print(
            f"{row['status']:16s} {row['asset_file'][:52]:52s} {row['asset_id']:18s} "
            f"{class_text:26s} {fidelity_text:30s} {imag_text}"
        )
    changes = sum(1 for row in rows if row["status"] in {"would_rebuild", "rebuilt"})
    mode = "rebuilt" if args.apply else "would rebuild"
    print(f"\n{len(rows)} sidecar(s) inspected, {changes} {mode}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
