"""Wave-2 acceptance tests for the RPH-P recovery workstream (``rph-p/recovery``).

Covers the frozen recovery contract:

* ``inspect_reaction`` diagnoses direct, in-situ condensation and bounded
  oxidation records with the frozen status vocabulary;
* ``transform_species`` walks one in-situ nitrone condensation record from
  "missing active species" to a *content-identical* recovery of the core graph's
  active species, retaining atom provenance and the water byproduct;
* DIRECT recovery reproduces the frozen Wave-0 ``species_candidates_direct``
  fixture;
* negative/failure injection stays ``INVALID`` / ``NEEDS_COMPLETION`` /
  ``UNSUPPORTED`` with explicit diagnostics, never with a silent guess;
* every output validates against ``models`` and is deterministic;
* the transform output is consumable by ``identify_center`` (contract-only check:
  ``center.py`` belongs to workstream A and is not merged here).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import api, inspect as inspection, models, rules

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def fixture_manifest() -> dict:
    return load("fixtures.json")


def diagnostic_codes(payload: dict, key: str = "diagnostics") -> list[str]:
    return [str(item.get("code")) for item in payload.get(key) or []]


def candidate_by_role(payload: dict, role: str) -> list[dict]:
    return [item for item in payload.get("candidates") or [] if item.get("role") == role]


# ---------------------------------------------------------------------------
# 1. direct records: READY diagnosis and a closed explain balance
# ---------------------------------------------------------------------------


def test_direct_predict_inspection_is_ready() -> None:
    record = load("record_direct_predict.json")
    payload = api.inspect_reaction(record, mode="predict")

    models.validate_inspection(payload)
    assert payload["status"] == "READY"
    assert payload["mode"] == "predict"
    assert payload["record"]["record_id"] == record["record_id"]
    assert len(payload["components"]) == 2
    roles = payload["roles"]
    assert "active_species" in roles["present"]
    assert "dipolarophile" in roles["present"]
    assert roles["missing"] == []
    assert roles["present"]["active_species"] == ["sp_6f30ccc74518"]
    assert roles["present"]["dipolarophile"] == ["sp_132860eeec41"]
    assert payload["balance"]["balanced"] is None
    assert payload["balance"]["state"] == "not_applicable"
    assert payload["candidate_rule_ids"] == ["direct_active_species"]
    assert payload["missing"] == []
    assert payload["diagnostics"] == []


def test_direct_explain_inspection_balance_closes() -> None:
    record = load("record_direct_explain.json")
    payload = api.inspect_reaction(record, mode="explain")

    models.validate_inspection(payload)
    assert payload["status"] == "READY"
    balance = payload["balance"]
    assert balance["balanced"] is True
    assert balance["state"] == "closed"
    assert balance["element_delta"] == {}
    assert balance["adjusted_element_delta"] == {}
    assert balance["charge_delta"] == 0
    assert balance["spin_delta"] == 0
    assert balance["reactant_elements"] == {"C": 10, "H": 13, "N": 1, "O": 1}
    assert balance["observed_product"]["species_id"] == "sp_90effaabd8e4"
    assert payload["diagnostics"] == []


# ---------------------------------------------------------------------------
# 2. condensation records: explicit missing-active-species diagnosis
# ---------------------------------------------------------------------------


def test_condensation_predict_needs_active_species() -> None:
    record = load("record_condensation_predict.json")
    payload = api.inspect_reaction(record, mode="predict")

    models.validate_inspection(payload)
    assert payload["status"] == "NEEDS_COMPLETION"
    codes = diagnostic_codes(payload)
    assert models.DIAG_MISSING_ACTIVE_SPECIES in codes
    assert models.DIAG_MISSING_ACTIVE_SPECIES in diagnostic_codes(payload, "missing")
    assert payload["candidate_rule_ids"] == ["nitrone_condensation"]
    # The active species is genuinely absent from the record components: the
    # inspection reports a gap, it does not guess chemistry.
    assert candidate_by_role(payload, "active_species") == []
    assert payload["roles"]["missing"] == ["active_species"]
    patterns = payload["roles"]["precursor_patterns"]
    assert patterns["hydroxylamine"]["present"] is True
    assert patterns["aldehyde"]["present"] is True


def test_condensation_explain_reports_missing_water_gap() -> None:
    record = load("record_condensation_explain.json")
    payload = api.inspect_reaction(record, mode="explain")

    models.validate_inspection(payload)
    assert payload["status"] == "NEEDS_COMPLETION"
    codes = diagnostic_codes(payload)
    assert models.DIAG_MISSING_ACTIVE_SPECIES in codes
    assert models.DIAG_SUSPECTED_MISSING_REAGENT in codes
    balance = payload["balance"]
    # Reactants vs observed product: exactly one water is unaccounted for.
    assert balance["element_delta"] == {"H": 2, "O": 1}
    # The declared water byproduct closes the adjusted balance.
    assert balance["adjusted_element_delta"] == {}
    assert balance["balanced"] is True
    assert balance["state"] == "explained_by_declared_byproducts"
    candidates = balance["missing_reagent_candidates"]
    assert any(item["formula"] == "H2O" for item in candidates)
    # No silent product guess: neither a product nor an active species is a
    # record component.
    assert candidate_by_role(payload, "product") == []
    assert candidate_by_role(payload, "active_species") == []


# ---------------------------------------------------------------------------
# 3. the acceptance item: in-situ condensation -> verified core active species
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["predict", "explain"])
def test_condensation_transform_recovers_core_active_species(mode: str) -> None:
    record = load(f"record_condensation_{mode}.json")
    inspection_payload = api.inspect_reaction(record, mode=mode)
    payload = api.transform_species(record, inspection_payload, mode=mode)

    models.validate_species_candidates(payload)
    assert payload["status"] in ("READY", "REVIEW_REQUIRED")
    assert payload["activation_mode"] == "CONDENSATION"
    # Wave-0 contract revision 2: identify_center scopes core rules by family.
    assert payload["reaction_type"] == record["reaction_type"] == "nitrone_3_2"

    recovered = candidate_by_role(payload, "active_species")
    assert len(recovered) == 1
    nitrone = recovered[0]

    # STRONG CHECK: content identity with the core graph's active species.
    core_graph = load("core_graph_direct_nitrone.json")
    core_active = next(
        item for item in core_graph["species"] if item["role"] == "active_species"
    )
    assert nitrone["species_id"] == core_active["species_id"]
    assert nitrone["smiles"] == core_active["smiles"]
    assert nitrone["formula"] == core_active["formula"]
    assert nitrone["charge"] == core_active["charge"]
    assert nitrone["multiplicity"] == core_active["multiplicity"]

    # Water byproduct is retained and identified.
    byproducts = candidate_by_role(payload, "byproduct")
    assert len(byproducts) == 1
    water = byproducts[0]
    assert water["formula"] == "H2O"
    assert water["smiles"] == "O"
    assert payload["recovery"]["leaving_species"][0]["species_id"] == water["species_id"]

    # Precursor provenance retained: the hydroxylamine + aldehyde are the
    # precursors of the recovered nitrone, and every product atom traces back.
    record_components = [
        inspection_payload["components"][index]
        for index in range(len(inspection_payload["components"]))
    ]
    precursor_ids = {
        item["species_id"]
        for item in record_components
        if item["role"] == "precursor"
    }
    assert set(nitrone["precursor_ids"]) == precursor_ids
    assert len(nitrone["precursor_ids"]) == 2
    provenance = nitrone["extras"]["atom_provenance"]
    assert len(provenance) == len(nitrone["atom_uids"]) == 10
    for atom_uid in provenance.values():
        parsed = models.AtomUID.parse(atom_uid)
        assert parsed.species_id in precursor_ids
    assert payload["recovery"]["atom_provenance"][nitrone["species_id"]] == provenance
    assert payload["recovery"]["steps"], "recovery must record the condensation edits"
    step_ops = {str(item.get("op")) for item in payload["recovery"]["steps"]}
    assert {"form", "break", "proton_transfer", "change_charge"} <= step_ops

    # Rule bookkeeping is explicit and versioned.
    rule_refs = {item["rule_id"]: item for item in payload["rules"]}
    assert "nitrone_condensation" in rule_refs
    assert rule_refs["nitrone_condensation"]["version"] == "1.0.0"
    assert rule_refs["nitrone_condensation"]["content_hash"].startswith("sha256:")
    assert payload["recovery"]["rule_id"] == "nitrone_condensation"
    assert payload["recovery"]["rule_content_hash"] == rule_refs["nitrone_condensation"][
        "content_hash"
    ]

    # EXPLAIN carries the observed endpoint verbatim; PREDICT carries no result.
    assert payload["observed"] == record["observed"]
    if mode == "explain":
        products = candidate_by_role(payload, "product")
        assert len(products) == 1
        assert products[0]["species_id"] == record["observed"]["product_id"]
        assert products[0]["smiles"] == record["observed"]["product_smiles"]
    else:
        assert candidate_by_role(payload, "product") == []

    assert payload["role_assignments"]["active_species"] == [nitrone["species_id"]]
    assert payload["role_assignments"]["dipolarophile"] == ["sp_132860eeec41"]


# ---------------------------------------------------------------------------
# 4. DIRECT transform reproduces the frozen Wave-0 candidates fixture
# ---------------------------------------------------------------------------


def test_direct_transform_reproduces_frozen_candidates() -> None:
    frozen = load("species_candidates_direct.json")
    record = load("record_direct_predict.json")
    payload = api.transform_species(record, mode="predict")

    models.validate_species_candidates(payload)
    assert payload["status"] == "READY"
    assert payload["activation_mode"] == "DIRECT"
    assert payload["reaction_type"] == record["reaction_type"] == "nitrone_3_2"
    # Order-insensitive species identity + role assignments.
    assert {item["species_id"] for item in payload["candidates"]} == {
        item["species_id"] for item in frozen["candidates"]
    }
    assert payload["role_assignments"] == frozen["role_assignments"]
    # Recovered candidates are content-identical to the frozen fixture payloads.
    assert payload["candidates"] == frozen["candidates"]
    # Candidate id is content-derived and matches the frozen artifact.
    assert payload["candidates_id"] == frozen["candidates_id"]
    assert payload["recovery"]["rule_id"] == "direct_active_species"
    assert payload["observed"] == {}


def test_direct_explain_transform_carries_product() -> None:
    record = load("record_direct_explain.json")
    payload = api.transform_species(record, mode="explain")

    models.validate_species_candidates(payload)
    assert payload["status"] == "READY"
    assert payload["observed"] == record["observed"]
    products = candidate_by_role(payload, "product")
    assert len(products) == 1
    assert products[0]["species_id"] == "sp_90effaabd8e4"
    assert products[0]["smiles"] == record["observed"]["product_smiles"]
    assert payload["role_assignments"]["product"] == ["sp_90effaabd8e4"]


# ---------------------------------------------------------------------------
# 5. negative and failure-injection cases
# ---------------------------------------------------------------------------


def test_unmatched_precursor_stays_diagnosed_without_a_guess() -> None:
    record = copy.deepcopy(load("record_condensation_predict.json"))
    # Replace the aldehyde by a ketone: outside the registered condensation scope.
    record["compounds"][1]["smiles"] = "CC(=O)c1ccccc1"
    record["compounds"][1]["formula"] = "C8H8O"

    inspection_payload = api.inspect_reaction(record, mode="predict")
    assert inspection_payload["status"] in ("NEEDS_COMPLETION", "UNSUPPORTED")

    payload = api.transform_species(record, mode="predict")
    models.validate_species_candidates(payload)
    assert payload["status"] in ("NEEDS_COMPLETION", "UNSUPPORTED")
    codes = diagnostic_codes(payload)
    assert models.DIAG_NO_COMPATIBLE_RULE in codes or models.DIAG_MISSING_ROLE in codes
    # No active species and no byproduct may be invented from a failed match.
    assert candidate_by_role(payload, "active_species") == []
    assert candidate_by_role(payload, "byproduct") == []
    assert payload["coverage"]["complete"] is False


def test_predict_record_rejects_injected_observed_chemistry() -> None:
    record = copy.deepcopy(load("record_direct_predict.json"))
    record["observed"] = {"product_smiles": "CN1OCCC1c1ccccc1"}
    with pytest.raises(contracts.ContractError):
        api.inspect_reaction(record, mode="predict")
    with pytest.raises(contracts.ContractError):
        api.transform_species(record, mode="predict")

    # A record without an explicit mode field is treated as PREDICT as well.
    record = copy.deepcopy(load("record_direct_predict.json"))
    record.pop("mode")
    record["observed"] = {"product_smiles": "CN1OCCC1c1ccccc1"}
    with pytest.raises(contracts.ContractError):
        api.inspect_reaction(record, mode="predict")


def test_malformed_smiles_is_invalid_not_ready() -> None:
    record = copy.deepcopy(load("record_direct_predict.json"))
    record["compounds"][0]["smiles"] = "C[N+]([O-])=C1CC("
    record["compounds"][0].pop("formula", None)

    inspection_payload = api.inspect_reaction(record, mode="predict")
    assert inspection_payload["status"] == "INVALID"
    assert models.DIAG_INVALID_STRUCTURE in diagnostic_codes(inspection_payload)

    try:
        payload = api.transform_species(record, mode="predict")
    except contracts.ContractError:
        return  # a contract error is an accepted negative outcome
    models.validate_species_candidates(payload)
    assert payload["status"] != "READY"


def test_condensation_ambiguity_reports_alternatives() -> None:
    record = {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": "condensation_ambiguous_001",
        "reaction_type": "nitrone_3_2",
        "activation_mode": "CONDENSATION",
        "compounds": [
            {"role": "precursor", "smiles": "CNO", "formula": "CH5NO"},
            {"role": "precursor", "smiles": "O=Cc1ccccc1", "formula": "C7H6O"},
            {"role": "precursor", "smiles": "Cc1ccc(C=O)cc1", "formula": "C8H8O"},
            {"role": "dipolarophile", "smiles": "C=C", "formula": "C2H4"},
        ],
        "mode": "predict",
        "observed": {},
    }
    inspection_payload = api.inspect_reaction(record, mode="predict")
    assert inspection_payload["status"] in ("NEEDS_COMPLETION", "REVIEW_REQUIRED")
    assert inspection_payload["roles"]["ambiguous"] is True
    assert models.DIAG_MULTIPLE_CANDIDATES in diagnostic_codes(inspection_payload)

    payload = api.transform_species(record, mode="predict")
    models.validate_species_candidates(payload)
    assert payload["status"] == "REVIEW_REQUIRED"
    assert len(payload["alternatives"]) == 1
    assert payload["alternatives"][0]["kind"] == "precursor_pairing"
    assert models.DIAG_MULTIPLE_CANDIDATES in diagnostic_codes(payload)


# ---------------------------------------------------------------------------
# 6. bounded oxidation recovery and registered-but-unsupported postprocessing
# ---------------------------------------------------------------------------


def oxidation_record(*, conditions: dict) -> dict:
    return {
        "schema_version": models.SCHEMA_RECORD,
        "record_id": "oxidation_001",
        "reaction_type": "nitrone_3_2",
        "activation_mode": "OXIDATION",
        "compounds": [
            {"role": "precursor", "smiles": "CNO", "formula": "CH5NO", "charge": 0, "multiplicity": 1},
            {"role": "dipolarophile", "smiles": "C=C", "formula": "C2H4", "charge": 0, "multiplicity": 1},
        ],
        "conditions": conditions,
        "mode": "predict",
        "observed": {},
    }


def test_oxidation_recovery_requires_a_declared_oxidant() -> None:
    positive = oxidation_record(conditions={"oxidant": "MnO2"})
    inspection_payload = api.inspect_reaction(positive, mode="predict")
    assert inspection_payload["status"] == "NEEDS_COMPLETION"
    assert inspection_payload["candidate_rule_ids"] == ["nitrone_oxidation"]
    assert models.DIAG_MISSING_ACTIVE_SPECIES in diagnostic_codes(inspection_payload)

    payload = api.transform_species(positive, mode="predict")
    models.validate_species_candidates(payload)
    assert payload["status"] == "READY"
    nitrone = candidate_by_role(payload, "active_species")
    assert len(nitrone) == 1
    assert nitrone[0]["precursor_ids"] == [
        item["species_id"]
        for item in inspection_payload["components"]
        if item["role"] == "precursor"
    ]
    assert payload["recovery"]["bounded_conditions"] == {"oxidant": "MnO2"}
    assert any(
        ref["rule_id"] == "nitrone_oxidation" for ref in payload["rules"]
    )

    negative = oxidation_record(conditions={})
    inspection_payload = api.inspect_reaction(negative, mode="predict")
    assert models.DIAG_SUSPECTED_MISSING_REAGENT in diagnostic_codes(inspection_payload)
    payload = api.transform_species(negative, mode="predict")
    models.validate_species_candidates(payload)
    assert payload["status"] == "NEEDS_COMPLETION"
    assert models.DIAG_SUSPECTED_MISSING_REAGENT in diagnostic_codes(payload)
    assert candidate_by_role(payload, "active_species") == []


def test_postprocessing_rule_is_registered_but_not_executed() -> None:
    record = load("record_condensation_predict.json")
    payload = api.transform_species(
        record, mode="predict", rule_id="nitrone_postprocessing_deprotection"
    )
    models.validate_species_candidates(payload)
    assert payload["status"] == "UNSUPPORTED"
    codes = diagnostic_codes(payload)
    assert models.DIAG_NO_COMPATIBLE_RULE in codes
    assert models.DIAG_UNRECOVERABLE_POSTPROCESSING in codes
    assert payload["alternatives"] == []

    with pytest.raises(contracts.ContractError):
        api.transform_species(record, mode="predict", rule_id="not_a_rule")


# ---------------------------------------------------------------------------
# 7. rule files / loaders
# ---------------------------------------------------------------------------


def test_transform_rules_load_and_describe_their_scope() -> None:
    documents = inspection.load_transform_rules()
    ids = [str(item["rule_id"]) for item in documents]
    assert ids == sorted(ids)
    assert {
        "direct_active_species",
        "nitrone_condensation",
        "nitrone_oxidation",
        "nitrone_postprocessing_deprotection",
        "nitrone_postprocessing_aromatization",
    } <= set(ids)
    for document in documents:
        assert document["kind"] == "transform"
        assert document["schema_version"] == models.SCHEMA_RULE
        content = document["content"]
        assert content["stage"] in ("activation", "postprocessing")
        assert content["reaction_type"] in models.REACTION_TYPES
        assert content["executor"] in inspection.TRANSFORM_EXECUTORS
        assert content["preconditions"]
        assert content["applicability"]["counterexamples"] is not None
        assert isinstance(content["verified"], bool)
        assert content["verified_scope"]
        ref = rules.rule_ref(document)
        assert ref["content_hash"].startswith("sha256:")

    condensation = next(
        item for item in documents if item["rule_id"] == "nitrone_condensation"
    )
    content = condensation["content"]
    assert content["activation_mode"] == "CONDENSATION"
    assert content["verified"] is True
    kinds = [item["kind"] for item in content["precursor_patterns"]]
    assert kinds == ["hydroxylamine", "aldehyde"]
    assert content["product_pattern"]["smarts"] == "[N+]([O-])=[C]"
    assert content["leaving_species"][0]["formula"] == "H2O"

    # The frozen envelope loader accepts the two family-bundle files.
    raw_documents = rules.load_rule_dir(rules.default_rules_dir(), kind="transform")
    assert {Path(str(item["path"])).name for item in raw_documents} >= {
        "activation.yaml",
        "postprocessing.yaml",
    }


def test_rule_directory_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    single_rule = tmp_path / "single.yaml"
    single_rule.write_text(
        "\n".join(
            [
                "schema_version: rph_p_rule.v1",
                "rule_id: custom_condensation",
                "version: 0.2.0",
                "kind: transform",
                "family: condensation",
                "content:",
                "  stage: activation",
                "  family: condensation",
                "  reaction_type: nitrone_3_2",
                "  activation_mode: CONDENSATION",
                "  executor: condensation_water",
                "  requires_roles: [precursor, dipolarophile]",
                "  precursor_patterns:",
                "    - {kind: hydroxylamine, role: precursor, smarts: '[NX3;H1][OX2;H1]', atom_labels: [N, O]}",
                "  product_pattern: {role: active_species, smarts: '[N+]([O-])=[C]', atom_labels: [N, O, C]}",
                "  leaving_species:",
                "    - {name: water, smiles: 'O', formula: H2O, elements: {H: 2, O: 1}}",
                "  preconditions:",
                "    - {code: PRECURSOR, description: registered precursor}",
                "  applicability:",
                "    description: custom test rule",
                "    counterexamples: [ketone precursor]",
                "  verified: false",
                "  verified_scope: unit-test only",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RPH_P_RULES_DIR", str(tmp_path))
    documents = inspection.load_transform_rules()
    assert [item["rule_id"] for item in documents] == ["custom_condensation"]
    assert inspection.rules_directory() == tmp_path


# ---------------------------------------------------------------------------
# 8. validation + determinism + identify_center compatibility contract
# ---------------------------------------------------------------------------


RECORDS = [
    ("record_direct_predict.json", "predict"),
    ("record_direct_explain.json", "explain"),
    ("record_condensation_predict.json", "predict"),
    ("record_condensation_explain.json", "explain"),
]


@pytest.mark.parametrize(("name", "mode"), RECORDS)
def test_outputs_validate_and_are_deterministic(name: str, mode: str) -> None:
    record = load(name)
    first_inspection = api.inspect_reaction(record, mode=mode)
    second_inspection = api.inspect_reaction(record, mode=mode)
    models.validate_inspection(first_inspection)
    assert json.dumps(first_inspection, sort_keys=True) == json.dumps(
        second_inspection, sort_keys=True
    )

    first_candidates = api.transform_species(record, first_inspection, mode=mode)
    second_candidates = api.transform_species(record, second_inspection, mode=mode)
    models.validate_species_candidates(first_candidates)
    assert json.dumps(first_candidates, sort_keys=True) == json.dumps(
        second_candidates, sort_keys=True
    )


def test_transform_output_is_identify_center_compatible() -> None:
    """Contract-only check: ``identify_center`` (workstream A) is not imported."""

    record = load("record_condensation_explain.json")
    payload = api.transform_species(record, mode="explain")
    models.validate_species_candidates(payload)
    assert payload["reaction_type"] == record["reaction_type"]

    # identify_center consumes active_species + dipolarophile candidates and the
    # verbatim observed endpoint.
    active = candidate_by_role(payload, "active_species")
    dipolarophile = candidate_by_role(payload, "dipolarophile")
    product = candidate_by_role(payload, "product")
    assert len(active) == 1 and len(dipolarophile) == 1 and len(product) == 1
    assert payload["observed"]["product_smiles"] == product[0]["smiles"]
    assert payload["observed"]["product_id"] == product[0]["species_id"]

    # AtomUIDs are well-formed and belong to their species (compat projection
    # requirement: endpoints must resolve through atom_maps).
    for species in payload["candidates"]:
        assert species["species_id"]
        assert species["atom_uids"], species["species_id"]
        for uid in species["atom_uids"]:
            assert models.AtomUID.parse(uid).species_id == species["species_id"]
        if species["role"] in ("active_species", "dipolarophile", "product"):
            assert len(species["atom_maps"]) == len(species["atom_uids"])
            assert all(item is not None for item in species["atom_maps"])

    # The recovered nitrone is the same content identity as the Wave-0 core graph.
    core_active = next(
        item
        for item in load("core_graph_direct_nitrone.json")["species"]
        if item["role"] == "active_species"
    )
    assert active[0]["species_id"] == core_active["species_id"]
    assert models.species_id_for(
        active[0]["smiles"],
        active[0]["charge"],
        active[0]["multiplicity"],
    ) == active[0]["species_id"]


# ---------------------------------------------------------------------------
# 9. fixture-manifest alignment (frozen Wave-0 expectations)
# ---------------------------------------------------------------------------


def test_inspection_matches_frozen_fixture_expectations() -> None:
    fixtures = fixture_manifest()["fixtures"]
    for name in (
        "record_direct_predict.json",
        "record_direct_explain.json",
        "record_condensation_predict.json",
        "record_condensation_explain.json",
    ):
        entry = fixtures[name]
        record = load(name)
        mode = entry["mode"]
        payload = api.inspect_reaction(record, mode=mode)
        assert payload["status"] == entry["expected_status"], name
        codes = set(diagnostic_codes(payload))
        for expected in entry.get("expected_diagnostics") or []:
            assert expected in codes, (name, expected)
