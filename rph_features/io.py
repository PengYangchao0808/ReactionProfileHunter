"""Feature bundle IO: three parquet tables plus the JSON artifacts.

The on-disk layout is the exchange format consumed by Agent T::

    <out_dir>/species_features.parquet
    <out_dir>/path_features.parquet
    <out_dir>/pair_features.parquet
    <out_dir>/features.v1.json
    <out_dir>/feature_provenance.v1.json

Every parquet file is written with the *round-3* column contract of
:mod:`rph_features.schema` (the frozen long-table columns plus the
``execution_mode``/``derivation`` traceability columns, decision D-026),
atomically (temporary file plus ``os.replace``).  The JSON index is written
through :func:`rph_core.v5.contracts.write_json` and validated with
:func:`rph_core.v5.contracts.validate_features_index`.

Read compatibility (D-016 principle): a bundle written before round 3 (legacy
11/13-column tables and an index without ``execution_modes``) is still readable;
its missing traceability is adapted to ``execution_mode="unknown"`` /
``derivation=None`` so downstream admission sees legacy provenance instead of a
parse failure.
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from rph_core.v5 import contracts

from rph_features import schema, specs

logger = logging.getLogger(__name__)

#: Bundle table name -> published parquet filename.
TABLE_FILES: Mapping[str, str] = {
    "species": contracts.FILE_SPECIES_FEATURES,
    "path": contracts.FILE_PATH_FEATURES,
    "pair": contracts.FILE_PAIR_FEATURES,
}

#: Index keys that point at sidecar artifacts instead of being embedded.
_SIDECAR_INDEX_KEYS = frozenset({"tables", "feature_provenance", "feature_specs"})


def _require_columns(table: str, frame: pd.DataFrame, *, allow_legacy: bool) -> str:
    if allow_legacy:
        try:
            return schema.validate_feature_table_columns(table, frame.columns)
        except contracts.ContractError:
            raise
    actual = [str(column) for column in frame.columns]
    expected = list(schema.feature_columns(table))
    if actual != expected:
        raise contracts.ContractError(
            f"{table} feature table columns do not match the round-3 contract: "
            f"expected {expected}, got {actual}"
        )
    return "v2"


def _as_frame(table: str, value: Any, *, allow_legacy: bool = False) -> pd.DataFrame:
    if isinstance(value, pd.DataFrame):
        frame = value.copy()
    else:
        frame = pd.DataFrame(value)
    layout = _require_columns(table, frame, allow_legacy=allow_legacy)
    if layout == "legacy":
        frame = adapt_legacy_table(frame)
    return frame


def adapt_legacy_table(frame: pd.DataFrame) -> pd.DataFrame:
    """Return a legacy feature table with the round-3 columns adapted.

    Historical tables are not rewritten on disk; in memory they gain
    ``execution_mode="unknown"`` and ``derivation=None`` (D-016: readable, never
    admitted as real training data).
    """

    adapted = frame.copy()
    if "execution_mode" not in adapted.columns:
        adapted["execution_mode"] = "unknown"
    if "derivation" not in adapted.columns:
        adapted["derivation"] = None
    return adapted


def _json_safe(value: Any) -> Any:
    """Recursively convert a payload into strict JSON-safe primitives."""

    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value
    if hasattr(value, "item") and callable(value.item):
        return _json_safe(value.item())
    return str(value)


def _write_parquet_atomic(frame: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        frame.to_parquet(temporary_path, index=False)
        os.replace(temporary_path, path)
    except Exception:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
        raise
    return path


def build_feature_provenance(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Build the ``feature_provenance.v1`` payload of an in-memory bundle."""

    payload = bundle.get("feature_provenance")
    if isinstance(payload, Mapping):
        return _json_safe(dict(payload))
    provenance = bundle.get("provenance")
    if not isinstance(provenance, Mapping):
        provenance = {}
    execution_modes = _json_safe(
        bundle.get("execution_modes")
        or provenance.get("execution_modes")
        or {"real": 0, "dry_run": 0, "skeleton": 0, "unknown": 0}
    )
    return {
        "schema_version": schema.SCHEMA_FEATURE_PROVENANCE,
        "feature_version": bundle.get("feature_version") or specs.FEATURE_VERSION,
        "graph_id": bundle.get("graph_id"),
        "derivation": _json_safe(bundle.get("derivation") or {}),
        "execution_modes": execution_modes,
        "source_assets": _json_safe(provenance.get("source_assets") or {}),
        "rows": [],
    }


