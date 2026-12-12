"""Acceptance tests for the RPH-P Minimal dissipation + compilation workstream.

Scope (Agent D, Wave 3):

* first-order peripheral dissipation enumeration over the frozen taxonomy,
* the full bipartite graph compiler and its three downstream specs,
* the legacy ``reaction_graph.v1`` / planning projection (independent TS jobs),
* negative and determinism guarantees (evidence promotion, path merging,
  reference-state separation, experiment-metadata invariance).

Frozen Wave-0 fixtures under ``tests/rph_p_fixtures`` are used unchanged; the
in-situ condensation route is synthesized locally from the same fixture core
graph so no real data enters the public repository.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import (
    api,
    compat,
    compile as compile_tool,
    dissipation as dissipation_tool,
    models,
    molecule,
)
from rph_core.v5.planning import api as planning

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"
CORE_GRAPH: dict = json.loads(
    (FIXTURES / "core_graph_direct_nitrone.json").read_text(encoding="utf-8")
)
SPECIES_CANDIDATES: dict = json.loads(
    (FIXTURES / "species_candidates_direct.json").read_text(encoding="utf-8")
)
DISSIPATION_DIRECT = api.enumerate_dissipation(CORE_GRAPH, None, SPECIES_CANDIDATES)
COMPLETED_DIRECT = api.compile_graph(CORE_GRAPH, DISSIPATION_DIRECT, SPECIES_CANDIDATES)


# ---------------------------------------------------------------------------
# Synthetic in-situ condensation route (same core chemistry, precursor variant)
# ---------------------------------------------------------------------------


def _species(smiles: str, role: str, *, activation_mode: str = "CONDENSATION") -> dict:
    return molecule.build_species(smiles, role, activation_mode=activation_mode)


def _condensation_core() -> dict:
    core = copy.deepcopy(CORE_GRAPH)
    core["activation_mode"] = "CONDENSATION"
    for species in core["species"]:
        species["activation_mode"] = "CONDENSATION"
    core["core_graph_hash"] = models.core_graph_hash(core)
    return core


def _condensation_candidates() -> dict:
    candidates = copy.deepcopy(SPECIES_CANDIDATES)
    nitrone = dict(candidates["candidates"][0])
    nitrone["activation_mode"] = "CONDENSATION"
    ethene = dict(candidates["candidates"][1])
    ethene["activation_mode"] = "CONDENSATION"
    hydroxylamine = _species("CNO", "precursor")
    aldehyde = _species("O=Cc1ccccc1", "precursor")
    water = _species("O", "byproduct")
    peroxide = _species("OO", "precursor")
    acid = _species("O=C(O)c1ccccc1", "byproduct")
    candidates["activation_mode"] = "CONDENSATION"
    candidates["candidates"] = [
        nitrone,
        ethene,
        hydroxylamine,
        aldehyde,
        water,
        peroxide,
        acid,
    ]
    candidates["recovery"] = {
        "rule_id": "nitrone_condensation",
        "rule_version": "1.0.0",
        # Conditions are experiment metadata: they must never enter a hash.
        "conditions": {"solvent": "ethanol", "temperature_C": 25.0},
        "steps": [
            {
                "step_id": "rc_condensation",
                "step_type": "activation",
                "rule_id": "nitrone_condensation",
                "version": "1.0.0",
                "reactants": [hydroxylamine["species_id"], aldehyde["species_id"]],
                "products": [nitrone["species_id"], water["species_id"]],
            },
            {
                "step_id": "rc_precursor_degradation",
                "step_type": "precursor_degradation",
                "rule_id": "aldehyde_oxidation",
                "version": "1.0.0",
                "reactants": [aldehyde["species_id"], peroxide["species_id"]],
                "products": [acid["species_id"], water["species_id"]],
            },
        ],
    }
    return candidates


CONDENSATION_CORE = _condensation_core()
CONDENSATION_CANDIDATES = _condensation_candidates()
DISSIPATION_CONDENSATION = api.enumerate_dissipation(
    CONDENSATION_CORE, None, CONDENSATION_CANDIDATES
)
COMPLETED_CONDENSATION = api.compile_graph(
    CONDENSATION_CORE, DISSIPATION_CONDENSATION, CONDENSATION_CANDIDATES
)


# ---------------------------------------------------------------------------
# 0. rule pack
# ---------------------------------------------------------------------------


def test_dissipation_rule_pack_freezes_taxonomy() -> None:
    documents = dissipation_tool.load_dissipation_rules()
    assert documents, "the packaged dissipation rule pack must load"
    document = documents[0]
    assert document["kind"] == "dissipation"
    assert document["schema_version"] == models.SCHEMA_RULE
    content = document["content"]
    channels = {item["loss_type"]: item for item in content["channels"]}
    assert set(channels) == set(models.LOSS_TYPES)
    for stage, loss_types in models.DISSIPATION_STAGES.items():
        assert [
            channels[loss_type]["stage"] for loss_type in loss_types
        ] == [stage, stage]
        assert tuple(content["taxonomy"][f"stage_{stage}"]) == tuple(loss_types)
    for channel in channels.values():
        assert channel["compute_class"] in models.JOB_CLASSES
        assert channel["confidence"] in ("verified", "provisional")
        assert channel["descriptor_slots"]


def test_dissipation_rule_pack_rejects_drift() -> None:
    document = dissipation_tool.load_dissipation_rules()[0]
    broken = copy.deepcopy(document)
    broken["content"]["channels"].pop()
    with pytest.raises(contracts.ContractError):
        dissipation_tool.validate_dissipation_rule_document(broken)
    wrong_stage = copy.deepcopy(document)
    wrong_stage["content"]["channels"][0]["loss_type"] = "PRODUCT_DEGRADATION"
    with pytest.raises(contracts.ContractError):
        dissipation_tool.validate_dissipation_rule_document(wrong_stage)


# ---------------------------------------------------------------------------
# 1. dissipation enumeration
# ---------------------------------------------------------------------------


def test_dissipation_covers_six_loss_types_across_three_stages() -> None:
    payload = DISSIPATION_CONDENSATION
    models.validate_dissipation(payload)
    pairs = {(int(edge["stage"]), str(edge["loss_type"])) for edge in payload["edges"]}
    expected = {
        (stage, loss_type)
        for stage, loss_types in models.DISSIPATION_STAGES.items()
        for loss_type in loss_types
    }
    assert pairs == expected
    legal = {
        (stage, loss_type)
        for stage, loss_types in models.DISSIPATION_STAGES.items()
        for loss_type in loss_types
    }
    assert pairs <= legal
    assert payload["core_graph_hash"] == models.core_graph_hash(CONDENSATION_CORE)
    assert payload["status"] == "READY"
    assert payload["coverage"]["complete"] is True
    assert payload["masks"]["one_count_per_loss"] is True
    assert payload["masks"]["active_stages"] == [1, 2, 3]
    assert payload["masks"]["direct_activation_closes_generation_loss"] is False


def test_dissipation_direct_activation_closes_generation_loss() -> None:
    payload = DISSIPATION_DIRECT
    models.validate_dissipation(payload)
    assert payload["masks"]["direct_activation_closes_generation_loss"] is True
    assert payload["masks"]["active_stages"] == [2, 3]
    assert payload["masks"]["stage_loss_types"]["1"] == []
    assert all(int(edge["stage"]) != 1 for edge in payload["edges"])
    # The two stage-2 and two stage-3 frozen loss types remain enumerated.
    assert {
        edge["loss_type"] for edge in payload["edges"]
    } == {
        "ACTIVE_SPECIES_LOSS",
        "NON_CORE_COMPETITION",
        "PRODUCT_DEGRADATION",
        "REVERSE_PROCESS",
    }


def test_dissipation_evidence_classes_and_states() -> None:
    payload = DISSIPATION_CONDENSATION
    by_loss = {edge["loss_type"]: edge for edge in payload["edges"]}
    assert by_loss["GENERATION_LOSS"]["kind"] == "EXPLICIT_EDGE"
    assert by_loss["PRECURSOR_DEGRADATION"]["kind"] == "EXPLICIT_EDGE"
    generation = by_loss["GENERATION_LOSS"]
    assert generation["evidence"]["state"] == "confirmed"
    assert generation["evidence"]["verified"] is True
    assert generation["evidence"]["conservation"]["checked"] is True
    assert generation["evidence"]["conservation"]["passes"] is True
    assert generation["trigger"]["step_id"] == "rc_condensation"
    assert generation["trigger"]["recovery_rule_id"] == "nitrone_condensation"
    assert by_loss["ACTIVE_SPECIES_LOSS"]["kind"] == "HYPOTHETICAL_EDGE"
    assert by_loss["ACTIVE_SPECIES_LOSS"]["evidence"]["state"] == "pending"
    assert by_loss["NON_CORE_COMPETITION"]["kind"] == "HYPOTHETICAL_EDGE"
    assert by_loss["NON_CORE_COMPETITION"]["evidence"]["state"] == "pending"
    assert by_loss["PRODUCT_DEGRADATION"]["kind"] == "EFFECTIVE_CHANNEL"
    assert by_loss["PRODUCT_DEGRADATION"]["evidence"]["state"] == "effective"
    assert by_loss["REVERSE_PROCESS"]["kind"] == "EFFECTIVE_CHANNEL"
    # No new QC job is created by stage 2/3 channels.
    assert by_loss["ACTIVE_SPECIES_LOSS"]["compute_class"] == "NO_COMPUTE"
    assert by_loss["PRODUCT_DEGRADATION"]["compute_class"] == "NO_COMPUTE"


def test_dissipation_is_deterministic() -> None:
    first = dissipation_tool.enumerate_dissipation(
        CONDENSATION_CORE, None, CONDENSATION_CANDIDATES
    )
    second = dissipation_tool.enumerate_dissipation(
        CONDENSATION_CORE, None, CONDENSATION_CANDIDATES
    )
    assert first == second
    assert first["spec_id"] == second["spec_id"]


def test_dissipation_rules_dir_env_override(monkeypatch, tmp_path: Path) -> None:
    source = dissipation_tool.rules_directory() / "dissipation.yaml"
    overridden = tmp_path / "dissipation.yaml"
    overridden.write_text(
        source.read_text(encoding="utf-8").replace("version: 1.0.0", "version: 9.9.9", 1),
        encoding="utf-8",
    )
    monkeypatch.setenv("RPH_P_RULES_DIR", str(tmp_path))
    payload = dissipation_tool.enumerate_dissipation(
        CONDENSATION_CORE, None, CONDENSATION_CANDIDATES
    )
    assert payload["rules"][0]["rule_id"] == "peripheral_dissipation_v1"
    assert payload["rules"][0]["version"] == "9.9.9"
    assert all(
        edge["trigger"]["version"] == "9.9.9" for edge in payload["edges"]
    )


def test_dissipation_unknown_precursor_route_is_diagnostic_not_invented() -> None:
    core = _condensation_core()
    candidates = copy.deepcopy(SPECIES_CANDIDATES)
    candidates["activation_mode"] = "CONDENSATION"
    candidates["recovery"] = {
        "rule_id": "nitrone_condensation",
        "rule_version": "1.0.0",
        "steps": [],
    }
    payload = dissipation_tool.enumerate_dissipation(core, None, candidates)
    models.validate_dissipation(payload)
    assert payload["status"] == "REVIEW_REQUIRED"
    assert payload["coverage"]["complete"] is False
    assert "precursor_activation_route" in payload["coverage"]["unknown_processes"]
    assert all(int(edge["stage"]) != 1 for edge in payload["edges"])
    assert "RECOVERY_ROUTE_INCOMPLETE" in {
        item["code"] for item in payload["diagnostics"]
    }


def test_dissipation_needs_candidates_for_generation_loss() -> None:
    payload = dissipation_tool.enumerate_dissipation(
        _condensation_core(), None, None
    )
    models.validate_dissipation(payload)
    assert all(int(edge["stage"]) != 1 for edge in payload["edges"])
    assert payload["coverage"]["complete"] is False
    assert payload["status"] == "REVIEW_REQUIRED"


# ---------------------------------------------------------------------------
# 2. compile the frozen fixture core graph
# ---------------------------------------------------------------------------


def test_compiled_fixture_graph_is_valid_and_closed() -> None:
    graph = COMPLETED_DIRECT
    models.validate_completed_graph(graph)
    assert graph["status"] == "READY"
    assert graph["core_graph_hash"] == models.core_graph_hash(CORE_GRAPH)
    assert graph["validation"] == {"status": "READY", "report_id": None}

    species_ids = {str(item["species_id"]) for item in graph["species"]}
    assert species_ids == {str(item["species_id"]) for item in CORE_GRAPH["species"]}

    path_ids = {str(item["path_id"]) for item in CORE_GRAPH["pathways"]}
    edge_ids = {str(edge["edge_id"]) for edge in DISSIPATION_DIRECT["edges"]}
    seen_reaction_ids: set[str] = set()
    for node in graph["reactions"]:
        assert node["reaction_id"] not in seen_reaction_ids
        seen_reaction_ids.add(node["reaction_id"])
        assert node["kind"] in models.REACTION_NODE_KINDS
        for side in ("reactants", "products"):
            for ref in node[side]:
                assert ref["species_id"] in species_ids
        assert set(node["path_ids"]) <= path_ids
        assert set(node["edge_ids"]) <= edge_ids
    assert len(seen_reaction_ids) == len(graph["reactions"])


def test_compute_spec_declares_one_full_core_pes_per_same_product_path() -> None:
    graph = COMPLETED_DIRECT
    compute = graph["compute_spec"]
    models.validate_completed_graph(graph)
    assert compute["schema_version"] == models.SCHEMA_COMPUTE_SPEC
    assert compute["level"] is None
    expected_paths = {
        str(item["path_id"]) for item in CORE_GRAPH["pathways"]
    }
    declared = {str(item["path_id"]) for item in compute["pathways"]}
    assert declared == expected_paths
    assert len(compute["pathways"]) == 2
    for item in compute["pathways"]:
        assert item["job_class"] == "FULL_CORE_PES"
        assert [job["job_type"] for job in item["jobs"]] == [
            "peb_scan",
            "ts_opt",
            "frequency",
            "irc",
        ]
        assert all(job["reason"] for job in item["jobs"])
        assert item["reaction_ids"]

    resolution = compute["resolution"]
    assert resolution["core_paths"] == len(compute["pathways"])
    assert resolution["full_core_pes_paths"] == 2
    assert resolution["ts_jobs_per_path"] == 1
    assert resolution["dissipation_edges"] == len(compute["edges"])
    assert resolution["descriptor_only_edges"] + resolution["no_compute_edges"] == len(
        compute["edges"]
    )
    assert {
        item["job_class"] for item in compute["edges"]
    } <= {"DESCRIPTOR_ONLY", "NO_COMPUTE"}
    assert resolution["endpoint_assets_reused"] is True


def test_model_spec_is_the_frozen_equation() -> None:
    spec = COMPLETED_DIRECT["model_spec"]
    models.validate_completed_graph(COMPLETED_DIRECT)
    assert spec["equation"] == models.MODEL_EQUATION == "Y_base = P_target * exp(-(L1+L2+L3))"
    assert spec["loss_equation"] == models.MODEL_LOSS_EQ == "Ls = ms * softplus(bs + ws^T zs)"
    assert [stage["stage"] for stage in spec["stages"]] == [1, 2, 3]
    assert spec["masks"]["direct_activation_closes_generation_loss"] is True
    assert spec["masks"]["one_count_per_loss"] is True
    assert spec["masks"]["single_observation_shared_stage_parameters"] is True
    assert spec["stages"][0]["loss_terms"] == []
    assert spec["stages"][0]["mask"]["applies"] is False
    assert set(spec["stages"][1]["loss_terms"]) == {
        "ACTIVE_SPECIES_LOSS",
        "NON_CORE_COMPETITION",
    }
    assert set(spec["stages"][2]["loss_terms"]) == {
        "PRODUCT_DEGRADATION",
        "REVERSE_PROCESS",
    }
    # Both same-product attack paths share exactly one reactant reference state.
    assert len(spec["denominator_sets"]) == 1
    denominator = spec["denominator_sets"][0]
    assert set(denominator["path_ids"]) == {
        str(item["path_id"]) for item in CORE_GRAPH["pathways"]
    }
    assert denominator["parallel_competition_assumed"] is True
    assert denominator["reference_state"]["reactants"] == sorted(
        str(item["species_id"])
        for item in CORE_GRAPH["species"]
        if item["role"] in ("active_species", "dipolarophile")
    )
    protocol = spec["evaluation_protocol"]
    assert protocol["temperature_unit"] == "kelvin"
    assert protocol["beta"] == "1/(R*T)"
    # Energy unit comes from config/defaults.yaml, never a hardcoded kcal/mol.
    from rph_core.utils.config_loader import load_config

    config_units = load_config()["v5"]["units"]["energy"]
    assert protocol["energy_unit"] == config_units


def test_compiled_condensation_route_carries_peripheral_nodes() -> None:
    graph = COMPLETED_CONDENSATION
    models.validate_completed_graph(graph)
    assert graph["status"] == "READY"
    species_ids = {str(item["species_id"]) for item in graph["species"]}
    precursor_ids = {
        str(item["species_id"])
        for item in CONDENSATION_CANDIDATES["candidates"]
        if item["role"] in ("precursor", "byproduct")
    }
    assert precursor_ids <= species_ids
    kinds = [node["kind"] for node in graph["reactions"]]
    assert kinds.count("precursor_activation") == 1
    precursor_node = next(
        node for node in graph["reactions"] if node["kind"] == "precursor_activation"
    )
    assert "de_generation_loss" in precursor_node["edge_ids"]
    assert precursor_node["stage"] == 1
    # Stage-1 explicit edge is linked from the precursor node, not duplicated.
    dissipation_node_edges = [
        edge_id
        for node in graph["reactions"]
        if node["kind"] == "dissipation"
        for edge_id in node["edge_ids"]
    ]
    assert "de_generation_loss" not in dissipation_node_edges
    stage1 = graph["model_spec"]["stages"][0]
    assert stage1["mask"]["applies"] is True
    assert set(stage1["loss_terms"]) == {"GENERATION_LOSS", "PRECURSOR_DEGRADATION"}
    assert {
        ref["rule_id"] for ref in graph["rules"]
    } >= {"nitrone_3_2_direct", "peripheral_dissipation_v1"}


# ---------------------------------------------------------------------------
# 3. legacy projection + planning (independent TS work orders)
# ---------------------------------------------------------------------------


def test_completed_graph_projects_and_plans_two_distinct_ts_jobs() -> None:
    legacy = compat.project_reaction_graph(COMPLETED_DIRECT)
    contracts.validate_reaction_graph(legacy)
    assert legacy["reaction_type"] == "[3+2]"
    assert len(legacy["pathways"]) == 2
    profile = planning.load_profile("L3")
    obligations = planning.plan_jobs(legacy, profile)
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2
    assert all(item["reaction_center_bonds"] for item in ts_jobs)
    # The edge seed job is config-driven (L3 defaults to reverse SE-GSM
    # ``path_scan``; historical configs keep ``peb_scan``): each path still gets
    # its own independent edge work order.
    edge_jobs = [
        item for item in obligations if item["job_type"] in {"peb_scan", "path_scan"}
    ]
    assert len(edge_jobs) == 2
    assert len({item["job_key"] for item in edge_jobs}) == 2


def test_compiled_condensation_graph_also_projects() -> None:
    legacy = compat.project_reaction_graph(COMPLETED_CONDENSATION)
    contracts.validate_reaction_graph(legacy)
    assert len(legacy["pathways"]) == 2


# ---------------------------------------------------------------------------
# 4. different reactant reference states must not share a denominator
# ---------------------------------------------------------------------------


def _two_reference_state_core() -> dict:
    core = copy.deepcopy(CORE_GRAPH)
    nitrone = next(item for item in core["species"] if item["role"] == "active_species")
    product = next(item for item in core["species"] if item["role"] == "product")
    alternative = _species("CC=C", "dipolarophile", activation_mode="DIRECT")
    core["species"].append(alternative)
    step = core["steps"][1]
    step["reactants"] = [nitrone["species_id"], alternative["species_id"]]
    step["bond_changes"] = [
        {
            "op": "form",
            "a": f"{nitrone['species_id']}:2",
            "b": f"{alternative['species_id']}:0",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
        {
            "op": "form",
            "a": f"{nitrone['species_id']}:3",
            "b": f"{alternative['species_id']}:1",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
        {
            "op": "change_order",
            "a": f"{nitrone['species_id']}:1",
            "b": f"{nitrone['species_id']}:3",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
        {
            "op": "change_order",
            "a": f"{alternative['species_id']}:0",
            "b": f"{alternative['species_id']}:1",
            "order": 1.0,
            "a_xyz_index": None,
            "b_xyz_index": None,
        },
    ]
    step["products"] = [product["species_id"]]
    core["core_graph_hash"] = models.core_graph_hash(core)
    models.validate_core_graph(core)
    return core


def test_different_reference_states_split_denominator_sets() -> None:
    core = _two_reference_state_core()
    dissipation = dissipation_tool.enumerate_dissipation(core, None, None)
    assert dissipation["status"] == "READY"
    graph = compile_tool.compile_completed_graph(core, dissipation, None)
    models.validate_completed_graph(graph)
    sets = graph["model_spec"]["denominator_sets"]
    assert len(sets) == 2, "different reactant reference states must not be merged"
    for set_item in sets:
        assert set_item["parallel_competition_assumed"] is True
    reference_states = {
        tuple(item["reference_state"]["reactants"]) for item in sets
    }
    nitrone_id = next(
        str(item["species_id"]) for item in core["species"] if item["role"] == "active_species"
    )
    alternative_id = next(
        str(item["species_id"])
        for item in core["species"]
        if item["role"] == "dipolarophile" and item["species_id"] != _species("C=C", "dipolarophile")["species_id"]
    )
    ethene_id = next(
        str(item["species_id"])
        for item in core["species"]
        if item["role"] == "dipolarophile" and item["species_id"] != alternative_id
    )
    assert reference_states == {
        tuple(sorted([nitrone_id, ethene_id])),
        tuple(sorted([nitrone_id, alternative_id])),
    }
    assert any(
        item["code"] == "REFERENCE_STATE_MISMATCH"
        for item in graph["model_spec"]["diagnostics"]
    )
    assert graph["status"] == "REVIEW_REQUIRED"
    assert graph["validation"]["status"] == "REVIEW_REQUIRED"
    # The legacy projection refuses a not-audited graph.
    with pytest.raises(contracts.ContractError):
        compat.project_reaction_graph(graph)


# ---------------------------------------------------------------------------
# 5. mutation / negative cases
# ---------------------------------------------------------------------------


def test_hypothetical_edge_promoted_to_explicit_is_rejected() -> None:
    broken = copy.deepcopy(DISSIPATION_DIRECT)
    hypothetical = next(
        edge for edge in broken["edges"] if edge["kind"] == "HYPOTHETICAL_EDGE"
    )
    hypothetical["kind"] = "EXPLICIT_EDGE"
    # evidence.state is still "pending": the compiler must not confirm it.
    with pytest.raises(contracts.ContractError):
        compile_tool.compile_completed_graph(CORE_GRAPH, broken, SPECIES_CANDIDATES)


def test_duplicate_loss_type_is_rejected() -> None:
    broken = copy.deepcopy(DISSIPATION_DIRECT)
    edge = copy.deepcopy(broken["edges"][0])
    edge["edge_id"] = "de_duplicate_loss"
    broken["edges"].append(edge)
    with pytest.raises(contracts.ContractError):
        compile_tool.compile_completed_graph(CORE_GRAPH, broken, SPECIES_CANDIDATES)


def test_dissipation_for_another_core_graph_is_rejected() -> None:
    broken = copy.deepcopy(DISSIPATION_DIRECT)
    broken["core_graph_hash"] = "sha256:" + "0" * 64
    with pytest.raises(contracts.ContractError):
        compile_tool.compile_completed_graph(CORE_GRAPH, broken, SPECIES_CANDIDATES)


def test_identical_paths_keep_independent_compute_declarations() -> None:
    core = copy.deepcopy(CORE_GRAPH)
    # Make the two attack paths chemically identical (same stereo); only the
    # path identity differs.  Compilation may share the reaction node but must
    # never merge the two FULL_CORE_PES declarations / TS work orders.
    core["steps"][1]["stereo_id"] = core["steps"][0]["stereo_id"]
    core["steps"][1]["description"] = core["steps"][0]["description"]
    core["core_graph_hash"] = models.core_graph_hash(core)
    models.validate_core_graph(core)
    dissipation = dissipation_tool.enumerate_dissipation(core, None, SPECIES_CANDIDATES)
    graph = compile_tool.compile_completed_graph(core, dissipation, SPECIES_CANDIDATES)
    models.validate_completed_graph(graph)
    core_nodes = [
        node for node in graph["reactions"] if node["kind"] == "core_cycloaddition"
    ]
    assert len(core_nodes) == 1
    assert set(core_nodes[0]["path_ids"]) == {
        str(item["path_id"]) for item in CORE_GRAPH["pathways"]
    }
    path_declarations = [
        item
        for item in graph["compute_spec"]["pathways"]
        if item["job_class"] == "FULL_CORE_PES"
    ]
    assert len(path_declarations) == 2
    assert len({item["path_id"] for item in path_declarations}) == 2
    # Even with a shared reaction node, the legacy planner keeps two TS jobs.
    legacy = compat.project_reaction_graph(graph)
    jobs = planning.plan_jobs(legacy, planning.load_profile("L3"))
    ts_jobs = [item for item in jobs if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2


def test_experiment_metadata_does_not_change_hash_or_jobs() -> None:
    baseline = COMPLETED_DIRECT
    altered = copy.deepcopy(SPECIES_CANDIDATES)
    altered["recovery"]["conditions"] = {
        "temperature_C": 80.0,
        "solvent": "toluene",
        "time_h": 12.0,
    }
    altered["observed"] = {"yield": 0.55, "rr": 3.2, "dr": 1.1}
    altered["record_conditions"] = {"temperature_C": 80.0}
    dissipation = api.enumerate_dissipation(CORE_GRAPH, None, altered)
    graph = api.compile_graph(CORE_GRAPH, dissipation, altered)
    assert graph["core_graph_hash"] == baseline["core_graph_hash"] == models.core_graph_hash(
        CORE_GRAPH
    )
    assert graph["completed_graph_hash"] == baseline["completed_graph_hash"]
    assert graph["compute_spec"] == baseline["compute_spec"]
    assert graph["model_spec"] == baseline["model_spec"]


def test_invalid_dissipation_stage_loss_pair_raises() -> None:
    broken = copy.deepcopy(DISSIPATION_DIRECT)
    stage2 = next(edge for edge in broken["edges"] if int(edge["stage"]) == 2)
    stage2["stage"] = 1  # ACTIVE_SPECIES_LOSS is not a stage-1 loss
    with pytest.raises(contracts.ContractError):
        api.compile_graph(CORE_GRAPH, broken, SPECIES_CANDIDATES)


def test_compile_rejects_invalid_core_graph() -> None:
    broken = copy.deepcopy(CORE_GRAPH)
    broken["pathways"][0]["product_species_id"] = "sp_unknown"
    with pytest.raises(contracts.ContractError):
        compile_tool.compile_completed_graph(broken, None, None)


# ---------------------------------------------------------------------------
# 6. determinism
# ---------------------------------------------------------------------------


def test_compile_is_deterministic() -> None:
    first = compile_tool.compile_completed_graph(
        CORE_GRAPH, DISSIPATION_DIRECT, SPECIES_CANDIDATES
    )
    second = compile_tool.compile_completed_graph(
        CORE_GRAPH, DISSIPATION_DIRECT, SPECIES_CANDIDATES
    )
    assert first == second
    assert first["completed_graph_hash"] == second["completed_graph_hash"]
    assert first["graph_id"] == second["graph_id"]
    assert models.to_json(first) == models.to_json(second)


def test_compile_without_dissipation_is_review_required_not_invented() -> None:
    graph = compile_tool.compile_completed_graph(CORE_GRAPH, None, SPECIES_CANDIDATES)
    models.validate_completed_graph(graph)
    assert graph["status"] == "REVIEW_REQUIRED"
    assert graph["compute_spec"]["edges"] == []
    assert any(
        item["code"] == "DISSIPATION_NOT_PROVIDED" for item in graph["diagnostics"]
    )
    assert graph["validation"]["status"] == "REVIEW_REQUIRED"


# ---------------------------------------------------------------------------
# 7. projected provenance: derivation + machine review status (R3-2 S2-4)
# ---------------------------------------------------------------------------


def test_projection_declares_machine_candidate_but_keeps_planning_intact() -> None:
    legacy = compat.project_reaction_graph(COMPLETED_DIRECT)
    contracts.validate_reaction_graph(legacy)
    # D-013: the mechanism-level carrier says machine_candidate...
    assert legacy["mechanism_review_status"] == "machine_candidate"
    # ...while the pathway/step review status stays approved (risk R7: changing
    # it would disconnect planning.obligations._collect_approved_steps).
    assert all(pathway["review_status"] == "approved" for pathway in legacy["pathways"])
    assert all(step["review_status"] == "approved" for step in legacy["steps"])
    obligations = planning.plan_jobs(legacy, planning.load_profile("L3"))
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2


def test_projection_derivation_is_chemistry_stable_and_provenance_deterministic() -> None:
    baseline_dissipation = api.enumerate_dissipation(CORE_GRAPH, None, SPECIES_CANDIDATES)
    baseline_graph = api.compile_graph(CORE_GRAPH, baseline_dissipation, SPECIES_CANDIDATES)
    baseline = compat.project_reaction_graph(baseline_graph)
    # Editing experimental conditions in the candidates must not change the
    # projected mechanism or its chemistry content hash (B-1 / B-6).
    altered = copy.deepcopy(SPECIES_CANDIDATES)
    altered["observed"] = {"yield": 0.42, "temperature_c": 80.0}
    altered["recovery"]["conditions"] = {"solvent": "toluene"}
    dissipation = api.enumerate_dissipation(CORE_GRAPH, None, altered)
    graph = api.compile_graph(CORE_GRAPH, dissipation, altered)
    legacy = compat.project_reaction_graph(graph)
    assert legacy["content_hash"] == baseline["content_hash"]
    assert legacy["derivation"] == baseline["derivation"]
    assert legacy["mechanism_review_status"] == baseline["mechanism_review_status"]
