"""Contract tests for :mod:`rph_core.v5.contracts` (V5 stage 1).

These tests pin the shared exchange-format rules that Agents P/C/F/T build
against: canonical hashing, graph/asset/feature validation and path safety.
They use only synthetic payloads.
"""

from __future__ import annotations

import math

import pytest

from rph_core.v5 import contracts as c


def _graph_payload() -> dict:
    graph = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_test",
        "revision": 1,
        "created_utc": "2026-11-30T00:00:00Z",
        "reaction_type": "[3+2]",
        "template": {"name": "nitrone", "steps": 1},
        "source": {"rows": ["row_001"]},
        "species": [
            {
                "species_id": "sp_nitrone",
                "role": "active_species",
                "smiles": "C1=CC=CC=C1",
                "mapped_smiles": "[CH3:1]",
                "canonical_smiles": "C1=CC=CC=C1",
                "formula": "C6H6",
                "charge": 0,
                "multiplicity": 1,
                "provenance": {"source_rows": ["row_001"]},
            },
            {
                "species_id": "sp_alkene",
                "role": "dipolarophile",
                "smiles": "C=C",
                "mapped_smiles": "[CH2:2]=[CH2:3]",
                "canonical_smiles": "C=C",
                "formula": "C2H4",
                "charge": 0,
                "multiplicity": 1,
                "provenance": {"source_rows": ["row_001"]},
            },
            {
                "species_id": "sp_product",
                "role": "product",
                "smiles": "C1CC1",
                "mapped_smiles": "[CH2:1]1[CH2:2][CH2:3]1",
                "canonical_smiles": "C1CC1",
                "formula": "C3H6",
                "charge": 0,
                "multiplicity": 1,
                "provenance": {"source_rows": ["row_001"]},
            },
        ],
        "steps": [
            {
                "step_id": "st_001",
                "pathway_id": "pw_001",
                "reactants": ["sp_nitrone", "sp_alkene"],
                "products": ["sp_product"],
                "bond_edits": [
                    {"op": "form", "a": 0, "b": 1, "order": 1.0},
                    {"op": "form", "a": 2, "b": 3, "order": 1.0},
                ],
                "transition_state_id": None,
                "review_status": "approved",
            }
        ],
        "pathways": [
            {
                "pathway_id": "pw_001",
                "kind": "main",
                "product_species_id": "sp_product",
                "step_ids": ["st_001"],
                "review_status": "approved",
            }
        ],
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
    }
    graph["content_hash"] = c.content_hash(graph)
    return graph


def _asset_payload() -> dict:
    return {
        "schema_version": "qc_asset.v1",
        "run_id": "v5-test-run",
        "profile_id": "v5_L2_test",
        "graph_id": "rg_test",
        "assets": [
            {
                "asset_id": "qc_abc123",
                "species_id": "sp_product",
                "step_id": None,
                "level": "L2",
                "job_type": "geometry_opt",
                "role": "product",
                "status": "done",
                "geometry_sha256": "a" * 64,
                "engine": "orca",
                "engine_version": "6.1",
                "units": {"energy": "hartree", "distance": "angstrom"},
                "files": [{"kind": "opt_xyz", "path": "assets/qc_abc123/opt.xyz", "sha256": "b" * 64}],
                "energy": {"method": "r2SCAN-3c", "basis": None, "hartree": -100.0, "reference": "gas"},
                "evidence": {"frequencies_cm1": []},
            }
        ],
    }


def test_canonical_json_is_sorted_and_unicode_safe() -> None:
    payload = {"b": 1, "a": "硝酮", "nested": {"z": [1, 2, 3], "y": None}}
    text = c.canonical_json(payload)
    assert text.startswith('{"a":"硝酮","b":1,"nested":')
    assert '"y":null' in text


def test_canonical_json_handles_nested_and_set_values() -> None:
    payload = {"items": [1.000000001, {"k": (1, 2)}], "tags": {"b", "a"}}
    normalized = c.normalize_payload(payload)
    assert normalized["tags"] == ["a", "b"]
    assert normalized["items"][0] == 1.0
    assert normalized["items"][1]["k"] == [1, 2]


def test_hash_json_is_stable_across_float_noise_and_key_order() -> None:
    assert c.hash_json({"x": 1.0, "y": [2, 3]}) == c.hash_json({"y": [2, 3], "x": 1.0000000001})
    assert len(c.hash_json({"x": 1})) == 64
    assert len(c.hash_json({"x": 1}, length=12)) == 12


def test_content_hash_ignores_provenance_and_labels() -> None:
    graph = _graph_payload()
    baseline = c.content_hash(graph)
    mutated = _graph_payload()
    mutated["created_utc"] = "2030-01-01T00:00:00Z"
    mutated["provenance"] = {"pipeline": "different"}
    mutated["source"] = {"rows": ["row_999"], "yield": 0.41}
    mutated["review"] = {"unresolved": [{"source_row_id": "row_009"}]}
    mutated["content_hash"] = "sha256:" + baseline
    assert c.content_hash(mutated) == baseline


def test_content_hash_ignores_nested_review_status_and_notes() -> None:
    """Approving a pathway is review bookkeeping, not chemistry."""

    graph = _graph_payload()
    baseline = c.content_hash(graph)
    mutated = _graph_payload()
    for species in mutated["species"]:
        species["review_status"] = "approved"
        species["notes"] = "chemist reviewed"
    for step in mutated["steps"]:
        step["review_status"] = "approved"
    for pathway in mutated["pathways"]:
        pathway["review_status"] = "approved"
        pathway["source_rows"] = ["row_999"]
        pathway["notes"] = "approval note"
    assert c.content_hash(mutated) == baseline

    # Chemistry still moves the hash: the bond edit is content.
    chemistry = _graph_payload()
    chemistry["steps"][0]["bond_edits"][0]["order"] = 2.0
    assert c.content_hash(chemistry) != baseline


