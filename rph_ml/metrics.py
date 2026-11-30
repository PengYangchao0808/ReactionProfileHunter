"""Metrics for the V5 yield/selectivity baselines.

Yield errors are always reported in **percentage points** (a 41% vs 45%
comparison gives 4 pp).  The evaluation contract asks for

* point-wise MAE (``percent_point_mae``),
* substrate macro-averaged MAE (mean of per-group MAEs; each substrate group
  weighs the same regardless of how many conditions it has),
* per-group residuals,
* explicit reporting of the restricted / two-step labels that are *not* part
  of the point-MAE denominator.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5.contracts import VALUE_KINDS


def _clean_pairs(y_true: Sequence[float], y_pred: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    true = np.asarray(y_true, dtype=float).reshape(-1)
    pred = np.asarray(y_pred, dtype=float).reshape(-1)
    if true.shape != pred.shape:
        raise ValueError(f"y_true/y_pred shape mismatch: {true.shape} vs {pred.shape}")
    mask = np.isfinite(true) & np.isfinite(pred)
    return true[mask], pred[mask]


def percent_point_mae(y_true: Sequence[float], y_pred: Sequence[float]) -> float:
    """Mean absolute error in percentage points."""

    true, pred = _clean_pairs(y_true, y_pred)
    if true.size == 0:
        return float("nan")
    return float(np.mean(np.abs(true - pred)))


def rmse(y_true: Sequence[float], y_pred: Sequence[float]) -> float:
    true, pred = _clean_pairs(y_true, y_pred)
    if true.size == 0:
        return float("nan")
    return float(math.sqrt(np.mean((true - pred) ** 2)))


def bias(y_true: Sequence[float], y_pred: Sequence[float]) -> float:
    """Mean signed residual ``y_true - y_pred`` (positive = under-prediction)."""

    true, pred = _clean_pairs(y_true, y_pred)
    if true.size == 0:
        return float("nan")
    return float(np.mean(true - pred))


def max_abs_error(y_true: Sequence[float], y_pred: Sequence[float]) -> float:
    true, pred = _clean_pairs(y_true, y_pred)
    if true.size == 0:
        return float("nan")
    return float(np.max(np.abs(true - pred)))


def grouped_mae(
    groups: Sequence[str],
    y_true: Sequence[float],
    y_pred: Sequence[float],
) -> pd.DataFrame:
    """Return one MAE row per substrate group."""

    frame = pd.DataFrame(
        {
            "group_id": [str(group) for group in groups],
            "y_true": np.asarray(y_true, dtype=float),
            "y_pred": np.asarray(y_pred, dtype=float),
        }
    )
    frame = frame[np.isfinite(frame["y_true"]) & np.isfinite(frame["y_pred"])]
    if frame.empty:
        return pd.DataFrame(columns=["group_id", "n", "mae_pp", "bias_pp", "max_abs_error_pp"])
    frame["abs_error"] = (frame["y_true"] - frame["y_pred"]).abs()
    frame["signed_error"] = frame["y_true"] - frame["y_pred"]
    grouped = (
        frame.groupby("group_id", sort=True)
        .agg(
            n=("abs_error", "size"),
            mae_pp=("abs_error", "mean"),
            bias_pp=("signed_error", "mean"),
            max_abs_error_pp=("abs_error", "max"),
        )
        .reset_index()
    )
    return grouped


def macro_group_mae(grouped: pd.DataFrame) -> float:
    """Substrate macro-averaged MAE (unweighted mean of per-group MAE)."""

    if grouped.empty:
        return float("nan")
    return float(grouped["mae_pp"].mean())


def summarize_oof(
    oof: pd.DataFrame,
    *,
    observations: pd.DataFrame | None = None,
    group_by_observation: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Summarize per-model OOF metrics, group residuals and label coverage."""

    models: dict[str, Any] = {}
    if oof.empty:
        return {"models": models, "n_oof_rows": 0}
    group_lookup: dict[str, str] = {}
    if group_by_observation is not None:
        group_lookup = {str(key): str(value) for key, value in group_by_observation.items()}
    elif observations is not None:
        group_lookup = {
            str(observation_id): str(group)
            for observation_id, group in zip(observations["observation_id"], observations["group_id"])
        }

    for model_id, frame in oof.groupby("model_id", sort=True):
        frame = frame[np.isfinite(frame["y_true"]) & np.isfinite(frame["y_pred"])]
        if frame.empty:
            models[str(model_id)] = {"n": 0, "status": "no_predictions"}
            continue
        groups = [group_lookup.get(str(obs), "unknown") for obs in frame["observation_id"]]
        grouped = grouped_mae(groups, frame["y_true"].tolist(), frame["y_pred"].tolist())
        per_fold = {}
        for fold_id, fold_frame in frame.groupby("fold_id", sort=True):
            per_fold[str(fold_id)] = {
                "n": int(len(fold_frame)),
                "mae_pp": percent_point_mae(fold_frame["y_true"], fold_frame["y_pred"]),
            }
        models[str(model_id)] = {
            "n": int(len(frame)),
            "mae_pp": percent_point_mae(frame["y_true"], frame["y_pred"]),
            "rmse_pp": rmse(frame["y_true"], frame["y_pred"]),
            "bias_pp": bias(frame["y_true"], frame["y_pred"]),
            "max_abs_error_pp": max_abs_error(frame["y_true"], frame["y_pred"]),
            "macro_mae_pp": macro_group_mae(grouped),
            "n_groups": int(grouped["group_id"].nunique()) if not grouped.empty else 0,
            "per_fold": per_fold,
            "per_group": grouped.to_dict("records"),
        }
    return {"models": models, "n_oof_rows": int(len(oof))}


def label_summary(observations: pd.DataFrame) -> dict[str, Any]:
    """Return value-kind and yield-scope counts with the point-label denominator."""

    kinds = observations["value_kind"].astype(str)
    counts = {kind: int((kinds == kind).sum()) for kind in VALUE_KINDS}
    scopes = observations["yield_scope"].astype(str)
    scope_counts = {str(scope): int(count) for scope, count in scopes.value_counts().sort_index().items()}
    point_mask = (kinds == "point") & observations["value"].notna()
    training_mask = point_mask & (scopes == "single_product")
    restricted = {
        "upper_bound": observations.loc[kinds == "upper_bound", ["observation_id", "upper"]].to_dict("records"),
        "two_step_total": observations.loc[
            kinds == "two_step_total", ["observation_id", "value", "yield_scope"]
        ].to_dict("records"),
        "non_reported": observations.loc[
            kinds == "non_reported", ["observation_id", "raw_text"]
        ].to_dict("records"),
        "not_determined": observations.loc[
            kinds == "not_determined", ["observation_id", "raw_text"]
        ].to_dict("records"),
        "missing": observations.loc[kinds == "missing", ["observation_id", "raw_text"]].to_dict("records"),
    }
    return {
        "value_kind_counts": counts,
        "yield_scope_counts": scope_counts,
        "observations_total": int(len(observations)),
        "point_labels": int(point_mask.sum()),
        "trainable_point_labels": int(training_mask.sum()),
        "restricted_or_two_step_labels": restricted,
    }


__all__ = [
    "bias",
    "grouped_mae",
    "label_summary",
    "macro_group_mae",
    "max_abs_error",
    "percent_point_mae",
    "rmse",
    "summarize_oof",
]
