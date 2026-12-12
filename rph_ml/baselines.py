"""B0-B3 yield baselines and the fold-aware training core.

Models (plan section 7):

* ``B0`` -- mean of the training fold;
* ``B1`` -- Ridge on the E1 condition design matrix;
* ``B2`` -- Ridge on the intrinsic (F1-F4) design matrix;
* ``B3`` -- ``B2`` plus a Ridge fitted on the **condition residual** of the
  intrinsic model.  The intrinsic OOF used for that residual is produced by
  grouped inner folds *inside the outer training fold only*, and every
  preprocessing step (median imputation, standard scaling) is fitted on the
  training data of the fold it belongs to.

Folds are frozen once and shared by all models, so B0-B3 are compared on
exactly the same observations.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from rph_core.v5.contracts import ContractError
from rph_ml.features import FeatureMatrices, apply_feature_aliases, build_feature_matrices
from rph_ml.folds import (
    DEFAULT_INNER_SEED,
    DEFAULT_INNER_SPLITS,
    DEFAULT_N_SPLITS,
    DEFAULT_SEED,
    attach_folds,
    fold_fingerprint,
    inner_splits,
    load_folds,
    make_folds,
    split_role_frame,
)
from rph_ml.metrics import label_summary, summarize_oof
from rph_ml.oof import build_oof_frame
from rph_ml.observations import load_observations
from rph_ml.selectivity import fit_selectivity

logger = logging.getLogger(__name__)

DEFAULT_ALPHA = 1.0
DEFAULT_MODELS = ("B0", "B1", "B2", "B3")


def make_ridge(alpha: float = DEFAULT_ALPHA) -> Pipeline:
    """Return the fold-local preprocessing + Ridge pipeline."""

    return Pipeline(
        [
            ("impute", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scale", StandardScaler()),
            ("ridge", Ridge(alpha=float(alpha))),
        ]
    )


class MeanBaseline:
    """Training-fold mean predictor (B0)."""

    def __init__(self) -> None:
        self.mean_: float = float("nan")
        self.n_: int = 0

    def fit(self, X: Any, y: Sequence[float]) -> "MeanBaseline":
        values = np.asarray(y, dtype=float)
        self.mean_ = float(np.mean(values)) if values.size else float("nan")
        self.n_ = int(values.size)
        return self

    def predict(self, X: Any) -> np.ndarray:
        rows = len(X) if hasattr(X, "__len__") else 0
        return np.full(int(rows), self.mean_, dtype=float)


def _as_array(frame: pd.DataFrame) -> np.ndarray:
    if frame is None or frame.empty or len(frame.columns) == 0:
        return np.empty((len(frame) if frame is not None else 0, 0), dtype=float)
    return frame.to_numpy(dtype=float, na_value=np.nan)


def _fit_predict_ridge(
    X_train: np.ndarray,
    y_train: np.ndarray,
    X_test: np.ndarray,
    *,
    alpha: float,
) -> np.ndarray:
    if X_train.shape[1] == 0:
        mean = float(np.mean(y_train)) if y_train.size else float("nan")
        return np.full(X_test.shape[0], mean, dtype=float)
    pipeline = make_ridge(alpha=alpha)
    pipeline.fit(X_train, y_train)
    return np.asarray(pipeline.predict(X_test), dtype=float)


def cross_fit(
    intrinsic: pd.DataFrame,
    condition: pd.DataFrame,
    y: Sequence[float],
    groups: Sequence[str],
    fold_ids: Sequence[str],
    *,
    models: Sequence[str] = DEFAULT_MODELS,
    alpha: float = DEFAULT_ALPHA,
    inner_n_splits: int = DEFAULT_INNER_SPLITS,
    inner_seed: int = DEFAULT_INNER_SEED,
) -> dict[str, Any]:
    """Produce OOF predictions for every requested model with shared folds."""

    requested = tuple(str(model) for model in models)
    unknown = sorted(set(requested) - set(DEFAULT_MODELS))
    if unknown:
        raise ContractError(f"unknown baseline models: {unknown}; expected a subset of {DEFAULT_MODELS}")
    target = np.asarray(y, dtype=float).reshape(-1)
    group_values = np.asarray([str(group) for group in groups], dtype=object)
    fold_values = np.asarray([str(fold) for fold in fold_ids], dtype=object)
    if not (len(target) == len(group_values) == len(fold_values) == len(intrinsic) == len(condition)):
        raise ContractError("cross_fit inputs are not aligned")
    X = _as_array(intrinsic)
    C = _as_array(condition)
    if X.shape[0] != len(target) or C.shape[0] != len(target):
        raise ContractError("design matrices are not aligned with the target vector")

    predictions: dict[str, np.ndarray] = {
        model: np.full(len(target), np.nan, dtype=float) for model in requested
    }
    fold_report: dict[str, Any] = {}
    notes: list[str] = []
    intrinsic_available = X.shape[1] > 0
    if not intrinsic_available:
        notes.append("intrinsic features unavailable: B2/B3 predictions are not produced")
    condition_available = C.shape[1] > 0
    if not condition_available:
        notes.append("condition features unavailable: B1 degenerates to the training-fold mean")

    for fold in sorted(set(fold_values.tolist())):
        test_index = np.flatnonzero(fold_values == fold)
        train_index = np.flatnonzero(fold_values != fold)
        if train_index.size == 0 or test_index.size == 0:
            notes.append(f"fold {fold!r} skipped (empty train or test side)")
            fold_report[str(fold)] = {"n_train": int(train_index.size), "n_test": int(test_index.size), "status": "skipped"}
            continue
        y_train = target[train_index]
        fold_report[str(fold)] = {
            "n_train": int(train_index.size),
            "n_test": int(test_index.size),
            "n_train_groups": int(len(set(group_values[train_index]))),
            "status": "ok",
        }

        if "B0" in predictions:
            predictions["B0"][test_index] = float(np.mean(y_train))

        if "B1" in predictions:
            predictions["B1"][test_index] = _fit_predict_ridge(
                C[train_index], y_train, C[test_index], alpha=alpha
            )

        if "B2" in predictions:
            if intrinsic_available:
                predictions["B2"][test_index] = _fit_predict_ridge(
                    X[train_index], y_train, X[test_index], alpha=alpha
                )
            else:
                fold_report[str(fold)]["status"] = "partial"
                fold_report[str(fold)]["note"] = "B2/B3 unavailable without intrinsic features"

        if "B3" in predictions and intrinsic_available:
            splits = inner_splits(
                group_values[train_index].tolist(),
                n_splits=inner_n_splits,
                seed=inner_seed,
            )
            intrinsic_oof = np.full(train_index.size, np.nan, dtype=float)
            if splits:
                for inner_train, inner_validation in splits:
                    intrinsic_oof[inner_validation] = _fit_predict_ridge(
                        X[train_index][inner_train],
                        y_train[inner_train],
                        X[train_index][inner_validation],
                        alpha=alpha,
                    )
            else:
                intrinsic_oof[:] = float(np.mean(y_train))
                notes.append(f"fold {fold!r}: inner grouped folds unavailable; B3 residual uses the fold mean")
            residual = y_train - intrinsic_oof
            if condition_available:
                pipeline = make_ridge(alpha=alpha)
                pipeline.fit(C[train_index], residual)
                residual_prediction = np.asarray(pipeline.predict(C[test_index]), dtype=float)
            else:
                residual_prediction = np.full(test_index.size, float(np.mean(residual)), dtype=float)
            intrinsic_prediction = _fit_predict_ridge(
                X[train_index], y_train, X[test_index], alpha=alpha
            )
            predictions["B3"][test_index] = intrinsic_prediction + residual_prediction
        elif "B3" in predictions and not intrinsic_available:
            fold_report[str(fold)]["status"] = "partial"
            fold_report[str(fold)]["note"] = "B3 unavailable without intrinsic features"

    for model in requested:
        if not np.isfinite(predictions[model]).any():
            notes.append(f"model {model} produced no finite OOF prediction")

    return {
        "predictions": predictions,
        "fold_report": fold_report,
        "notes": notes,
        "intrinsic_available": intrinsic_available,
        "condition_available": condition_available,
        "n_intrinsic_columns": int(X.shape[1]),
        "n_condition_columns": int(C.shape[1]),
    }


def _trainable_mask(observations: pd.DataFrame, *, target: str) -> pd.Series:
    kinds = observations["value_kind"].astype(str)
    scopes = observations["yield_scope"].astype(str)
    if target == "yield":
        return (kinds == "point") & observations["value"].notna() & (scopes == "single_product")
    raise ContractError(f"unsupported fit target {target!r}; only 'yield' uses the B0-B3 baselines")


def _selectivity_features(features: Any, aliases: Mapping[str, Any] | None) -> Any:
    """Give the selectivity model the same aliased feature tables as the fit."""

    if not aliases or features is None:
        return features
    return apply_feature_aliases(features, aliases)


def _fit_degenerate(
    frame: pd.DataFrame,
    trainable: pd.DataFrame,
    *,
    features: Any,
    target: str,
    models: Sequence[str],
    families: Sequence[str] | None,
    folds: Any,
    n_splits: int,
    seed: int,
    alpha: float,
    condition_features: Any,
    aliases: Mapping[str, Any] | None,
    min_trainable: int,
    training_mode: str = "exploratory",
    admitted_observations: set[str] | None = None,
    n_admitted_excluded: int = 0,
) -> dict[str, Any]:
    """Build matrices/OOF for a ledger below the 3-row baseline minimum.

    Nothing is fabricated here: the matrices and feature joins are real, but a
    fold whose outer training side is empty yields ``y_pred = NaN`` rather than
    an in-sample estimate dressed up as an out-of-fold prediction.  The result
    is explicitly marked ``degenerate`` and records that no leakage-producing
    fit happened (``leakage_scope = "none"``).
    """

    n_trainable = int(len(trainable))
    provided_folds = load_folds(folds)
    fold_note: str | None = None
    if provided_folds is not None:
        fold_frame = attach_folds(frame, provided_folds)
    else:
        try:
            fold_frame = make_folds(frame, n_splits=n_splits, seed=seed)
        except ContractError as exc:
            # A single-system ledger cannot supply the two groups that grouped
            # folds require; keep one explicit fold so the refusal is auditable.
            fold_frame = pd.DataFrame(
                {
                    "observation_id": frame["observation_id"].astype(str).tolist(),
                    "group_id": frame["group_id"].astype(str).tolist(),
                    "fold_id": ["outer_degenerate"] * int(len(frame)),
                    "split_role": ["outer"] * int(len(frame)),
                }
            )
            fold_note = f"single outer fold fallback: {exc}"
    fold_frame = split_role_frame(frame, fold_frame)
    fold_lookup = dict(zip(fold_frame["observation_id"].astype(str), fold_frame["fold_id"].astype(str)))

    matrices: FeatureMatrices = build_feature_matrices(
        frame,
        features,
        families=families,
        condition_features=condition_features,
        aliases=aliases,
        admitted_observations=admitted_observations,
    )
    ids = trainable["observation_id"].astype(str).tolist()
    intrinsic = matrices.intrinsic.reindex(ids).fillna(np.nan)
    intrinsic_available = matrices.n_intrinsic_columns_with_values > 0
    if not intrinsic_available:
        # Rule A5/A6: an all-NaN intrinsic matrix carries no real values;
        # fitting it would fabricate B2/B3 predictions from imputed constants.
        intrinsic = intrinsic.iloc[:, 0:0]
    condition = matrices.condition.reindex(ids).fillna(np.nan)
    y = trainable["value"].to_numpy(dtype=float)
    groups = trainable["group_id"].astype(str).tolist()
    fold_ids = [fold_lookup.get(observation_id, "excluded") for observation_id in ids]

    fit_result = cross_fit(
        intrinsic,
        condition,
        y,
        groups,
        fold_ids,
        models=models,
        alpha=alpha,
        inner_n_splits=DEFAULT_INNER_SPLITS,
        inner_seed=DEFAULT_INNER_SEED,
    )

    fold_training_rows = {
        str(fold): int(report.get("n_train", 0)) for fold, report in fit_result["fold_report"].items()
    }
    folds_with_training_data = sorted(fold for fold, count in fold_training_rows.items() if count > 0)
    records: list[dict[str, Any]] = []
    for position, observation_id in enumerate(ids):
        for model in models:
            prediction = float(fit_result["predictions"][str(model)][position])
            fitted = bool(np.isfinite(prediction))
            records.append(
                {
                    "observation_id": observation_id,
                    "model_id": str(model),
                    "fold_id": str(fold_ids[position]),
                    "y_true": float(y[position]),
                    "y_pred": prediction if fitted else float("nan"),
                    "residual": float(y[position]) - prediction if fitted else float("nan"),
                    "y_kind": "percent_point",
                    "split_role": "outer",
                }
            )
    oof_yield = build_oof_frame(records)
    n_fitted_rows = int(sum(1 for record in records if np.isfinite(float(record["y_pred"]))))
    metrics = summarize_oof(oof_yield, observations=frame)
    degenerate_reason = (
        f"only {n_trainable} trainable point observation(s); the B0-B3 baselines need at least 3"
    )
    if not folds_with_training_data:
        degenerate_reason += (
            "; every outer fold had an empty training side, so no OOF prediction could be fitted"
        )
    metrics.update(
        {
            "leakage_scope": "none",
            "fold_training_rows": fold_training_rows,
            "folds_with_training_data": folds_with_training_data,
            "n_fitted_rows": n_fitted_rows,
            "degenerate_reason": degenerate_reason,
            "n_trainable": n_trainable,
            "min_trainable": int(min_trainable),
        }
    )
    selectivity = fit_selectivity(frame, _selectivity_features(features, aliases))
    all_records = records + list(selectivity.get("oof", []))
    oof_all = build_oof_frame(all_records)

    family_columns = {family: columns for family, columns in matrices.family_columns.items() if columns}
    note_list = list(fit_result["notes"])
    if folds_with_training_data:
        note_list.append(
            "degenerate tiny-n fit: below the 3-row baseline minimum; predictions come from "
            "outer folds with very few training rows and must not be read as validated skill"
        )
    else:
        note_list.append(
            "degenerate tiny-n fit: matrices/OOF rows are written, but no outer fold had "
            "usable training data; y_pred stays NaN instead of an in-sample estimate"
        )
    if fold_note is not None:
        note_list.append(fold_note)
    if not intrinsic_available:
        note_list.append("intrinsic features unavailable: B2/B3 not estimated")
    intrinsic_status = {
        "status": "available" if intrinsic_available else "unavailable",
        "n_columns": int(fit_result["n_intrinsic_columns"]),
        "reason": None
        if intrinsic_available
        else matrices.missing_reasons.get("intrinsic_features", {}).get(
            "reason", "intrinsic features unavailable"
        ),
        "note": "B2/B3 require intrinsic features with at least one usable value; B0/B1 remain available",
    }
    oof_rows_by_model = {
        str(model): int((oof_yield["model_id"].astype(str) == str(model)).sum()) for model in models
    }
    model_configs = {
        "B0": {"type": "train_fold_mean", "inputs": []},
        "B1": {
            "type": "ridge",
            "inputs": "condition",
            "alpha": float(alpha),
            "preprocessing": "median impute + standard scale fitted on the training fold",
            "n_columns": int(fit_result["n_condition_columns"]),
        },
        "B2": {
            "type": "ridge",
            "inputs": "intrinsic",
            "alpha": float(alpha),
            "preprocessing": "median impute + standard scale fitted on the training fold",
            "n_columns": int(fit_result["n_intrinsic_columns"]),
        },
        "B3": {
            "type": "intrinsic_ridge_plus_condition_residual_ridge",
            "inputs": "intrinsic+condition",
            "alpha": float(alpha),
            "inner_group_folds": int(DEFAULT_INNER_SPLITS),
            "preprocessing": "fold-local median impute + standard scale for both stages",
            "n_columns": int(fit_result["n_intrinsic_columns"]),
        },
    }

    result: dict[str, Any] = {
        "status": "degenerate",
        "degenerate_reason": degenerate_reason,
        "target": target,
        "training_mode": training_mode,
        "admission": {
            "training_mode": training_mode,
            "n_admitted": int(len(trainable)) + int(n_admitted_excluded),
            "n_admission_excluded": int(n_admitted_excluded),
        },
        "models_requested": [str(model) for model in models],
        "n_observations": int(len(frame)),
        "n_trainable": n_trainable,
        "min_trainable": int(min_trainable),
        "folds": fold_frame,
        "fold_fingerprint": fold_fingerprint(fold_frame),
        "fold_report": fit_result["fold_report"],
        "oof": oof_all,
        "oof_yield": oof_yield,
        "oof_rows_by_model": oof_rows_by_model,
        "metrics": metrics,
        "labels": label_summary(frame),
        "feature_report": {
            "tables_found": matrices.tables_found,
            "intrinsic_features_available": intrinsic_available,
            "intrinsic_status": intrinsic_status,
            "intrinsic_columns": list(matrices.intrinsic.columns),
            "condition_columns": list(matrices.condition.columns),
            "family_columns": family_columns,
            "missing_reasons": matrices.missing_reasons,
            "notes": matrices.notes,
        },
        "selectivity": selectivity,
        "model_configs": {model: model_configs[model] for model in models if model in model_configs},
        "notes": note_list,
    }
    if aliases:
        result["feature_report"]["identity_aliases"] = matrices.alias_report
        columns_with_values = [
            column
            for column in matrices.intrinsic.columns
            if matrices.intrinsic[column].notna().any()
        ]
        result["feature_report"]["intrinsic_columns_with_values"] = columns_with_values
        result["feature_report"]["n_intrinsic_columns_with_values"] = len(columns_with_values)
    logger.info(
        "fit_core degenerate: target=%s trainable=%d fitted_rows=%d folds_with_training=%s",
        target,
        n_trainable,
        n_fitted_rows,
        folds_with_training_data,
    )
    return result


def fit_core(
    observations: pd.DataFrame | Mapping[str, Any] | Any,
    features: Any = None,
    *,
    target: str = "yield",
    models: Sequence[str] = DEFAULT_MODELS,
    folds: Any = None,
    families: Sequence[str] | None = None,
    n_splits: int = DEFAULT_N_SPLITS,
    seed: int = DEFAULT_SEED,
    alpha: float = DEFAULT_ALPHA,
    condition_features: Any = None,
    aliases: Mapping[str, Any] | None = None,
    min_trainable: int = 3,
    training_mode: str = "exploratory",
    admitted_observations: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Fit the fold-aware baselines and return OOF/metrics without writing files.

    ``min_trainable`` is the explicit fleet floor (default 3).  Lowering it to
    the number of available real rows does **not** fabricate metrics: the fit is
    reported as ``degenerate``, with ``NaN`` predictions for folds that had no
    training data (see :func:`_fit_degenerate`).

    Rule A6: in ``training_mode="real"`` only the ``admitted_observations`` may
    be trained on (the mask is the label mask AND the admission mask).  When no
    trainable row was admitted the fit is ``not_estimable`` -- never fabricated.
    ``exploratory`` keeps the historical behaviour but is recorded as such.
    """

    frame = load_observations(observations)
    mask = _trainable_mask(frame, target=target)
    trainable_all = frame.loc[mask].reset_index(drop=True)
    n_trainable_before_admission = int(len(trainable_all))
    admitted_set: set[str] | None = None
    n_admitted_excluded = 0
    if training_mode == "real":
        if admitted_observations is None:
            raise ContractError(
                "training_mode='real' requires an admission report (rule A6); "
                "build one with rph_ml.admission.build_admission_report"
            )
        admitted_set = {str(item) for item in admitted_observations}
        trainable = trainable_all[
            trainable_all["observation_id"].astype(str).isin(admitted_set)
        ].reset_index(drop=True)
        n_admitted_excluded = n_trainable_before_admission - int(len(trainable))
    elif training_mode == "exploratory":
        trainable = trainable_all
    else:
        raise ContractError(
            f"training_mode must be 'real' or 'exploratory', got {training_mode!r}"
        )
    n_trainable = int(len(trainable))
    min_trainable = int(min_trainable)
    if min_trainable < 1:
        raise ContractError(f"min_trainable must be >= 1, got {min_trainable!r}")
    if training_mode == "real" and n_trainable == 0:
        return {
            "status": "not_estimable",
            "reason": (
                "no trainable observation was admitted for real training "
                "(rule A6: labels need verified evidence and intrinsic features need "
                "real, integrity-verified assets)"
            ),
            "target": target,
            "training_mode": training_mode,
            "admission": {
                "training_mode": training_mode,
                "n_admitted": 0,
                "n_admission_excluded": n_admitted_excluded,
            },
            "n_observations": int(len(frame)),
            "n_trainable": 0,
            "n_trainable_before_admission": n_trainable_before_admission,
            "min_trainable": min_trainable,
        }
    if n_trainable < min_trainable:
        return {
            "status": "not_estimable",
            "reason": f"only {n_trainable} trainable point observations; at least {min_trainable} are required",
            "target": target,
            "training_mode": training_mode,
            "admission": {
                "training_mode": training_mode,
                "n_admitted": n_trainable,
                "n_admission_excluded": n_admitted_excluded,
            },
            "n_observations": int(len(frame)),
            "n_trainable": n_trainable,
            "min_trainable": min_trainable,
        }
    if n_trainable < 3:
        return _fit_degenerate(
            frame,
            trainable,
            features=features,
            target=target,
            models=models,
            families=families,
            folds=folds,
            n_splits=n_splits,
            seed=seed,
            alpha=alpha,
            condition_features=condition_features,
            aliases=aliases,
            min_trainable=min_trainable,
            training_mode=training_mode,
            admitted_observations=admitted_set,
            n_admitted_excluded=n_admitted_excluded,
        )

    provided_folds = load_folds(folds)
    fold_frame = attach_folds(frame, provided_folds) if provided_folds is not None else make_folds(
        frame, n_splits=n_splits, seed=seed
    )
    fold_frame = split_role_frame(frame, fold_frame)
    fold_lookup = dict(zip(fold_frame["observation_id"].astype(str), fold_frame["fold_id"].astype(str)))

    matrices: FeatureMatrices = build_feature_matrices(
        frame,
        features,
        families=families,
        condition_features=condition_features,
        aliases=aliases,
        admitted_observations=admitted_observations,
    )
    ids = trainable["observation_id"].astype(str).tolist()
    intrinsic = matrices.intrinsic.reindex(ids).fillna(np.nan)
    intrinsic_available = matrices.n_intrinsic_columns_with_values > 0
    if not intrinsic_available:
        # Rule A5/A6: an all-NaN intrinsic matrix carries no real values;
        # fitting it would fabricate B2/B3 predictions from imputed constants.
        intrinsic = intrinsic.iloc[:, 0:0]
    condition = matrices.condition.reindex(ids).fillna(np.nan)
    y = trainable["value"].to_numpy(dtype=float)
    groups = trainable["group_id"].astype(str).tolist()
    fold_ids = [fold_lookup.get(observation_id, "excluded") for observation_id in ids]

    if len(set(fold_ids)) < 2:
        raise ContractError(
            "the trainable observations fall into a single outer fold; at least two folds are required"
        )

    fit_result = cross_fit(
        intrinsic,
        condition,
        y,
        groups,
        fold_ids,
        models=models,
        alpha=alpha,
        inner_n_splits=DEFAULT_INNER_SPLITS,
        inner_seed=DEFAULT_INNER_SEED,
    )

    records: list[dict[str, Any]] = []
    for position, observation_id in enumerate(ids):
        for model in models:
            prediction = float(fit_result["predictions"][model][position])
            if not np.isfinite(prediction):
                continue
            records.append(
                {
                    "observation_id": observation_id,
                    "model_id": str(model),
                    "fold_id": str(fold_ids[position]),
                    "y_true": float(y[position]),
                    "y_pred": prediction,
                    "residual": float(y[position]) - prediction,
                    "y_kind": "percent_point",
                    "split_role": "outer",
                }
            )
    oof_yield = build_oof_frame(records)
    metrics = summarize_oof(oof_yield, observations=frame)
    selectivity = fit_selectivity(frame, _selectivity_features(features, aliases))
    all_records = records + list(selectivity.get("oof", []))
    oof_all = build_oof_frame(all_records)

    family_columns = {family: columns for family, columns in matrices.family_columns.items() if columns}
    note_list = list(fit_result["notes"])
    if not intrinsic_available:
        note_list.append("intrinsic features unavailable: B2/B3 not estimated")
    if not matrices.has_condition:
        note_list.append("condition features unavailable: B1 not informative")
    intrinsic_status = {
        "status": "available" if intrinsic_available else "unavailable",
        "n_columns": int(fit_result["n_intrinsic_columns"]),
        "reason": None
        if intrinsic_available
        else matrices.missing_reasons.get("intrinsic_features", {}).get(
            "reason", "intrinsic features unavailable"
        ),
        "note": "B2/B3 require intrinsic features with at least one usable value; B0/B1 remain available",
    }
    oof_rows_by_model = {
        str(model): int((oof_yield["model_id"].astype(str) == str(model)).sum()) for model in models
    }

    model_configs = {
        "B0": {"type": "train_fold_mean", "inputs": []},
        "B1": {
            "type": "ridge",
            "inputs": "condition",
            "alpha": float(alpha),
            "preprocessing": "median impute + standard scale fitted on the training fold",
            "n_columns": int(fit_result["n_condition_columns"]),
        },
        "B2": {
            "type": "ridge",
            "inputs": "intrinsic",
            "alpha": float(alpha),
            "preprocessing": "median impute + standard scale fitted on the training fold",
            "n_columns": int(fit_result["n_intrinsic_columns"]),
        },
        "B3": {
            "type": "intrinsic_ridge_plus_condition_residual_ridge",
            "inputs": "intrinsic+condition",
            "alpha": float(alpha),
            "inner_group_folds": int(DEFAULT_INNER_SPLITS),
            "preprocessing": "fold-local median impute + standard scale for both stages",
            "n_columns": int(fit_result["n_intrinsic_columns"]),
        },
    }

    status = "ok" if len(oof_yield) else "not_estimable"
    result: dict[str, Any] = {
        "status": status,
        "target": target,
        "training_mode": training_mode,
        "admission": {
            "training_mode": training_mode,
            "n_admitted": int(n_trainable),
            "n_admission_excluded": int(n_admitted_excluded),
            "n_trainable_before_admission": int(n_trainable_before_admission),
        },
        "models_requested": [str(model) for model in models],
        "n_observations": int(len(frame)),
        "n_trainable": n_trainable,
        "folds": fold_frame,
        "fold_fingerprint": fold_fingerprint(fold_frame),
        "fold_report": fit_result["fold_report"],
        "oof": oof_all,
        "oof_yield": oof_yield,
        "oof_rows_by_model": oof_rows_by_model,
        "metrics": metrics,
        "labels": label_summary(frame),
        "feature_report": {
            "tables_found": matrices.tables_found,
            "intrinsic_features_available": intrinsic_available,
            "intrinsic_status": intrinsic_status,
            "intrinsic_columns": list(matrices.intrinsic.columns),
            "condition_columns": list(matrices.condition.columns),
            "family_columns": family_columns,
            "missing_reasons": matrices.missing_reasons,
            "notes": matrices.notes,
        },
        "selectivity": selectivity,
        "model_configs": {model: model_configs[model] for model in models if model in model_configs},
        "notes": note_list,
    }
    if aliases:
        result["feature_report"]["identity_aliases"] = matrices.alias_report
        columns_with_values = [
            column
            for column in matrices.intrinsic.columns
            if matrices.intrinsic[column].notna().any()
        ]
        result["feature_report"]["intrinsic_columns_with_values"] = columns_with_values
        result["feature_report"]["n_intrinsic_columns_with_values"] = len(columns_with_values)
    logger.info(
        "fit_core done: target=%s trainable=%d folds=%d oof_rows=%d models=%s",
        target,
        n_trainable,
        fold_frame["fold_id"].nunique(),
        len(oof_all),
        result["metrics"].get("models", {}).keys(),
    )
    return result


__all__ = [
    "DEFAULT_ALPHA",
    "DEFAULT_MODELS",
    "MeanBaseline",
    "cross_fit",
    "fit_core",
    "make_ridge",
]
