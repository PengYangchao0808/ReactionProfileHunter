"""Public T-workstream API for the V5 stage-1 integration (M0).

``import_workbook``
    Read the source workbook (explicit merged-region expansion), write
    ``observations.parquet``, ``structure_candidates.v1.json`` (T -> P),
    ``condition_features.parquet`` (E1) and ``coverage.v1.json``.

``fit_models``
    Freeze grouped outer folds (substrate identity, no leakage), fit B0-B3 with
    fold-local preprocessing, derive the dr selectivity targets and write
    ``fold_assignments.parquet`` + ``oof_predictions.parquet`` +
    ``models.v1.json``.

``evaluate``
    Write ``evaluation.v1.json`` with per-model/per-fold metrics, substrate
    macro MAE, per-group residuals, the fixed-fold ablation table and the
    selectivity results (including the one-sided dr constraint handling).

``coverage_report``
    Build (and optionally write) ``coverage.v1.json``: source coverage,
    mechanism completion, unresolved items and training coverage denominators.

All outputs are versioned JSON/parquet artifacts under the caller-provided
``out_dir``; the source workbook itself is never modified or copied.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from rph_core.v5.contracts import (
    FILE_EVALUATION,
    FILE_FOLD_ASSIGNMENTS,
    FILE_OOF_PREDICTIONS,
    SCHEMA_EVALUATION,
    ContractError,
    read_json,
    utc_now_iso,
    write_json,
)
from rph_features.schema import FILE_ADMISSION_REPORT
from rph_ml.ablation import run_ablation
from rph_ml.admission import (
    DEFAULT_TRAINING_MODE,
    TRAINING_MODES,
    admission_summary,
    admitted_observation_ids,
    build_admission_report,
    input_provenance,
    stale_oof_source_reason,
    write_admission_report,
)
from rph_ml.baselines import DEFAULT_ALPHA, DEFAULT_MODELS, fit_core
from rph_ml.bridge import (
    aliases_from_bridge,
    build_identity_bridge,
    load_identity_bridge,
    write_identity_bridge,
)
from rph_ml.coverage import coverage_report as _coverage_report_impl
from rph_ml.features import apply_feature_aliases, build_feature_matrices
from rph_ml.folds import (
    DEFAULT_N_SPLITS,
    DEFAULT_SEED,
    fold_fingerprint,
    load_folds,
    make_folds,
    write_folds,
)
from rph_ml.labels import FILE_LABEL_CONVERSIONS
from rph_ml.metrics import label_summary, summarize_oof
from rph_ml.oof import load_oof, write_oof
from rph_ml.observations import (
    build_condition_features,
    build_observations,
    label_conversion_payload,
    load_observations,
    structure_candidates_payload,
    write_observations,
)
from rph_ml.selectivity import fit_selectivity
from rph_ml.workbook import provenance_payload, read_workbook

logger = logging.getLogger(__name__)

FILE_MODELS_SUMMARY = "models.v1.json"
FILE_CONDITION_FEATURES = "condition_features.parquet"
FILE_WORKBOOK_IMPORT = "workbook_import.v1.json"
FILE_RESIDUALS_BY_GROUP = "residuals_by_group.parquet"


# ---------------------------------------------------------------------------
# import
# ---------------------------------------------------------------------------


def import_workbook(
    workbook: Path | str,
    out_dir: Path | str,
    *,
    sheet: str = "Sheet1",
    header_row: int = 2,
    column_map: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Import the source workbook into the versioned T label ledger."""

    table = read_workbook(workbook, sheet=sheet, header_row=header_row, column_map=column_map)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    observations = build_observations(table)
    observations_path = write_observations(observations, target_dir)

    # J-3/J-4: record the authoritative E-layer conversions of the legacy import.
    conversions_path = target_dir / FILE_LABEL_CONVERSIONS
    write_json(conversions_path, label_conversion_payload(table))

    candidates = structure_candidates_payload(table)
    candidates_path = target_dir / "structure_candidates.v1.json"
    write_json(candidates_path, candidates)

    condition_features = build_condition_features(table, observations)
    condition_path = target_dir / FILE_CONDITION_FEATURES
    condition_features.to_parquet(condition_path, index=False)

    provenance = provenance_payload(table)
    provenance_path = target_dir / FILE_WORKBOOK_IMPORT
    write_json(provenance_path, provenance)

    coverage = _coverage_report_impl(
        observations,
        graph=None,
        out_dir=target_dir,
        structure_candidates=candidates,
        source=provenance["source"],
    )
    result: dict[str, Any] = {
        "observations": observations,
        "coverage": coverage,
        "structure_candidates": candidates,
        "condition_features": condition_features,
        "source": {
            "sha256": table.sha256,
            "bytes": table.byte_size,
            "rows": len(table.rows),
            "sheet": table.sheet,
            "header_row": table.header_row,
            "merged_regions": len(table.merged_ranges),
        },
        "artifacts": {
            "observations": str(observations_path),
            "label_conversions": str(conversions_path),
            "structure_candidates": str(candidates_path),
            "condition_features": str(condition_path),
            "workbook_import": str(provenance_path),
            "coverage": coverage.get("artifact"),
        },
    }
    logger.info(
        "import_workbook %s -> %s (%d observations, %d candidates)",
        Path(workbook).name,
        target_dir,
        len(observations),
        len(candidates["rows"]),
    )
    return result


