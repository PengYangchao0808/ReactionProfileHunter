"""``oof_predictions.parquet`` read/write helpers (contract columns)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from rph_core.v5.contracts import (
    FILE_OOF_PREDICTIONS,
    OOF_COLUMNS,
    ContractError,
)

logger = logging.getLogger(__name__)


def build_oof_frame(records: list[dict[str, Any]]) -> pd.DataFrame:
    """Build a validated OOF frame from record dicts."""

    if not records:
        return pd.DataFrame(columns=list(OOF_COLUMNS))
    frame = pd.DataFrame.from_records(records)
    for column in OOF_COLUMNS:
        if column not in frame.columns:
            frame[column] = None
    frame = frame.reindex(columns=list(OOF_COLUMNS))
    for column in ("y_true", "y_pred", "residual"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    validate_oof(frame)
    return frame


def validate_oof(oof: pd.DataFrame) -> None:
    missing = [column for column in OOF_COLUMNS if column not in oof.columns]
    if missing:
        raise ContractError(f"OOF table is missing columns: {missing}")
    if oof.empty:
        return
    finite = oof.dropna(subset=["y_true", "y_pred"])
    expected = finite["y_true"] - finite["y_pred"]
    if not (abs(expected - finite["residual"].astype(float)) < 1e-9).all():
        raise ContractError("OOF residual must equal y_true - y_pred")


def write_oof(oof: pd.DataFrame, out_dir: Path) -> Path:
    validate_oof(oof)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / FILE_OOF_PREDICTIONS
    oof[list(OOF_COLUMNS)].to_parquet(path, index=False)
    logger.info("wrote %s (%d rows)", path, len(oof))
    return path


def load_oof(path: Path | str | pd.DataFrame | Mapping[str, Any] | None) -> pd.DataFrame | None:
    if path is None:
        return None
    if isinstance(path, pd.DataFrame):
        validate_oof(path)
        return path
    if isinstance(path, Mapping):
        if "oof" in path:
            return load_oof(path["oof"])
        if "path" in path:
            return load_oof(path["path"])
        raise ContractError("OOF mapping must contain an 'oof' or 'path' entry")
    file_path = Path(path)
    if not file_path.is_file():
        raise ContractError(f"OOF predictions file not found: {file_path}")
    frame = pd.read_parquet(file_path)
    validate_oof(frame)
    return frame


__all__ = ["build_oof_frame", "load_oof", "validate_oof", "write_oof"]
