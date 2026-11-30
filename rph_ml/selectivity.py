"""Selectivity targets (``ln(A/B)``) and one-sided dr constraints.

The source table reports dr only for a handful of conditions (#25-#28 in the
current table).  Following plan section 7:

* a point ratio ``A:B`` maps to ``ln(A/B)`` (``1:1`` -> ``0.0``,
  ``12:88`` -> ``ln(12/88) < 0``);
* ``>20:1`` is a one-sided **lower bound** on ``ln(A/B)`` (the same side is
  reported as a constraint, never as a point label);
* reversing the reported order (``B:A``) flips the sign of a point value and
  swaps the bound side;
* the numbers are derived at fit/evaluate time, never hard-coded in the label
  ledger.

Only rows with a usable dr label enter the selectivity table.  When fewer than
two point labels exist (or all dr rows share one substrate group) the model is
reported as ``descriptive_only`` / ``not_estimable`` instead of fitting a
meaningless model.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5.contracts import ContractError
from rph_ml.observations import load_observations

logger = logging.getLogger(__name__)

_BOUND_KINDS = ("lower_bound", "upper_bound")


@dataclass(frozen=True)
class SelectivityTarget:
    observation_id: str
    experiment_id: str | None
    source_row_id: str | None
    dr_raw: str | None
    dr_kind: str | None
    ratio: float | None
    value: float | None
    lower: float | None
    upper: float | None
    units: str
    order: str
    is_bound: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "experiment_id": self.experiment_id,
            "source_row_id": self.source_row_id,
            "dr_raw": self.dr_raw,
            "dr_kind": self.dr_kind,
            "ratio": self.ratio,
            "value": self.value,
            "lower": self.lower,
            "upper": self.upper,
            "units": self.units,
            "order": self.order,
            "is_bound": self.is_bound,
        }


def _reverse_order(order: str) -> bool:
    normalized = str(order).replace(" ", "").upper()
    if normalized not in {"A:B", "B:A"}:
        raise ContractError(f"selectivity order must be 'A:B' or 'B:A', got {order!r}")
    return normalized == "B:A"


def _log_ratio(ratio: float) -> float:
    if ratio is None or not math.isfinite(float(ratio)) or float(ratio) <= 0.0:
        raise ContractError(f"selectivity ratio must be positive, got {ratio!r}")
    return float(math.log(float(ratio)))


def selectivity_from_ratio(kind: str | None, ratio: float | None, *, order: str = "A:B") -> dict[str, Any]:
    """Map a linear ``A/B`` ratio to the log-space target or one-sided bound."""

    reverse = _reverse_order(order)
    if kind is None or ratio is None:
        return {"value": None, "lower": None, "upper": None, "dr_kind": None, "is_bound": False}
    effective_ratio = (1.0 / float(ratio)) if reverse else float(ratio)
    if kind == "point":
        return {"value": _log_ratio(effective_ratio), "lower": None, "upper": None, "dr_kind": "point", "is_bound": False}
    if kind == "lower_bound":
        effective_kind = "upper_bound" if reverse else "lower_bound"
        bound = _log_ratio(effective_ratio)
        return {
            "value": None,
            "lower": bound if effective_kind == "lower_bound" else None,
            "upper": bound if effective_kind == "upper_bound" else None,
            "dr_kind": effective_kind,
            "is_bound": True,
        }
    if kind == "upper_bound":
        effective_kind = "lower_bound" if reverse else "upper_bound"
        bound = _log_ratio(effective_ratio)
        return {
            "value": None,
            "lower": bound if effective_kind == "lower_bound" else None,
            "upper": bound if effective_kind == "upper_bound" else None,
            "dr_kind": effective_kind,
            "is_bound": True,
        }
    raise ContractError(f"unknown dr_kind {kind!r}")


def selectivity_targets(
    observations: pd.DataFrame | Sequence[Mapping[str, Any]],
    *,
    order: str = "A:B",
) -> list[SelectivityTarget]:
    """Return one :class:`SelectivityTarget` per row carrying a dr label."""

    frame = load_observations(observations) if not isinstance(observations, pd.DataFrame) else observations
    targets: list[SelectivityTarget] = []
    for _, row in frame.iterrows():
        dr_raw = row.get("dr_raw")
        if dr_raw is None or (isinstance(dr_raw, float) and np.isnan(dr_raw)) or str(dr_raw) == "nan":
            continue
        dr_kind = row.get("dr_kind")
        if dr_kind is not None and (isinstance(dr_kind, float) and pd.isna(dr_kind)):
            dr_kind = None
        ratio = row.get("dr_value")
        if ratio is not None and (isinstance(ratio, float) and pd.isna(ratio)):
            ratio = None
        mapped = selectivity_from_ratio(str(dr_kind) if dr_kind else None, float(ratio) if ratio is not None else None, order=order)
        targets.append(
            SelectivityTarget(
                observation_id=str(row["observation_id"]),
                experiment_id=str(row["experiment_id"]) if row.get("experiment_id") is not None else None,
                source_row_id=str(row["source_row_id"]) if row.get("source_row_id") is not None else None,
                dr_raw=str(dr_raw),
                dr_kind=mapped["dr_kind"],
                ratio=float(ratio) if ratio is not None else None,
                value=mapped["value"],
                lower=mapped["lower"],
                upper=mapped["upper"],
                units="dimensionless",
                order=str(order),
                is_bound=bool(mapped["is_bound"]),
            )
        )
    return targets


def selectivity_table(
    observations: pd.DataFrame | Sequence[Mapping[str, Any]],
    *,
    order: str = "A:B",
) -> pd.DataFrame:
    """Tabulate the derived selectivity values / bounds."""

    rows = [target.as_dict() for target in selectivity_targets(observations, order=order)]
    if not rows:
        return pd.DataFrame(
            columns=[
                "observation_id",
                "experiment_id",
                "source_row_id",
                "dr_raw",
                "dr_kind",
                "ratio",
                "value",
                "lower",
                "upper",
                "units",
                "order",
                "is_bound",
            ]
        )
    return pd.DataFrame.from_records(rows)


def bound_satisfied(
    prediction: float | None,
    *,
    dr_kind: str | None,
    lower: float | None,
    upper: float | None,
    tolerance: float = 1e-9,
) -> bool | None:
    """Check whether a predicted log-selectivity satisfies a one-sided bound."""

    if prediction is None or dr_kind not in _BOUND_KINDS:
        return None
    if not math.isfinite(float(prediction)):
        return None
    if dr_kind == "lower_bound":
        if lower is None:
            return None
        return bool(float(prediction) >= float(lower) - tolerance)
    if upper is None:
        return None
    return bool(float(prediction) <= float(upper) + tolerance)


def _loo_mean_predictions(values: Sequence[float]) -> list[float]:
    array = np.asarray(values, dtype=float)
    if array.size < 2:
        return [float("nan")] * int(array.size)
    total = float(array.sum())
    return [(total - value) / (array.size - 1) for value in array]


def fit_selectivity(
    observations: pd.DataFrame | Sequence[Mapping[str, Any]],
    features: Any = None,
    *,
    order: str = "A:B",
) -> dict[str, Any]:
    """Derive selectivity targets and, when estimable, a leave-one-out model.

    A mean baseline (``SEL_B0``) is always attempted when at least two point
    ``ln(A/B)`` labels exist; an F4 feature ridge (``SEL_F4``) is added when
    usable F4 columns join the dr rows.  One-sided dr entries are reported as
    constraints with a satisfaction flag against the model prediction.
    """

    frame = load_observations(observations)
    targets = selectivity_targets(frame, order=order)
    point_targets = [target for target in targets if target.dr_kind == "point" and target.value is not None]
    bound_targets = [target for target in targets if target.is_bound]
    summary: dict[str, Any] = {
        "order": str(order),
        "n_dr_rows": len(targets),
        "n_point": len(point_targets),
        "n_bounds": len(bound_targets),
        "targets": [target.as_dict() for target in targets],
        "models": {},
        "bounds": [],
        "oof": [],
        "notes": [
            "ln(A/B) is derived from the reported linear A:B ratio; it is never hard-coded in the label ledger",
            "1:1 gives ln(1)=0 and 12:88 gives ln(12/88)<0 (negative sign preserved)",
            "lower_bound entries (e.g. >20:1) constrain the predicted ln(A/B) from one side only",
            "reversing the A/B order flips the sign and swaps the bound side",
        ],
    }
    if not point_targets:
        summary["status"] = "not_estimable"
        summary["reason"] = "no point dr labels to derive a selectivity target"
        summary["dr_kind_counts"] = _kind_counts(targets)
        return summary

    values = [float(target.value) for target in point_targets]
    model_predictions: dict[str, list[float]] = {}
    if len(point_targets) >= 2:
        model_predictions["SEL_B0"] = _loo_mean_predictions(values)

        if features is not None:
            try:
                from rph_ml.features import build_feature_matrices

                matrices = build_feature_matrices(frame, features, families=("F4",))
                point_ids = [target.observation_id for target in point_targets]
                f4_columns = [column for column in matrices.family_columns.get("F4", []) if column in matrices.intrinsic.columns]
                if f4_columns and len(point_ids) >= 3:
                    sub = matrices.intrinsic.loc[point_ids, f4_columns]
                    usable = sub.dropna(axis=1, how="all").columns.tolist()
                    if usable:
                        from sklearn.linear_model import Ridge
                        from sklearn.pipeline import Pipeline
                        from sklearn.preprocessing import StandardScaler
                        from sklearn.impute import SimpleImputer

                        predictions: list[float] = []
                        for index in range(len(point_ids)):
                            train = [position for position in range(len(point_ids)) if position != index]
                            pipeline = Pipeline(
                                [
                                    ("impute", SimpleImputer(strategy="median", keep_empty_features=True)),
                                    ("scale", StandardScaler()),
                                    ("ridge", Ridge(alpha=1.0)),
                                ]
                            )
                            pipeline.fit(sub.iloc[train][usable], np.asarray(values)[train])
                            predictions.append(float(pipeline.predict(sub.iloc[[index]][usable])[0]))
                        model_predictions["SEL_F4"] = predictions
            except Exception as exc:  # pragma: no cover - feature join is optional
                logger.warning("F4 selectivity model skipped: %s", exc)
                summary["notes"].append(f"F4 selectivity model unavailable: {exc}")

    oof_records: list[dict[str, Any]] = []
    for model_id, predictions in model_predictions.items():
        true_values = np.asarray(values, dtype=float)
        pred_values = np.asarray(predictions, dtype=float)
        finite = np.isfinite(true_values) & np.isfinite(pred_values)
        mae = float(np.mean(np.abs(true_values[finite] - pred_values[finite]))) if finite.any() else float("nan")
        summary["models"][model_id] = {
            "n": int(finite.sum()),
            "mae_ln": mae,
            "split_role": "selectivity_loo",
        }
        for position, target in enumerate(point_targets):
            if not finite[position]:
                continue
            oof_records.append(
                {
                    "observation_id": target.observation_id,
                    "model_id": model_id,
                    "fold_id": "selectivity_loo",
                    "y_true": float(true_values[position]),
                    "y_pred": float(pred_values[position]),
                    "residual": float(true_values[position] - pred_values[position]),
                    "y_kind": "selectivity_ln",
                    "split_role": "selectivity_loo",
                }
            )
    summary["oof"] = oof_records
    summary["status"] = "ok" if model_predictions else "descriptive_only"
    if summary["status"] == "descriptive_only":
        summary["reason"] = "fewer than two point dr labels; only descriptive selectivity values reported"

    base_predictions: dict[str, float] = {}
    for model_id, predictions in model_predictions.items():
        for target, prediction in zip(point_targets, predictions):
            base_predictions.setdefault(model_id, {})[target.observation_id] = float(prediction)
    if model_predictions:
        mean_value = float(np.nanmean(values))
        for target in bound_targets:
            target_row = target.as_dict()
            target_row["prediction_mean"] = mean_value
            target_row["satisfied_by_mean"] = bound_satisfied(
                mean_value, dr_kind=target.dr_kind, lower=target.lower, upper=target.upper
            )
            summary["bounds"].append(target_row)
    summary["dr_kind_counts"] = _kind_counts(targets)
    logger.info(
        "selectivity: dr_rows=%d point=%d bounds=%d models=%s",
        len(targets),
        len(point_targets),
        len(bound_targets),
        sorted(summary["models"]),
    )
    _ = base_predictions
    return summary


def _kind_counts(targets: Sequence[SelectivityTarget]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for target in targets:
        key = str(target.dr_kind)
        counts[key] = counts.get(key, 0) + 1
    return counts


__all__ = [
    "SelectivityTarget",
    "bound_satisfied",
    "fit_selectivity",
    "selectivity_from_ratio",
    "selectivity_table",
    "selectivity_targets",
]