# ---------------------------------------------------------------------------
# identity bridge (F -> T hand-off)
# ---------------------------------------------------------------------------


def link_identity_bridge(
    graph: Any,
    observations: Any,
    out_dir: Path | str,
) -> dict[str, Any]:
    """Build and write ``identity_bridge.v1.json`` for one graph/ledger pair."""

    bridge = build_identity_bridge(graph, observations)
    path = write_identity_bridge(bridge, Path(out_dir))
    result = dict(bridge)
    result["artifact"] = str(path)
    logger.info(
        "link_identity_bridge -> %s: linked=%d ambiguous=%d unmatched=%d",
        path,
        bridge["summary"]["linked"],
        bridge["summary"]["ambiguous"],
        bridge["summary"]["unmatched"],
    )
    return result


def _resolve_bridge(
    bridge: Any,
    aliases: Mapping[str, Any] | None,
) -> tuple[dict[str, Any] | None, Mapping[str, Any] | None]:
    """Resolve ``bridge`` into (payload, aliases); keep the no-bridge path exact."""

    if bridge is None:
        return None, aliases
    if aliases is not None:
        raise ContractError("pass either 'bridge' or 'aliases', not both")
    payload = load_identity_bridge(bridge)
    return payload, aliases_from_bridge(payload)


def _bridge_summary(payload: Mapping[str, Any], source: Any) -> dict[str, Any]:
    summary = dict(payload.get("summary", {}) or {})
    return {
        "graph_id": payload.get("graph_id"),
        "source": str(source) if isinstance(source, (str, Path)) else None,
        "linked": summary.get("linked"),
        "ambiguous": summary.get("ambiguous"),
        "unmatched": summary.get("unmatched"),
        "observation_ids": list(summary.get("observation_ids", [])),
    }


# ---------------------------------------------------------------------------
# fit
# ---------------------------------------------------------------------------


def _resolve_observations(observations: Any) -> pd.DataFrame:
    return load_observations(observations)


_FIT_SUMMARY_EXCLUDE_KEYS = frozenset(
    {"oof", "oof_yield", "folds", "admission_report"}
)


def _write_fit_artifacts(result: Mapping[str, Any], out_dir: Path) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, str] = {}
    folds = result.get("folds")
    if isinstance(folds, pd.DataFrame) and not folds.empty:
        artifacts["folds"] = str(write_folds(folds, out_dir))
    oof = result.get("oof")
    if isinstance(oof, pd.DataFrame):
        artifacts["oof"] = str(write_oof(oof, out_dir))
    summary = {
        key: value
        for key, value in result.items()
        if key not in _FIT_SUMMARY_EXCLUDE_KEYS
    }
    summary["generated_utc"] = utc_now_iso()
    summary_path = out_dir / FILE_MODELS_SUMMARY
    write_json(summary_path, summary)
    artifacts["models_summary"] = str(summary_path)
    return artifacts


