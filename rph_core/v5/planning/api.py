"""Public API for the V5 planning/execution workstream (contract section 3.2).

Only five functions are part of the cross-workstream contract::

    load_profile(level, config=None) -> dict
    plan_jobs(graph, profile)      -> list[dict]   # obligations
    run_pending(obligations, resources, *, out_dir, graph, executor=None, resume=False) -> dict
    read_assets(path)               -> dict
    validate_assets(asset_file, graph=None) -> dict

Round-3 additive read-side helper (used by F and the future service layer)::

    verify_run_integrity(asset_file, *, run_dir=None) -> dict   # integrity_report.v1

Everything else (``profiles``/``obligations``/``store``/``assets``/``runner``)
is implementation detail that other workstreams should not import directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from rph_core.v5.planning import integrity as integrity_module
from rph_core.v5.planning.assets import read_asset_file, validate_asset_file
from rph_core.v5.planning.obligations import plan_jobs
from rph_core.v5.planning.profiles import load_profile, resolve_resources
from rph_core.v5.planning.runner import run_pending

__all__ = [
    "load_profile",
    "plan_jobs",
    "read_assets",
    "resolve_resources",
    "run_pending",
    "validate_assets",
    "verify_run_integrity",
]


def read_assets(path: Path) -> dict[str, Any]:
    """Read and structurally validate a ``qc_asset.v1.json`` file."""

    return read_asset_file(Path(path))


def validate_assets(
    asset_file: Mapping[str, Any] | Path | str,
    graph: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate asset evidence and return a detailed report."""

    payload: Mapping[str, Any]
    if isinstance(asset_file, (str, Path)):
        payload = read_asset_file(Path(asset_file))
    else:
        payload = asset_file
    return validate_asset_file(payload, graph)


def verify_run_integrity(
    asset_file: Mapping[str, Any] | Path | str,
    *,
    run_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Return the ``integrity_report.v1`` of a run (rules A2/A3/A7).

    Thin read-only wrapper over
    :func:`rph_core.v5.planning.integrity.verify_run` for the F workstream and
    the future service layer; the existing F read path is untouched.  Accepts
    the run directory, the path of a ``qc_asset.v1.json`` file, or an already
    parsed payload.  ``run_dir`` defaults to the asset file's parent directory
    so relative ``files[].path`` entries resolve correctly.
    """

    if isinstance(asset_file, Mapping):
        if run_dir is None:
            raise ValueError("run_dir is required when a parsed asset payload is passed")
        resolved_dir = Path(run_dir)
        report = _verify_payload(asset_file, run_dir=resolved_dir)
        report["asset_file"] = str(resolved_dir / "qc_asset.v1.json")
        return report
    path = Path(asset_file)
    if path.is_dir():
        return integrity_module.verify_run(path)
    resolved_dir = Path(run_dir) if run_dir is not None else path.parent
    return integrity_module.verify_run(resolved_dir, asset_file=path)


def _verify_payload(payload: Mapping[str, Any], *, run_dir: Path) -> dict[str, Any]:
    """Verify an in-memory asset payload against a run directory."""

    import json
    import tempfile

    with tempfile.TemporaryDirectory(prefix="rph_integrity_") as staging:
        staging_path = Path(staging) / "qc_asset.v1.json"
        staging_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return integrity_module.verify_run(run_dir, asset_file=staging_path)
