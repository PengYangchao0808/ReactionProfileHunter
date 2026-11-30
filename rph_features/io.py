"""Feature bundle IO: three parquet tables plus ``features.v1.json``.

The on-disk layout is the exchange format consumed by Agent T::

    <out_dir>/species_features.parquet
    <out_dir>/path_features.parquet
    <out_dir>/pair_features.parquet
    <out_dir>/features.v1.json

Every parquet file is written with the *exact* column list of
:data:`rph_core.v5.contracts.FEATURE_TABLE_COLUMNS`, atomically (temporary file
plus ``os.replace``).  The JSON index is written through
:func:`rph_core.v5.contracts.write_json` and validated with
:func:`rph_core.v5.contracts.validate_features_index`.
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

from rph_features import specs

logger = logging.getLogger(__name__)

#: Bundle table name -> published parquet filename.
TABLE_FILES: Mapping[str, str] = {
    "species": contracts.FILE_SPECIES_FEATURES,
    "path": contracts.FILE_PATH_FEATURES,
    "pair": contracts.FILE_PAIR_FEATURES,
}


def _require_columns(table: str, frame: pd.DataFrame) -> None:
    expected = list(contracts.FEATURE_TABLE_COLUMNS[table])
    actual = [str(column) for column in frame.columns]
    if actual != expected:
        raise contracts.ContractError(
            f"{table} feature table columns do not match the contract: "
            f"expected {expected}, got {actual}"
        )


def _as_frame(table: str, value: Any) -> pd.DataFrame:
    if isinstance(value, pd.DataFrame):
        frame = value.copy()
    else:
        frame = pd.DataFrame(value)
    _require_columns(table, frame)
    return frame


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
        if key != "tables"
    }
    index.setdefault("schema_version", contracts.SCHEMA_FEATURES_INDEX)
    index.setdefault("feature_version", specs.FEATURE_VERSION)
    index.setdefault("profile_id", "unprofiled")
    index["tables"] = {table: filename for table, filename in TABLE_FILES.items()}
    index["table_rows"] = {table: int(len(frame)) for table, frame in frames.items()}
    index.setdefault("missing_summary", {})
    index["missing_summary"] = _json_safe(index["missing_summary"])
    return index


def write_feature_bundle(bundle: Mapping[str, Any], out_dir: Path) -> dict[str, Any]:
    """Write three parquet tables plus the ``features.v1.json`` index."""

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    index = build_feature_index(bundle)
    tables = bundle["tables"]
    for table, filename in TABLE_FILES.items():
        frame = _as_frame(table, tables[table])
        _write_parquet_atomic(frame, out_path / filename)
    index_path = out_path / contracts.FILE_FEATURES_INDEX
    contracts.write_json(index_path, index)
    contracts.validate_features_index(index)
    return index


def read_feature_bundle(out_dir: Path) -> dict[str, Any]:
    """Read a written feature bundle back into memory (frames + index fields)."""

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
        filename = tables.get(table)
        if not filename:
            raise contracts.ContractError(f"features index is missing table pointer {table!r}")
        path = out_path / str(filename)
        if not path.is_file():
            raise contracts.ContractError(f"declared feature table does not exist: {path}")
        frame = pd.read_parquet(path)
        _require_columns(table, frame)
        frames[table] = frame
    result: dict[str, Any] = dict(index)
    result["tables"] = frames
    return result


__all__ = [
    "TABLE_FILES",
    "build_feature_index",
    "read_feature_bundle",
    "write_feature_bundle",
]
