"""Synthetic tests for the F->T identity bridge and the tiny-n honesty path.

Everything here is synthetic (simple SMILES, a hand-built ``reaction_graph.v1``
payload and a hand-built observation ledger); no research workbook or local
``.v5_local`` artifact is read.  The point of the fixture is to prove the
mechanics:

* graph-native entity ids are bridged to the hash-based observation ids by
  recomputing the ledger's own ``stable_id`` identities;
* an ambiguous pathway is refused instead of guessed;
* aliases rewrite/duplicate long-table ``entity_id`` values without mutating
  the caller's tables;
* a below-minimum ledger yields an explicitly ``degenerate`` OOF artifact with
  ``NaN`` predictions, never an in-sample fit presented as out-of-fold.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
import pytest

from rph_core.v5.contracts import OBSERVATION_COLUMNS, ContractError, stable_id
from rph_ml.baselines import fit_core
from rph_ml.bridge import (
    SCHEMA_IDENTITY_BRIDGE,
    aliases_from_bridge,
    build_identity_bridge,
    load_identity_bridge,
    validate_identity_bridge,
    write_identity_bridge,
)
from rph_ml.cli import main as cli_main
from rph_ml.features import build_feature_matrices
from rph_ml.observations import canonicalize_smiles, substrate_identity

SUB = "CC=O"
PROD = "CCCO"
OTHER_SUB = "CCO"
OTHER_PROD = "CCCCO"
ORPHAN = "CC(=O)O"


# ---------------------------------------------------------------------------
# synthetic fixtures
# ---------------------------------------------------------------------------


def _observation(
    observation_id: str,
    *,
    substrate_smiles: str,
    product_smiles: str,
    value: float = 50.0,
    pathway_id: str | None = None,
) -> dict[str, Any]:
    substrate_key = substrate_identity(substrate_smiles)
    product_key = canonicalize_smiles(product_smiles)
    record: dict[str, Any] = {column: None for column in OBSERVATION_COLUMNS}
    record.update(
        {
            "observation_id": observation_id,
            "experiment_id": f"exp_{observation_id}",
            "source_row_id": f"row_{observation_id}",
            "product_id": stable_id("prod", product_key),
            "pool_id": None,
            "condition_id": f"cond_{observation_id}",
            "substrate_id": stable_id("sub", substrate_key),
            "group_id": f"grp_{observation_id}",
            "reaction_id": None,
            "pathway_id": pathway_id,
            "value_kind": "point",
            "value": float(value),
            "lower": None,
            "upper": None,
            "units": "percent",
            "yield_scope": "single_product",
            "dr_raw": None,
            "dr_value": None,
            "dr_kind": None,
            "temperature_c": 120.0,
            "solvent": "toluene",
            "concentration": None,
            "reagents": None,
            "reaction_time": "18 h",
            "doi": None,
            "source_sheet": "Sheet1",
            "source_cell": None,
            "raw_text": "0.5",
            "measurement_method": "text_percent",
            "mechanism_scope": "intrinsic_3_2_candidate",
            "assigned": True,
            "inclusion_reason": "primary_point_label",
        }
    )
    return record


def _frame(records: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    frame = pd.DataFrame.from_records(list(records))
    frame = frame.reindex(columns=list(OBSERVATION_COLUMNS))
    for column in ("value", "lower", "upper", "dr_value", "temperature_c"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
    frame["assigned"] = frame["assigned"].astype(bool)
    return frame


def _species(species_id: str, role: str, smiles: str) -> dict[str, Any]:
    return {
        "species_id": species_id,
        "role": role,
        "smiles": smiles,
        "canonical_smiles": canonicalize_smiles(smiles),
        "charge": 0,
        "multiplicity": 1,
    }


def _graph() -> dict[str, Any]:
    return {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_synthetic",
        "species": [
            _species("sp_sub", "active_species", SUB),
            _species("sp_prod", "product", PROD),
            _species("sp_orphan", "product", ORPHAN),
        ],
        "steps": [
            {
                "step_id": "st_1",
                "pathway_id": "pw_1",
                "reactants": ["sp_sub"],
                "products": ["sp_prod"],
            }
        ],
        "pathways": [
            {
                "pathway_id": "pw_1",
                "kind": "main",
                "product_species_id": "sp_prod",
                "step_ids": ["st_1"],
            }
        ],
        "content_hash": "sha256:test",
    }


def _two_row_ledger() -> pd.DataFrame:
    return _frame(
        [
            _observation("obs_a", substrate_smiles=SUB, product_smiles=PROD, value=70.0),
            _observation("obs_b", substrate_smiles=OTHER_SUB, product_smiles=OTHER_PROD, value=40.0),
        ]
    )


def _feature_tables() -> dict[str, pd.DataFrame]:
    return {
        "species": pd.DataFrame.from_records(
            [
                {
                    "entity_id": "sp_sub",
                    "feature_id": "F1.sub_homo",
                    "feature_family": "F1",
                    "value": 1.5,
                    "status": "ok",
                },
                {
                    "entity_id": "sp_prod",
                    "feature_id": "F1.prod_homo",
                    "feature_family": "F1",
                    "value": 2.5,
                    "status": "ok",
                },
            ]
        ),
        "path": pd.DataFrame.from_records(
            [
                {
                    "entity_id": "st_1",
                    "feature_id": "F3.barrier",
                    "feature_family": "F3",
                    "value": 18.0,
                    "status": "ok",
                }
            ]
        ),
        "pair": pd.DataFrame.from_records(
            [
                {
                    "entity_id": "pw_1",
                    "feature_id": "F4.delta_delta",
                    "feature_family": "F4",
                    "value": None,
                    "status": "missing",
                }
            ]
        ),
    }


# ---------------------------------------------------------------------------
# bridge resolution
# ---------------------------------------------------------------------------


def test_bridge_links_species_step_and_pathway_by_identity() -> None:
    ledger = _two_row_ledger()
    bridge = build_identity_bridge(_graph(), ledger)

    assert bridge["schema_version"] == SCHEMA_IDENTITY_BRIDGE
    assert bridge["graph_id"] == "rg_synthetic"
    assert bridge["observation_source"]["n_observations"] == 2
    links = {link["entity_id"]: link for link in bridge["links"]}

    substrate_id = stable_id("sub", substrate_identity(SUB))
    product_id = stable_id("prod", canonicalize_smiles(PROD))
    assert links["sp_sub"]["status"] == "linked"
    assert links["sp_sub"]["matched_sides"] == ["substrate"]
    assert links["sp_sub"]["identity"]["substrate_id"] == substrate_id
    assert links["sp_sub"]["aliases"] == [{"id_type": "substrate_id", "value": substrate_id}]
    assert links["sp_sub"]["observation_ids"] == ["obs_a"]

    assert links["sp_prod"]["status"] == "linked"
    assert links["sp_prod"]["matched_sides"] == ["product"]
    assert links["sp_prod"]["aliases"] == [{"id_type": "product_id", "value": product_id}]
    assert links["sp_prod"]["observation_ids"] == ["obs_a"]

    assert links["st_1"]["status"] == "linked"
    assert links["st_1"]["observation_ids"] == ["obs_a"]
    assert links["st_1"]["aliases"] == [{"id_type": "observation_id", "value": "obs_a"}]

    assert links["pw_1"]["status"] == "linked"
    assert links["pw_1"]["observation_ids"] == ["obs_a"]
    assert links["pw_1"]["via"] == "product_species+steps"

    assert links["sp_orphan"]["status"] == "unmatched"
    assert links["sp_orphan"]["reason"]

    summary = bridge["summary"]
    assert summary["entities"] == 5
    assert summary["linked"] == 4
    assert summary["ambiguous"] == 0
    assert summary["unmatched"] == 1
    assert summary["by_kind"]["species"] == {
        "entities": 3,
        "linked": 2,
        "ambiguous": 0,
        "unmatched": 1,
    }
    assert summary["observation_ids"] == ["obs_a"]


def test_bridge_is_deterministic_and_round_trips(tmp_path: Path) -> None:
    graph = _graph()
    ledger = _two_row_ledger()
    first = build_identity_bridge(graph, ledger)
    second = build_identity_bridge(graph, ledger)
    assert first == second

    path = write_identity_bridge(first, tmp_path / "bridge")
    assert path.name == "identity_bridge.v1.json"
    assert path.is_file()
    loaded = load_identity_bridge(path)
    assert loaded == first
    assert aliases_from_bridge(loaded) == {
        "sp_sub": [stable_id("sub", substrate_identity(SUB))],
        "sp_prod": [stable_id("prod", canonicalize_smiles(PROD))],
        "st_1": ["obs_a"],
        "pw_1": ["obs_a"],
    }


def test_bridge_refuses_ambiguous_pathway() -> None:
    graph = {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_ambiguous",
        "species": [
            _species("sp_s1", "active_species", SUB),
            _species("sp_p1", "product", PROD),
            _species("sp_s2", "active_species", OTHER_SUB),
            _species("sp_p2", "product", OTHER_PROD),
        ],
        "steps": [
            {"step_id": "st_a", "pathway_id": "pw_bad", "reactants": ["sp_s1"], "products": ["sp_p1"]},
            {"step_id": "st_b", "pathway_id": "pw_bad", "reactants": ["sp_s2"], "products": ["sp_p2"]},
        ],
        "pathways": [
            {
                "pathway_id": "pw_bad",
                "product_species_id": "sp_p1",
                "step_ids": ["st_b"],
            }
        ],
    }
    bridge = build_identity_bridge(graph, _two_row_ledger())
    links = {link["entity_id"]: link for link in bridge["links"]}
    assert links["pw_bad"]["status"] == "ambiguous"
    assert "pw_bad" not in aliases_from_bridge(bridge)
    assert links["pw_bad"]["evidence"] == {
        "product_species_observations": ["obs_a"],
        "step_observations": ["obs_b"],
    }
    assert links["pw_bad"]["reason"]
    assert bridge["summary"]["ambiguous"] == 1


def test_bridge_validation_rejects_wrong_schema(tmp_path: Path) -> None:
    bad = {"schema_version": "not-a-bridge", "graph_id": "x", "links": []}
    with pytest.raises(ContractError):
        validate_identity_bridge(bad)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ContractError):
        load_identity_bridge(path)
    with pytest.raises(ContractError):
        build_identity_bridge({"schema_version": "reaction_graph.v0", "graph_id": "x"}, _two_row_ledger())


# ---------------------------------------------------------------------------
# feature-table aliasing
# ---------------------------------------------------------------------------


def test_feature_aliases_enable_the_real_join_without_mutation() -> None:
    ledger = _two_row_ledger()
    one_row = ledger[ledger["observation_id"] == "obs_a"].reset_index(drop=True)
    bridge = build_identity_bridge(_graph(), ledger)
    aliases = aliases_from_bridge(bridge)
    tables = _feature_tables()
    original_entities = {kind: table["entity_id"].tolist() for kind, table in tables.items()}

    without = build_feature_matrices(one_row, tables)
    assert without.intrinsic.empty or len(without.intrinsic.columns) == 0
    assert without.missing_reasons["intrinsic_features"]["status"] == "missing"

    with_aliases = build_feature_matrices(one_row, tables, aliases=aliases)
    assert set(with_aliases.intrinsic.columns) == {"F1.sub_homo", "F1.prod_homo", "F3.barrier", "F4.delta_delta"}
    assert with_aliases.intrinsic.loc["obs_a", "F1.sub_homo"] == pytest.approx(1.5)
    assert with_aliases.intrinsic.loc["obs_a", "F1.prod_homo"] == pytest.approx(2.5)
    assert with_aliases.intrinsic.loc["obs_a", "F3.barrier"] == pytest.approx(18.0)
    assert np.isnan(with_aliases.intrinsic.loc["obs_a", "F4.delta_delta"])
    assert with_aliases.missing_reasons["pathway_join"]["status"] == "aliased"
    assert with_aliases.alias_report["species"]["entities_matched"] == 2
    assert with_aliases.alias_report["unused_entities"] == []

    # the caller's tables are not mutated
    for kind, table in tables.items():
        assert table["entity_id"].tolist() == original_entities[kind]


def test_alias_duplicates_a_row_for_every_target_id() -> None:
    ledger = _two_row_ledger()
    ledger.loc[ledger["observation_id"] == "obs_b", "substrate_id"] = "custom_alias"
    table = pd.DataFrame.from_records(
        [
            {
                "entity_id": "sp_sub",
                "feature_id": "F1.only",
                "feature_family": "F1",
                "value": 5.0,
                "status": "ok",
            }
        ]
    )
    aliases = {
        "sp_sub": [stable_id("sub", substrate_identity(SUB)), "custom_alias"],
        "unused_entity": ["whatever"],
    }
    matrices = build_feature_matrices(ledger, {"species": table}, aliases=aliases)
    assert matrices.intrinsic["F1.only"].tolist() == pytest.approx([5.0, 5.0])
    assert matrices.alias_report["species"]["duplicated_rows"] == 1
    assert matrices.alias_report["unused_entities"] == ["unused_entity"]
    assert table["entity_id"].tolist() == ["sp_sub"]

    without = build_feature_matrices(ledger, {"species": table})
    assert len(without.intrinsic.columns) == 0


# ---------------------------------------------------------------------------
# tiny-n honesty
# ---------------------------------------------------------------------------


def test_degenerate_fit_writes_nan_oof_instead_of_in_sample_metrics() -> None:
    ledger = _two_row_ledger()
    one_row = ledger[ledger["observation_id"] == "obs_a"].reset_index(drop=True)
    bridge = build_identity_bridge(_graph(), ledger)
    aliases = aliases_from_bridge(bridge)

    result = fit_core(one_row, _feature_tables(), aliases=aliases, min_trainable=1)
    assert result["status"] == "degenerate"
    assert result["degenerate_reason"]
    assert result["n_trainable"] == 1
    assert "not_estimable" not in result["degenerate_reason"]

    oof = result["oof"]
    assert list(oof["model_id"]) == ["B0", "B1", "B2", "B3"]
    assert set(oof["observation_id"]) == {"obs_a"}
    assert oof["y_pred"].isna().all()
    assert oof["residual"].isna().all()
    assert oof["y_true"].tolist() == pytest.approx([70.0] * 4)
    assert set(oof["fold_id"]) == {"outer_degenerate"}

    assert result["metrics"]["leakage_scope"] == "none"
    assert result["metrics"]["fold_training_rows"] == {"outer_degenerate": 0}
    assert result["metrics"]["folds_with_training_data"] == []
    assert result["metrics"]["n_fitted_rows"] == 0

    feature_report = result["feature_report"]
    assert feature_report["intrinsic_features_available"] is True
    assert len(feature_report["intrinsic_columns"]) == 4
    assert feature_report["n_intrinsic_columns_with_values"] == 3
    assert feature_report["identity_aliases"]["species"]["entities_matched"] == 2

    folds = result["folds"]
    assert folds["fold_id"].tolist() == ["outer_degenerate"]
    assert folds["split_role"].tolist() == ["outer"]

    with pytest.raises(ContractError):
        fit_core(one_row, _feature_tables(), aliases=aliases, min_trainable=0)

    not_estimable = fit_core(one_row, _feature_tables(), aliases=aliases)
    assert not_estimable["status"] == "not_estimable"
    assert "oof" not in not_estimable
    assert not_estimable["min_trainable"] == 3


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _write_bundle(tmp_path: Path) -> dict[str, Path]:
    graph_path = tmp_path / "graph" / "reaction_graph.v1.json"
    graph_path.parent.mkdir(parents=True)
    graph_path.write_text(json.dumps(_graph()), encoding="utf-8")
    ledger = _two_row_ledger()
    observations_path = tmp_path / "t" / "observations.parquet"
    observations_path.parent.mkdir(parents=True)
    ledger.to_parquet(observations_path, index=False)
    one_row_path = tmp_path / "t" / "obs_a.parquet"
    ledger[ledger["observation_id"] == "obs_a"].reset_index(drop=True).to_parquet(one_row_path, index=False)
    feature_dir = tmp_path / "features"
    feature_dir.mkdir()
    tables = _feature_tables()
    for kind, file_name in (
        ("species", "species_features.parquet"),
        ("path", "path_features.parquet"),
        ("pair", "pair_features.parquet"),
    ):
        tables[kind].to_parquet(feature_dir / file_name, index=False)
    return {
        "graph": graph_path,
        "observations": observations_path,
        "one_row": one_row_path,
        "features": feature_dir,
    }


def test_cli_link_and_degenerate_fit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bundle = _write_bundle(tmp_path)
    link_dir = tmp_path / "bridge"

    assert cli_main(
        [
            "link",
            "--graph",
            str(bundle["graph"]),
            "--observations",
            str(bundle["observations"]),
            "--out",
            str(link_dir),
            "--json",
        ]
    ) == 0
    link_payload = json.loads(capsys.readouterr().out)
    assert link_payload["summary"]["linked"] == 4
    bridge_path = link_dir / "identity_bridge.v1.json"
    assert bridge_path.is_file()

    fit_dir = tmp_path / "fit"
    assert cli_main(
        [
            "fit",
            "--observations",
            str(bundle["one_row"]),
            "--features",
            str(bundle["features"]),
            "--bridge",
            str(bridge_path),
            "--min-trainable",
            "1",
            "--out",
            str(fit_dir),
            "--json",
        ]
    ) == 3
    fit_payload = json.loads(capsys.readouterr().out)
    assert fit_payload["status"] == "degenerate"
    assert fit_payload["n_trainable"] == 1
    assert fit_payload["feature_join"]["n_intrinsic_columns"] == 4
    assert fit_payload["feature_join"]["n_intrinsic_columns_with_values"] == 3
    assert fit_payload["identity_bridge"]["linked"] == 4

    oof = pd.read_parquet(fit_dir / "oof_predictions.parquet")
    assert len(oof) == 4
    assert set(oof["observation_id"]) == {"obs_a"}
    assert oof["y_pred"].isna().all()

    bad_bridge = tmp_path / "bad_bridge.json"
    bad_bridge.write_text(json.dumps({"schema_version": "nope"}), encoding="utf-8")
    assert cli_main(
        [
            "fit",
            "--observations",
            str(bundle["one_row"]),
            "--features",
            str(bundle["features"]),
            "--bridge",
            str(bad_bridge),
            "--min-trainable",
            "1",
            "--out",
            str(tmp_path / "bad_fit"),
            "--json",
        ]
    ) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "contract_error"
