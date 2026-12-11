"""R3-2 S2-1: PREDICT white-list input, E -> P record builder and B-1/B-2.

Covers the rule-B1/B2 contract of the E layer (design sections 3 B1/B2 and 6.4):

* ``rph_e.mapping.predict_input`` builds a deterministic ``predict_input.v1``
  from a native V2 reaction using **only** the white-listed fields: reaction
  type, reported reactant/catalyst/reagent/solvent/additive structures and their
  declared identity (charge/multiplicity, nullable).  Experimental conditions are
  not admitted (decision D-014).
* Any non-white-listed key raises ``PredictInputLeakage`` with the stable code
  ``predict_input_leakage`` (negative case B-2).
* Editing the real product, the yield or the evidence does not change the
  PREDICT input digest, the built record or the automatically projected
  ``reaction_graph.v1`` / ``projection_receipt.v1`` (negative case B-1).
* ``rph_e.mapping.record_builder`` builds ``rph_p_record.v1`` records: EXPLAIN
  keeps ``observed``, PREDICT never carries it, and a row without reported
  structures becomes an ``unresolved`` entry (``no_structures``, decision D-028)
  without aborting the batch.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts as v5contracts
from rph_core.v5.mechanism.minimal import api, models
from rph_core.v5.planning import api as planning

from rph_e import contracts as econtracts
from rph_e.mapping import record_builder
from rph_e.mapping.predict_input import (
    PREDICT_INPUT_SCHEMA,
    PredictInputLeakage,
    build_predict_input,
    predict_input_digest,
    predict_participants_from_reaction,
    reaction_to_predict_input,
)

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"

NITRONE_SMILES = "C[N+]([O-])=Cc1ccccc1"
ETHENE_SMILES = "C=C"
PRODUCT_SMILES = "CN1OCCC1c1ccccc1"


def nitrone_reaction() -> dict:
    """A native V2 shaped verified reaction with the answer fields filled in."""

    return {
        "project_id": "proj_r32",
        "paper_id": "paper_r32",
        "reaction_id": "rx.proj_r32.paper_r32.exp_001",
        "schema_version": "2.0.0",
        "status": "verified",
        "reactants": [
            {
                "participant_id": "pt_nitrone",
                "role": "substrate",
                "label": "nitrone",
                "p_role": "active_species",
                "structure": {
                    "state": "reported",
                    "value": {"canonical_smiles": NITRONE_SMILES},
                },
            }
        ],
        "reagents": [
            {
                "participant_id": "pt_ethene",
                "role": "reagent",
                "label": "ethene",
                "p_role": "dipolarophile",
                "structure": {
                    "state": "reported",
                    "value": {"canonical_smiles": ETHENE_SMILES},
                },
            }
        ],
        "products": [
            {
                "participant_id": "pt_product",
                "role": "product",
                "label": "cycloadduct",
                "structure": {
                    "state": "reported",
                    "value": {"canonical_smiles": PRODUCT_SMILES},
                },
            }
        ],
        "conditions": {
            "temperature": {
                "state": "reported",
                "value": {"raw": "25", "operator": "=", "value": 25, "unit": "C"},
            },
            "solvents": {"state": "reported", "value": [{"name": "CH2Cl2"}]},
        },
        "outcomes": [
            {
                "outcome_id": "out_001",
                "yield": {
                    "state": "reported",
                    "value": {"measure": {"raw": "88%", "operator": "=", "value": 88, "unit": "%"}},
                },
                "selectivity": {
                    "state": "reported",
                    "value": [{"kind": "ee", "percent": 99}],
                },
            }
        ],
        "evidence": [
            {"evidence_id": "ev_001", "quote": "88% yield, dr 95:5 (the answer)"}
        ],
        "template_ref": "tpl_aligned_to_real_product",
        "last_decision": {"event_id": "evt_1", "note": "approved the real product"},
    }


def _answer_edited(reaction: dict) -> dict:
    """Same reaction with the real product / yield / evidence / conditions edited."""

    edited = copy.deepcopy(reaction)
    edited["products"][0]["structure"]["value"]["canonical_smiles"] = "CC(=O)O"
    edited["outcomes"][0]["yield"]["value"]["measure"] = {
        "raw": "5%",
        "operator": "=",
        "value": 5,
        "unit": "%",
    }
    edited["outcomes"][0]["selectivity"]["value"] = [{"kind": "ee", "percent": 12}]
    edited["evidence"][0]["quote"] = "completely different text"
    edited["conditions"]["temperature"]["value"]["value"] = 80
    edited["conditions"]["solvents"] = {"state": "reported", "value": [{"name": "toluene"}]}
    edited["template_ref"] = "tpl_aligned_to_a_different_product"
    edited["last_decision"] = {"event_id": "evt_2", "note": "rejected"}
    return edited


@pytest.fixture(scope="module")
def reaction() -> dict:
    return nitrone_reaction()


# --------------------------------------------------------------------------- #
# PredictInput white list (B-1 / B-2)
# --------------------------------------------------------------------------- #


def test_predict_input_keeps_only_whitelisted_fields(reaction):
    predict_input = reaction_to_predict_input(reaction)
    assert predict_input["schema_version"] == PREDICT_INPUT_SCHEMA
    assert predict_input["reaction_type"] == "nitrone_3_2"
    assert [item["role"] for item in predict_input["participants"]] == [
        "substrate",
        "reagent",
    ]
    assert [item["p_role"] for item in predict_input["participants"]] == [
        "active_species",
        "dipolarophile",
    ]
    assert [item["smiles"] for item in predict_input["participants"]] == [
        NITRONE_SMILES,
        ETHENE_SMILES,
    ]
    # Native V2 rows declare no electronic state -> explicit null, never 0/1.
    assert [item["charge"] for item in predict_input["participants"]] == [None, None]
    assert [item["multiplicity"] for item in predict_input["participants"]] == [None, None]
    assert predict_input["hash_algorithm"] == econtracts.HASH_ALGORITHM
    # Nothing answer-bearing may appear anywhere in the object.
    serialized = json.dumps(predict_input, ensure_ascii=False)
    for forbidden in ("88", "product", "yield", "evidence", "temperature", "solvent"):
        assert forbidden not in serialized


def test_predict_input_digest_ignores_the_real_answer(reaction):
    base = reaction_to_predict_input(reaction)
    edited = reaction_to_predict_input(_answer_edited(reaction))
    assert edited == base
    assert edited["input_digest"] == base["input_digest"]
    assert predict_input_digest(base) == base["input_digest"]


def test_predict_input_digest_changes_with_input_chemistry(reaction):
    base = reaction_to_predict_input(reaction)
    changed = copy.deepcopy(reaction)
    changed["reactants"][0]["structure"]["value"]["canonical_smiles"] = "CC[N+]([O-])=Cc1ccccc1"
    assert reaction_to_predict_input(changed)["input_digest"] != base["input_digest"]
    # An unresolved (not reported) structure cannot enter the white list and is
    # simply absent; it never contributes an invented structure.
    unresolved = copy.deepcopy(reaction)
    unresolved["reagents"][0]["structure"] = {"state": "unresolved", "value": None}
    assert predict_input_digest(reaction_to_predict_input(unresolved)) != base["input_digest"]


def test_predict_input_digest_is_deterministic(reaction):
    first = reaction_to_predict_input(reaction)
    second = reaction_to_predict_input(copy.deepcopy(reaction))
    assert first == second
    assert len(first["input_digest"]) == 64


@pytest.mark.parametrize(
    "key",
    [
        "outcome",
        "outcomes",
        "yield",
        "selectivity",
        "evidence",
        "source_crops",
        "template_ref",
        "proposal",
        "proposals",
        "review",
        "review_notes",
        "conditions",
        "temperature",
        "solvents",
        "atom_maps",
        "products",
        "byproducts",
        "notes",
    ],
)
def test_predict_input_rejects_non_whitelisted_keys(reaction, key):
    payload = {
        "reaction_type": "nitrone_3_2",
        "participants": [
            {"role": "substrate", "smiles": NITRONE_SMILES, "p_role": "active_species"}
        ],
        key: "the answer",
    }
    with pytest.raises(PredictInputLeakage) as error:
        build_predict_input(payload)
    assert error.value.code == "predict_input_leakage"
    assert isinstance(error.value, econtracts.ContractError)


def test_predict_input_rejects_product_participants():
    for role in ("product", "byproduct"):
        with pytest.raises(PredictInputLeakage) as error:
            build_predict_input(
                {
                    "reaction_type": "nitrone_3_2",
                    "participants": [{"role": role, "smiles": PRODUCT_SMILES}],
                }
            )
        assert error.value.code == "predict_input_leakage"


def test_predict_input_rejects_participant_level_leakage():
    with pytest.raises(PredictInputLeakage) as error:
        build_predict_input(
            {
                "reaction_type": "nitrone_3_2",
                "participants": [
                    {
                        "role": "substrate",
                        "smiles": NITRONE_SMILES,
                        "atom_maps": [1, 2, 3],
                    }
                ],
            }
        )
    assert error.value.code == "predict_input_leakage"
    assert "atom mappings" in str(error.value)


def test_predict_input_requires_a_whitelisted_role_and_structure():
    with pytest.raises(PredictInputLeakage):
        build_predict_input(
            {
                "reaction_type": "nitrone_3_2",
                "participants": [{"role": "other", "smiles": ETHENE_SMILES}],
            }
        )
    with pytest.raises(econtracts.ContractError):
        build_predict_input(
            {"reaction_type": "nitrone_3_2", "participants": [{"role": "substrate"}]}
        )


def test_predict_participants_skip_unresolved_structures_from_fixture():
    fixture = econtracts.load_fixture("synthetic-main-si.reactions")
    participants = predict_participants_from_reaction(fixture["reactions"][0])
    assert [item["role"] for item in participants] == ["substrate"]
    assert participants[0]["smiles"] == "C[C@H](N)C(=O)O"


# --------------------------------------------------------------------------- #
# record_builder: PREDICT never carries the answer, EXPLAIN does (6.4)
# --------------------------------------------------------------------------- #


def test_predict_record_is_validated_and_carries_no_answer(reaction):
    record = record_builder.build_record(reaction, mode="predict")
    assert not record_builder.is_unresolved(record)
    models.validate_record(record)
    assert record["mode"] == "predict"
    assert record["observed"] == {}
    assert record["conditions"] == {}
    assert {compound["role"] for compound in record["compounds"]} == {
        "active_species",
        "dipolarophile",
    }
    assert all(compound["charge"] is None for compound in record["compounds"])
    serialized = json.dumps(record, ensure_ascii=False)
    for forbidden in ("88", "yield", "Product", "evidence"):
        assert forbidden not in serialized
    # The record carries the white-list digest as its rule-B2 derivation.
    predict_input = reaction_to_predict_input(reaction)
    assert record["derivation"] == {
        "research_mode": "predict",
        "input_digest": predict_input["input_digest"],
    }


def test_explain_record_carries_the_observed_answer(reaction):
    record = record_builder.build_record(reaction, mode="explain")
    models.validate_record(record)
    assert record["observed"]["product_smiles"] == PRODUCT_SMILES
    assert record["observed"]["yield"]["raw"] == "88%"
    assert record["derivation"]["research_mode"] == "explain"
    assert record["derivation"]["source_reaction_id"] == reaction["reaction_id"]
    # The E layer tags digests with ``hash_algorithm``; the bare digest is the
    # RFC 8785/SHA-256 hex (the same family as the PREDICT input digest).
    assert len(record["derivation"]["input_digest"]) == 64
    # The explain input digest *does* depend on the answer.
    edited = record_builder.build_record(_answer_edited(reaction), mode="explain")
    assert edited["derivation"]["input_digest"] != record["derivation"]["input_digest"]


def test_predict_record_id_is_deterministic_and_answer_independent(reaction):
    first = record_builder.build_record(reaction, mode="predict")
    second = record_builder.build_record(copy.deepcopy(reaction), mode="predict")
    edited = record_builder.build_record(_answer_edited(reaction), mode="predict")
    assert first["record_id"] == second["record_id"] == edited["record_id"]
    assert first["record_id"].startswith("e2p_")


def test_declared_p_roles_are_projected_verbatim_in_both_modes(reaction):
    # The native V2 schema cannot express the P-side active-species/dipolarophile
    # distinction; an explicit ``p_role`` declaration is projected, never guessed.
    predict = record_builder.build_record(reaction, mode="predict")
    explain = record_builder.build_record(reaction, mode="explain")
    assert {compound["role"] for compound in predict["compounds"]} == {
        "active_species",
        "dipolarophile",
    }
    assert {compound["role"] for compound in explain["compounds"]} >= {
        "active_species",
        "dipolarophile",
        "product",
    }


def test_without_a_declared_p_role_the_frozen_default_mapping_is_used(reaction):
    reaction = copy.deepcopy(reaction)
    for group in ("reactants", "reagents"):
        for participant in reaction[group]:
            participant.pop("p_role", None)
    record = record_builder.build_record(reaction, mode="predict")
    assert {compound["role"] for compound in record["compounds"]} == {
        "precursor",
        "spectator",
    }


def test_explain_projection_carries_the_source_reaction_id(tmp_path, reaction):
    record = record_builder.build_record(reaction, mode="explain")
    assert record["derivation"]["source_reaction_id"] == reaction["reaction_id"]
    out = tmp_path / "explain"
    result = api.run_record(record, mode="explain", out_dir=out)
    assert result["projection"]["status"] == "projected"
    graph = json.loads((out / models.FILE_REACTION_GRAPH).read_text(encoding="utf-8"))
    assert graph["derivation"]["research_mode"] == "explain"
    assert graph["derivation"]["source_reaction_id"] == reaction["reaction_id"]
    assert graph["derivation"]["input_digest"] == record["derivation"]["input_digest"]


# --------------------------------------------------------------------------- #
# D-028: structure-less rows become unresolved, the batch never aborts
# --------------------------------------------------------------------------- #


def _no_structure_reaction(reaction_id: str = "rx_no_structures") -> dict:
    return {
        "reaction_id": reaction_id,
        "status": "verified",
        "reactants": [
            {
                "participant_id": "pt_unresolved",
                "role": "substrate",
                "structure": {"state": "unresolved", "value": None},
            }
        ],
        "reagents": [],
        "products": [],
        "conditions": {},
        "outcomes": [],
    }


def test_structure_less_row_becomes_unresolved_not_an_exception():
    for mode in ("predict", "explain"):
        entry = record_builder.build_record(_no_structure_reaction(), mode=mode)
        assert record_builder.is_unresolved(entry)
        assert entry["reason"] == record_builder.REASON_NO_STRUCTURES
        assert entry["status"] == "unresolved"
        assert entry["source_reaction_id"] == "rx_no_structures"
        assert "message" in entry


def test_batch_keeps_good_rows_and_reports_unresolved_ones(reaction):
    batch = record_builder.build_record_batch(
        [reaction, _no_structure_reaction(), {"reaction_id": "rx_pending", "status": "pending"}],
        mode="predict",
    )
    assert batch["counts"] == {"records": 1, "unresolved": 2, "total": 3}
    assert [record["record_id"] for record in batch["records"]] == [
        record_builder.build_record(reaction, mode="predict")["record_id"]
    ]
    reasons = {entry["reason"] for entry in batch["unresolved"]}
    assert reasons == {"no_structures", "not_verified"}
    # The batch result is deterministic.
    again = record_builder.build_record_batch(
        [reaction, _no_structure_reaction(), {"reaction_id": "rx_pending", "status": "pending"}],
        mode="predict",
    )
    assert again == batch


# --------------------------------------------------------------------------- #
# B-2 on the P side: validate_record enforces the same white list
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("yield", 88),
        ("outcome", {"yield": 88}),
        ("products", [{"role": "product", "smiles": PRODUCT_SMILES}]),
        ("evidence", [{"quote": "the answer"}]),
        ("template_ref", "tpl_real_product"),
        ("proposals", [{"id": "p1"}]),
        ("review_notes", "approved"),
        ("atom_maps", [1, 2, 3]),
    ],
)
def test_p_side_validate_record_rejects_leakage(reaction, key, value):
    record = record_builder.build_record(reaction, mode="predict")
    tampered = copy.deepcopy(record)
    tampered[key] = value
    with pytest.raises(models.PredictInputLeakage) as error:
        models.validate_record(tampered)
    assert error.value.code == "predict_input_leakage"
    assert isinstance(error.value, v5contracts.ContractError)


def test_p_side_validate_record_rejects_product_compound_and_observed(reaction):
    record = record_builder.build_record(reaction, mode="predict")
    with_product = copy.deepcopy(record)
    with_product["compounds"].append({"role": "product", "smiles": PRODUCT_SMILES})
    with pytest.raises(models.PredictInputLeakage):
        models.validate_record(with_product)

    with_observed = copy.deepcopy(record)
    with_observed["observed"] = {"product_smiles": PRODUCT_SMILES}
    with pytest.raises(models.PredictInputLeakage) as error:
        models.validate_record(with_observed)
    assert "observed product chemistry" in str(error.value)

    with_atom_maps = copy.deepcopy(record)
    with_atom_maps["compounds"][0]["atom_maps"] = [1, 2, 3]
    with pytest.raises(models.PredictInputLeakage):
        models.validate_record(with_atom_maps)


def test_p_side_validate_record_checks_the_derivation_block(reaction):
    record = record_builder.build_record(reaction, mode="predict")
    wrong_mode = copy.deepcopy(record)
    wrong_mode["derivation"]["research_mode"] = "explain"
    with pytest.raises(v5contracts.ContractError):
        models.validate_record(wrong_mode)
    missing_digest = copy.deepcopy(record)
    missing_digest["derivation"] = {"research_mode": "predict"}
    with pytest.raises(v5contracts.ContractError):
        models.validate_record(missing_digest)
    # EXPLAIN derivation must name the source reaction (rule B2).
    explain = record_builder.build_record(reaction, mode="explain")
    explain["derivation"].pop("source_reaction_id")
    with pytest.raises(v5contracts.ContractError):
        models.validate_record(explain)


# --------------------------------------------------------------------------- #
# B-1 end to end: same PREDICT record -> same projected graph and plan
# --------------------------------------------------------------------------- #


def _read(path: Path) -> bytes:
    return path.read_bytes()


def test_b1_projected_graph_and_plan_are_answer_independent(tmp_path, reaction):
    base = reaction_to_predict_input(reaction)
    edited = reaction_to_predict_input(_answer_edited(reaction))
    assert edited["input_digest"] == base["input_digest"]

    record_a = record_builder.build_record(reaction, mode="predict")
    record_b = record_builder.build_record(_answer_edited(reaction), mode="predict")
    assert record_a == record_b

    out_a = tmp_path / "run_a"
    out_b = tmp_path / "run_b"
    result_a = api.run_record(record_a, mode="predict", out_dir=out_a)
    result_b = api.run_record(record_b, mode="predict", out_dir=out_b)
    assert result_a["projection"]["status"] == "projected"
    assert result_b["projection"]["status"] == "projected"

    graph_a = json.loads((out_a / models.FILE_REACTION_GRAPH).read_text(encoding="utf-8"))
    graph_b = json.loads(_read(out_b / models.FILE_REACTION_GRAPH).decode("utf-8"))
    assert graph_a == graph_b
    assert graph_a["derivation"] == {
        "research_mode": "predict",
        "input_digest": base["input_digest"],
    }
    assert (
        _read(out_a / models.FILE_PROJECTION_RECEIPT)
        == _read(out_b / models.FILE_PROJECTION_RECEIPT)
    )

    profile = planning.load_profile("L2")
    plan_a = planning.plan_jobs(graph_a, profile)
    plan_b = planning.plan_jobs(graph_b, profile)
    assert [item["job_key"] for item in plan_a] == [item["job_key"] for item in plan_b]
    assert plan_a


def test_run_record_writes_deterministic_projection_receipt(tmp_path, reaction):
    record = record_builder.build_record(reaction, mode="predict")
    first = tmp_path / "first"
    second = tmp_path / "second"
    api.run_record(record, mode="predict", out_dir=first)
    api.run_record(record, mode="predict", out_dir=second)

    receipt_bytes = (first / models.FILE_PROJECTION_RECEIPT).read_bytes()
    assert receipt_bytes == (second / models.FILE_PROJECTION_RECEIPT).read_bytes()
    receipt = json.loads(receipt_bytes.decode("utf-8"))
    models.validate_projection_receipt(receipt)
    assert receipt["research_mode"] == "predict"
    assert receipt["input_digest"] == record["derivation"]["input_digest"]
    assert receipt["mechanism_review_status"] == "machine_candidate"
    assert receipt["reaction_graph_file"] == models.FILE_REACTION_GRAPH
    # No timestamp / run id may leak into the deterministic receipt (risk R8).
    serialized = json.dumps(receipt).lower()
    for forbidden in ("created", "timestamp", "utc", "run_id"):
        assert forbidden not in serialized


def test_projection_is_unresolved_when_the_pipeline_is_not_ready(tmp_path):
    record = json.loads((FIXTURES / "record_direct_predict.json").read_text(encoding="utf-8"))
    broken = copy.deepcopy(record)
    broken["compounds"][0]["smiles"] = "C[N+]([O-])=C1CC("
    broken["compounds"][0].pop("formula", None)
    out = tmp_path / "broken"
    result = api.run_record(broken, mode="predict", out_dir=out)
    assert result["status"] != "READY"
    assert result["projection"]["status"] == "unresolved"
    assert "core graph status" in result["projection"]["reason"]
    projection_unresolved = [
        item for item in result["unresolved"] if item.get("tool") == "projection"
    ]
    assert projection_unresolved and projection_unresolved[0]["reason"]
    assert not (out / models.FILE_REACTION_GRAPH).exists()
    assert not (out / models.FILE_PROJECTION_RECEIPT).exists()


def test_projection_is_unresolved_when_validation_does_not_match(tmp_path, reaction, monkeypatch):
    record = record_builder.build_record(reaction, mode="predict")
    real_validate = api.validate_reaction

    def mismatched_validate(graph):
        report = real_validate(graph)
        report["graph_hash"] = "sha256:" + "0" * 64
        return report

    monkeypatch.setattr(api, "validate_reaction", mismatched_validate)
    out = tmp_path / "mismatch"
    result = api.run_record(record, mode="predict", out_dir=out)
    assert result["projection"]["status"] == "unresolved"
    assert "graph_hash" in result["projection"]["reason"]
    assert not (out / models.FILE_REACTION_GRAPH).exists()


# --------------------------------------------------------------------------- #
# R3-2c: round-4 declarations (D-040 electronic_state / D-051 standard_states)
# --------------------------------------------------------------------------- #


def _declared_reaction(
    *,
    active_state: dict | None = None,
    dipolarophile_state: dict | None = None,
    product_state: dict | None = None,
    standard_states: dict | None = None,
) -> dict:
    """``nitrone_reaction`` with the additive R4-1e declaration fields filled in."""

    declared = copy.deepcopy(nitrone_reaction())
    declarations = (
        (declared["reactants"][0], active_state),
        (declared["reagents"][0], dipolarophile_state),
        (declared["products"][0], product_state),
    )
    for participant, state in declarations:
        if state is not None:
            participant["electronic_state"] = copy.deepcopy(state)
    if standard_states is not None:
        declared["standard_states"] = copy.deepcopy(standard_states)
    return declared


def _declared_defaults() -> dict:
    return _declared_reaction(
        active_state={"charge": 0, "multiplicity": 1},
        dipolarophile_state={"charge": None, "multiplicity": None},
        product_state={"charge": 0, "multiplicity": 1},
        standard_states={
            "st_forward_1": {
                "state": "solution",
                "concentration_molar": 0.1,
                "declared_by": "reviewer-1",
            }
        },
    )


def test_electronic_state_declaration_is_read_into_predict_input() -> None:
    predict_input = reaction_to_predict_input(_declared_defaults())
    assert predict_input["participants"][0]["charge"] == 0
    assert predict_input["participants"][0]["multiplicity"] == 1
    # A declared null pair stays null (never inferred to 0/1).
    assert predict_input["participants"][1]["charge"] is None
    assert predict_input["participants"][1]["multiplicity"] is None


def test_electronic_state_declaration_changes_the_input_digest() -> None:
    plain = reaction_to_predict_input(nitrone_reaction())
    declared = reaction_to_predict_input(
        _declared_reaction(active_state={"charge": -1, "multiplicity": 2})
    )
    assert declared["input_digest"] != plain["input_digest"]
    record_plain = record_builder.build_record(nitrone_reaction(), mode="predict")
    record_declared = record_builder.build_record(
        _declared_reaction(active_state={"charge": -1, "multiplicity": 2}), mode="predict"
    )
    assert record_declared["record_id"] != record_plain["record_id"]
    assert (
        record_declared["derivation"]["input_digest"]
        == declared["input_digest"]
    )


def test_undeclared_participants_keep_null_or_omitted_identity() -> None:
    plain = nitrone_reaction()
    predict_input = reaction_to_predict_input(plain)
    assert {item["charge"] for item in predict_input["participants"]} == {None}
    assert {item["multiplicity"] for item in predict_input["participants"]} == {None}
    predict_record = record_builder.build_record(plain, mode="predict")
    assert all(compound["charge"] is None for compound in predict_record["compounds"])
    assert all(compound["multiplicity"] is None for compound in predict_record["compounds"])
    explain_record = record_builder.build_record(plain, mode="explain")
    for compound in explain_record["compounds"]:
        assert "charge" not in compound
        assert "multiplicity" not in compound


def test_null_pair_declaration_is_preserved_not_inferred() -> None:
    reaction = _declared_reaction(
        active_state={"charge": None, "multiplicity": None},
        dipolarophile_state={"charge": None, "multiplicity": None},
    )
    predict_input = reaction_to_predict_input(reaction)
    assert [(item["charge"], item["multiplicity"]) for item in predict_input["participants"]] == [
        (None, None),
        (None, None),
    ]
    record = record_builder.build_record(reaction, mode="predict")
    for compound in record["compounds"]:
        assert compound["charge"] is None
        assert compound["multiplicity"] is None


def test_declared_identity_is_projected_into_predict_and_explain_records() -> None:
    reaction = _declared_defaults()
    predict_record = record_builder.build_record(reaction, mode="predict")
    models.validate_record(predict_record)
    by_smiles = {compound["smiles"]: compound for compound in predict_record["compounds"]}
    assert by_smiles[NITRONE_SMILES]["charge"] == 0
    assert by_smiles[NITRONE_SMILES]["multiplicity"] == 1
    assert by_smiles[ETHENE_SMILES]["charge"] is None

    explain_record = record_builder.build_record(reaction, mode="explain")
    models.validate_record(explain_record)
    by_role = {compound["role"]: compound for compound in explain_record["compounds"]}
    assert by_role["active_species"]["charge"] == 0
    assert by_role["active_species"]["multiplicity"] == 1
    assert by_role["product"]["charge"] == 0
    assert by_role["product"]["multiplicity"] == 1
    assert by_role["dipolarophile"]["charge"] is None
    assert "charge" in by_role["dipolarophile"]


def test_standard_states_are_carried_into_record_provenance() -> None:
    reaction = _declared_defaults()
    expected = {
        "st_forward_1": {
            "state": "solution",
            "concentration_molar": 0.1,
            "declared_by": "reviewer-1",
        }
    }
    for mode in ("predict", "explain"):
        record = record_builder.build_record(reaction, mode=mode)
        assert record["provenance"]["standard_states"] == expected
        models.validate_record(record)
        # Deterministic: rebuilding the same input yields the same record.
        assert record_builder.build_record(copy.deepcopy(reaction), mode=mode) == record


def test_no_standard_states_leaves_the_provenance_clean() -> None:
    for mode in ("predict", "explain"):
        record = record_builder.build_record(nitrone_reaction(), mode=mode)
        assert "standard_states" not in record["provenance"]


def test_standard_states_are_sorted_for_determinism() -> None:
    first = _declared_defaults()
    first["standard_states"] = {
        "st_b": {"state": "gas"},
        "st_a": {"state": "solution", "concentration_molar": 1.0},
    }
    second = copy.deepcopy(first)
    second["standard_states"] = {
        "st_a": {"state": "solution", "concentration_molar": 1.0},
        "st_b": {"state": "gas"},
    }
    record_first = record_builder.build_record(first, mode="predict")
    record_second = record_builder.build_record(second, mode="predict")
    assert record_first["provenance"]["standard_states"] == record_second["provenance"]["standard_states"]
    assert list(record_first["provenance"]["standard_states"]) == ["st_a", "st_b"]


@pytest.mark.parametrize(
    "state",
    [
        {"charge": 0},  # the pair is declared together
        {"multiplicity": 1},
        {"charge": 0, "multiplicity": 1, "extra": 1},
        {"charge": 0.0, "multiplicity": 1},
        {"charge": 0, "multiplicity": 0},
        {"charge": 0, "multiplicity": True},
        {"charge": "0", "multiplicity": 1},
        "not-an-object",
    ],
)
def test_malformed_electronic_state_is_rejected(state) -> None:
    reaction = _declared_reaction(active_state=state)
    with pytest.raises(econtracts.ContractError):
        reaction_to_predict_input(reaction)
    with pytest.raises(econtracts.ContractError):
        record_builder.build_record(reaction, mode="predict")


@pytest.mark.parametrize(
    "declaration",
    [
        {},
        {"concentration_molar": 0.1},
        {"state": ""},
        {"state": "solution", "unknown": 1},
        {"state": "solution", "concentration_molar": 0},
        {"state": "solution", "concentration_molar": -1.0},
        {"state": "solution", "concentration_molar": "0.1"},
        {"state": "solution", "declared_by": ""},
        "not-an-object",
    ],
)
def test_malformed_standard_state_is_rejected(declaration) -> None:
    reaction = _declared_reaction(standard_states={"st_bad": declaration})
    with pytest.raises(econtracts.ContractError):
        record_builder.build_record(reaction, mode="predict")
    with pytest.raises(econtracts.ContractError):
        record_builder.build_record(reaction, mode="explain")


def test_conflicting_electronic_states_raise_identity_conflict() -> None:
    conflict = copy.deepcopy(nitrone_reaction())
    conflicting = copy.deepcopy(conflict["reactants"][0])
    conflicting["electronic_state"] = {"charge": 1, "multiplicity": 2}
    conflict["reactants"][0]["electronic_state"] = {"charge": 0, "multiplicity": 1}
    conflict["reactants"].append(conflicting)  # same smiles, different declared state
    with pytest.raises(v5contracts.IdentityConflict) as error:
        reaction_to_predict_input(conflict)
    assert error.value.code == "identity_conflict"
    with pytest.raises(v5contracts.IdentityConflict):
        record_builder.build_record(conflict, mode="explain")


def test_conflict_between_nested_and_flat_identity_is_rejected() -> None:
    reaction = copy.deepcopy(nitrone_reaction())
    participant = reaction["reactants"][0]
    participant["electronic_state"] = {"charge": 0, "multiplicity": 1}
    participant["charge"] = 1  # contradicting flat spelling
    participant["multiplicity"] = 1
    with pytest.raises(v5contracts.IdentityConflict) as error:
        reaction_to_predict_input(reaction)
    assert error.value.code == "identity_conflict"


def test_batch_reports_identity_conflict_without_aborting() -> None:
    conflict = copy.deepcopy(nitrone_reaction())
    clashing = copy.deepcopy(conflict["reactants"][0])
    clashing["electronic_state"] = {"charge": 1, "multiplicity": 2}
    conflict["reactants"][0]["electronic_state"] = {"charge": 0, "multiplicity": 1}
    conflict["reactants"].append(clashing)
    batch = record_builder.build_record_batch(
        [conflict, nitrone_reaction()], mode="predict"
    )
    assert batch["counts"] == {"records": 1, "unresolved": 1, "total": 2}
    assert batch["unresolved"][0]["reason"] == record_builder.REASON_IDENTITY_CONFLICT
    assert batch["records"][0]["record_id"].startswith("e2p_")


def test_declared_identity_reaches_the_projected_graph(tmp_path, ) -> None:
    reaction = _declared_reaction(
        active_state={"charge": 0, "multiplicity": 1},
        dipolarophile_state={"charge": 0, "multiplicity": 1},
    )
    record = record_builder.build_record(reaction, mode="predict")
    out = tmp_path / "declared"
    result = api.run_record(record, mode="predict", out_dir=out)
    assert result["projection"]["status"] == "projected"
    graph = json.loads((out / models.FILE_REACTION_GRAPH).read_text(encoding="utf-8"))
    by_role = {species["role"]: species for species in graph["species"]}
    assert by_role["active_species"]["charge"] == 0
    assert by_role["active_species"]["multiplicity"] == 1
    assert by_role["dipolarophile"]["charge"] == 0
    assert by_role["dipolarophile"]["multiplicity"] == 1
    assert (
        graph["derivation"]["input_digest"] == record["derivation"]["input_digest"]
    )