def build_feature_index(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Build the ``features.v1.json`` payload from an in-memory bundle."""

    tables = bundle.get("tables")
    if not isinstance(tables, Mapping):
        raise contracts.ContractError("feature bundle is missing its tables mapping")
    frames: dict[str, pd.DataFrame] = {}
    for table in TABLE_FILES:
        if table not in tables:
            raise contracts.ContractError(f"feature bundle is missing table {table!r}")
        frames[table] = _as_frame(table, tables[table])

    index: dict[str, Any] = {
        key: _json_safe(value)
        for key, value in bundle.items()
        if key not in _SIDECAR_INDEX_KEYS
    }
    index.setdefault("schema_version", contracts.SCHEMA_FEATURES_INDEX)
    index.setdefault("feature_version", specs.FEATURE_VERSION)
    index.setdefault("profile_id", "unprofiled")
    index["tables"] = {table: filename for table, filename in TABLE_FILES.items()}
    index["table_rows"] = {table: int(len(frame)) for table, frame in frames.items()}
    index.setdefault("execution_modes", {"real": 0, "dry_run": 0, "skeleton": 0, "unknown": 0})
    index.setdefault("derivation", {})
    index["provenance_file"] = schema.FILE_FEATURE_PROVENANCE
    index.setdefault("missing_summary", {})
    index["missing_summary"] = _json_safe(index["missing_summary"])
    return index


def write_feature_bundle(bundle: Mapping[str, Any], out_dir: Path) -> dict[str, Any]:
    """Write the three parquet tables plus the JSON index and provenance sidecar."""

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    index = build_feature_index(bundle)
    tables = bundle["tables"]
    for table, filename in TABLE_FILES.items():
        frame = _as_frame(table, tables[table])
        _write_parquet_atomic(frame, out_path / filename)

    provenance = build_feature_provenance(bundle)
    schema.validate_feature_provenance(provenance)
    provenance_path = out_path / schema.FILE_FEATURE_PROVENANCE
    contracts.write_json(provenance_path, provenance)
    index["feature_provenance_sha256"] = contracts.sha256_file(provenance_path)

    index_path = out_path / contracts.FILE_FEATURES_INDEX
    contracts.write_json(index_path, index)
    contracts.validate_features_index(index)
    return index


def read_feature_provenance(out_dir: Path) -> dict[str, Any] | None:
    """Read and validate ``feature_provenance.v1.json`` (``None`` when absent)."""

    path = Path(out_dir) / schema.FILE_FEATURE_PROVENANCE
    if not path.is_file():
        return None
    payload = contracts.read_json(path)
    if not isinstance(payload, Mapping):
        raise contracts.ContractError(f"{path} must contain a JSON object")
    schema.validate_feature_provenance(payload)
    return dict(payload)


def read_feature_bundle(out_dir: Path) -> dict[str, Any]:
    """Read a written feature bundle back into memory (frames + index fields).

    Legacy bundles (round-2 tables without the traceability columns) are adapted
    in memory: their tables carry ``execution_mode="unknown"`` and
    ``derivation=None`` and the index gets an adapted ``execution_modes`` block.
    """

    out_path = Path(out_dir)
    index_path = out_path / contracts.FILE_FEATURES_INDEX
    index = contracts.read_json(index_path)
    if not isinstance(index, Mapping):
        raise contracts.ContractError(f"{index_path} must contain a JSON object")
    contracts.validate_features_index(index)
    tables = index.get("tables") or {}
    if not isinstance(tables, Mapping):
        raise contracts.ContractError("features index tables must be an object")
    frames: dict[str, pd.DataFrame] = {}
    for table in TABLE_FILES:
        pointer = tables.get(table, TABLE_FILES[table])
        if isinstance(pointer, Mapping):
            # Historical index shape: the table description was inlined.
            pointer = pointer.get("path") or pointer.get("file") or TABLE_FILES[table]
        filename = str(pointer or TABLE_FILES[table])
        path = out_path / filename
        if not path.is_file():
            # Fall back to the canonical filename (test fixtures and early
            # round-2 bundles wrote placeholder table pointers).
            fallback = out_path / TABLE_FILES[table]
            if fallback.is_file():
                path = fallback
            else:
                raise contracts.ContractError(
                    f"declared feature table does not exist: {path}"
                )
        frame = pd.read_parquet(path)
        _require_columns(table, frame, allow_legacy=True)
        frames[table] = adapt_legacy_table(frame)
    result: dict[str, Any] = dict(index)
    result.setdefault("execution_modes", _adapted_execution_modes(frames))
    result.setdefault("derivation", {})
    result["tables"] = frames
    provenance = read_feature_provenance(out_path)
    if provenance is None:
        provenance = {
            "schema_version": schema.SCHEMA_FEATURE_PROVENANCE,
            "feature_version": result.get("feature_version"),
            "graph_id": result.get("graph_id"),
            "derivation": dict(result.get("derivation") or {}),
            "execution_modes": dict(result.get("execution_modes") or {}),
            "source_assets": {},
            "rows": [],
        }
    result["feature_provenance"] = provenance
    return result


def _adapted_execution_modes(frames: Mapping[str, pd.DataFrame]) -> dict[str, Any]:
    counts = {"real": 0, "dry_run": 0, "skeleton": 0, "unknown": 0}
    for frame in frames.values():
        if "execution_mode" not in frame.columns:
            continue
        for mode, count in frame["execution_mode"].astype(str).value_counts().items():
            if str(mode) in counts:
                counts[str(mode)] += int(count)
    return counts


__all__ = [
    "TABLE_FILES",
    "adapt_legacy_table",
    "build_feature_index",
    "build_feature_provenance",
    "read_feature_bundle",
    "read_feature_provenance",
    "write_feature_bundle",
]
