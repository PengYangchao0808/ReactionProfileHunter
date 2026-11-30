"""F1 / F1+F2 / +F3 / +F4 ablation on one frozen fold assignment.

Plan section 7 requires every comparison to use **the same fold file**, to
report raw coverage and the number of paired observations, and to keep the
incrementally added feature families as the only changing element.  The fold
fingerprint stored in ``ablation.v1.json`` proves the parity.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.v5.contracts import ContractError, utc_now_iso, write_json
from rph_ml.baselines import DEFAULT_ALPHA, fit_core
from rph_ml.features import family_definitions
from rph_ml.folds import DEFAULT_SEED, fold_fingerprint, load_folds, make_folds
from rph_ml.observations import load_observations

logger = logging.getLogger(__name__)

DEFAULT_STEPS: tuple[tuple[str, tuple[str, ...]], ...] = tuple(family_definitions().items())


def run_ablation(
    observations: Any,
    features: Any,
    out_dir: Path | str | None = None,
    *,
    models: Sequence[str] = ("B2", "B3"),
    folds: Any = None,
    steps: Sequence[tuple[str, Sequence[str]]] = DEFAULT_STEPS,
    target: str = "yield",
    n_splits: int = 5,
    seed: int = DEFAULT_SEED,
    alpha: float = DEFAULT_ALPHA,
) -> dict[str, Any]:
    """Run the feature-family ablation on one frozen fold assignment."""

    frame = load_observations(observations)
    base_folds = load_folds(folds)
    if base_folds is None:
        base_folds = make_folds(frame, n_splits=n_splits, seed=seed)
    fingerprint = fold_fingerprint(base_folds)

    rows: list[dict[str, Any]] = []
    for step_name, families in steps:
        result = fit_core(
            frame,
            features,
            target=target,
            models=models,
            folds=base_folds,
            families=tuple(families),
            n_splits=n_splits,
            seed=seed,
            alpha=alpha,
        )
        if result.get("status") != "ok":
            rows.append(
                {
                    "step": step_name,
                    "families": list(families),
                    "models": {},
                    "status": result.get("status"),
                    "reason": result.get("reason"),
                }
            )
            continue
        if result.get("fold_fingerprint") != fingerprint:
            raise ContractError(
                f"ablation step {step_name!r} changed the fold assignment; ablations must share one frozen fold file"
            )
        model_rows = {}
        for model in models:
            metrics = result.get("metrics", {}).get("models", {}).get(model, {})
            model_rows[str(model)] = {
                "n": metrics.get("n"),
                "mae_pp": metrics.get("mae_pp"),
                "macro_mae_pp": metrics.get("macro_mae_pp"),
                "n_groups": metrics.get("n_groups"),
                "per_fold": metrics.get("per_fold", {}),
            }
        rows.append(
            {
                "step": step_name,
                "families": list(families),
                "models": model_rows,
                "status": "ok",
                "fold_fingerprint": result.get("fold_fingerprint"),
                "feature_report": {
                    "intrinsic_features_available": result.get("feature_report", {}).get("intrinsic_features_available"),
                    "family_columns": {
                        family: columns
                        for family, columns in result.get("feature_report", {}).get("family_columns", {}).items()
                        if family in families
                    },
                },
            }
        )
        logger.info("ablation step %s done: %s", step_name, model_rows)

    payload: dict[str, Any] = {
        "schema_version": "ablation.v1",
        "generated_utc": utc_now_iso(),
        "target": target,
        "fold_fingerprint": fingerprint,
        "n_observations": int(len(frame)),
        "models": [str(model) for model in models],
        "steps": rows,
        "notes": [
            "all steps share one frozen outer fold assignment",
            "B2 uses the intrinsic feature families; B3 adds the condition-residual Ridge",
            "missing feature values are median-imputed inside each training fold",
        ],
    }
    if out_dir is not None:
        out_path = Path(out_dir) / "ablation.v1.json"
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        write_json(out_path, payload)
        payload["artifact"] = str(out_path)
    return payload


__all__ = ["DEFAULT_STEPS", "run_ablation"]
