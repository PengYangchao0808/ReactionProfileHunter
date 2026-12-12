"""S3 gate: verified-only literature graph + observation-evidence projection.

Inputs are the frozen native ChemEx V2 p05 fixtures ingested through
``ingest_native_v2`` and moved to ``verified``/``flagged`` through the real
review command, so "only verified" is exercised end to end rather than by
hand-editing statuses.

Gates:

* pending/flagged/rejected reactions never enter the graph or the evidence;
* the JCS content digest recomputes, is stable for identical content (even with
  a different ``created_at``), and is written into the object;
* the E layer keeps the reported ``Qty`` verbatim — no x100, no midpoint, and a
  ``n.r.`` yield stays ``null``;
* the two additive RPH-E schema files are versioned and their Python validators
  reject tampered payloads.
"""

from __future__ import annotations

import copy
import json

import pytest

from rph_e import contracts
from rph_e.literature_graph import (
    HASH_ALGORITHM,
    SCHEMA_LITERATURE_GRAPH,
    SCHEMA_OBSERVATION_EVIDENCE,
    build_literature_graph,
    build_literature_graph_from_state,
    build_observation_evidence,
    build_observation_evidence_from_state,
    literature_graph_digest,
    observation_evidence_digest,
    write_literature_graph,
    write_observation_evidence,
)
from rph_e.review import ClaimStore, apply_review_command
from rph_e.review.operations import CHECKS_KEYS
from rph_e.schemas import (
    SchemaError,
    literature_graph_schema_path,
    load_schema,
    observation_evidence_schema_path,
    validate_literature_graph,
    validate_observation_evidence,
)
from rph_e.workspace import ingest_native_v2, open_workspace

ACTOR = {"actor_id": "reviewer-1", "display_name": "Reviewer One"}
CREATED_AT = "2026-12-05T00:00:00Z"


@pytest.fixture(scope="module")
def p05_paper() -> dict:
    return contracts.load_fixture("p05.paper")


@pytest.fixture(scope="module")
def p05_reactions() -> dict:
    return contracts.load_fixture("p05.reactions")


def _submit(workspace, ref, claims, claim, reaction: dict, operation: dict, op_id: str) -> dict:
    command = {
        "project_id": ref["project_id"],
        "paper_id": ref["paper_id"],
        "reaction_id": reaction["reaction_id"],
        "client_op_id": op_id,
        "claim_id": claim["claim_id"],
        "expected_version": reaction["version"],
        "operation": operation,
    }
    return apply_review_command(workspace, command, claims=claims, actor=ACTOR)


def _verify(workspace, ref, claims, claim, reaction: dict, op_id: str) -> dict:
    evidence_ids = [item["evidence_id"] for item in reaction.get("evidence") or []]
    assert evidence_ids, "p05 reactions carry seed-row evidence"
    checks = {
        key: {"result": "matched", "evidence_ids": list(evidence_ids), "reason": None}
        for key in CHECKS_KEYS
    }
    return _submit(
        workspace,
        ref,
        claims,
        claim,
        reaction,
        {"kind": "verify", "checks": checks},
        op_id,
    )


def _workspace_with(
    tmp_path,
    p05_paper: dict,
    p05_reactions: dict,
    *,
    verify: tuple[int, ...] = (),
    flag: tuple[int, ...] = (),
):
    workspace = open_workspace(tmp_path / "ws")
    ingest_native_v2(workspace, p05_paper, p05_reactions)
    ref = {"project_id": p05_paper["project_id"], "paper_id": p05_paper["paper_id"]}
    claims = ClaimStore()
    claim = claims.acquire(ref, ACTOR["actor_id"])
    state = workspace.paper_state(ref)
    reaction_ids = sorted(state.reactions)
    for index in verify:
        reaction = state.reactions[reaction_ids[index]]
        _verify(workspace, ref, claims, claim, reaction, f"op_verify_{index}")
    for index in flag:
        state = workspace.paper_state(ref)
        reaction = state.reactions[reaction_ids[index]]
        _submit(
            workspace,
            ref,
            claims,
            claim,
            reaction,
            {"kind": "flag", "tag": "other", "note": "triage"},
            f"op_flag_{index}",
        )
    return workspace, ref, reaction_ids


