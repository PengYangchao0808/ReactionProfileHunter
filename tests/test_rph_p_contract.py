"""Wave 0 contract tests for RPH-P Minimal V1.0.

These tests freeze the interfaces every workstream branches from:

* every synthetic fixture validates against its frozen schema,
* content hashes depend on chemistry only,
* the legacy ``reaction_graph.v1`` projection keeps two attack paths to the
  same product as two independently planned TS work orders,
* the six tool signatures and the rule-envelope semantics do not drift,
* the ``rph-p`` CLI exposes the new subcommands.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_core.v5.mechanism import cli
from rph_core.v5.mechanism.minimal import api, compat, models, molecule, rules
from rph_core.v5.planning import api as planning

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def manifest() -> dict:
    return load("fixtures.json")


# ---------------------------------------------------------------------------
# fixtures and schemas
# ---------------------------------------------------------------------------


def test_fixture_manifest_lists_frozen_files() -> None:
    entries = manifest()["fixtures"]
    on_disk = {path.name for path in FIXTURES.glob("*.json")} - {"fixtures.json"}
    assert set(entries) == on_disk
    for name, entry in entries.items():
        assert entry["kind"] in models.VALIDATORS, name


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("record_direct_predict.json", "record"),
        ("record_direct_explain.json", "record"),
        ("record_condensation_predict.json", "record"),
        ("record_condensation_explain.json", "record"),
        ("species_candidates_direct.json", "species_candidates"),
        ("core_graph_direct_nitrone.json", "core_graph"),
        ("completed_graph_direct_nitrone.json", "completed_graph"),
    ],
)
def test_fixtures_validate(name: str, kind: str) -> None:
    models.validate_payload(kind, load(name))


def test_predict_record_rejects_observed_product_chemistry() -> None:
    record = load("record_direct_predict.json")
    record["observed"] = {"product_smiles": "CN1OCCC1c1ccccc1"}
    with pytest.raises(contracts.ContractError):
        models.validate_record(record)


def test_explain_record_requires_no_injected_result_in_predict() -> None:
    record = load("record_direct_explain.json")
    record["mode"] = "predict"
    with pytest.raises(contracts.ContractError):
        models.validate_record(record)


def test_record_rejects_unknown_activation_mode_species_role() -> None:
    record = load("record_direct_predict.json")
    record["compounds"][0]["role"] = "magic"
    with pytest.raises(contracts.ContractError):
        models.validate_record(record)


def test_core_graph_fixture_expectations() -> None:
    graph = load("core_graph_direct_nitrone.json")
    entry = manifest()["fixtures"]["core_graph_direct_nitrone.json"]
    assert len(graph["pathways"]) == entry["expected_paths"]
    products = {path["product_species_id"] for path in graph["pathways"]}
    assert len(products) == entry["expected_products"]
    for step in graph["steps"]:
        forming = [change for change in step["bond_changes"] if change["op"] == "form"]
        assert len(forming) == entry["expected_forming_bonds_per_path"]
    assert len({path["path_id"] for path in graph["pathways"]}) == len(graph["pathways"])
    assert len({step["step_id"] for step in graph["steps"]}) == len(graph["steps"])


def test_completed_graph_fixture_expectations() -> None:
    graph = load("completed_graph_direct_nitrone.json")
    entry = manifest()["fixtures"]["completed_graph_direct_nitrone.json"]
    assert graph["status"] == entry["expected_status"]
    assert len(graph["core_graph"]["pathways"]) == entry["expected_paths"]
    assert len(load("completed_graph_direct_nitrone.json")["reactions"]) >= 2
    full_core = [
        item for item in graph["compute_spec"]["pathways"] if item["job_class"] == "FULL_CORE_PES"
    ]
    assert len(full_core) == entry["expected_full_core_pes_paths"]
    assert graph["model_spec"]["equation"] == models.MODEL_EQUATION
    assert [stage["stage"] for stage in graph["model_spec"]["stages"]] == [1, 2, 3]


# ---------------------------------------------------------------------------
# identity and hashing
# ---------------------------------------------------------------------------


def test_species_identity_ignores_input_smiles_ordering() -> None:
    from rdkit import Chem

    def canonical(smiles: str) -> str:
        return Chem.MolToSmiles(Chem.MolFromSmiles(smiles), isomericSmiles=True)

    # ``species_id_for`` consumes the canonical SMILES produced by
    # ``minimal.molecule``; reordering the input SMILES must not change identity.
    first = models.species_id_for(canonical("C[N+]([O-])=Cc1ccccc1"))
    second = models.species_id_for(canonical("c1ccccc1C=[N+](C)[O-]"))
    assert first == second


def test_species_identity_includes_charge_and_multiplicity() -> None:
    neutral = models.species_id_for("C[N+]([O-])=Cc1ccccc1", 0, 1)
    charged = models.species_id_for("C[N+]([O-])=Cc1ccccc1", 1, 1)
    triplet = models.species_id_for("C[N+]([O-])=Cc1ccccc1", 0, 3)
    assert len({neutral, charged, triplet}) == 3


def test_atom_uid_round_trip_and_validation() -> None:
    uid = models.atom_uid("sp_abc", 3)
    assert str(uid) == "sp_abc:3"
    assert models.AtomUID.parse("sp_abc:3") == uid
    with pytest.raises(contracts.ContractError):
        models.AtomUID.parse("not-a-uid")


def test_core_graph_hash_ignores_provenance_but_not_chemistry() -> None:
    graph = load("core_graph_direct_nitrone.json")
    baseline = models.core_graph_hash(graph)

    provenance_only = dict(graph)
    provenance_only["mode"] = "explain"
    provenance_only["source"] = {"record_id": "renamed", "source_rows": ["other"]}
    provenance_only["diagnostics"] = [models.diagnostic("NOTE", "annotation")]
    provenance_only["coverage"] = {"complete": False}
    provenance_only["graph_id"] = "cg_other"
    assert models.core_graph_hash(provenance_only) == baseline

    chemistry_changed = json.loads(json.dumps(graph))
    chemistry_changed["pathways"][0]["stereo_id"] = "flipped"
    assert models.core_graph_hash(chemistry_changed) != baseline


def test_core_graph_hash_detects_bond_change_edits() -> None:
    graph = load("core_graph_direct_nitrone.json")
    baseline = models.core_graph_hash(graph)
    mutated = json.loads(json.dumps(graph))
    mutated["steps"][0]["bond_changes"][0]["order"] = 2.0
    assert models.core_graph_hash(mutated) != baseline


def test_core_graph_hash_detects_charge_changes() -> None:
    graph = load("core_graph_direct_nitrone.json")
    graph["steps"][0]["charge_changes"] = [
        {"atom": graph["steps"][0]["bond_changes"][0]["a"], "to": 0}
    ]
    baseline = models.core_graph_hash(graph)
    graph["steps"][0]["charge_changes"][0]["to"] = 1
    assert models.core_graph_hash(graph) != baseline


def test_core_graph_validates_charge_changes() -> None:
    graph = load("core_graph_direct_nitrone.json")
    graph["steps"][0]["charge_changes"] = [
        {"atom": graph["steps"][0]["bond_changes"][0]["a"], "to": 0}
    ]
    graph["core_graph_hash"] = models.core_graph_hash(graph)
    models.validate_core_graph(graph)
    graph["steps"][0]["charge_changes"][0]["atom"] = "sp_unknown:0"
    graph["core_graph_hash"] = models.core_graph_hash(graph)
    with pytest.raises(contracts.ContractError):
        models.validate_core_graph(graph)


def test_species_candidates_reaction_type_is_scoped() -> None:
    candidates = load("species_candidates_direct.json")
    candidates["reaction_type"] = "nitrone_3_2"
    models.validate_species_candidates(candidates)
    candidates["reaction_type"] = "not_a_family"
    with pytest.raises(contracts.ContractError):
        models.validate_species_candidates(candidates)


# ---------------------------------------------------------------------------
# legacy projection + planning (the early acceptance item)
# ---------------------------------------------------------------------------


def test_core_graph_projects_to_valid_reaction_graph() -> None:
    legacy = compat.project_reaction_graph(load("core_graph_direct_nitrone.json"))
    contracts.validate_reaction_graph(legacy)
    assert legacy["reaction_type"] == "[3+2]"
    assert len(legacy["pathways"]) == 2
    assert all(pathway["review_status"] == "approved" for pathway in legacy["pathways"])
    for species in legacy["species"]:
        assert species["mapped_smiles"], species["species_id"]


def test_completed_graph_projects_to_valid_reaction_graph() -> None:
    legacy = compat.project_reaction_graph(load("completed_graph_direct_nitrone.json"))
    contracts.validate_reaction_graph(legacy)


def test_projection_raises_for_unready_graphs() -> None:
    graph = load("core_graph_direct_nitrone.json")
    graph["status"] = "REVIEW_REQUIRED"
    with pytest.raises(contracts.ContractError):
        compat.project_reaction_graph(graph)


def test_projection_requires_atom_maps() -> None:
    graph = load("core_graph_direct_nitrone.json")
    for species in graph["species"]:
        species["atom_maps"] = [None] * len(species["atom_maps"])
    graph["core_graph_hash"] = models.core_graph_hash(graph)
    with pytest.raises(contracts.ContractError):
        compat.project_reaction_graph(graph)


def test_two_attack_paths_to_one_product_get_independent_ts_jobs() -> None:
    graph = load("core_graph_direct_nitrone.json")
    legacy = compat.project_reaction_graph(graph)
    profile = planning.load_profile("L3")
    obligations = planning.plan_jobs(legacy, profile)

    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2
    assert {item["pathway_id"] for item in ts_jobs} == set(legacy["pathways"][i]["pathway_id"] for i in range(2))
    assert all(item["reaction_center_bonds"] for item in ts_jobs)

    # Endpoint species assets are shared, not duplicated per path.
    for pathway in legacy["pathways"]:
        product = pathway["product_species_id"]
        product_single_points = [
            item
            for item in obligations
            if item["job_type"] == "single_point" and item["species_id"] == product
        ]
        assert len(product_single_points) == 1
    # Every core path has its own TS work order and its own initial-guess scan.
    peb_jobs = [item for item in obligations if item["job_type"] == "peb_scan"]
    assert len(peb_jobs) == 2
    assert len({item["job_key"] for item in peb_jobs}) == 2


# ---------------------------------------------------------------------------
# shared molecule conventions
# ---------------------------------------------------------------------------


def test_build_species_reproduces_fixture_identity() -> None:
    graph = load("core_graph_direct_nitrone.json")
    nitrone = next(item for item in graph["species"] if item["role"] == "active_species")
    rebuilt = molecule.build_species(nitrone["smiles"], "active_species")
    assert rebuilt["species_id"] == nitrone["species_id"]
    assert rebuilt["formula"] == nitrone["formula"]
    assert rebuilt["atom_uids"] == nitrone["atom_uids"]


def test_build_species_is_insensitive_to_smiles_atom_order() -> None:
    first = molecule.build_species("C[N+]([O-])=Cc1ccccc1", "active_species")
    second = molecule.build_species("c1ccccc1C=[N+](C)[O-]", "active_species")
    assert first["species_id"] == second["species_id"]
    assert first["atom_uids"] == second["atom_uids"]


def test_species_mol_applies_external_atom_maps() -> None:
    graph = load("core_graph_direct_nitrone.json")
    species = graph["species"][0]
    mol = molecule.species_mol(species)
    maps = [atom.GetAtomMapNum() for atom in mol.GetAtoms()]
    assert maps == [int(item) for item in species["atom_maps"]]
    mapped = molecule.mapped_smiles(species)
    assert mapped and ":1" in mapped


def test_contract_fixture_species_are_canonical() -> None:
    graph = load("core_graph_direct_nitrone.json")
    for species in graph["species"]:
        assert molecule.canonical_smiles(species["smiles"]) == species["smiles"], species["species_id"]


# ---------------------------------------------------------------------------
# public API surface
# ---------------------------------------------------------------------------


EXPECTED_SIGNATURES = {
    "inspect_reaction": ["record", "mode"],
    "transform_species": ["record", "inspection", "mode", "rule_id"],
    "identify_center": ["species_candidates", "mode"],
    "enumerate_dissipation": ["core_graph", "inspection", "species_candidates"],
    "compile_graph": ["core_graph", "dissipation", "species_candidates"],
    "validate_reaction": ["graph"],
}


@pytest.mark.parametrize(("name", "parameters"), EXPECTED_SIGNATURES.items())
def test_tool_signature_is_frozen(name: str, parameters: list[str]) -> None:
    function = getattr(api, name)
    assert callable(function)
    actual = list(inspect.signature(function).parameters)
    assert actual == parameters


def test_mode_vocabulary_is_frozen() -> None:
    assert models.MODES == ("predict", "explain")
    assert models.STATUSES == (
        "READY",
        "NEEDS_COMPLETION",
        "REVIEW_REQUIRED",
        "UNSUPPORTED",
        "INVALID",
    )
    assert models.ACTIVATION_MODES == ("DIRECT", "OXIDATION", "CONDENSATION")


def test_cli_exposes_every_tool() -> None:
    parser = cli.build_parser()
    subparsers = next(
        action for action in parser._actions if getattr(action, "choices", None)
    )
    assert {"map", "compile", "inspect", "transform", "identify", "dissipation", "validate", "run"} <= set(
        subparsers.choices
    )


# ---------------------------------------------------------------------------
# rule envelopes
# ---------------------------------------------------------------------------


def _write_rule(path: Path, *, content: str = "direct", description: str = "") -> Path:
    path.write_text(
        "\n".join(
            [
                "schema_version: rph_p_rule.v1",
                "rule_id: nitrone_3_2_test",
                "version: 1.0.0",
                "kind: core",
                "family: nitrone_3_2",
                f"description: {description}",
                "content:",
                f"  pattern: {content}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_rule_document_versioning(tmp_path: Path) -> None:
    first = rules.load_rule_document(_write_rule(tmp_path / "a.yaml", content="one"))
    second = rules.load_rule_document(
        _write_rule(tmp_path / "b.yaml", content="one", description="edited comment")
    )
    third = rules.load_rule_document(_write_rule(tmp_path / "c.yaml", content="two"))
    assert first["content_hash"] == second["content_hash"]
    assert first["content_hash"] != third["content_hash"]
    ref = rules.rule_ref(first)
    assert set(ref) >= {"rule_id", "version", "content_hash"}
    assert rules.rule_refs([first, second]) == [ref]


def test_rule_loader_rejects_bad_envelope(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("rule_id: x\nversion: 1\n", encoding="utf-8")
    with pytest.raises(contracts.ContractError):
        rules.load_rule_document(bad)


# ---------------------------------------------------------------------------
# core rule content schema (executor <-> chemistry interface)
# ---------------------------------------------------------------------------


def core_rule_content() -> dict:
    return {
        "reaction_type": "nitrone_3_2",
        "executor": "concerted_cycloaddition",
        "molecularity": [2],
        "active_species": {
            "role": "active_species",
            "smarts": "[O-][N+]=C",
            "atom_labels": ["O", "N", "Calpha"],
        },
        "dipolarophile": {
            "role": "dipolarophile",
            "smarts": "C=C",
            "atom_labels": ["Wa", "Wb"],
        },
        "site": {"site_id": "nitrone_C_N_O", "description": "test site"},
        "bond_formation": [
            {"between": ["active_species:O", "dipolarophile:Wa"], "order": 1.0},
            {"between": ["active_species:Calpha", "dipolarophile:Wb"], "order": 1.0},
        ],
        "bond_order_changes": [
            {"between": ["active_species:N", "active_species:Calpha"], "order": 1.0},
            {"between": ["dipolarophile:Wa", "dipolarophile:Wb"], "order": 1.0},
        ],
        "charge_changes": [
            {"atom": "active_species:N", "to": 0},
            {"atom": "active_species:O", "to": 0},
        ],
        "stereo": {"modes": ["re", "si"], "product_stereo": "unspecified"},
        "regio": {"enumerate_orientations": True, "allowed_orientations": []},
        "applicability": {"description": "test scope", "counterexamples": []},
    }


def test_core_rule_content_schema_accepts_minimal_rule() -> None:
    models.validate_core_rule_content(core_rule_content())
    document = rules.rule_document(
        rule_id="test_rule",
        version="1.0.0",
        kind="core",
        family="nitrone_3_2",
        content=core_rule_content(),
    )
    models.validate_core_rule_document(document)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda content: content["bond_formation"].pop(),
        lambda content: content["bond_formation"][0].update({"order": 2.0}),
        lambda content: content["active_species"]["atom_labels"].append("N"),
        lambda content: content.update({"molecularity": [3]}),
        lambda content: content["stereo"].update({"product_stereo": "maybe"}),
        lambda content: content["bond_formation"][0].update(
            {"between": ["active_species:missing", "dipolarophile:Wa"]}
        ),
        lambda content: content["regio"].update({"enumerate_orientations": "yes"}),
        lambda content: content.pop("applicability"),
    ],
)
def test_core_rule_content_schema_rejects_drift(mutation) -> None:
    content = core_rule_content()
    mutation(content)
    with pytest.raises(contracts.ContractError):
        models.validate_core_rule_content(content)


# ---------------------------------------------------------------------------
# validation report semantics
# ---------------------------------------------------------------------------


def test_validation_report_consistency_rules() -> None:
    good = {
        "schema_version": models.SCHEMA_VALIDATION,
        "report_id": "vr_1",
        "graph_id": "cg_1",
        "graph_hash": "sha256:x",
        "status": "READY",
        "valid": True,
        "checks": [models.validation_check("conservation", "pass")],
        "path_replays": [{"path_id": "path_1", "status": "pass"}],
    }
    models.validate_validation_report(good)

    bad = json.loads(json.dumps(good))
    bad["checks"] = [models.validation_check("conservation", "fail")]
    with pytest.raises(contracts.ContractError):
        models.validate_validation_report(bad)

    inconsistent = json.loads(json.dumps(good))
    inconsistent["valid"] = False
    with pytest.raises(contracts.ContractError):
        models.validate_validation_report(inconsistent)
