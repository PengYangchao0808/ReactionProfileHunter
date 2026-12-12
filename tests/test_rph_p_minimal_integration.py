"""Cross-workstream integration acceptance for RPH-P Minimal V1.0.

These tests are the integration lead's Wave 1-3 gate: they exercise the *real*
merge of the reaction-centre, recovery, dissipation/compile and audit
workstreams against the frozen Wave-0 fixtures.  They complement the
per-workstream unit tests (which use synthetic rules/mocks).

Wave mapping (see docs/RPH_P_Minimal_V1_Parallel_Development_and_Acceptance.md):
* Wave 1 — direct nitrone [3+2]: predict/explain parity, two independent TS
  work orders, negative classes blocked.
* Wave 2 — inspection/recovery: in-situ condensation record reaches a verified
  core mapping.
* Wave 3 — dissipation + completed graph + three specs, deterministic and
  mutation-safe.
* Wave 4/5 — batch ``run`` pipeline writes the frozen artifact set.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_core.v5.mechanism import cli
from rph_core.v5.mechanism.minimal import api, compat, models, molecule
from rph_core.v5.planning import api as planning

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def direct_predict() -> dict:
    return load("record_direct_predict.json")


@pytest.fixture(scope="module")
def direct_explain() -> dict:
    return load("record_direct_explain.json")


@pytest.fixture(scope="module")
def condensation_explain() -> dict:
    return load("record_condensation_explain.json")


@pytest.fixture(scope="module")
def predict_candidates(direct_predict: dict) -> dict:
    inspection = api.inspect_reaction(direct_predict, mode="predict")
    return api.transform_species(direct_predict, inspection, mode="predict")


# ---------------------------------------------------------------------------
# Wave 1 — direct nitrone shortest loop
# ---------------------------------------------------------------------------


def test_wave1_inspect_direct_record_is_ready(direct_predict: dict) -> None:
    inspection = api.inspect_reaction(direct_predict, mode="predict")
    models.validate_inspection(inspection)
    assert inspection["status"] == "READY"
    assert inspection["record_id"] == direct_predict["record_id"]


def test_wave1_explain_parity_same_core_enumeration(
    direct_predict: dict, direct_explain: dict, predict_candidates: dict
) -> None:
    explain_candidates = api.transform_species(
        direct_explain,
        api.inspect_reaction(direct_explain, mode="explain"),
        mode="explain",
    )
    predict_core = api.identify_center(predict_candidates, mode="predict")
    explain_core = api.identify_center(explain_candidates, mode="explain")
    models.validate_core_graph(predict_core)
    models.validate_core_graph(explain_core)
    assert predict_core["status"] == "READY"
    assert explain_core["status"] == "READY"
    # mode/provenance never enter the core hash
    assert predict_core["core_graph_hash"] == explain_core["core_graph_hash"]
    assert {path["path_id"] for path in predict_core["pathways"]} == {
        path["path_id"] for path in explain_core["pathways"]
    }
    # EXPLAIN marks which enumerated paths reproduce the observed product.
    matches = {
        (path.get("evidence") or {}).get("match") for path in explain_core["pathways"]
    }
    assert matches & {"exact", "connectivity"}


def test_wave1_core_graph_matches_frozen_fixture_chemistry(predict_candidates: dict) -> None:
    graph = api.identify_center(predict_candidates, mode="predict")
    fixture = load("core_graph_direct_nitrone.json")
    fixture_product = next(
        item["species_id"] for item in fixture["species"] if item["role"] == "product"
    )
    products = {path["product_species_id"] for path in graph["pathways"]}
    assert products == {fixture_product}
    # two chemically distinct attack paths to the same product
    assert len(graph["pathways"]) == 2
    assert len({path["stereo_id"] for path in graph["pathways"]}) == 2
    for step in graph["steps"]:
        forming = [change for change in step["bond_changes"] if change["op"] == "form"]
        assert len(forming) == 2
    # bond edits (including charge changes) must replay independently
    species_by_id = {item["species_id"]: item for item in graph["species"]}
    for step in graph["steps"]:
        replay = molecule.replay_step(species_by_id, step)
        assert replay["status"] == "pass", replay
        assert replay["element_conservation"] is True, replay
        assert replay["charge_conservation"] is True, replay


def test_wave1_two_paths_project_to_two_ts_jobs(predict_candidates: dict) -> None:
    graph = api.identify_center(predict_candidates, mode="predict")
    legacy = compat.project_reaction_graph(graph)
    contracts.validate_reaction_graph(legacy)
    obligations = planning.plan_jobs(legacy, planning.load_profile("L3"))
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2
    assert len({item["pathway_id"] for item in ts_jobs}) == 2


def test_wave1_negative_classes_are_blocked(predict_candidates: dict) -> None:
    graph = api.identify_center(predict_candidates, mode="predict")
    assert api.validate_reaction(graph)["valid"] is True

    chemistry_mutations = [_mutate_bond_edit, _mutate_step_product, _mutate_spectator_bond]
    for mutation in chemistry_mutations:
        mutated = mutation(copy.deepcopy(graph))
        report = api.validate_reaction(mutated)
        assert report["valid"] is False, mutation.__name__
        assert any(check["status"] == "fail" for check in report["checks"]), mutation.__name__
    # contract-level corruption may be rejected outright instead of reported
    for mutation in (_mutate_atom_maps,):
        mutated = mutation(copy.deepcopy(graph))
        _assert_blocked(mutated)


def _assert_blocked(graph: dict) -> None:
    try:
        report = api.validate_reaction(graph)
    except contracts.ContractError:
        return
    assert report["valid"] is False


def _refresh_hash(graph: dict) -> dict:
    graph["core_graph_hash"] = models.core_graph_hash(graph)
    graph["graph_id"] = models.make_id("cg", {"core_graph_hash": graph["core_graph_hash"]})
    return graph


def _mutate_element(graph: dict) -> dict:
    product = next(item for item in graph["species"] if item["role"] == "product")
    product["smiles"] = product["smiles"].replace("N", "P", 1)
    product["species_id"] = models.species_id_for(
        product["smiles"], product["charge"], product["multiplicity"]
    )
    for step in graph["steps"]:
        step["products"] = [
            product["species_id"] if item == product["species_id"] else item
            for item in step["products"]
        ]
    for path in graph["pathways"]:
        path["product_species_id"] = product["species_id"]
    return _refresh_hash(graph)


def _mutate_charge(graph: dict) -> dict:
    product = next(item for item in graph["species"] if item["role"] == "product")
    product["charge"] = 1
    product["species_id"] = models.species_id_for(
        product["smiles"], product["charge"], product["multiplicity"]
    )
    return _refresh_hash(graph)


def _mutate_bond_edit(graph: dict) -> dict:
    changes = graph["steps"][0]["bond_changes"]
    change = next(item for item in changes if item["op"] == "change_order")
    change["order"] = 2.0 if float(change["order"]) < 1.5 else 1.0
    return _refresh_hash(graph)


def _mutate_step_product(graph: dict) -> dict:
    graph["steps"][0]["products"] = [graph["steps"][0]["reactants"][0]]
    return _refresh_hash(graph)


def _mutate_atom_maps(graph: dict) -> dict:
    """Non-bijective external atom mapping (contract-level corruption)."""
    active = next(item for item in graph["species"] if item["role"] == "active_species")
    active["atom_maps"][1] = active["atom_maps"][0]
    return _refresh_hash(graph)


def _mutate_spectator_bond(graph: dict) -> dict:
    """Undeclared change on a spectator (phenyl) bond inside the product."""
    product = next(item for item in graph["species"] if item["role"] == "product")
    species_id = product["species_id"]
    graph["steps"][0]["bond_changes"].append(
        {
            "op": "change_order",
            "a": f"{species_id}:6",
            "b": f"{species_id}:7",
            "order": 2.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        }
    )
    return _refresh_hash(graph)


# ---------------------------------------------------------------------------
# Wave 2 — diagnosis and recovery
# ---------------------------------------------------------------------------


def test_wave2_condensation_record_diagnoses_missing_active_species(
    condensation_explain: dict,
) -> None:
    inspection = api.inspect_reaction(condensation_explain, mode="explain")
    models.validate_inspection(inspection)
    assert inspection["status"] == "NEEDS_COMPLETION"
    codes = {item["code"] for item in inspection["diagnostics"]}
    assert models.DIAG_MISSING_ACTIVE_SPECIES in codes


def test_wave2_condensation_recovery_reaches_verified_core(
    condensation_explain: dict,
) -> None:
    inspection = api.inspect_reaction(condensation_explain, mode="explain")
    candidates = api.transform_species(
        condensation_explain, inspection, mode="explain"
    )
    models.validate_species_candidates(candidates)
    assert candidates["status"] in ("READY", "NEEDS_COMPLETION")

    fixture = load("core_graph_direct_nitrone.json")
    fixture_active = next(
        item["species_id"] for item in fixture["species"] if item["role"] == "active_species"
    )
    active_ids = (candidates.get("role_assignments") or {}).get("active_species") or [
        item["species_id"] for item in candidates["candidates"] if item["role"] == "active_species"
    ]
    assert fixture_active in active_ids, (
        "recovered active species must be content-identical to the verified nitrone; "
        f"got {active_ids}"
    )
    assert candidates.get("recovery", {}).get("rule_id")

    core = api.identify_center(candidates, mode="explain")
    models.validate_core_graph(core)
    assert core["status"] == "READY"
    assert len(core["pathways"]) >= 1
    report = api.validate_reaction(core)
    assert report["valid"] is True


# ---------------------------------------------------------------------------
# Wave 3 — dissipation, completed graph, three specs
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def completed_graph(predict_candidates: dict) -> dict:
    core = api.identify_center(predict_candidates, mode="predict")
    inspection = api.inspect_reaction(load("record_direct_predict.json"), mode="predict")
    dissipation = api.enumerate_dissipation(core, inspection, predict_candidates)
    completed = api.compile_graph(core, dissipation, predict_candidates)
    return completed


def test_wave3_completed_graph_validates(completed_graph: dict) -> None:
    models.validate_completed_graph(completed_graph)
    assert completed_graph["status"] == "READY"
    assert completed_graph["core_graph_hash"] == completed_graph["core_graph"]["core_graph_hash"]
    report = api.validate_reaction(completed_graph)
    assert report["valid"] is True


def test_wave3_specs_cover_every_core_path(completed_graph: dict) -> None:
    core_paths = {path["path_id"] for path in completed_graph["core_graph"]["pathways"]}
    compute = {
        item["path_id"]
        for item in completed_graph["compute_spec"]["pathways"]
        if item["job_class"] == "FULL_CORE_PES"
    }
    assert compute == core_paths
    model = completed_graph["model_spec"]
    assert model["equation"] == models.MODEL_EQUATION
    assert [stage["stage"] for stage in model["stages"]] == [1, 2, 3]
    for set_item in model["denominator_sets"]:
        assert set(set_item["path_ids"]) <= core_paths
    species_ids = {item["species_id"] for item in completed_graph["species"]}
    for reaction in completed_graph["reactions"]:
        for side in ("reactants", "products"):
            for ref in reaction.get(side) or []:
                assert ref["species_id"] in species_ids


def test_wave3_projection_still_keeps_paths_independent(completed_graph: dict) -> None:
    legacy = compat.project_reaction_graph(completed_graph)
    obligations = planning.plan_jobs(legacy, planning.load_profile("L3"))
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == len(completed_graph["core_graph"]["pathways"])
    assert len({item["job_key"] for item in ts_jobs}) == len(ts_jobs)


def test_wave3_compile_is_deterministic(
    completed_graph: dict, predict_candidates: dict
) -> None:
    core = completed_graph["core_graph"]
    inspection = api.inspect_reaction(load("record_direct_predict.json"), mode="predict")
    dissipation = api.enumerate_dissipation(core, inspection, predict_candidates)
    first = api.compile_graph(core, dissipation, predict_candidates)
    second = api.compile_graph(core, dissipation, predict_candidates)
    assert first == second


def test_wave3_condition_changes_do_not_change_core_identity(predict_candidates: dict) -> None:
    core = api.identify_center(predict_candidates, mode="predict")
    changed = copy.deepcopy(predict_candidates)
    changed["observed"] = {
        "product_smiles": "CN1OCCC1c1ccccc1",
        "yield": 0.42,
        "temperature_c": 80.0,
        "solvent": "toluene",
    }
    changed_core = api.identify_center(changed, mode="explain")
    assert changed_core["core_graph_hash"] == core["core_graph_hash"]
    assert {path["path_id"] for path in changed_core["pathways"]} == {
        path["path_id"] for path in core["pathways"]
    }


# ---------------------------------------------------------------------------
# Wave 4/5 — batch pipeline
# ---------------------------------------------------------------------------


def test_wave45_batch_run_writes_frozen_artifacts(tmp_path: Path) -> None:
    dataset = {
        "records": [
            load("record_direct_explain.json"),
            load("record_condensation_explain.json"),
        ]
    }
    out = tmp_path / "batch"
    results = []
    for record in dataset["records"]:
        results.append(api.run_record(record, mode=record.get("mode", "explain"), out_dir=out / record["record_id"]))
    assert len(results) == 2
    for result in results:
        record_dir = out / result["record_id"]
        for name in (
            models.FILE_INSPECTION,
            models.FILE_SPECIES_CANDIDATES,
            models.FILE_CORE_GRAPH,
            models.FILE_DISSIPATION,
            models.FILE_COMPLETED_GRAPH,
            models.FILE_VALIDATION,
            models.FILE_UNRESOLVED,
        ):
            assert (record_dir / name).is_file(), (result["record_id"], name)
        assert result["status"] in ("READY", "NEEDS_COMPLETION", "REVIEW_REQUIRED", "UNSUPPORTED")
        # R3-2: a READY, audited run is automatically projected (section 6.6).
        assert result["projection"]["status"] == "projected"
        for name in (models.FILE_REACTION_GRAPH, models.FILE_PROJECTION_RECEIPT):
            assert (record_dir / name).is_file(), (result["record_id"], name)


def test_wave45_automatic_projection_is_deterministic(tmp_path: Path) -> None:
    record = load("record_direct_explain.json")
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first = api.run_record(record, mode="explain", out_dir=first_dir)
    second = api.run_record(load("record_direct_explain.json"), mode="explain", out_dir=second_dir)
    assert first["status"] == "READY"
    assert first["projection"]["status"] == "projected"
    for name in (models.FILE_REACTION_GRAPH, models.FILE_PROJECTION_RECEIPT):
        assert (first_dir / name).read_bytes() == (second_dir / name).read_bytes(), name

    graph = json.loads((first_dir / models.FILE_REACTION_GRAPH).read_text(encoding="utf-8"))
    contracts.validate_reaction_graph(graph)
    assert graph["mechanism_review_status"] == "machine_candidate"
    assert all(pathway["review_status"] == "approved" for pathway in graph["pathways"])

    receipt = json.loads(
        (first_dir / models.FILE_PROJECTION_RECEIPT).read_text(encoding="utf-8")
    )
    models.validate_projection_receipt(receipt)
    # The receipt records exactly the audit that gated the write (section 6.6).
    assert receipt["validation_graph_id"] == receipt["completed_graph_id"]
    assert receipt["validation_graph_hash"] == receipt["completed_graph_hash"]
    assert receipt["reaction_graph_id"] == graph["graph_id"]
    assert receipt["reaction_graph_content_hash"] == graph["content_hash"]
    # The projected graph still expands to the same independent TS work orders.
    obligations = planning.plan_jobs(graph, planning.load_profile("L3"))
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2


def test_wave45_not_ready_run_reports_projection_unresolved(tmp_path: Path) -> None:
    record = load("record_direct_predict.json")
    broken = copy.deepcopy(record)
    broken["compounds"][0]["smiles"] = "C[N+]([O-])=C1CC("
    broken["compounds"][0].pop("formula", None)
    out = tmp_path / "broken"
    result = api.run_record(broken, mode="predict", out_dir=out)
    assert result["status"] != "READY"
    assert result["projection"]["status"] == "unresolved"
    assert result["projection"]["reason"]
    projection_items = [
        item for item in result["unresolved"] if item.get("tool") == "projection"
    ]
    assert projection_items and projection_items[0]["reason"]
    assert not (out / models.FILE_REACTION_GRAPH).exists()
    assert not (out / models.FILE_PROJECTION_RECEIPT).exists()


def test_wave3_prediction_input_digest_uses_only_whitelisted_fields() -> None:
    # Negative case B-1 at the P boundary: provenance/conditions/notes never enter
    # the PREDICT input digest, so editing the answer cannot change it.
    record = load("record_direct_predict.json")
    digest = models.record_input_digest(record)
    edited = copy.deepcopy(record)
    edited["conditions"] = {"temperature_c": 80.0, "solvent": "toluene"}
    edited["notes"] = "edited provenance text"
    edited["source_rows"] = ["another-row"]
    assert models.record_input_digest(edited) == digest
    changed = copy.deepcopy(record)
    changed["compounds"][0]["smiles"] = "C[N+]([O-])=Cc1ccc(F)cc1"
    assert models.record_input_digest(changed) != digest
    # EXPLAIN hashes the full record (the observed answer is an input there).
    explain = load("record_direct_explain.json")
    explain_changed = copy.deepcopy(explain)
    explain_changed["observed"]["yield"] = {"raw": "5%", "value": 5, "unit": "%"}
    assert models.record_input_digest(explain_changed) != models.record_input_digest(explain)


def test_wave45_cli_run_summary_reports_projections(tmp_path: Path, capsys) -> None:
    dataset = {
        "records": [
            load("record_direct_explain.json"),
            load("record_condensation_explain.json"),
        ]
    }
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    output = tmp_path / "cli_out"
    exit_code = cli.main(
        ["run", str(dataset_path), "--mode", "explain", "--output", str(output), "--json"]
    )
    assert exit_code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["projections"] == 2
    summary = json.loads((output / "run_summary.json").read_text(encoding="utf-8"))
    assert summary["projections"] == 2
    assert summary["ready"] == 2
    assert {row["projection"] for row in summary["rows"]} == {"projected"}
    assert all(row["reaction_graph_id"] for row in summary["rows"])