# --------------------------------------------------------------------------- #
# literature_graph.v1
# --------------------------------------------------------------------------- #


def test_only_verified_reactions_enter_the_graph(tmp_path, p05_paper, p05_reactions):
    workspace, ref, reaction_ids = _workspace_with(
        tmp_path, p05_paper, p05_reactions, verify=(0,)
    )
    state = workspace.paper_state(ref)
    graph = build_literature_graph_from_state(state, created_at=CREATED_AT)

    assert graph["schema_version"] == SCHEMA_LITERATURE_GRAPH
    assert graph["hash_algorithm"] == HASH_ALGORITHM
    assert graph["project_id"] == ref["project_id"]
    assert graph["paper_id"] == ref["paper_id"]
    assert graph["source"]["journal_seq"] == 2
    assert graph["source"]["journal_last_sha256"] == state.previous_sha256
    assert [edge["reaction_id"] for edge in graph["hyperedges"]] == [reaction_ids[0]]
    edge = graph["hyperedges"][0]
    assert edge["status"] == "verified"
    assert edge["decision"]["event_id"] == state.reactions[reaction_ids[0]]["last_decision"]["event_id"]
    assert edge["conditions"] == state.reactions[reaction_ids[0]]["conditions"]
    assert edge["outcomes"] == state.reactions[reaction_ids[0]]["outcomes"]
    assert [item["evidence_id"] for item in edge["evidence_refs"]] == ["ev_row13"]
    # p05 structures are unresolved: no node is invented, they are listed as such.
    assert graph["nodes"] == []
    assert len(edge["participants"]["unresolved"]) == 2
    assert graph["exclusions"] == {"pending": 5, "flagged": 0, "rejected": 0, "non_verified": 5}
    validate_literature_graph(graph)


def test_pending_and_flagged_reactions_are_excluded(tmp_path, p05_paper, p05_reactions):
    workspace, ref, reaction_ids = _workspace_with(
        tmp_path, p05_paper, p05_reactions, verify=(1,), flag=(0,)
    )
    state = workspace.paper_state(ref)
    assert state.reactions[reaction_ids[0]]["status"] == "flagged"
    assert state.reactions[reaction_ids[1]]["status"] == "verified"

    graph = build_literature_graph_from_state(state, created_at=CREATED_AT)
    assert [edge["reaction_id"] for edge in graph["hyperedges"]] == [reaction_ids[1]]
    assert graph["exclusions"] == {"pending": 4, "flagged": 1, "rejected": 0, "non_verified": 5}

    evidence = build_observation_evidence_from_state(state, created_at=CREATED_AT)
    assert {item["reaction_id"] for item in evidence["observations"]} == {reaction_ids[1]}
    assert evidence["exclusions"]["non_verified_reactions"] == 5


def test_graph_digest_is_stable_and_recomputable(tmp_path, p05_paper, p05_reactions):
    workspace, ref, _ = _workspace_with(tmp_path, p05_paper, p05_reactions, verify=(0, 1))
    state = workspace.paper_state(ref)

    first = build_literature_graph_from_state(state, created_at=CREATED_AT)
    second = build_literature_graph_from_state(state, created_at=CREATED_AT)
    assert first == second
    assert first["digest"] == second["digest"]
    assert first["graph_id"] == second["graph_id"]
    assert literature_graph_digest(first) == first["digest"]["canonical_sha256"]

    # A different build timestamp does not change the chemical content digest.
    delayed = build_literature_graph_from_state(state, created_at="2026-12-31T23:59:59Z")
    assert delayed["digest"] == first["digest"]
    assert delayed["graph_id"] == first["graph_id"]
    assert delayed["created_at"] != first["created_at"]


