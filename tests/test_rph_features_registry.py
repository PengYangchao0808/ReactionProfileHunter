"""Declarative feature registry (design section 8.1) and round-3 row traceability.

Covers recon F-1 (registry + compat shim), F-2 (reason vocabulary + unit
contract), F-3 (FEATURE_VERSION bump) and F-4 (``execution_mode`` /
``derivation`` on every feature value/row).
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from rph_core.v5 import contracts
from rph_features import registry, schema, specs
from rph_features.extract import extract_features
from rph_features.io import read_feature_bundle, write_feature_bundle

PROFILE = "v5_L2_r2scan3c_irc_v1"
METHOD = "r2SCAN-3c"


# ---------------------------------------------------------------------------
# Minimal real workspace
# ---------------------------------------------------------------------------


def _write_xyz(path: Path, atoms=8) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [str(atoms), "synthetic geometry"]
    for index in range(atoms):
        lines.append(f"C {index * 1.2:.6f} 0.000000 0.000000")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _graph() -> dict:
    species = [
        {
            "species_id": "sp_a",
            "role": "dipole",
            "smiles": "C=O",
            "formula": "CH2O",
            "charge": 0,
            "multiplicity": 1,
            "provenance": {"reaction_center_atoms": [0, 1]},
        },
        {
            "species_id": "sp_b",
            "role": "dipole",
            "smiles": "C=N",
            "formula": "CH3N",
            "charge": 0,
            "multiplicity": 1,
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
    step = {
        "step_id": "st_1",
        "pathway_id": "pw_1",
        "reactants": ["sp_a", "sp_b"],
        "products": ["sp_p"],
        "bond_edits": [{"op": "form", "a": 0, "b": 1, "order": 1.0}],
        "stoichiometry": [
            {"species_id": "sp_a", "nu": 1},
            {"species_id": "sp_b", "nu": 1},
            {"species_id": "sp_p", "nu": 1},
        ],
        "standard_state": {"state": "solution", "concentration_molar": 0.1},
    }
    pathway = {
        "pathway_id": "pw_1",
        "kind": "main",
        "product_species_id": "sp_p",
        "step_ids": ["st_1"],
        "review_status": "approved",
    }
    graph = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_registry_test",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": species,
        "steps": [step],
        "pathways": [pathway],
        "derivation": {"research_mode": "predict", "input_digest": "sha256:" + "a" * 64},
    }
    return graph


def _asset(asset_id: str, *, species_id: str, hartree: float, run: Path, **overrides) -> dict:
    xyz = _write_xyz(run / "assets" / f"{asset_id}.xyz")
    asset = {
        "asset_id": asset_id,
        "species_id": species_id,
        "step_id": None,
        "profile_id": PROFILE,
        "level": "L2",
        "job_type": "single_point",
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
                "path": str((run / "assets" / f"{asset_id}.xyz").relative_to(run)).replace("\\", "/"),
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
        "evidence": {"multiplicity": 1, "homo_hartree": -0.41, "lumo_hartree": 0.09},
        "derivation": {"research_mode": "predict"},
    }
    asset.update(overrides)
    return asset


def _workspace(tmp_path: Path) -> dict:
    run = tmp_path / "run"
    assets = [
        _asset("qc_a", species_id="sp_a", hartree=-100.0, run=run),
        _asset("qc_b", species_id="sp_b", hartree=-101.0, run=run, job_type="single_point"),
        _asset("qc_p", species_id="sp_p", hartree=-202.0, run=run, role="product"),
    ]
    payload = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-registry",
        "profile_id": PROFILE,
        "graph_id": "rg_registry_test",
        "assets": assets,
    }
    return {"graph": _graph(), "path": tmp_path / "run", "assets": payload}


# ---------------------------------------------------------------------------
# Registry invariants (F-1/F-2)
# ---------------------------------------------------------------------------


def test_default_registry_matches_the_frozen_catalogue() -> None:
    default = registry.default_registry()
    assert [d.feature_id for d in default.defs("species")] == [
        item["feature_id"] for item in specs.SPECIES_FEATURE_DEFS
    ]
    for table in ("species", "path", "pair"):
        assert default.rows_for(table) == specs.feature_defs(table)
    ids = [definition.feature_id for definition in default.definitions]
    assert len(ids) == len(set(ids)) == 26
    for definition in default.definitions:
        assert definition.unit in set(contracts.UNITS.values())
        assert definition.family in contracts.FEATURE_FAMILIES


def test_registry_rejects_duplicate_feature_id() -> None:
    catalogue = registry.default_registry()
    duplicate = registry.FeatureDef(
        table="species",
        family="F1",
        feature_id="F1.homo_hartree",
        unit=contracts.UNITS["energy_hartree"],
        description="duplicate",
    )
    with pytest.raises(contracts.ContractError, match="duplicate feature_id"):
        catalogue.register(duplicate)


def test_registry_rejects_unknown_unit_and_family() -> None:
    with pytest.raises(contracts.ContractError, match="unknown unit"):
        registry.FeatureDef(
            table="species", family="F1", feature_id="F1.x", unit="eV", description="x"
        ).validate()
    with pytest.raises(contracts.ContractError, match="unknown family"):
        registry.FeatureDef(
            table="species",
            family="F9",
            feature_id="F9.x",
            unit=contracts.UNITS["energy_hartree"],
            description="x",
        ).validate()


def test_row_validation_requires_source_assets_for_ok_asset_rows() -> None:
    default = registry.default_registry()
    with pytest.raises(contracts.ContractError, match="source_asset_ids"):
        default.validate_row(
            "species",
            "F1.homo_hartree",
            unit=contracts.UNITS["energy_hartree"],
            status="ok",
            reason=None,
            source_asset_ids=(),
        )
    with pytest.raises(contracts.ContractError, match="reason"):
        default.validate_row(
            "path",
            "F3.delta_e_barrier_kcal",
            unit=contracts.UNITS["barrier_kcal"],
            status="missing",
            reason=None,
            source_asset_ids=(),
        )
    with pytest.raises(contracts.ContractError, match="belongs to table"):
        default.validate_row(
            "species",
            "F3.delta_e_barrier_kcal",
            unit=contracts.UNITS["barrier_kcal"],
            status="missing",
            reason="not_computed",
            source_asset_ids=(),
        )
    # The graph-derived step index is allowed to cite no asset.
    default.validate_row(
        "path",
        "F3.pathway_step_index",
        unit=contracts.UNITS["ratio_dimensionless"],
        status="ok",
        reason=None,
        source_asset_ids=(),
    )


def test_feature_specs_are_versioned_and_detached() -> None:
    first = specs.default_feature_specs()
    second = specs.default_feature_specs()
    assert first == second
    assert first["feature_version"] == "f1.3.0"
    assert first["spec_version"] == "specs.f1.3.0"
    assert first["schema_version"] == contracts.SCHEMA_FEATURES_INDEX
    first["F2"]["geometry_rule"]["forming_distance_max_angstrom"] = 99.0
    assert specs.default_feature_specs()["F2"]["geometry_rule"]["forming_distance_max_angstrom"] == 3.2


def test_missing_reason_vocabulary_carries_round3_codes() -> None:
    for reason in (
        "not_converged",
        "execution_mode_not_real",
        "integrity_failed",
        "legacy_unverified",
        "standard_state_undeclared",
        "energy_kind_mismatch",
        "stoichiometry_undeclared",
        "derivation_forbidden",
        "ensemble_scope_mismatch",
    ):
        assert reason in specs.MISSING_REASONS


def test_feature_value_carries_mode_and_derivation() -> None:
    value = specs.FeatureValue.ok(
        1.0,
        source_asset_ids=("qc_a",),
        execution_mode="real",
        derivation="predict",
    )
    assert (value.execution_mode, value.derivation) == ("real", "predict")
    missing = specs.FeatureValue.missing(
        "no_asset", execution_mode="dry_run", derivation=None
    )
    assert (missing.execution_mode, missing.derivation) == ("dry_run", None)
    specs.validate_feature(value, contracts.UNITS["ratio_dimensionless"])
    specs.validate_feature(missing, contracts.UNITS["ratio_dimensionless"])
    with pytest.raises(contracts.ContractError):
        specs.validate_feature(
            specs.FeatureValue(
                value=1.0,
                execution_mode="real",
                derivation="sideways",  # type: ignore[arg-type]
            ),
            contracts.UNITS["ratio_dimensionless"],
        )


# ---------------------------------------------------------------------------
# Round-3 long-table contract on a real workspace (F-4)
# ---------------------------------------------------------------------------


def test_extracted_rows_have_v2_columns_and_provenance(tmp_path: Path) -> None:
    workspace = _workspace(tmp_path)
    bundle = extract_features(
        workspace["graph"], workspace["assets"], work_dir=workspace["path"]
    )
    assert bundle["feature_version"] == "f1.3.0"
    assert bundle["execution_modes"]["overall"] == "real"
    assert bundle["features_execution_mode"] == "real"
    total_ok = 0
    for table, frame in bundle["tables"].items():
        assert list(frame.columns) == list(schema.feature_columns(table))
        ok_rows = frame[frame["status"] == "ok"]
        total_ok += len(ok_rows)
        assert set(ok_rows["execution_mode"]) <= {"real"}
        assert set(ok_rows["derivation"]) <= {"predict"}
        # Only the graph-derived step index may omit source assets.
        for _, row in ok_rows.iterrows():
            if row["feature_id"] == "F3.pathway_step_index":
                continue
            assert list(row["source_asset_ids"])
    assert total_ok > 0

    out_dir = tmp_path / "bundle"
    index = write_feature_bundle(bundle, out_dir)
    assert index["provenance_file"] == schema.FILE_FEATURE_PROVENANCE
    provenance = json.loads(
        (out_dir / schema.FILE_FEATURE_PROVENANCE).read_text(encoding="utf-8")
    )
    assert provenance["schema_version"] == schema.SCHEMA_FEATURE_PROVENANCE
    assert sum(len(frame) for frame in bundle["tables"].values()) == len(provenance["rows"])
    assert provenance["execution_modes"]["overall"] == "real"
    assert provenance["source_assets"]["qc_a"]["energy_kind"] == "electronic_energy"
    assert provenance["source_assets"]["qc_a"]["observed_engine_version"] == "6.1.0"
    assert provenance["source_assets"]["qc_a"]["integrity_ok"] is True

    reread = read_feature_bundle(out_dir)
    assert reread["feature_provenance"]["schema_version"] == schema.SCHEMA_FEATURE_PROVENANCE
    for table in ("species", "path", "pair"):
        assert list(reread["tables"][table].columns) == list(schema.feature_columns(table))


def test_legacy_bundle_tables_are_adapted_on_read(tmp_path: Path) -> None:
    out_dir = tmp_path / "legacy_bundle"
    out_dir.mkdir(parents=True)
    legacy_columns = {
        "species": ["entity_id", "feature_version", "profile_id", "level", "feature_family",
                    "feature_id", "value", "unit", "status", "source_asset_ids", "reason"],
        "path": ["entity_id", "pathway_id", "step_id", "feature_version", "profile_id", "level",
                 "feature_family", "feature_id", "value", "unit", "status", "source_asset_ids", "reason"],
        "pair": ["entity_id", "pathway_a", "pathway_b", "feature_version", "profile_id", "level",
                 "feature_family", "feature_id", "value", "unit", "status", "source_asset_ids", "reason"],
    }
    for table, filename in (
        ("species", "species_features.parquet"),
        ("path", "path_features.parquet"),
        ("pair", "pair_features.parquet"),
    ):
        record = {
            "entity_id": "sp_a",
            "pathway_id": "pw_1",
            "step_id": "st_1",
            "pathway_a": "pw_1",
            "pathway_b": "pw_2",
            "feature_version": "f1.2.0",
            "profile_id": "legacy_profile",
            "level": "L2",
            "feature_family": "F1",
            "feature_id": "F1.homo_hartree",
            "value": -5.0,
            "unit": "hartree",
            "status": "ok",
            "source_asset_ids": ["qc_a"],
            "reason": None,
        }
        frame = pd.DataFrame([{column: record[column] for column in legacy_columns[table]}])
        frame.to_parquet(out_dir / filename, index=False)
    (out_dir / "features.v1.json").write_text(
        json.dumps(
            {
                "schema_version": "features.v1",
                "feature_version": "f1.2.0",
                "profile_id": "legacy",
                "tables": {
                    "species": "species_features.parquet",
                    "path": "path_features.parquet",
                    "pair": "pair_features.parquet",
                },
                "missing_summary": {},
            }
        ),
        encoding="utf-8",
    )
    bundle = read_feature_bundle(out_dir)
    for frame in bundle["tables"].values():
        assert "execution_mode" in frame.columns
        assert set(frame["execution_mode"]) == {"unknown"}
        assert "derivation" in frame.columns
