"""Rule-A5 read boundary and rule-A6 structural evidence checks in RPH-F.

Negative cases covered: A-6 (a conformer energy is never an ensemble free
energy), A-7 (integrity re-check refuses a broken asset), A-8 (historical /
version-unobserved asset is readable but can never back a real feature), plus
the round-3 execution-mode gate (dry_run/skeleton/legacy/integrity/convergence).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_features import conformal, sources, specs
from rph_features.extract import extract_features

PROFILE = "v5_L2_r2scan3c_irc_v1"
METHOD = "r2SCAN-3c"


def _write_xyz(path: Path, *, natoms: int = 8) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [str(natoms), "synthetic"]
    for index in range(natoms):
        lines.append(f"C {index * 1.3:.6f} 0.000000 0.000000")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _graph(*, with_competitor: bool = False) -> dict:
    species = [
        {
            "species_id": "sp_r1",
            "role": "reactant",
            "smiles": "C=O",
            "formula": "CH2O",
            "charge": 0,
            "multiplicity": 1,
            "provenance": {"reaction_center_atoms": [0, 1]},
        },
        {
            "species_id": "sp_p",
            "role": "product",
            "smiles": "C=CO",
            "formula": "C2H4O",
            "charge": 0,
            "multiplicity": 1,
        },
    ]
    steps = [
        {
            "step_id": "st_1",
            "pathway_id": "pw_1",
            "reactants": ["sp_r1"],
            "products": ["sp_p"],
            "bond_edits": [{"op": "form", "a": 0, "b": 1, "order": 1.0}],
        }
    ]
    pathways = [
        {
            "pathway_id": "pw_1",
            "kind": "main",
            "product_species_id": "sp_p",
            "step_ids": ["st_1"],
            "review_status": "approved",
        }
    ]
    return {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_gate_test",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": species,
        "steps": steps,
        "pathways": pathways,
        "derivation": {"research_mode": "predict"},
    }


def _asset(
    asset_id: str,
    *,
    species_id: str,
    run: Path,
    hartree: float,
    job_type: str = "single_point",
    **overrides,
) -> dict:
    xyz = _write_xyz(run / "assets" / f"{asset_id}.xyz")
    payload = {
        "asset_id": asset_id,
        "species_id": species_id,
        "step_id": None,
        "profile_id": PROFILE,
        "level": "L2",
        "job_type": job_type,
        "role": "precursor",
        "status": "done",
        "geometry_sha256": contracts.sha256_file(xyz),
        "engine": "orca",
        "execution_mode": "real",
        "observed_engine_version": "6.1.0",
        "synthetic": False,
        "input_digest": "sha256:" + "1" * 64,
        "output_digest": "sha256:" + "2" * 64,
        "input_fingerprint": "sha256:" + "3" * 64,
        "geometry_ref": contracts.sha256_file(xyz),
        "atom_order_ref": "sha256:" + "4" * 64,
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": [
            {
                "kind": "opt_xyz",
                "path": f"assets/{asset_id}.xyz",
                "sha256": contracts.sha256_file(xyz),
                "size_bytes": xyz.stat().st_size,
                "mime_type": "chemical/x-xyz",
                "role": "optimized",
                "artifact_ref": f"qc_{asset_id}:geometry",
            }
        ],
        "energy": {
            "value": hartree,
            "unit": "hartree",
            "kind": "electronic_energy",
            "model_profile_ref": PROFILE,
            "reference": "gas",
            "ensemble_scope": "single_conformer",
            "method": METHOD,
            "basis": None,
            "hartree": hartree,
        },
        "evidence": {"multiplicity": 1},
        "derivation": {"research_mode": "predict"},
    }
    payload.update(overrides)
    return payload


def _payload(run: Path, assets: list[dict], **extra) -> dict:
    return {
        "schema_version": "qc_asset.v1",
        "run_id": "run-gate",
        "profile_id": PROFILE,
        "graph_id": "rg_gate_test",
        "assets": assets,
        **extra,
    }


def _bundle(tmp_path: Path, assets: list[dict], *, integrity=None) -> dict:
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    context = sources.normalize_asset_index(
        _payload(run, assets), work_dir=run, integrity=integrity
    )
    graph = _graph()
    return extract_features(
        graph, _payload(run, assets), work_dir=run, integrity=integrity
    )


def _reason(bundle: dict, table: str, feature_id: str, **filters) -> str:
    frame = bundle["tables"][table]
    for column, value in filters.items():
        frame = frame[frame[column] == value]
    rows = frame[frame["feature_id"] == feature_id]
    assert len(rows) == 1
    row = rows.iloc[0]
    assert row["status"] == "missing", f"{feature_id} unexpectedly ok ({row['value']})"
    return str(row["reason"])


# ---------------------------------------------------------------------------
# Gate semantics (A5)
# ---------------------------------------------------------------------------


def test_real_integrity_verified_asset_is_admitted(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    asset = _asset("qc_r1", species_id="sp_r1", run=run, hartree=-100.0)
    context = sources.normalize_asset_index(_payload(run, [asset]), work_dir=run)
    assert sources.asset_feature_usable(context, asset)
    assert sources.asset_integrity_status(context, asset)[0] == sources.INTEGRITY_VERIFIED


def test_dry_run_asset_is_refused_with_its_own_reason(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    dry = _asset("qc_r1", species_id="sp_r1", run=run, hartree=-100.0, execution_mode="dry_run")
    dry["synthetic"] = True
    bundle = _bundle(tmp_path, [dry])
    assert bundle["execution_modes"]["overall"] == "dry_run"
    assert _reason(bundle, "species", "F1.homo_hartree", entity_id="sp_r1") == (
        "execution_mode_not_real"
    )
    context = sources.normalize_asset_index(_payload(run, [dry]), work_dir=run)
    assert sources.feature_gate_reason(context, dry) == "execution_mode_not_real"
    assert not sources.asset_feature_usable(context, dry)


def test_legacy_asset_is_readable_but_never_real(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    legacy = _asset("qc_r1", species_id="sp_r1", run=run, hartree=-100.0)
    legacy.pop("execution_mode")
    legacy.pop("synthetic")
    legacy.pop("observed_engine_version")
    context = sources.normalize_asset_index(_payload(run, [legacy]), work_dir=run)
    assert sources.asset_execution_mode(legacy) == "unknown"
    assert sources.asset_observed_engine_version(legacy) is None
    assert sources.feature_gate_reason(context, legacy) == "legacy_unverified"
    bundle = _bundle(tmp_path, [legacy])
    assert bundle["execution_modes"]["unknown"] == 1
    assert _reason(bundle, "species", "F1.homo_hartree", entity_id="sp_r1") == (
        "legacy_unverified"
    )


def test_non_converged_optimisation_asset_is_not_converged(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    asset = _asset(
        "qc_r1",
        species_id="sp_r1",
        run=run,
        hartree=-100.0,
        job_type="geometry_opt",
        engine_reported={
            "terminated_normally": True,
            "optimization_converged": False,
            "n_imaginary": 0,
        },
    )
    context = sources.normalize_asset_index(_payload(run, [asset]), work_dir=run)
    assert sources.feature_gate_reason(context, asset) == "not_converged"
    bundle = _bundle(tmp_path, [asset])
    assert _reason(bundle, "species", "F1.homo_hartree", entity_id="sp_r1") == (
        "not_converged"
    )


def test_missing_engine_report_is_refused(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    asset = _asset("qc_r1", species_id="sp_r1", run=run, hartree=-100.0)
    asset.pop("engine_reported")
    context = sources.normalize_asset_index(_payload(run, [asset]), work_dir=run)
    assert sources.feature_gate_reason(context, asset) == "engine_reported_missing"


def test_tampered_file_fails_integrity_and_feature(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    asset = _asset("qc_r1", species_id="sp_r1", run=run, hartree=-100.0)
    (run / "assets" / "qc_r1.xyz").write_text("8\nx\nC 9 9 9\n", encoding="utf-8")
    context = sources.normalize_asset_index(_payload(run, [asset]), work_dir=run)
    status, detail = sources.asset_integrity_status(context, asset)
    assert status == sources.INTEGRITY_FAILED
    assert any(error["code"] == "hash_mismatch" for error in detail["errors"])

    bundle = _bundle(tmp_path, [asset])
    assert _reason(bundle, "species", "F1.homo_hartree", entity_id="sp_r1") == (
        "integrity_failed"
    )


def test_explicit_integrity_report_overrides_self_check(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    asset = _asset("qc_r1", species_id="sp_r1", run=run, hartree=-100.0)
    failed_report = {
        "asset_id": "qc_r1",
        "integrity_status": sources.INTEGRITY_FAILED,
        "errors": [{"code": "missing_file", "asset_id": "qc_r1"}],
    }
    context = sources.normalize_asset_index(
        _payload(run, [asset]), work_dir=run, integrity=[failed_report]
    )
    assert sources.feature_gate_reason(context, asset) == "integrity_failed"
    verified_report = {
        "asset_id": "qc_r1",
        "integrity_status": sources.INTEGRITY_VERIFIED,
        "errors": [],
    }
    context = sources.normalize_asset_index(
        _payload(run, [asset]), work_dir=run, integrity={"qc_r1": verified_report}
    )
    assert sources.asset_feature_usable(context, asset)


# ---------------------------------------------------------------------------
# Execution-mode aggregation rules (design 8.4)
# ---------------------------------------------------------------------------


def test_execution_mode_aggregation_rules() -> None:
    assert sources.aggregate_execution_mode(["real", "real"]) == "real"
    assert sources.aggregate_execution_mode(["dry_run", "dry_run"]) == "dry_run"
    assert sources.aggregate_execution_mode(["real", "dry_run"]) == "mixed"
    assert sources.aggregate_execution_mode(["skeleton"]) == "mixed"
    assert sources.aggregate_execution_mode(["real", "unknown"]) == "unknown"
    assert sources.aggregate_execution_mode([]) == "unknown"

    summary = sources.summarize_execution_modes(
        [
            {"asset_id": "a", "execution_mode": "real"},
            {"asset_id": "b", "execution_mode": "dry_run"},
        ]
    )
    assert summary["real"] == 1 and summary["dry_run"] == 1
    assert summary["overall"] == "mixed"
    assert summary["synthetic_assets"] == 1


# ---------------------------------------------------------------------------
# A-6: a conformer single-point energy is never an ensemble free energy
# ---------------------------------------------------------------------------


def _conformer_asset(run: Path, *, kind: str = "electronic_energy", scope: str = "conformer_ensemble") -> dict:
    frames = run / "ens" / "conformers.xyz"
    frames.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for energy in (-100.0, -99.5):
        lines.append("2")
        lines.append(f"{energy:.8f}")
        lines.append("C 0 0 0")
        lines.append("C 1.5 0 0")
    frames.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return _asset(
        "qc_conf",
        species_id="sp_r1",
        run=run,
        hartree=-100.0,
        job_type="conformer_search",
        role="complex",
        energy={
            "value": -100.0,
            "unit": "hartree",
            "kind": kind,
            "model_profile_ref": PROFILE,
            "reference": "gas",
            "ensemble_scope": scope,
            "method": "GFN2-xTB",
            "basis": None,
            "hartree": -100.0,
        },
        evidence={
            "natoms": 2,
            "conformer_ensemble": {
                "geometry_file": "ens/conformers.xyz",
                "n_conformers": 2,
            },
        },
        conformer_id="conf_0001",
    )


def test_a6_relative_energy_kind_is_refused_for_conformer_energies(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir(parents=True)
    asset = _conformer_asset(run, kind="relative_energy")
    context = sources.normalize_asset_index(_payload(run, [asset]), work_dir=run)
    collection = conformal.collect_conformer_ensemble(
        context, _graph(), {"species_id": "sp_r1"}, specs.default_feature_specs()
    )
    assert collection.reason == "energy_kind_mismatch"
    bundle = _bundle(tmp_path, [asset])
    assert _reason(bundle, "species", "F2.n_valid_conformers", entity_id="sp_r1") == (
        "energy_kind_mismatch"
    )


def test_a6_structural_contract_rejects_free_energy_kind() -> None:
    """``gibbs_free_energy`` is not an accepted energy kind of a real asset."""

    asset = {
        "asset_id": "qc_conf",
        "level": "L4",
        "job_type": "conformer_search",
        "role": "complex",
        "status": "done",
        "geometry_sha256": "a" * 64,
        "engine": "crest",
        "execution_mode": "real",
        "observed_engine_version": "6.1.0",
        "synthetic": False,
        "input_digest": "sha256:" + "1" * 64,
        "output_digest": "sha256:" + "2" * 64,
        "input_fingerprint": "sha256:" + "3" * 64,
        "geometry_ref": "a" * 64,
        "atom_order_ref": "sha256:" + "4" * 64,
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": None,
            "n_imaginary": 0,
        },
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": [],
        "evidence": {},
        "energy": {
            "value": -100.0,
            "unit": "hartree",
            "kind": "gibbs_free_energy",
            "model_profile_ref": PROFILE,
            "reference": "gas",
            "ensemble_scope": "conformer_ensemble",
            "method": "GFN2-xTB",
        },
    }
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-gate",
        "profile_id": PROFILE,
        "assets": [asset],
    }
    with pytest.raises(contracts.ContractError, match="energy.kind"):
        contracts.validate_qc_asset(payload)