def test_graph_write_round_trip(tmp_path, p05_paper, p05_reactions):
    workspace, ref, _ = _workspace_with(tmp_path, p05_paper, p05_reactions, verify=(0,))
    graph = build_literature_graph_from_state(workspace.paper_state(ref), created_at=CREATED_AT)
    target = write_literature_graph(graph, tmp_path / "literature_graph.v1.json")
    reloaded = json.loads(target.read_text(encoding="utf-8"))
    assert reloaded == graph
    validate_literature_graph(reloaded)


def test_graph_projects_reported_structures_into_nodes(tmp_path, p05_paper, p05_reactions):
    """Synthetic structure injected into a p05 copy to exercise node projection."""
    workspace, ref, reaction_ids = _workspace_with(
        tmp_path, p05_paper, p05_reactions, verify=(0,)
    )
    state = workspace.paper_state(ref)
    reactions = copy.deepcopy(list(state.reactions.values()))
    target = next(item for item in reactions if item["reaction_id"] == reaction_ids[0])
    target["reactants"][0]["structure"] = {
        "state": "reported",
        "value": {
            "canonical_smiles": "CCO",
            "molblock_v3000": None,
            "coordinate_origin": "none",
            "source_crop_id": None,
            "depiction": {
                "basis": "native",
                "template_id": None,
                "template_revision": None,
                "aligned_molblock_v3000": None,
                "rotate_quarters": 0,
                "flip_x": False,
                "flip_y": False,
            },
        },
        "evidence_ids": [],
        "origin": "human",
    }
    graph = build_literature_graph(
        reactions,
        project_id=ref["project_id"],
        paper_id=ref["paper_id"],
        created_at=CREATED_AT,
    )
    assert len(graph["nodes"]) == 1
    node = graph["nodes"][0]
    assert node["node_kind"] == "observed_structure"
    assert node["smiles"] == "CCO"
    assert node["observed_roles"] == ["substrate"]
    assert graph["hyperedges"][0]["participants"]["reactants"] == [node["node_id"]]
    assert len(graph["hyperedges"][0]["participants"]["unresolved"]) == 1


def test_graph_validator_rejects_tampered_payloads(tmp_path, p05_paper, p05_reactions):
    workspace, ref, _ = _workspace_with(tmp_path, p05_paper, p05_reactions, verify=(0,))
    graph = build_literature_graph_from_state(workspace.paper_state(ref), created_at=CREATED_AT)

    tampered = copy.deepcopy(graph)
    tampered["hyperedges"][0]["status"] = "pending"
    with pytest.raises(SchemaError):
        validate_literature_graph(tampered)

    tampered = copy.deepcopy(graph)
    tampered["digest"]["canonical_sha256"] = "0" * 64
    validate_literature_graph(tampered)  # structural validator checks shape, not content
    tampered = copy.deepcopy(graph)
    del tampered["digest"]
    with pytest.raises(SchemaError):
        validate_literature_graph(tampered)
    tampered = copy.deepcopy(graph)
    tampered["exclusions"]["pending"] = -1
    with pytest.raises(SchemaError):
        validate_literature_graph(tampered)


# --------------------------------------------------------------------------- #
# observation_evidence.v1
# --------------------------------------------------------------------------- #


