"""M0 integration test for the V5 stage-1 four-agent handoff.

Runs the integrated, QC-free pipeline on synthetic fixtures::

    workbook import (T) -> compile_graph (P) -> plan_jobs/run_pending --dry-run (C)
    -> extract_features (F) -> fit_models / coverage_report (T)

The assertions pin the cross-module contract: shared IDs, schema versions,
units, deterministic content hash, zero QC calls and fold/idempotency rules.
No research data is used; the workbook is generated on the fly with openpyxl.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest
from openpyxl import Workbook

from rph_core.v5 import contracts as c
from rph_core.v5.mechanism import api as papi
from rph_core.v5.planning import api as capi
from rph_features import api as fapi
from rph_ml.api import coverage_report, fit_models, import_workbook

FIXTURES = Path(__file__).parent / "v5_fixtures" / "m0"

WORKBOOK_HEADER = [
    "文献来源 (DOI，原始文献)",
    "反应编号",
    "底物结构SMILES",
    "产物SMILES",
    "温度（°C）",
    "溶剂",
    "浓度",
    "试剂/条件",
    "反应时间",
    "产率",
    "dr",
]

WORKBOOK_ROWS = [
    ["10.0000/v5.m0.001", 1, "C=[N+]([O-])C.C=C", "CN1OCCC1", 75, "toluene", "0.1M", "Et3N", "o.n.", "54%（2 steps）", None],
    ["10.0000/v5.m0.002", 2, "C=[N+]([O-])C.CC=C", "CN1CCC(C)O1", 80, "toluene", "0.01M", "DBU", "16.5 h", 0.41, "1:1"],
    [None, None, "C=[N+]([O-])C.CC=C", "CN1CC(C)CO1", None, None, None, None, None, 0.28, None],
    ["10.0000/v5.m0.003", 3, "C[CH]=[N+]([O-])CC[Si](C)(C)C", "CN1C(C)CCO1", 70, "THF", "0.025M", "PPTS", "12 h", 41, None],
    ["10.0000/v5.m0.004", 4, "CC(=O)CC", "CC1CC1O", 60, "DCM", "0.1M", None, "6 h", "n.r.", None],
]

# The importer names rows after their Excel row numbers (header on row 2, data
# starts on row 3), so map them onto the fixture row ids in fixture order.
IMPORT_ORDER = ["row_001", "row_002", "row_003", "row_004", "row_005"]

PATHWAY_BY_ROW = {
    "row_001": "pw_row_001_main",
    "row_002": "pw_row_002_main",
    "row_003": "pw_row_003_competitive_b",
    "row_004": "pw_row_004_main",
}


def _write_workbook(path: Path) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append([])  # row 1 is empty in the source workbook
    sheet.append(WORKBOOK_HEADER)
    for row in WORKBOOK_ROWS:
        sheet.append(row)
    # Declared merged region: rows 4-6 share the source of the two-product experiment.
    sheet.merge_cells("A3:A5")
    sheet["A3"] = "10.0000/v5.m0.002"
    book.save(path)
    return path


@pytest.fixture(scope="module")
def pipeline(tmp_path_factory) -> dict:
    """Run the full M0 chain once and return all intermediate artifacts."""

    root = tmp_path_factory.mktemp("m0")
    result: dict = {"root": root}

    # --- P: compile the reaction graph -----------------------------------
    candidates = papi.load_candidates(FIXTURES / "structure_candidates.v1.json")
    edits = papi.load_approved_edits(FIXTURES / "approved_edits.v1.json")
    graph = papi.compile_graph(candidates, edits)
    c.validate_reaction_graph(graph)
    graph_path = papi.write_graph(graph, root / "graph" / "reaction_graph.v1.json")
    result.update(graph=graph, graph_path=graph_path)

    # --- C: plan and dry-run the L2 obligations --------------------------
    profile = capi.load_profile("L2")
    obligations = capi.plan_jobs(graph, profile)
    (root / "plan").mkdir(parents=True, exist_ok=True)
    (root / "plan" / "obligations.json").write_text(
        json.dumps(obligations, ensure_ascii=False), encoding="utf-8"
    )
    run = capi.run_pending(
        obligations,
        {"max_cores": 8, "memory_gb": 16},
        out_dir=root / "run",
        graph=graph,
    )
    asset_file = capi.read_assets(root / "run" / c.FILE_QC_ASSET)
    c.validate_qc_asset(asset_file)
    result.update(profile=profile, obligations=obligations, run=run, assets=asset_file)

    # --- F: extract the intrinsic features ------------------------------
    bundle = fapi.extract_features(graph, asset_file)
    assert bundle["qc_calls"] == 0
    mounts = fapi.write_feature_bundle(bundle, root / "features")
    c.validate_features_index(mounts)
    result.update(bundle=bundle, feature_index=mounts)

    # --- T: import the workbook and fit the baselines -------------------
    workbook = _write_workbook(root / "synthetic_workbook.xlsx")
    imported = import_workbook(workbook, root / "import")
    observations = imported["observations"].sort_values("source_row_id").reset_index(drop=True)
    observations["source_row_id"] = IMPORT_ORDER[: len(observations)]
    observations["pathway_id"] = observations["source_row_id"].map(PATHWAY_BY_ROW)
    observations["product_id"] = None
    fit = fit_models(observations, bundle, root / "fit")
    coverage = coverage_report(observations, graph, root / "coverage")
    result.update(
        imported=imported,
        observations=observations,
        fit=fit,
        coverage=coverage,
    )
    return result


def test_p_graph_contract_and_review(pipeline) -> None:
    graph = pipeline["graph"]
    assert graph["schema_version"] == c.SCHEMA_REACTION_GRAPH
    assert graph["reaction_type"] == "[3+2]"
    assert len(graph["pathways"]) == 4
    assert {p["kind"] for p in graph["pathways"]} == {"main", "competitive"}
    assert "row_005" in {item["source_row_id"] for item in graph["review"]["unresolved"]}
    assert papi.graph_content_hash(graph).removeprefix("sha256:") == c.content_hash(graph)


def test_p_content_hash_ignores_labels_and_provenance(pipeline) -> None:
    graph = pipeline["graph"]
    baseline = papi.graph_content_hash(graph)
    mutated = json.loads(json.dumps(graph))
    mutated["created_utc"] = "2030-01-01T00:00:00Z"
    mutated["source"] = {"rows": ["row_999"], "label_note": "yield=41%"}
    mutated["provenance"] = {"different": True}
    mutated["review"] = {"unresolved": []}
    assert papi.graph_content_hash(mutated) == baseline


def test_c_obligations_cover_levels_and_ts_jobs(pipeline) -> None:
    obligations = pipeline["obligations"]
    by_type = {}
    for obligation in obligations:
        by_type.setdefault(obligation["job_type"], 0)
        by_type[obligation["job_type"]] += 1
        assert obligation["level"] == "L2"
        assert obligation["profile_id"] == pipeline["profile"]["profile_id"]
        assert obligation["job_key"]
    # L2 requires optimisations, TS jobs, frequencies, IRC and a bridge SP.
    for required in ("geometry_opt", "ts_opt", "frequency", "irc", "single_point"):
        assert by_type.get(required, 0) > 0, f"L2 planning is missing {required}"

    # Each elementary step must have a TS obligation, a TS frequency and IRC.
    steps = {step["step_id"]: step for step in pipeline["graph"]["steps"]}
    for step_id in steps:
        step_jobs = {
            o["job_type"]
            for o in obligations
            if o.get("step_id") == step_id and o.get("role") == "ts"
        }
        assert {"ts_opt", "frequency", "irc"} <= step_jobs, f"step {step_id} has no TS jobs"


def test_c_dry_run_assets_are_contract_valid_and_idempotent(pipeline) -> None:
    assets = pipeline["assets"]
    graph = pipeline["graph"]
    assert assets["profile_id"] == pipeline["profile"]["profile_id"]
    assert {a["status"] for a in assets["assets"]} == {"done"}

    species_ids = {species["species_id"] for species in graph["species"]}
    for asset in assets["assets"]:
        if asset.get("species_id"):
            assert asset["species_id"] in species_ids
        assert set(asset["units"]) >= {"energy", "distance"}
        for file_entry in asset["files"]:
            assert not Path(file_entry["path"]).is_absolute()
    ts_assets = [a for a in assets["assets"] if a.get("role") == "ts"]
    assert ts_assets, "dry-run produced no TS asset"
    ts_frequency_assets = [a for a in ts_assets if a["job_type"] == "frequency"]
    assert ts_frequency_assets, "dry-run produced no TS frequency asset"
    for asset in ts_frequency_assets:
        frequencies = asset["evidence"].get("frequencies_cm1") or []
        assert sum(1 for value in frequencies if value < 0) == 1
        assert asset["evidence"].get("ts_mode_valid") is True
    irc_assets = [a for a in assets["assets"] if a["job_type"] == "irc"]
    assert irc_assets, "dry-run produced no IRC asset"
    for asset in irc_assets:
        endpoints = asset["evidence"]["irc_endpoints"]
        assert endpoints.get("forward") and endpoints.get("reverse")
        assert asset["evidence"].get("endpoint_ok") is True

    # Re-running with resume must not duplicate or recompute completed jobs.
    before = {a["job_key"] for a in assets["assets"]}
    rerun = capi.run_pending(
        pipeline["obligations"],
        {"max_cores": 8, "memory_gb": 16},
        out_dir=pipeline["root"] / "run",
        graph=graph,
        resume=True,
    )
    after = {a["job_key"] for a in capi.read_assets(pipeline["root"] / "run" / c.FILE_QC_ASSET)["assets"]}
    assert before == after
    assert rerun["resume"] is True


def test_f_features_are_contract_valid_and_link_assets(pipeline) -> None:
    from rph_features import schema

    bundle = pipeline["bundle"]
    assets = pipeline["assets"]
    graph = pipeline["graph"]
    assert bundle["schema_version"] == c.SCHEMA_FEATURES_INDEX
    assert bundle["feature_version"] == "f1.3.0"
    assert bundle["qc_calls"] == 0
    tables = bundle["tables"]
    # Round 3 contract columns: the frozen columns plus the two traceability
    # columns (decision D-026).
    for table in ("species", "path", "pair"):
        assert list(tables[table].columns) == list(schema.feature_columns(table))

    # D-027 / rule A5: the M0 chain is a *dry-run*; its features must never be
    # presented as usable values.  Every data feature is missing with the
    # execution-mode gate reason, and the bundle records the dry-run provenance.
    assert bundle["execution_modes"]["dry_run"] > 0
    assert bundle["execution_modes"]["real"] == 0
    assert bundle["execution_modes"]["overall"] == "dry_run"
    assert bundle["features_execution_mode"] == "dry_run"
    assert bundle["synthetic_assets"] == bundle["execution_modes"]["dry_run"]
    for frame in tables.values():
        assert set(frame["execution_mode"]) <= {"dry_run", "unknown"}
        assert (frame["execution_mode"] == "dry_run").any()
        # The only allowed non-missing row is the pure graph index.
        ok_rows = frame[frame["status"] == "ok"]
        assert set(ok_rows["feature_id"]) <= {"F3.pathway_step_index"}
    assert set(tables["path"]["reason"].dropna()) <= {
        "execution_mode_not_real",
        "legacy_unverified",
        "asset_not_usable",
        "integrity_failed",
        "engine_reported_missing",
        "not_converged",
        "missing_ts_asset",
    }
    provenance = bundle["feature_provenance"]
    assert provenance["schema_version"] == "feature_provenance.v1"
    assert provenance["execution_modes"]["overall"] == "dry_run"

    asset_ids = {asset["asset_id"] for asset in assets["assets"]}
    species_ids = {species["species_id"] for species in graph["species"]}
    pathway_ids = {pathway["pathway_id"] for pathway in graph["pathways"]}
    step_ids = {step["step_id"] for step in graph["steps"]}

    assert set(tables["species"]["entity_id"]) <= species_ids
    assert set(tables["path"]["entity_id"]) <= step_ids
    assert set(tables["path"]["pathway_id"]) <= pathway_ids
    for frame in tables.values():
        for value in frame["source_asset_ids"]:
            if isinstance(value, str) and value.startswith("["):
                value = json.loads(value)
            for asset_id in value or []:
                assert asset_id in asset_ids

    # The dry-run TS frequency evidence carries exactly one imaginary mode, but
    # F must not turn it into a usable F3 feature.
    for feature_id in (
        "F3.delta_e_barrier_kcal",
        "F3.reaction_energy_kcal",
        "F3.ts_n_imaginary_frequencies",
        "F3.ts_mode_valid",
    ):
        rows = tables["path"].query("feature_id == @feature_id")
        assert not rows.empty
        assert (rows["status"] == "missing").all()

    pairs = tables["pair"].query("feature_id == 'F4.delta_delta_e_barrier_kcal'")
    assert not pairs.empty
    assert (pairs["status"] == "missing").all()


def test_t_observations_labels_and_folds(pipeline) -> None:
    observations = pipeline["observations"]
    imported = pipeline["imported"]
    assert len(observations) == 5
    c.validate_column_contract(list(observations.columns), c.OBSERVATION_COLUMNS, label="observations")

    kinds = observations.set_index("source_row_id")["value_kind"].to_dict()
    assert kinds["row_001"] == "two_step_total"
    assert kinds["row_002"] == "point"
    assert kinds["row_005"] == "non_reported"
    points = observations[observations["value_kind"] == "point"]
    assert points["value"].tolist() == pytest.approx([41.0, 28.0, 41.0])
    assert points["units"].eq("percent").all()

    fit = pipeline["fit"]
    folds = pd.DataFrame(fit["folds"])
    if folds.empty:
        folds = fit["folds"]
    assert fit["n_trainable"] == 3
    # D-027 / rule A5-A6: the dry-run feature bundle carries no real values, so
    # B2/B3 cannot be estimated; only the label/condition baselines produce OOF.
    assert set(fit["oof_rows_by_model"]) >= {"B0", "B1"}
    assert fit["oof_rows_by_model"]["B0"] == 3
    assert fit["oof_rows_by_model"]["B1"] == 3
    assert fit["oof_rows_by_model"].get("B2", 0) == 0
    assert fit["oof_rows_by_model"].get("B3", 0) == 0
    assert fit["training_mode"] == "exploratory"
    assert fit["admission"]["summary"]["n_admitted"] == 0
    assert "label_unreviewed" in fit["admission"]["summary"]["by_reason"]
    assert fit["admission"]["execution_modes"]["dry_run"] > 0

    # Grouped folds: an observation must not appear in more than one test fold.
    fold_frame = fit["folds"]
    if isinstance(fold_frame, pd.DataFrame):
        grouped = fold_frame.groupby("group_id")["fold_id"].nunique()
        assert (grouped == 1).all(), "a group leaked across outer folds"


def test_t_metrics_and_cross_module_ids(pipeline) -> None:
    fit = pipeline["fit"]
    metrics = fit["metrics"]["models"]
    # Only the label/condition baselines can be estimated from dry-run features.
    for model_id in ("B0", "B1"):
        assert model_id in metrics
        assert metrics[model_id]["n"] == fit["n_trainable"]
        assert metrics[model_id]["mae_pp"] >= 0.0
    assert "B2" not in metrics and "B3" not in metrics
    assert fit["feature_report"]["intrinsic_features_available"] is False
    assert (
        fit["feature_report"]["intrinsic_status"]["status"] == "unavailable"
    )
    assert pipeline["coverage"]["schema_version"] == c.SCHEMA_COVERAGE
    assert pipeline["coverage"]["source_coverage"]["total_source_rows"] == 5


def test_t_real_training_mode_refuses_dry_run_data(pipeline, tmp_path) -> None:
    """D-027 / rule A6: a real-mode fit must refuse the dry-run M0 chain."""

    fit = fit_models(
        pipeline["observations"],
        pipeline["bundle"],
        tmp_path / "real_fit",
        training_mode="real",
    )
    assert fit["status"] == "not_estimable"
    assert fit["training_mode"] == "real"
    assert fit["admission"]["summary"]["n_admitted"] == 0
    assert fit["admission"]["real_training_eligible"] is False
    assert "no trainable observation was admitted" in str(fit["reason"])
    admission_path = fit["artifacts"]["admission_report"]
    payload = json.loads(Path(admission_path).read_text(encoding="utf-8"))
    assert payload["schema_version"] == "admission_report.v1"
    assert payload["training_mode"] == "real"
    assert all(decision["decision"] == "rejected" for decision in payload["decisions"])


def test_m0_schema_versions_are_consistent(pipeline) -> None:
    assert pipeline["graph"]["schema_version"] == c.SCHEMA_REACTION_GRAPH
    assert pipeline["assets"]["schema_version"] == c.SCHEMA_QC_ASSET
    assert pipeline["bundle"]["schema_version"] == c.SCHEMA_FEATURES_INDEX
    assert pipeline["bundle"]["profile_id"] == pipeline["assets"]["profile_id"]
    assert pipeline["coverage"]["schema_version"] == c.SCHEMA_COVERAGE
