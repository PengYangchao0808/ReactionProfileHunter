"""Public API for the V5 planning/execution workstream (contract section 3.2).

Only five functions are part of the cross-workstream contract::

    load_profile(level, config=None) -> dict
    plan_jobs(graph, profile)      -> list[dict]   # obligations
    run_pending(obligations, resources, *, out_dir, graph, executor=None, resume=False) -> dict
    read_assets(path)               -> dict
    validate_assets(asset_file, graph=None) -> dict

Everything else (``profiles``/``obligations``/``store``/``assets``/``runner``)
is implementation detail that other workstreams should not import directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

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
