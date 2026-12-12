"""S4 gate: E -> P record hand-off and the single Qty -> percentage-point rule.

Covers task card R3-1a S4:

* ``rph_e.mapping.rph_p_record`` converts a verified Reaction into
  ``rph_p_record.v1`` and is accepted by the frozen P validator
  ``rph_core.v5.mechanism.minimal.models.validate_record``;
* an ``explain`` record carries the observed outcome; a ``predict`` record must
  not — a predict record carrying product chemistry is rejected (negative case
  B-1 precondition);
* the E -> P bundle is written to disk and reads back as the same contracts;
* ``rph_e/observations`` is the single Qty -> percentage-point conversion: only
  explicit ``%`` passes through, explicit fraction units scale by 100, missing
  units are rejected, ranges keep their bounds (no midpoint) and unreported
  yields stay ``None`` (never 0).
"""

from __future__ import annotations

import copy
import json

import pytest

from rph_core.v5 import contracts as v5contracts
from rph_core.v5.mechanism.minimal.models import SPECIES_ROLES

from rph_e import contracts
from rph_e.literature_graph import (
    build_literature_graph_from_state,
    build_observation_evidence_from_state,
    validate_literature_graph,
    validate_observation_evidence,
)
from rph_e.mapping import (
    ROLE_MAP,
    RphPRecordError,
    SCHEMA_RPH_P_RECORD,
    export_e_to_p_handoff,
    reaction_to_rph_p_record,
    validate_rph_p_record,
    write_rph_p_record,
)
from rph_e.observations import (
    PERCENT_POINT_UNIT,
    QtyConversionError,
    qty_to_percentage_points,
    yield_to_percentage_points,
)
from rph_e.workspace import ingest_native_v2, open_workspace

CREATED_AT = "2026-12-05T00:00:00Z"


@pytest.fixture(scope="module")
def synthetic_paper() -> dict:
    return contracts.load_fixture("synthetic-main-si.paper")


@pytest.fixture(scope="module")
def synthetic_reactions() -> dict:
    return contracts.load_fixture("synthetic-main-si.reactions")


@pytest.fixture(scope="module")
def p05_reactions() -> dict:
    return contracts.load_fixture("p05.reactions")


@pytest.fixture()
def synthetic_state(tmp_path, synthetic_paper, synthetic_reactions):
    workspace = open_workspace(tmp_path / "ws")
    ingest_native_v2(workspace, synthetic_paper, synthetic_reactions)
    ref = {"project_id": synthetic_paper["project_id"], "paper_id": synthetic_paper["paper_id"]}
    return workspace, ref, workspace.paper_state(ref)


def _verified_reaction(state) -> dict:
    verified = [item for item in state.reactions.values() if item["status"] == "verified"]
    assert len(verified) == 1, "synthetic fixture has exactly one verified reaction"
    return verified[0]


# --------------------------------------------------------------------------- #
# E -> P record
# --------------------------------------------------------------------------- #


def test_explain_record_from_verified_reaction_passes_validation(synthetic_state):
    _, _, state = synthetic_state
    reaction = _verified_reaction(state)
    graph = build_literature_graph_from_state(state, created_at=CREATED_AT)
    evidence = build_observation_evidence_from_state(state, created_at=CREATED_AT)

    record = reaction_to_rph_p_record(
        reaction, mode="explain", literature_graph=graph, observation_evidence=evidence
    )
    assert record["schema_version"] == SCHEMA_RPH_P_RECORD
    assert record["mode"] == "explain"
    assert record["reaction_type"] == "nitrone_3_2"
    assert record["observed"]["product_smiles"] == "COC(=O)[C@H](C)N"
    assert {compound["role"] for compound in record["compounds"]} == {"precursor", "product"}
    assert record["observed"]["yield"]["raw"] == "88%"
    assert record["observed"]["yield"]["unit"] == "%"
    assert record["observed"]["literature_graph_sha256"] == graph["digest"]["canonical_sha256"]
    assert record["observed"]["observation_evidence_sha256"] == evidence["digest"]["canonical_sha256"]
    # The frozen P validator (imported as a pure function) accepts the record.
    validate_rph_p_record(record)


def test_predict_record_carries_no_observed_product_chemistry(synthetic_state):
    _, _, state = synthetic_state
    reaction = _verified_reaction(state)
    record = reaction_to_rph_p_record(reaction, mode="predict")
    assert record["mode"] == "predict"
    assert record["observed"] == {}
    assert [compound["role"] for compound in record["compounds"]] == ["precursor"]
    assert "product_smiles" not in json.dumps(record["compounds"])
    validate_rph_p_record(record)