def fit_models(
    observations: Any,
    features: Any,
    out_dir: Path | str,
    *,
    target: str = "yield",
    models: Sequence[str] = DEFAULT_MODELS,
    folds: Any = None,
    n_splits: int = DEFAULT_N_SPLITS,
    seed: int = DEFAULT_SEED,
    alpha: float = DEFAULT_ALPHA,
    bridge: Any = None,
    aliases: Mapping[str, Any] | None = None,
    min_trainable: int = 3,
    training_mode: str = DEFAULT_TRAINING_MODE,
    label_evidence: Any = None,
    feature_provenance: Any = None,
) -> dict[str, Any]:
    """Fit the fold-aware B0-B3 baselines and write the OOF/fold artifacts.

    ``bridge`` is an ``identity_bridge.v1`` payload or JSON path; it is turned
    into the ``entity_id`` aliases that let graph-native F features join the
    hash-keyed observation ledger.  ``min_trainable`` below 3 only enables the
    explicit ``degenerate`` tiny-n path (never in-sample metrics).

    Rule A6: an ``admission_report.v1`` is always built and written.  In
    ``training_mode="real"`` only admitted rows are trained on; a run without
    admitted rows is ``not_estimable``.  ``exploratory`` (the round-3 default)
    records the same decisions and labels the fit exploratory -- it is never
    presented as real training data.  Rule F-2: the frozen input digests are
    recorded in ``models.v1.json`` so a later :func:`evaluate` can prove its OOF
    reuse is not stale.
    """

    frame = _resolve_observations(observations)
    target_dir = Path(out_dir)
    bridge_payload, bridge_aliases = _resolve_bridge(bridge, aliases)
    training_mode = str(training_mode or DEFAULT_TRAINING_MODE)
    if training_mode not in TRAINING_MODES:
        raise ContractError(
            f"training_mode must be one of {list(TRAINING_MODES)}, got {training_mode!r}"
        )
    admission = build_admission_report(
        frame,
        features,
        training_mode=training_mode,
        label_evidence=label_evidence,
        folds=folds,
        feature_provenance=feature_provenance,
    )
    admitted = admitted_observation_ids(admission) if training_mode == "real" else None
    result = fit_core(
        frame,
        features,
        target=target,
        models=models,
        folds=folds,
        n_splits=n_splits,
        seed=seed,
        alpha=alpha,
        aliases=bridge_aliases,
        min_trainable=min_trainable,
        training_mode=training_mode,
        admitted_observations=admitted,
    )
    result = dict(result)
    result["admission"] = admission_summary(admission)
    result["admission_report"] = admission
    provenance = input_provenance(
        frame,
        features,
        folds=result.get("folds") if isinstance(result.get("folds"), pd.DataFrame) else folds,
        training_mode=training_mode,
        admission_report=admission,
        label_evidence=label_evidence,
        feature_provenance=feature_provenance,
    )
    if result.get("fold_fingerprint"):
        provenance["fold_fingerprint"] = result["fold_fingerprint"]
    result["input_provenance"] = provenance
    if bridge_payload is not None:
        result["identity_bridge"] = _bridge_summary(bridge_payload, bridge)
    target_dir.mkdir(parents=True, exist_ok=True)
    admission_path = write_admission_report(admission, target_dir)
    artifacts = _write_fit_artifacts(result, target_dir)
    artifacts["admission_report"] = str(admission_path)
    if result.get("status") == "ok":
        selectivity = result.get("selectivity", {}) or {}
        selectivity_path = target_dir / "selectivity.v1.json"
        write_json(selectivity_path, selectivity)
        artifacts["selectivity"] = str(selectivity_path)
    result["artifacts"] = artifacts
    result["paths"] = artifacts
    logger.info(
        "fit_models -> %s: status=%s mode=%s admitted=%s trainable=%s models=%s",
        target_dir,
        result.get("status"),
        training_mode,
        admission["summary"]["n_admitted"],
        result.get("n_trainable"),
        list(result.get("metrics", {}).get("models", {})),
    )
    return result


# ---------------------------------------------------------------------------
# evaluate
# ---------------------------------------------------------------------------


def _residuals_by_group(oof_yield: pd.DataFrame, observations: pd.DataFrame) -> pd.DataFrame:
    if oof_yield.empty:
        return pd.DataFrame(
            columns=["observation_id", "group_id", "model_id", "fold_id", "y_true", "y_pred", "residual"]
        )
    group_lookup = dict(zip(observations["observation_id"].astype(str), observations["group_id"].astype(str)))
    frame = oof_yield.copy()
    frame["group_id"] = frame["observation_id"].astype(str).map(group_lookup).fillna("unknown")
    return frame[
        ["observation_id", "group_id", "model_id", "fold_id", "y_true", "y_pred", "residual"]
    ].reset_index(drop=True)