def test_observation_evidence_keeps_reported_qty_verbatim(tmp_path, p05_paper, p05_reactions):
    workspace, ref, reaction_ids = _workspace_with(
        tmp_path, p05_paper, p05_reactions, verify=(1,)
    )
    state = workspace.paper_state(ref)
    evidence = build_observation_evidence_from_state(state, created_at=CREATED_AT)
    validate_observation_evidence(evidence)
    assert evidence["schema_version"] == SCHEMA_OBSERVATION_EVIDENCE

    assert len(evidence["observations"]) == 1
    observation = evidence["observations"][0]
    reaction = state.reactions[reaction_ids[1]]
    assert observation["reaction_id"] == reaction_ids[1]
    assert observation["metric"] == "yield"
    assert observation["status"] == "verified"
    assert observation["decision_event_id"] == reaction["last_decision"]["event_id"]
    # The E layer stores the Qty verbatim: "35%" stays 35 with unit "%".
    assert observation["qty"] == reaction["outcomes"][0]["yield"]["value"]["measure"]
    assert observation["qty"]["raw"] == "35%"
    assert observation["qty"]["value"] == 35
    assert observation["qty"]["unit"] == "%"
    assert observation["basis"] == "not_reported"
    assert observation["scope"] == "not_reported"
    assert [item["evidence_id"] for item in observation["evidence"]] == ["ev_row14"]


def test_not_reported_yield_is_kept_as_null_never_zero(tmp_path, p05_paper, p05_reactions):
    workspace, ref, _ = _workspace_with(tmp_path, p05_paper, p05_reactions, verify=(0,))
    evidence = build_observation_evidence_from_state(
        workspace.paper_state(ref), created_at=CREATED_AT
    )
    observation = evidence["observations"][0]
    assert observation["qty"]["raw"] == "n.r."
    assert observation["qty"]["value"] is None
    assert observation["qty"]["operator"] == "not_reported"
    assert observation["qty"]["unit"] is None


def test_observation_evidence_digest_write_and_exclusions(tmp_path, p05_paper, p05_reactions):
    workspace, ref, _ = _workspace_with(tmp_path, p05_paper, p05_reactions, verify=(0, 1))
    state = workspace.paper_state(ref)
    evidence = build_observation_evidence_from_state(state, created_at=CREATED_AT)
    assert observation_evidence_digest(evidence) == evidence["digest"]["canonical_sha256"]
    assert evidence["exclusions"]["non_verified_reactions"] == 4
    assert evidence["exclusions"]["not_reported_outcomes"] == 0
    assert evidence["exclusions"]["unresolved_structures"] == 4
    target = write_observation_evidence(evidence, tmp_path / "observation_evidence.v1.json")
    assert json.loads(target.read_text(encoding="utf-8")) == evidence

    tampered = copy.deepcopy(evidence)
    tampered["observations"][0]["metric"] = "conversion"
    with pytest.raises(SchemaError):
        validate_observation_evidence(tampered)


def test_observation_evidence_is_stable(tmp_path, p05_paper, p05_reactions):
    workspace, ref, _ = _workspace_with(tmp_path, p05_paper, p05_reactions, verify=(1,))
    state = workspace.paper_state(ref)
    first = build_observation_evidence_from_state(state, created_at=CREATED_AT)
    second = build_observation_evidence_from_state(state, created_at="2027-01-01T00:00:00Z")
    assert first["digest"] == second["digest"]
    assert first["observations"] == second["observations"]


# --------------------------------------------------------------------------- #
# Additive schema files (decision D-008)
# --------------------------------------------------------------------------- #


def test_additive_schema_files_are_versioned():
    graph_schema = load_schema(SCHEMA_LITERATURE_GRAPH)
    evidence_schema = load_schema(SCHEMA_OBSERVATION_EVIDENCE)
    assert graph_schema["$id"] == "urn:rph-e:schema:literature_graph.v1"
    assert evidence_schema["$id"] == "urn:rph-e:schema:observation_evidence.v1"
    assert graph_schema["properties"]["schema_version"]["const"] == SCHEMA_LITERATURE_GRAPH
    assert evidence_schema["properties"]["schema_version"]["const"] == SCHEMA_OBSERVATION_EVIDENCE
    assert graph_schema["additionalProperties"] is False
    assert evidence_schema["additionalProperties"] is False
    assert literature_graph_schema_path().is_file()
    assert observation_evidence_schema_path().is_file()
