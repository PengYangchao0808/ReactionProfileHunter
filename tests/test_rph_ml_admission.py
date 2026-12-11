"""ML admission (rule A6): admission report, real-mode training mask and F-2.

Negative cases covered here: A-8 (version-unobserved / legacy assets never enter
real training), B-4 (a dry-run asset upstream cannot produce real training
features), B-5 (explain-derived rows are refused), F-1 (dry-run provenance is
never recycled into a real fit), F-2 (stale OOF/fold reuse is rejected) and
B-6 (no pre-split full-data fitting).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from rph_core.v5 import contracts
from rph_ml import admission, baselines
from rph_ml.api import evaluate, fit_models

FEATURE_VERSION = "f1.3.0"
OBSERVATION_COLUMNS = contracts.OBSERVATION_COLUMNS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _observations(n: int = 4) -> pd.DataFrame:
    rows = []
    for index in range(n):
        rows.append(
            {
                "observation_id": f"obs_{index:03d}",
                "experiment_id": f"exp_{index:03d}",
                "source_row_id": f"row_{index:03d}",
                "product_id": None,
                "pool_id": None,
                "condition_id": f"cond_{index:03d}",
                "substrate_id": f"sub_{index:03d}",
                "group_id": f"grp_{index:03d}",
                "reaction_id": None,
                "pathway_id": None,
                "value_kind": "point",
                "value": float(40 + index),
                "lower": None,
                "upper": None,
                "units": "percent",
                "yield_scope": "single_product",
                "dr_raw": None,
                "dr_value": None,
                "dr_kind": None,
                "temperature_c": 60.0 + index,
                "solvent": "THF",
                "concentration": "0.1M",
                "reagents": None,
                "reaction_time": "12 h",
                "doi": "10.0000/synthetic",
                "source_sheet": "Sheet1",
                "source_cell": f"J{index + 3}",
                "raw_text": str(float(40 + index)),
                "measurement_method": "reported_text",
                "mechanism_scope": "intrinsic_3_2_candidate",
                "assigned": True,
                "inclusion_reason": "primary_point_label",
            }
        )
    frame = pd.DataFrame.from_records(rows)
    return frame.reindex(columns=list(OBSERVATION_COLUMNS))


def _species_table(
    observations: pd.DataFrame,
    *,
    mode: str = "real",
    derivation: str | None = "predict",
    source_asset_ids: tuple[str, ...] = ("qc_a",),
) -> pd.DataFrame:
    rows = []
    for index, record in enumerate(observations.to_dict(orient="records")):
        rows.append(
            {
                "entity_id": record["substrate_id"],
                "feature_version": FEATURE_VERSION,
                "profile_id": "profile",
                "level": "L2",
                "feature_family": "F1",
                "feature_id": "F1.homo_hartree",
                "value": -5.0 - 0.1 * index,
                "unit": "hartree",
                "status": "ok",
                "source_asset_ids": list(source_asset_ids),
                "reason": None,
                "execution_mode": mode,
                "derivation": derivation,
            }
        )
    return pd.DataFrame.from_records(rows)


def _feature_bundle(
    observations: pd.DataFrame,
    *,
    species_mode: str = "real",
    derivation: str | None = "predict",
    asset_mode: str = "real",
    observed_engine_version: str | None = "6.1.0",
    integrity_ok: bool = True,
    species_source_ids: tuple[str, ...] = ("qc_a",),
) -> dict:
    species = _species_table(
        observations,
        mode=species_mode,
        derivation=derivation,
        source_asset_ids=species_source_ids,
    )
    empty = {
        "path": pd.DataFrame(
            columns=[
                "entity_id",
                "pathway_id",
                "step_id",
                "feature_version",
                "profile_id",
                "level",
                "feature_family",
                "feature_id",
                "value",
                "unit",
                "status",
                "source_asset_ids",
                "reason",
                "execution_mode",
                "derivation",
            ]
        ),
        "pair": pd.DataFrame(
            columns=[
                "entity_id",
                "pathway_a",
                "pathway_b",
                "feature_version",
                "profile_id",
                "level",
                "feature_family",
                "feature_id",
                "value",
                "unit",
                "status",
                "source_asset_ids",
                "reason",
                "execution_mode",
                "derivation",
            ]
        ),
    }
    tables = {"species": species, **empty}
    account = {
        "schema_version": "feature_provenance.v1",
        "feature_version": FEATURE_VERSION,
        "graph_id": "rg_ml_test",
        "derivation": {"research_mode": "predict"},
        "execution_modes": {"real": 1 if asset_mode == "real" else 0, "dry_run": 0, "skeleton": 0, "unknown": 0},
        "rows": [],
        "source_assets": {
            "qc_a": {
                "species_id": "sp_a",
                "execution_mode": asset_mode,
                "observed_engine_version": observed_engine_version,
                "integrity_ok": integrity_ok,
                "integrity_status": "verified" if integrity_ok else "failed",
                "energy_kind": "electronic_energy",
                "ensemble_scope": "single_conformer",
                "derivation": "predict",
            }
        },
    }
    return {
        "tables": tables,
        "feature_provenance": account,
        "feature_version": FEATURE_VERSION,
        "profile_id": "profile",
    }


def _label_evidence(observations: pd.DataFrame, *, status: str = "verified", tamper: bool = False) -> dict:
    entries = []
    for record in observations.to_dict(orient="records"):
        entry = {
            "observation_id": record["observation_id"],
            "metric": "yield",
            "status": status,
            "qty": {
                "raw": record["raw_text"],
                "operator": None,
                "value": record["value"],
                "range": None,
                "unit": "percent",
            },
        }
        reference = admission._canonical_sha256(entry)
        if tamper:
            reference = "0" * 64
        entry["evidence_ref"] = reference
        entries.append(entry)
    return {"schema_version": "observation_evidence.v1", "observations": entries}


# ---------------------------------------------------------------------------
# A-6 happy path / real-mode wiring
# ---------------------------------------------------------------------------


def test_a6_verified_labels_and_real_features_are_admitted(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    report = admission.build_admission_report(
        observations,
        bundle,
        training_mode="real",
        label_evidence=_label_evidence(observations),
    )
    assert report["schema_version"] == "admission_report.v1"
    assert report["summary"]["n_admitted"] == 4
    assert report["summary"]["n_rejected"] == 0
    assert report["real_training_eligible"] is True
    assert report["execution_modes"]["overall"] == "real"

    out_dir = tmp_path / "fit"
    result = fit_models(
        observations,
        bundle,
        out_dir,
        training_mode="real",
        label_evidence=_label_evidence(observations),
        min_trainable=3,
    )
    assert result["status"] == "ok"
    assert result["training_mode"] == "real"
    assert result["admission"]["summary"]["n_admitted"] == 4
    assert (out_dir / "admission_report.v1.json").is_file()


# ---------------------------------------------------------------------------
# A-8 / F-1: version-unobserved and dry-run provenance never enter real training
# ---------------------------------------------------------------------------


def test_a8_null_observed_engine_version_is_legacy_unverified(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations, observed_engine_version=None)
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=_label_evidence(observations)
    )
    assert report["summary"]["n_admitted"] == 0
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "legacy_unverified" in reasons
    assert report["real_training_eligible"] is False

    result = fit_models(
        observations,
        bundle,
        tmp_path / "fit",
        training_mode="real",
        label_evidence=_label_evidence(observations),
    )
    assert result["status"] == "not_estimable"
    assert "rule A6" in str(result["reason"])


def test_b4_dry_run_feature_row_cannot_enter_real_training(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations, species_mode="dry_run", asset_mode="dry_run")
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=_label_evidence(observations)
    )
    assert report["summary"]["n_admitted"] == 0
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "execution_mode_not_real" in reasons

    # Exploratory mode records the same decisions; the fit is labelled exploratory
    # and never presented as real training data.
    exploratory = fit_models(
        observations, bundle, tmp_path / "exploratory", training_mode="exploratory"
    )
    assert exploratory["status"] == "ok"
    assert exploratory["admission"]["summary"]["n_admitted"] == 0
    assert exploratory["training_mode"] == "exploratory"


def test_b4_mixed_dry_run_asset_blocks_only_its_rows(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    species = bundle["tables"]["species"].copy()
    # The last observation's feature row is backed by a dry-run asset.
    species.loc[3, "execution_mode"] = "dry_run"
    species.loc[3, "source_asset_ids"] = ["qc_dry"]
    bundle["tables"]["species"] = species
    bundle["feature_provenance"]["source_assets"]["qc_dry"] = {
        "execution_mode": "dry_run",
        "observed_engine_version": "6.1.0",
        "integrity_ok": True,
        "integrity_status": "not_real",
    }
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=_label_evidence(observations)
    )
    assert report["summary"]["n_admitted"] == 3
    rejected = [d for d in report["decisions"] if d["decision"] == "rejected"]
    assert rejected[0]["observation_id"] == "obs_003"
    admitted = admission.admitted_observation_ids(report)
    assert "obs_003" not in admitted
    assert len(admitted) == 3


def test_f1_dry_run_asset_is_not_recycled_as_real_feature() -> None:
    observations = _observations(4)
    # A row claims real mode but cites a dry-run asset: the asset provenance is
    # authoritative, so the row must be refused.
    bundle = _feature_bundle(observations, asset_mode="dry_run")
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=_label_evidence(observations)
    )
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "execution_mode_not_real" in reasons
    assert report["summary"]["n_admitted"] == 0


def test_integrity_failed_asset_is_refused() -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations, integrity_ok=False)
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=_label_evidence(observations)
    )
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "integrity_failed" in reasons
    assert report["summary"]["n_admitted"] == 0


# ---------------------------------------------------------------------------
# B-5: explain-derived rows are refused
# ---------------------------------------------------------------------------


def test_b5_explain_derived_rows_are_refused_for_predict_training() -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations, derivation="explain")
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=_label_evidence(observations)
    )
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "derivation_forbidden" in reasons
    assert report["summary"]["n_admitted"] == 0


# ---------------------------------------------------------------------------
# Label evidence (D-024)
# ---------------------------------------------------------------------------


def test_unreviewed_or_tampered_label_evidence_is_rejected() -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    unreviewed = admission.build_admission_report(
        observations, bundle, training_mode="real"
    )
    assert unreviewed["summary"]["n_admitted"] == 0
    assert unreviewed["summary"]["by_reason"]["label_unreviewed"] == 4

    tampered = admission.build_admission_report(
        observations,
        bundle,
        training_mode="real",
        label_evidence=_label_evidence(observations, tamper=True),
    )
    reasons = {reason for decision in tampered["decisions"] for reason in decision["reasons"]}
    assert "label_evidence_mismatch" in reasons
    assert tampered["summary"]["n_admitted"] == 0

    pending = admission.build_admission_report(
        observations,
        bundle,
        training_mode="real",
        label_evidence=_label_evidence(observations, status="pending"),
    )
    reasons = {reason for decision in pending["decisions"] for reason in decision["reasons"]}
    assert "label_status_unverified" in reasons


def test_label_evidence_accepts_a_json_path(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    evidence_path = tmp_path / "observation_evidence.v1.json"
    evidence_path.write_text(json.dumps(_label_evidence(observations)), encoding="utf-8")
    report = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=evidence_path
    )
    assert report["summary"]["n_admitted"] == 4


# ---------------------------------------------------------------------------
# F-2: stale OOF/fold sources are rejected
# ---------------------------------------------------------------------------


def test_f2_stale_oof_source_is_rejected(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    evidence = _label_evidence(observations)
    out_dir = tmp_path / "fit"
    result = fit_models(
        observations, bundle, out_dir, training_mode="real", label_evidence=evidence
    )
    assert result["status"] == "ok"
    assert (out_dir / contracts.FILE_OOF_PREDICTIONS).is_file()

    # Different feature values with the same row identities -> stale OOF source.
    mutated = _feature_bundle(observations)
    species = mutated["tables"]["species"].copy()
    species["value"] = species["value"] + 1.0
    mutated["tables"]["species"] = species
    with pytest.raises(contracts.ContractError, match="stale_oof_source"):
        evaluate(
            observations,
            mutated,
            out_dir,
            training_mode="real",
            label_evidence=evidence,
        )


def test_f2_missing_models_summary_is_rejected(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    evidence = _label_evidence(observations)
    out_dir = tmp_path / "fit"
    assert fit_models(
        observations, bundle, out_dir, training_mode="real", label_evidence=evidence
    )["status"] == "ok"
    (out_dir / "models.v1.json").unlink()
    with pytest.raises(contracts.ContractError, match="stale_oof_source"):
        evaluate(
            observations,
            bundle,
            out_dir,
            training_mode="real",
            label_evidence=evidence,
        )


def test_f2_same_inputs_allow_evaluation_reuse(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    evidence = _label_evidence(observations)
    out_dir = tmp_path / "fit"
    result = fit_models(
        observations, bundle, out_dir, training_mode="real", label_evidence=evidence
    )
    payload = evaluate(
        observations, bundle, out_dir, training_mode="real", label_evidence=evidence
    )
    assert payload["status"] == "ok"
    assert payload["fold_fingerprint"] == result["fold_fingerprint"]
    assert payload["training_mode"] == "real"


# ---------------------------------------------------------------------------
# F-3: every feature channel (mapping / DataFrame / parquet dir) shares the gate
# ---------------------------------------------------------------------------


def test_f3_dataframe_channel_is_refused_for_real_training(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations, species_mode="dry_run", asset_mode="dry_run")
    report = admission.build_admission_report(
        observations,
        bundle["tables"]["species"],
        training_mode="real",
        label_evidence=_label_evidence(observations),
    )
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "execution_mode_not_real" in reasons


def test_f3_parquet_bundle_channel_is_refused_for_real_training(tmp_path: Path) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations, species_mode="dry_run", asset_mode="dry_run")
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    for table in ("species", "path", "pair"):
        bundle["tables"][table].to_parquet(
            bundle_dir / f"{table}_features.parquet", index=False
        )
    (bundle_dir / "feature_provenance.v1.json").write_text(
        json.dumps(bundle["feature_provenance"]), encoding="utf-8"
    )
    (bundle_dir / "features.v1.json").write_text(
        json.dumps(
            {
                "schema_version": "features.v1",
                "feature_version": FEATURE_VERSION,
                "profile_id": "profile",
                "tables": {
                    "species": "species_features.parquet",
                    "path": "path_features.parquet",
                    "pair": "pair_features.parquet",
                },
                "execution_modes": bundle["feature_provenance"]["execution_modes"],
                "missing_summary": {},
            }
        ),
        encoding="utf-8",
    )
    report = admission.build_admission_report(
        observations,
        bundle_dir,
        training_mode="real",
        label_evidence=_label_evidence(observations),
    )
    reasons = {reason for decision in report["decisions"] for reason in decision["reasons"]}
    assert "execution_mode_not_real" in reasons


# ---------------------------------------------------------------------------
# Determinism / B-6 fold-local fitting
# ---------------------------------------------------------------------------


def test_admission_report_is_deterministic() -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    evidence = _label_evidence(observations)
    first = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=evidence
    )
    second = admission.build_admission_report(
        observations, bundle, training_mode="real", label_evidence=evidence
    )
    assert first == second
    assert admission.report_sha256(first) == admission.report_sha256(second)


def test_b6_models_are_fitted_within_folds_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    observations = _observations(4)
    bundle = _feature_bundle(observations)
    evidence = _label_evidence(observations)
    recorded: list[int] = []
    original = baselines._fit_predict_ridge

    def recording(X_train, y_train, X_test, *, alpha):
        recorded.append(int(len(y_train)))
        return original(X_train, y_train, X_test, alpha=alpha)

    monkeypatch.setattr(baselines, "_fit_predict_ridge", recording)
    result = fit_models(
        observations,
        bundle,
        tmp_path / "fit",
        training_mode="real",
        label_evidence=evidence,
        n_splits=2,
    )
    assert result["status"] == "ok"
    assert recorded, "no fold-local fit was recorded"
    assert max(recorded) < result["n_trainable"]


# ---------------------------------------------------------------------------
# B-3: six conditions of one system always share one outer fold
# ---------------------------------------------------------------------------


def test_b3_six_conditions_of_one_system_stay_in_one_fold() -> None:
    observations = _observations(6)
    # One substrate identity -> one group; six distinct condition rows.
    observations["substrate_id"] = "sub_shared"
    observations["group_id"] = "grp_shared"
    observations["condition_id"] = [f"cond_{index}" for index in range(6)]
    observations["temperature_c"] = [40.0, 50.0, 60.0, 70.0, 80.0, 90.0]
    for index in range(3):
        extra = _observations(6).iloc[[index]].copy()
        extra["observation_id"] = f"obs_extra_{index}"
        extra["substrate_id"] = f"sub_other_{index}"
        extra["group_id"] = f"grp_other_{index}"
        observations = pd.concat([observations, extra], ignore_index=True)
    from rph_ml.folds import make_folds

    folds = make_folds(observations, n_splits=2, seed=7)
    shared = folds[folds["group_id"] == "grp_shared"]
    assert len(shared) == 6
    assert shared["fold_id"].nunique() == 1
    assert set(shared["observation_id"]) == {f"obs_{index:03d}" for index in range(6)}