def test_graph_hash_changes_when_chemistry_changes() -> None:
    graph = _graph_payload()
    baseline = c.content_hash(graph)
    changed = _graph_payload()
    changed["species"][0]["smiles"] = "C1=CC=NC=C1"
    assert c.content_hash(changed) != baseline


def test_stable_id_deterministic_and_prefixed() -> None:
    first = c.stable_id("sp", {"smiles": "CCO", "charge": 0})
    second = c.stable_id("sp", {"charge": 0, "smiles": "CCO"})
    assert first == second
    assert first.startswith("sp_")
    assert first != c.stable_id("sp", {"smiles": "CCN", "charge": 0})


def test_sha256_file_matches_bytes(tmp_path) -> None:
    path = tmp_path / "payload.bin"
    path.write_bytes(b"rph-v5")
    assert c.sha256_file(path) == c.sha256_bytes(b"rph-v5")


def test_ensure_relative_path_accepts_nested_and_rejects_escapes() -> None:
    assert c.ensure_relative_path("assets/qc/opt.xyz", label="f") == "assets/qc/opt.xyz"
    with pytest.raises(c.ContractError):
        c.ensure_relative_path("../escape.xyz", label="f")
    with pytest.raises(c.ContractError):
        c.ensure_relative_path("C:/abs/path.xyz", label="f")
    with pytest.raises(c.ContractError):
        c.ensure_relative_path("", label="f")


def test_validate_graph_accepts_contract_payload() -> None:
    c.validate_reaction_graph(_graph_payload())


def test_validate_graph_rejects_unknown_role_and_tampered_hash() -> None:
    graph = _graph_payload()
    graph["species"][0]["role"] = "not_a_role"
    with pytest.raises(c.ContractError, match="unknown role"):
        c.validate_reaction_graph(graph)

    graph = _graph_payload()
    graph["species"][1]["smiles"] = "CC"
    with pytest.raises(c.ContractError, match="content_hash"):
        c.validate_reaction_graph(graph)


def test_validate_graph_rejects_dangling_step_references() -> None:
    graph = _graph_payload()
    graph["steps"][0]["reactants"] = ["sp_missing"]
    graph["content_hash"] = c.content_hash(graph)
    with pytest.raises(c.ContractError, match="unknown species"):
        c.validate_reaction_graph(graph)


def test_validate_qc_asset_contract() -> None:
    c.validate_qc_asset(_asset_payload())
    bad = _asset_payload()
    bad["assets"][0]["level"] = "L9"
    with pytest.raises(c.ContractError, match="unknown level"):
        c.validate_qc_asset(bad)

    bad = _asset_payload()
    bad["assets"][0]["files"][0]["path"] = "../outside.xyz"
    with pytest.raises(c.ContractError):
        c.validate_qc_asset(bad)


def test_validate_features_index_and_columns() -> None:
    index = {
        "schema_version": "features.v1",
        "feature_version": "f1.1.0",
        "profile_id": "v5_L2_test",
        "tables": {
            "species": {"path": "species_features.parquet", "rows": 1},
            "path": {"path": "path_features.parquet", "rows": 1},
            "pair": {"path": "pair_features.parquet", "rows": 1},
        },
        "missing_summary": {"F1": 0},
    }
    c.validate_features_index(index)
    c.validate_column_contract(list(c.SPECIES_FEATURE_COLUMNS), c.SPECIES_FEATURE_COLUMNS, label="species")
    with pytest.raises(c.ContractError, match="missing required columns"):
        c.validate_column_contract(["entity_id"], c.SPECIES_FEATURE_COLUMNS, label="species")

    broken = dict(index)
    broken["tables"] = {"species": {}}
    with pytest.raises(c.ContractError):
        c.validate_features_index(broken)


def test_normalize_payload_rejects_non_finite_floats() -> None:
    with pytest.raises(c.ContractError):
        c.normalize_payload({"x": math.inf})


def test_schema_constants_are_versioned() -> None:
    assert c.SCHEMA_REACTION_GRAPH == "reaction_graph.v1"
    assert c.SCHEMA_QC_ASSET == "qc_asset.v1"
    assert c.SCHEMA_FEATURES_INDEX == "features.v1"
    assert c.SCHEMA_OBSERVATIONS == "observations.v1"
    assert set(c.LEVELS) == {"L4", "L3", "L2", "L1"}
    assert "precursor" in c.SPECIES_ROLES and "ts" in c.SPECIES_ROLES
    assert "two_step_total" in c.VALUE_KINDS


def test_qc_asset_synthetic_marker_must_be_boolean() -> None:
    payload = _asset_payload()
    payload["assets"][0]["synthetic"] = True
    c.validate_qc_asset(payload)

    payload["assets"][0]["synthetic"] = "yes"
    with pytest.raises(c.ContractError):
        c.validate_qc_asset(payload)


def test_features_index_synthetic_count_must_be_non_negative_int() -> None:
    payload = {
        "schema_version": c.SCHEMA_FEATURES_INDEX,
        "feature_version": "fv_test",
        "profile_id": "profile_test",
        "tables": {"species": [], "path": [], "pair": []},
        "missing_summary": {},
        "synthetic_assets": 3,
    }
    c.validate_features_index(payload)

    for bad in (-1, True, "3"):
        broken = dict(payload)
        broken["synthetic_assets"] = bad
        with pytest.raises(c.ContractError):
            c.validate_features_index(broken)