def evaluate(
    observations: Any,
    features: Any,
    out_dir: Path | str,
    *,
    target: str = "yield",
    models: Sequence[str] = DEFAULT_MODELS,
    folds: Any = None,
    n_splits: int = DEFAULT_N_SPLITS,
    seed: int = DEFAULT_SEED,
    alpha: float = DEFAULT_ALPHA,
    bridge: Any = None,
    aliases: Mapping[str, Any] | None = None,
    min_trainable: int = 3,
    training_mode: str = DEFAULT_TRAINING_MODE,
    label_evidence: Any = None,
    feature_provenance: Any = None,
) -> dict[str, Any]:
    """Write ``evaluation.v1.json`` (metrics, residuals, ablation, selectivity).

    Rule F-2: when ``oof_predictions.parquet`` / ``fold_assignments.parquet``
    already exist they are only reused after the recorded ``models.v1.json``
    input digests (observations, feature tables, feature provenance, fold
    fingerprint, training mode) are re-checked against the current inputs; a
    mismatch raises ``stale_oof_source`` instead of silently mixing sources.
    Rule A6: the admission report is rebuilt for this evaluation and, in
    ``training_mode="real"``, only admitted rows can drive a refit.
    """

    frame = _resolve_observations(observations)
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    bridge_payload, bridge_aliases = _resolve_bridge(bridge, aliases)
    training_mode = str(training_mode or DEFAULT_TRAINING_MODE)
    if training_mode not in TRAINING_MODES:
        raise ContractError(
            f"training_mode must be one of {list(TRAINING_MODES)}, got {training_mode!r}"
        )
    evaluation_features = features
    if bridge_aliases and features is not None:
        evaluation_features = apply_feature_aliases(features, bridge_aliases)
    admission = build_admission_report(
        frame,
        features,
        training_mode=training_mode,
        label_evidence=label_evidence,
        folds=folds,
        feature_provenance=feature_provenance,
    )
    admitted = admitted_observation_ids(admission) if training_mode == "real" else None

    oof_path = target_dir / FILE_OOF_PREDICTIONS
    folds_path = target_dir / FILE_FOLD_ASSIGNMENTS
    oof = load_oof(oof_path) if oof_path.is_file() else None
    fold_frame = load_folds(folds) if folds is not None else (load_folds(folds_path) if folds_path.is_file() else None)
    if oof is not None and fold_frame is not None:
        stored_summary: Mapping[str, Any] | None = None
        summary_path = target_dir / FILE_MODELS_SUMMARY
        if summary_path.is_file():
            payload = read_json(summary_path)
            if isinstance(payload, Mapping):
                stored_summary = payload
        current = input_provenance(
            frame,
            features,
            folds=fold_frame,
            training_mode=training_mode,
            admission_report=admission,
            label_evidence=label_evidence,
            feature_provenance=feature_provenance,
        )
        stored = (stored_summary or {}).get("input_provenance")
        stale_reason = stale_oof_source_reason(current, stored)
        if stale_reason is not None:
            raise ContractError(
                f"stale_oof_source: {stale_reason}; refusing to reuse "
                f"{oof_path.name}/{folds_path.name} from a different input set (rule F-2)"
            )

    core_result: dict[str, Any] | None = None
    if oof is None or fold_frame is None:
        core_result = fit_core(
            frame,
            features,
            target=target,
            models=models,
            folds=fold_frame,
            n_splits=n_splits,
            seed=seed,
            alpha=alpha,
            aliases=bridge_aliases,
            min_trainable=min_trainable,
            training_mode=training_mode,
            admitted_observations=admitted,
        )
        if fold_frame is None and isinstance(core_result.get("folds"), pd.DataFrame):
            fold_frame = core_result["folds"]
        if oof is None:
            oof = core_result.get("oof")
        if core_result.get("status") != "ok":
            payload = {
                "schema_version": SCHEMA_EVALUATION,
                "generated_utc": utc_now_iso(),
                "target": target,
                "status": core_result.get("status", "not_estimable"),
                "reason": core_result.get("reason"),
                "degenerate_reason": core_result.get("degenerate_reason"),
                "n_trainable": core_result.get("n_trainable"),
                "min_trainable": core_result.get("min_trainable"),
                "training_mode": training_mode,
                "admission": admission_summary(admission),
                "notes": core_result.get("notes", []),
            }
            if bridge_payload is not None:
                payload["identity_bridge"] = _bridge_summary(bridge_payload, bridge)
            admission_path = write_admission_report(admission, target_dir)
            payload["artifacts"] = {"admission_report": str(admission_path)}
            write_json(target_dir / FILE_EVALUATION, payload)
            payload["artifact"] = str(target_dir / FILE_EVALUATION)
            return payload
        _write_fit_artifacts(core_result, target_dir)

    assert oof is not None
    oof_yield = oof[oof["y_kind"].astype(str) == "percent_point"].copy()
    metrics = summarize_oof(oof_yield, observations=frame)
    residual_path = target_dir / FILE_RESIDUALS_BY_GROUP
    residuals = _residuals_by_group(oof_yield, frame)
    residuals.to_parquet(residual_path, index=False)

    feature_report: dict[str, Any] = {}
    if core_result is not None:
        feature_report = dict(core_result.get("feature_report", {}) or {})
    elif (target_dir / FILE_MODELS_SUMMARY).is_file():
        try:
            summary = read_json(target_dir / FILE_MODELS_SUMMARY)
            if isinstance(summary, Mapping):
                feature_report = dict(summary.get("feature_report", {}) or {})
        except Exception as exc:  # pragma: no cover - optional provenance
            logger.warning("cannot read %s: %s", FILE_MODELS_SUMMARY, exc)
    oof_rows_by_model = {
        str(model): int((oof_yield["model_id"].astype(str) == str(model)).sum())
        for model in sorted(oof_yield["model_id"].astype(str).unique())
    }
    missing_reasons = dict(feature_report.get("missing_reasons", {}) or {})
    intrinsic_status = dict(
        feature_report.get("intrinsic_status", {})
        or {
            "status": "available" if feature_report.get("intrinsic_features_available") else "unavailable",
            "reason": None
            if feature_report.get("intrinsic_features_available")
            else "intrinsic features unavailable",
        }
    )

    if fold_frame is None:
        fold_frame = make_folds(frame, n_splits=n_splits, seed=seed)
    fingerprint = fold_fingerprint(fold_frame)

    if features is not None:
        ablation = run_ablation(
            frame,
            evaluation_features,
            out_dir=None,
            models=("B2", "B3"),
            folds=fold_frame,
            target=target,
            seed=seed,
            alpha=alpha,
        )
    else:
        ablation = {
            "status": "not_available",
            "reason": "no features were provided; the F1-F4 ablation cannot be evaluated",
        }

    selectivity = fit_selectivity(frame, evaluation_features)
    labels = label_summary(frame)

    per_group_residuals = {
        model: metrics["models"].get(model, {}).get("per_group", []) for model in metrics["models"]
    }
    admission_path = write_admission_report(admission, target_dir)
    current_inputs = input_provenance(
        frame,
        features,
        folds=fold_frame,
        training_mode=training_mode,
        admission_report=admission,
        label_evidence=label_evidence,
        feature_provenance=feature_provenance,
    )
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_EVALUATION,
        "generated_utc": utc_now_iso(),
        "target": target,
        "status": "ok" if metrics["models"] else "no_predictions",
        "training_mode": training_mode,
        "admission": admission_summary(admission),
        "inputs": current_inputs,
        "n_observations": int(len(frame)),
        "n_trainable": int(labels["trainable_point_labels"]),
        "fold_fingerprint": fingerprint,
        "models": metrics["models"],
        "oof_rows": int(len(oof_yield)),
        "oof_rows_by_model": oof_rows_by_model,
        "missing_reasons": missing_reasons,
        "intrinsic_status": intrinsic_status,
        "per_group_residuals": per_group_residuals,
        "restricted_labels": labels["restricted_or_two_step_labels"],
        "value_kind_counts": labels["value_kind_counts"],
        "ablation": ablation,
        "selectivity": selectivity,
        "notes": [
            "errors are in percentage points (pp)",
            "macro MAE averages per-substrate-group MAE so each group weighs the same",
            "every model and every ablation step uses the same frozen fold assignment",
            *(
                ["training_mode=exploratory: these metrics are NOT real training data (rule A6)"]
                if training_mode != "real"
                else []
            ),
        ],
        "artifacts": {
            "evaluation": str(target_dir / FILE_EVALUATION),
            "residuals_by_group": str(residual_path),
            "admission_report": str(admission_path),
        },
    }
    if bridge_payload is not None:
        payload["identity_bridge"] = _bridge_summary(bridge_payload, bridge)
    write_json(target_dir / FILE_EVALUATION, payload)
    logger.info(
        "evaluate -> %s: models=%s ablation_steps=%d",
        target_dir,
        list(metrics["models"]),
        len(ablation.get("steps", [])),
    )
    return payload


# ---------------------------------------------------------------------------
# coverage
# ---------------------------------------------------------------------------


def coverage_report(
    observations: Any,
    graph: Any = None,
    out_dir: Path | str | None = None,
    *,
    structure_candidates: Any = None,
    source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build (and optionally write) the ``coverage.v1.json`` ledger."""

    return _coverage_report_impl(
        observations,
        graph,
        out_dir,
        structure_candidates=structure_candidates,
        source=source,
    )


__all__ = [
    "FILE_ADMISSION_REPORT",
    "FILE_CONDITION_FEATURES",
    "FILE_MODELS_SUMMARY",
    "FILE_RESIDUALS_BY_GROUP",
    "FILE_WORKBOOK_IMPORT",
    "coverage_report",
    "evaluate",
    "fit_models",
    "import_workbook",
    "link_identity_bridge",
]