def test_predict_record_with_observed_product_keys_is_rejected(synthetic_state):
    _, _, state = synthetic_state
    reaction = _verified_reaction(state)
    record = reaction_to_rph_p_record(reaction, mode="explain")
    tampered = copy.deepcopy(record)
    tampered["mode"] = "predict"  # keeps observed.product_smiles -> B-1 violation
    with pytest.raises(v5contracts.ContractError) as error:
        validate_rph_p_record(tampered)
    assert "observed product chemistry" in str(error.value)


def test_non_verified_reaction_cannot_become_a_record(p05_reactions):
    pending = copy.deepcopy(p05_reactions["reactions"][0])
    assert pending["status"] == "pending"
    for status in ("pending", "flagged", "rejected"):
        candidate = copy.deepcopy(pending)
        candidate["status"] = status
        with pytest.raises(RphPRecordError) as error:
            reaction_to_rph_p_record(candidate, mode="explain")
        assert error.value.code == "not_verified"


def test_reaction_without_reported_structures_is_refused(p05_reactions):
    candidate = copy.deepcopy(p05_reactions["reactions"][0])
    candidate["status"] = "verified"
    with pytest.raises(RphPRecordError) as error:
        reaction_to_rph_p_record(candidate, mode="explain")
    assert error.value.code == "no_structures"


def test_record_id_is_deterministic(synthetic_state):
    _, _, state = synthetic_state
    reaction = _verified_reaction(state)
    first = reaction_to_rph_p_record(reaction, mode="explain")
    second = reaction_to_rph_p_record(copy.deepcopy(reaction), mode="explain")
    assert first["record_id"] == second["record_id"]
    assert first["record_id"].startswith("e2p_")
    predict = reaction_to_rph_p_record(reaction, mode="predict")
    assert predict["record_id"] != first["record_id"]


def test_role_map_values_are_frozen_p_species_roles():
    assert set(ROLE_MAP.values()) <= set(SPECIES_ROLES)
    assert ROLE_MAP["substrate"] == "precursor"
    assert ROLE_MAP["product"] == "product"


def test_write_rph_p_record_rejects_invalid_records(synthetic_state, tmp_path):
    _, _, state = synthetic_state
    record = reaction_to_rph_p_record(_verified_reaction(state), mode="explain")
    target = write_rph_p_record(record, tmp_path / "rph_p_record.v1.json")
    assert json.loads(target.read_text(encoding="utf-8")) == record

    tampered = copy.deepcopy(record)
    tampered["compounds"] = []
    with pytest.raises(v5contracts.ContractError):
        write_rph_p_record(tampered, tmp_path / "broken.json")
    assert not (tmp_path / "broken.json").exists()


# --------------------------------------------------------------------------- #
# E -> P hand-off bundle on disk (R3-1 exit criterion: no ZIP)
# --------------------------------------------------------------------------- #


def test_handoff_bundle_writes_contract_files(synthetic_state, tmp_path):
    workspace, ref, _ = synthetic_state
    bundle = export_e_to_p_handoff(
        workspace, ref, tmp_path / "handoff", created_at=CREATED_AT
    )
    paths = bundle["paths"]
    assert set(paths) == {"literature_graph", "observation_evidence", "rph_p_record"}
    graph = json.loads(paths["literature_graph"].read_text(encoding="utf-8"))
    evidence = json.loads(paths["observation_evidence"].read_text(encoding="utf-8"))
    record = json.loads(paths["rph_p_record"].read_text(encoding="utf-8"))
    validate_literature_graph(graph)
    validate_observation_evidence(evidence)
    validate_rph_p_record(record)
    assert graph == bundle["literature_graph"]
    assert evidence == bundle["observation_evidence"]
    assert record == bundle["rph_p_records"][0]
    assert paths["literature_graph"].name == "literature_graph.v1.json"
    assert paths["observation_evidence"].name == "observation_evidence.v1.json"
    assert paths["rph_p_record"].name == "rph_p_record.v1.json"
    # Provenance pins the exact E snapshot P consumes.
    assert record["provenance"]["literature_graph_sha256"] == graph["digest"]["canonical_sha256"]
    assert (
        record["provenance"]["observation_evidence_sha256"]
        == evidence["digest"]["canonical_sha256"]
    )


def test_handoff_requires_a_verified_reaction(tmp_path, synthetic_paper, p05_reactions):
    p05_paper = contracts.load_fixture("p05.paper")
    workspace = open_workspace(tmp_path / "ws")
    ingest_native_v2(workspace, p05_paper, p05_reactions)
    ref = {"project_id": p05_paper["project_id"], "paper_id": p05_paper["paper_id"]}
    with pytest.raises(RphPRecordError) as error:
        export_e_to_p_handoff(workspace, ref, tmp_path / "handoff")
    assert error.value.code == "not_verified"


# --------------------------------------------------------------------------- #
# observations: the single Qty -> percentage-point conversion (D-007)
# --------------------------------------------------------------------------- #


def _qty(raw="35%", operator="=", value=35, range_value=None, unit="%"):
    return {"raw": raw, "operator": operator, "value": value, "range": range_value, "unit": unit}


def test_percent_passes_through_without_multiplying_by_100():
    label = qty_to_percentage_points(_qty())
    assert label.value == 35.0
    assert label.unit == PERCENT_POINT_UNIT
    assert label.value_kind == "point"
    assert label.conversion["factor"] == 1.0
    assert label.conversion["rule"] == "percent_passthrough"
    assert label.conversion["source"]["raw"] == "35%"
    assert label.conversion["schema_version"] == "qty_conversion.v1"


def test_explicit_fraction_scales_by_100_with_a_conversion_record():
    label = qty_to_percentage_points(_qty(raw="0.35", value=0.35, unit="fraction"))
    assert label.value == 35.0
    assert label.conversion["factor"] == 100.0
    assert label.conversion["rule"] == "fraction_times_100"
    assert label.conversion["source"] == {
        "raw": "0.35",
        "operator": "=",
        "value": 0.35,
        "range": None,
        "unit": "fraction",
    }


def test_missing_unit_on_a_numeric_yield_is_rejected():
    with pytest.raises(QtyConversionError) as error:
        qty_to_percentage_points(_qty(unit=None))
    assert error.value.code == "missing_unit"
    with pytest.raises(QtyConversionError) as error:
        qty_to_percentage_points(
            _qty(raw="20-30", operator="range", value=None, range_value={"min": 20, "max": 30}, unit=None)
        )
    assert error.value.code == "missing_unit"


def test_unknown_unit_is_rejected_instead_of_guessed():
    with pytest.raises(QtyConversionError) as error:
        qty_to_percentage_points(_qty(raw="1 equiv", operator="=", value=1, unit="equiv"))
    assert error.value.code == "unsupported_unit"


def test_range_keeps_bounds_and_never_takes_a_midpoint():
    label = qty_to_percentage_points(
        _qty(raw="20-30%", operator="range", value=None, range_value={"min": 20, "max": 30})
    )
    assert label.value is None
    assert label.lower == 20.0
    assert label.upper == 30.0
    assert label.value_kind == "range"
    assert label.value != 25.0


def test_fraction_range_scales_both_bounds():
    label = qty_to_percentage_points(
        _qty(raw="0.2-0.3", operator="range", value=None, range_value={"min": 0.2, "max": 0.3}, unit="fraction")
    )
    assert (label.lower, label.upper) == (20.0, 30.0)


def test_not_reported_stays_null_and_is_never_zero():
    label = qty_to_percentage_points(_qty(raw="n.r.", operator="not_reported", value=None, unit=None))
    assert label.value is None
    assert label.lower is None and label.upper is None
    assert label.value_kind == "not_reported"
    assert label.conversion["factor"] is None


def test_bound_operators_keep_their_value_kind():
    assert qty_to_percentage_points(_qty(raw="<10%", operator="<", value=10)).value_kind == "upper_bound"
    assert qty_to_percentage_points(_qty(raw=">10%", operator=">", value=10)).value_kind == "lower_bound"


def test_yield_field_conversion_from_p05_fixture(p05_reactions):
    yield_field = p05_reactions["reactions"][1]["outcomes"][0]["yield"]
    label = yield_to_percentage_points(yield_field)
    assert label.value == 35.0
    assert label.value_kind == "point"
    assert label.conversion["source"]["raw"] == "35%"
    assert label.conversion["label"] == {"basis": "not_reported", "scope": "not_reported"}
    assert label.to_dict()["unit"] == PERCENT_POINT_UNIT


def test_yield_field_not_reported_returns_null(synthetic_reactions):
    not_reported = synthetic_reactions["reactions"][1]["outcomes"][0]["yield"]
    assert not_reported["state"] == "not_reported"
    label = yield_to_percentage_points(not_reported)
    assert label.value is None
    assert label.value_kind == "not_reported"
    assert label.conversion["rule"] == "field_state_not_reported"
