"""S2 gate: migrated review layer with an explicit, injected actor (D-010).

Ported from ``chemex_local`` ``tests/w1_core/test_review.py``. Every assertion
goes through ``apply_review_command`` — the real write path — after a native
ChemEx V2 ingest (no V1 package / ZIP).

RPH-E deltas:

* the command boundary requires an explicit ``actor``; omitting it is a
  ``TypeError`` and passing an empty one is ``409 claim_required`` — there is no
  ``local-dev`` fallback (rule C3, negative case C-6);
* ``ReviewError`` keeps the wire ``code -> HTTP status`` mapping for the future
  service layer (R4-1).
"""

from __future__ import annotations

import copy
import threading
from datetime import datetime, timedelta, timezone

import pytest

from rph_e import contracts
from rph_e.review import ClaimStore, ReviewError, apply_review_command
from rph_e.review.operations import CHECKS_KEYS
from rph_e.workspace import ingest_native_v2, open_workspace

ACTOR = {"actor_id": "reviewer-1", "display_name": "Reviewer One"}
OTHER = {"actor_id": "reviewer-2", "display_name": "Second Reviewer"}


class FakeClock:
    """Deterministic server clock for claim TTL tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture()
def claims(clock: FakeClock) -> ClaimStore:
    return ClaimStore(clock=clock)


@pytest.fixture(scope="module")
def p05_paper() -> dict:
    return contracts.load_fixture("p05.paper")


@pytest.fixture(scope="module")
def p05_reactions() -> dict:
    return contracts.load_fixture("p05.reactions")


@pytest.fixture()
def env(tmp_path, p05_paper, p05_reactions, claims):
    """Natively ingested p05 + a claim held by the explicit reviewer."""
    workspace = open_workspace(tmp_path / "ws")
    ingest_native_v2(workspace, p05_paper, p05_reactions)
    ref = {"project_id": p05_paper["project_id"], "paper_id": p05_paper["paper_id"]}
    state = workspace.paper_state(ref)
    reaction_id = sorted(state.reactions)[0]
    claim = claims.acquire(ref, ACTOR["actor_id"])
    return {
        "workspace": workspace,
        "ref": ref,
        "state": state,
        "reaction_id": reaction_id,
        "claim": claim,
        "claims": claims,
    }


def _command(env, operation, *, expected_version=None, op_id="op_1", claim=None):
    reaction = env["workspace"].paper_state(env["ref"]).reactions[env["reaction_id"]]
    return {
        "project_id": env["ref"]["project_id"],
        "paper_id": env["ref"]["paper_id"],
        "reaction_id": env["reaction_id"],
        "client_op_id": op_id,
        "claim_id": (claim or env["claim"])["claim_id"],
        "expected_version": expected_version if expected_version is not None else reaction["version"],
        "operation": operation,
    }


def _submit(env, operation, **kwargs):
    actor = kwargs.pop("actor", ACTOR)
    return apply_review_command(
        env["workspace"], _command(env, operation, **kwargs), claims=env["claims"], actor=actor
    )


def _complete_checks(evidence_id="ev_row13"):
    return {
        key: {"result": "matched", "evidence_ids": [evidence_id], "reason": None} for key in CHECKS_KEYS
    }


def _reaction(env):
    return env["workspace"].paper_state(env["ref"]).reactions[env["reaction_id"]]


# --------------------------------------------------------------------------- #
# Explicit actor (RPH-E delta, decision D-010)
# --------------------------------------------------------------------------- #


def test_command_requires_an_explicit_actor(env):
    operation = {"kind": "flag", "tag": "other", "note": "x"}
    with pytest.raises(TypeError):
        apply_review_command(env["workspace"], _command(env, operation), claims=env["claims"])
    for bad_actor in (None, {}, {"display_name": "no-id"}, {"actor_id": ""}):
        with pytest.raises(ReviewError) as error:
            apply_review_command(
                env["workspace"], _command(env, operation), claims=env["claims"], actor=bad_actor
            )
        assert error.value.code == "claim_required"
    # Nothing was written by any of the rejected calls.
    assert _reaction(env)["version"] == 1


def test_no_local_dev_default_identity_is_exported():
    import rph_e.review as review

    assert not hasattr(review, "DEFAULT_ACTOR")


def test_actor_must_match_the_claim_holder(env, claims):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "x"}, actor=OTHER)
    assert error.value.code == "claim_held"


def test_review_error_keeps_the_wire_status_mapping():
    assert ReviewError("claim_held", "held").status == 423
    assert ReviewError("version_conflict", "conflict").status == 409
    envelope = ReviewError("version_conflict", "conflict", current_version=2).to_envelope()
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "version_conflict"
    assert envelope["error"]["current_version"] == 2
    assert envelope["error"]["conflict_event_ids"] == []


# --------------------------------------------------------------------------- #
# Claims
# --------------------------------------------------------------------------- #


def test_claim_is_per_paper_and_exclusive(env, claims):
    with pytest.raises(ReviewError) as error:
        claims.acquire(env["ref"], OTHER["actor_id"])
    assert error.value.code == "claim_held"
    resumed = claims.acquire(env["ref"], ACTOR["actor_id"])
    assert resumed["claim_id"] == env["claim"]["claim_id"]
    other_paper = {"project_id": env["ref"]["project_id"], "paper_id": "p06"}
    other_claim = claims.acquire(other_paper, OTHER["actor_id"])
    assert other_claim["claim_id"] != env["claim"]["claim_id"]


def test_claim_held_by_other_is_423(env, claims):
    with pytest.raises(ReviewError) as error:
        claims.acquire(env["ref"], OTHER["actor_id"])
    assert error.value.code == "claim_held"
    assert error.value.status == 423
    assert error.value.claim_expires_at is not None


def test_claim_ttl_expiry_lets_another_actor_take_over(env, claims, clock):
    first = claims.peek(env["ref"])
    assert first["claim_id"] == env["claim"]["claim_id"]
    clock.advance(120)
    assert claims.peek(env["ref"]) is None
    taken = claims.acquire(env["ref"], OTHER["actor_id"])
    assert taken["actor_id"] == OTHER["actor_id"]
    assert taken["claim_id"] != env["claim"]["claim_id"]


def test_renew_extends_expiry_and_rejects_foreign_claim(env, claims, clock):
    clock.advance(30)
    renewed = claims.renew(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    assert renewed["expires_at"] > env["claim"]["expires_at"]
    clock.advance(100)
    renewed_again = claims.renew(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    assert renewed_again["expires_at"] > renewed["expires_at"]
    with pytest.raises(ReviewError) as error:
        claims.renew(env["ref"], env["claim"]["claim_id"], OTHER["actor_id"])
    assert error.value.code == "claim_held"


def test_release_removes_the_claim(env, claims):
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    assert claims.peek(env["ref"]) is None
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])


def test_stale_release_from_a_refreshed_page_keeps_the_renewed_lease(env, claims, clock):
    first = claims.peek(env["ref"])
    clock.advance(30)
    resumed = claims.acquire(env["ref"], ACTOR["actor_id"])
    assert resumed["claim_id"] == first["claim_id"]
    assert resumed["expires_at"] > first["expires_at"]
    claims.release(env["ref"], first["claim_id"], ACTOR["actor_id"], expected_expires_at=first["expires_at"])
    assert claims.peek(env["ref"]) is not None
    claims.release(env["ref"], resumed["claim_id"], ACTOR["actor_id"], expected_expires_at=resumed["expires_at"])
    assert claims.peek(env["ref"]) is None


def test_command_without_claim_is_rejected(env, claims):
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "x"})
    assert error.value.code == "claim_required"


def test_command_with_expired_claim_is_rejected(env, clock):
    clock.advance(121)
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "x"})
    assert error.value.code == "claim_expired"


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #


def test_verify_requires_all_four_checks(env):
    partial = _complete_checks()
    partial["outcomes"] = {"result": "unchecked", "evidence_ids": [], "reason": None}
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": partial})
    assert error.value.code == "invalid_payload"

    without_proof = _complete_checks()
    without_proof["structures"] = {"result": "matched", "evidence_ids": [], "reason": None}
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": without_proof})
    assert error.value.code == "invalid_payload"


def test_verify_commits_event_and_projection_status_becomes_verified(env):
    ack = _submit(env, {"kind": "verify", "checks": _complete_checks()})
    event = ack["event"]
    assert ack["seq"] == 2  # seq 1 was the native ingest
    assert event["base_version"] == 1
    assert event["next_version"] == 2
    assert event["actor"] == ACTOR
    assert event["baseline_sha256"] == _reaction(env)["legacy"]["baseline_sha256"]
    assert event["template_added"] is None
    reaction = _reaction(env)
    assert reaction["status"] == "verified"
    assert reaction["version"] == 2
    assert reaction["last_decision"]["event_id"] == event["event_id"]
    assert reaction["checks"]["structures"]["result"] == "matched"
    # The projection on disk carries the verified status too.
    import json

    on_disk = json.loads(
        env["workspace"]
        .paper_file(env["ref"]["project_id"], env["ref"]["paper_id"], "reactions.json")
        .read_text(encoding="utf-8")
    )
    by_id = {item["reaction_id"]: item for item in on_disk["reactions"]}
    assert by_id[env["reaction_id"]]["status"] == "verified"


def test_verify_allows_reason_instead_of_evidence(env):
    checks = {
        key: {"result": "not_reported", "evidence_ids": [], "reason": "cell is empty"}
        for key in CHECKS_KEYS
    }
    ack = _submit(env, {"kind": "verify", "checks": checks})
    assert ack["event"]["next_version"] == 2
    assert _reaction(env)["status"] == "verified"


def test_verify_blocks_needs_fix_even_with_evidence(env):
    checks = _complete_checks()
    checks["conditions"] = {"result": "needs_fix", "evidence_ids": ["ev_row13"], "reason": "wrong temperature"}
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": checks})
    assert error.value.code == "invalid_payload"
    assert "needs_fix" in str(error.value)
    assert _reaction(env)["status"] == "pending"


def test_verify_rejects_evidence_not_on_the_reaction(env):
    checks = _complete_checks()
    checks["provenance"]["evidence_ids"] = ["ev_from_another_reaction"]
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "verify", "checks": checks})
    assert error.value.code == "invalid_payload"
    assert "not present" in str(error.value)
    assert _reaction(env)["version"] == 1


# --------------------------------------------------------------------------- #
# CAS and concurrency
# --------------------------------------------------------------------------- #


def test_version_conflict_returns_409_and_changes_nothing(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_1")
    before = copy.deepcopy(_reaction(env))
    journal = env["workspace"].journal_path(env["ref"]["project_id"], env["ref"]["paper_id"])
    lines_before = len(journal.read_bytes().splitlines())

    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "late"}, expected_version=1, op_id="op_2")
    assert error.value.code == "version_conflict"
    assert error.value.status == 409
    assert error.value.current_version == 2
    assert _reaction(env) == before
    assert len(journal.read_bytes().splitlines()) == lines_before


def test_two_concurrent_submissions_have_exactly_one_winner(env):
    outcomes: list[dict] = []
    errors: list[ReviewError] = []
    lock = threading.Lock()

    def worker(op_id: str) -> None:
        try:
            ack = apply_review_command(
                env["workspace"],
                _command(env, {"kind": "flag", "tag": "other", "note": op_id}, expected_version=1, op_id=op_id),
                claims=env["claims"],
                actor=ACTOR,
            )
            with lock:
                outcomes.append(ack)
        except ReviewError as error:  # pragma: no cover - asserted below
            with lock:
                errors.append(error)

    threads = [threading.Thread(target=worker, args=(f"race_{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(outcomes) == 1, f"exactly one submission must win, got {len(outcomes)}"
    assert len(errors) == 1
    assert errors[0].code == "version_conflict"
    assert errors[0].current_version == 2
    reaction = _reaction(env)
    assert reaction["version"] == 2
    assert reaction["status"] == "flagged"
    journal = env["workspace"].journal_path(env["ref"]["project_id"], env["ref"]["paper_id"])
    assert len(journal.read_bytes().splitlines()) == 2


def test_two_actors_cannot_both_claim(env, claims):
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    results: list[str] = []
    lock = threading.Lock()

    def worker(actor_id: str) -> None:
        try:
            claims.acquire(env["ref"], actor_id)
            with lock:
                results.append(actor_id)
        except ReviewError as error:
            with lock:
                results.append(f"rejected:{error.code}")

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a1", "a2", "a3")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len([item for item in results if not item.startswith("rejected:")]) == 1
    assert results.count("rejected:claim_held") == 2


# --------------------------------------------------------------------------- #
# Idempotency
# --------------------------------------------------------------------------- #


def test_same_client_op_returns_original_ack(env):
    operation = {"kind": "flag", "tag": "other", "note": "same"}
    first = _submit(env, operation, op_id="op_same")
    journal = env["workspace"].journal_path(env["ref"]["project_id"], env["ref"]["paper_id"])
    lines = len(journal.read_bytes().splitlines())

    second = _submit(env, copy.deepcopy(operation), expected_version=1, op_id="op_same")
    assert second["event"]["event_id"] == first["event"]["event_id"]
    assert second["seq"] == first["seq"]
    assert len(journal.read_bytes().splitlines()) == lines
    assert _reaction(env)["version"] == 2


def test_same_client_op_with_different_payload_conflicts(env):
    _submit(env, {"kind": "flag", "tag": "other", "note": "first"}, op_id="op_dup")
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "flag", "tag": "other", "note": "different"}, expected_version=1, op_id="op_dup")
    assert error.value.code == "version_conflict"
    assert error.value.current_version == 2


def test_idempotency_survives_a_replay(env):
    first = _submit(env, {"kind": "flag", "tag": "other", "note": "durable"}, op_id="op_replay")
    reopened = open_workspace(env["workspace"].root)
    claims = ClaimStore()
    claim = claims.acquire(env["ref"], ACTOR["actor_id"])
    retry = apply_review_command(
        reopened,
        {
            **_command(
                env,
                {"kind": "flag", "tag": "other", "note": "durable"},
                expected_version=1,
                op_id="op_replay",
            ),
            "claim_id": claim["claim_id"],
        },
        claims=claims,
        actor=ACTOR,
    )
    assert retry["event"]["event_id"] == first["event"]["event_id"]
    assert retry["seq"] == first["seq"]


# --------------------------------------------------------------------------- #
# edit: checks reset and pose
# --------------------------------------------------------------------------- #


def _conditions_edit(env, temperature=200):
    conditions = copy.deepcopy(_reaction(env)["conditions"])
    conditions["temperature"]["value"]["value"] = temperature
    return {"kind": "edit", "changes": [{"kind": "conditions", "value": conditions}], "note": "re-measured"}


def test_substantive_edit_resets_related_check_and_status(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    assert _reaction(env)["status"] == "verified"

    ack = _submit(env, _conditions_edit(env), op_id="op_edit")
    reaction = _reaction(env)
    assert ack["event"]["next_version"] == 3
    assert reaction["status"] == "pending"
    assert reaction["checks"]["conditions"] == {"result": "unchecked", "evidence_ids": [], "reason": None}
    assert reaction["checks"]["structures"]["result"] == "matched"
    assert reaction["conditions"]["temperature"]["value"]["value"] == 200


def test_structure_edit_resets_structures_check(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    reaction = _reaction(env)
    participant = reaction["reactants"][0]
    mol = {
        "canonical_smiles": None,
        "molblock_v3000": "M  V30 BEGIN CTAB\nM  V30 END CTAB\n",
        "coordinate_origin": "none",
        "source_crop_id": None,
        "depiction": {
            "basis": "generated",
            "template_id": None,
            "template_revision": None,
            "aligned_molblock_v3000": None,
            "rotate_quarters": 0,
            "flip_x": False,
            "flip_y": False,
        },
    }
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                {
                    "kind": "structure",
                    "participant_id": participant["participant_id"],
                    "value": {"state": "reported", "value": mol, "evidence_ids": ["ev_row13"], "origin": "human"},
                }
            ],
            "note": "structure added",
        },
        op_id="op_structure",
    )
    reaction = _reaction(env)
    assert reaction["checks"]["structures"]["result"] == "unchecked"
    assert reaction["status"] == "pending"
    assert reaction["reactants"][0]["structure"]["state"] == "reported"


def test_pose_edit_keeps_status_and_checks(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    reaction = _reaction(env)
    participant = reaction["reactants"][0]
    mol = {
        "canonical_smiles": None,
        "molblock_v3000": "M  V30 BEGIN CTAB\nM  V30 END CTAB\n",
        "coordinate_origin": "none",
        "source_crop_id": None,
        "depiction": {
            "basis": "generated",
            "template_id": None,
            "template_revision": None,
            "aligned_molblock_v3000": None,
            "rotate_quarters": 0,
            "flip_x": False,
            "flip_y": False,
        },
    }
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                {
                    "kind": "structure",
                    "participant_id": participant["participant_id"],
                    "value": {"state": "reported", "value": mol, "evidence_ids": ["ev_row13"], "origin": "human"},
                }
            ],
            "note": "structure added",
        },
        op_id="op_structure",
    )
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify2")
    assert _reaction(env)["status"] == "verified"
    version_before = _reaction(env)["version"]

    pose = {
        "basis": "generated",
        "template_id": None,
        "template_revision": None,
        "aligned_molblock_v3000": None,
        "rotate_quarters": 1,
        "flip_x": False,
        "flip_y": False,
    }
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [{"kind": "pose", "participant_id": participant["participant_id"], "value": pose}],
            "note": "rotated",
        },
        op_id="op_pose",
    )
    reaction = _reaction(env)
    assert reaction["version"] == version_before + 1
    assert reaction["status"] == "verified"
    assert reaction["checks"]["structures"]["result"] == "matched"
    assert reaction["reactants"][0]["structure"]["value"]["depiction"]["rotate_quarters"] == 1


def test_edit_requires_at_least_one_change(env):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "edit", "changes": [], "note": None})
    assert error.value.code == "invalid_payload"


# --------------------------------------------------------------------------- #
# undo
# --------------------------------------------------------------------------- #


def test_undo_cannot_retract_a_superseded_decision(env):
    verify_ack = _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    _submit(env, {"kind": "flag", "tag": "structure", "note": "smiles suspect"}, op_id="op_flag")
    assert _reaction(env)["status"] == "flagged"

    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "undo", "target_event_id": verify_ack["event"]["event_id"]}, op_id="op_undo")
    assert error.value.code == "version_conflict"
    assert error.value.current_version == 3
    assert _reaction(env)["status"] == "flagged"


def test_undo_only_latest_decision(env):
    first = _submit(env, {"kind": "flag", "tag": "other", "note": "one"}, op_id="op_1")
    _submit(env, {"kind": "flag", "tag": "other", "note": "two"}, op_id="op_2")
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "undo", "target_event_id": first["event"]["event_id"]}, op_id="op_3")
    assert error.value.code == "version_conflict"
    assert error.value.current_version == 3


def test_undo_latest_flag_restores_verified(env):
    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    flag_ack = _submit(env, {"kind": "flag", "tag": "outcome", "note": "yield doubt"}, op_id="op_flag")
    assert _reaction(env)["status"] == "flagged"
    checks_before = copy.deepcopy(_reaction(env)["checks"])

    _submit(env, {"kind": "undo", "target_event_id": flag_ack["event"]["event_id"]}, op_id="op_undo")
    reaction = _reaction(env)
    assert reaction["status"] == "verified"
    assert reaction["checks"] == checks_before
    assert reaction["last_decision"]["event_id"] != flag_ack["event"]["event_id"]
    assert reaction["version"] == 4


def test_undo_someone_elses_decision_is_refused(env, claims):
    ack = _submit(env, {"kind": "flag", "tag": "other", "note": "mine"}, op_id="op_mine")
    claims.release(env["ref"], env["claim"]["claim_id"], ACTOR["actor_id"])
    other_claim = claims.acquire(env["ref"], OTHER["actor_id"])
    with pytest.raises(ReviewError) as error:
        _submit(
            env,
            {"kind": "undo", "target_event_id": ack["event"]["event_id"]},
            claim=other_claim,
            actor=OTHER,
            op_id="op_undo_other",
        )
    assert error.value.code == "invalid_payload"


def test_undo_unknown_event_is_not_found(env):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "undo", "target_event_id": "evt_missing"}, op_id="op_undo_missing")
    assert error.value.code == "not_found"


# --------------------------------------------------------------------------- #
# reject / flag validation and replay
# --------------------------------------------------------------------------- #


def test_reject_requires_note_and_sets_status(env):
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "reject", "tag": "out_of_scope", "note": ""})
    assert error.value.code == "invalid_payload"
    _submit(env, {"kind": "reject", "tag": "out_of_scope", "note": "not a reaction record"}, op_id="op_reject")
    reaction = _reaction(env)
    assert reaction["status"] == "rejected"
    assert reaction["last_decision"]["tag"] == "out_of_scope"


def test_events_replay_into_an_identical_projection(env):
    from rph_e.workspace import replay_paper

    _submit(env, {"kind": "verify", "checks": _complete_checks()}, op_id="op_verify")
    _submit(env, {"kind": "flag", "tag": "other", "note": "later"}, op_id="op_flag")
    before = copy.deepcopy(env["workspace"].paper_state(env["ref"]).reactions)
    replayed = replay_paper(env["workspace"], env["ref"])
    assert {reaction["reaction_id"]: reaction for reaction in replayed["reactions"]} == before
    assert replayed["seq"] == 3


# --------------------------------------------------------------------------- #
# Declaration channels: electronic_state / standard_state (D-040 / D-051, R4-1e)
# --------------------------------------------------------------------------- #


def _first_participant(env):
    reaction = _reaction(env)
    for group in ("reactants", "reagents", "products"):
        for participant in reaction.get(group) or []:
            if isinstance(participant, dict) and participant.get("participant_id"):
                return participant["participant_id"]
    raise AssertionError("the fixture reaction has no participant")


def _electronic_state_change(participant_id, charge=0, multiplicity=1):
    return {
        "kind": "electronic_state",
        "target": {"participant_id": participant_id},
        "value": {"charge": charge, "multiplicity": multiplicity},
    }


def _standard_state_change(step_id="st_cycle_a", state="solution", **extra):
    value = {"state": state}
    value.update(extra)
    return {"kind": "standard_state", "target": {"step_id": step_id}, "value": value}


def test_declaration_edit_kinds_are_registered():
    from rph_e.review.operations import EDIT_CHECK_RESET, EDIT_KINDS

    assert "electronic_state" in EDIT_KINDS
    assert "standard_state" in EDIT_KINDS
    assert EDIT_CHECK_RESET["electronic_state"] is None
    assert EDIT_CHECK_RESET["standard_state"] is None


def test_electronic_state_declaration_is_applied_verbatim(env):
    participant_id = _first_participant(env)
    before = _reaction(env)
    result = _submit(
        env,
        {"kind": "edit", "changes": [_electronic_state_change(participant_id, charge=-1, multiplicity=2)]},
    )
    after = _reaction(env)
    assert after["version"] == before["version"] + 1
    declared = next(
        participant
        for group in ("reactants", "reagents", "products")
        for participant in after.get(group) or []
        if participant.get("participant_id") == participant_id
    )
    assert declared["electronic_state"] == {"charge": -1, "multiplicity": 2}
    # Declarations are additive provenance: status/checks are untouched.
    assert after["status"] == before["status"]
    assert after["checks"] == before["checks"]
    event = result["event"]
    assert event["operation"]["changes"][0]["kind"] == "electronic_state"
    # Durable in the journal: a fresh replay exposes the declaration too.
    env["workspace"].invalidate(env["ref"]["project_id"], env["ref"]["paper_id"])
    replayed = env["workspace"].paper_state(env["ref"]).reactions[env["reaction_id"]]
    replayed_participant = next(
        participant
        for group in ("reactants", "reagents", "products")
        for participant in replayed.get(group) or []
        if participant.get("participant_id") == participant_id
    )
    assert replayed_participant["electronic_state"] == {"charge": -1, "multiplicity": 2}


def test_electronic_state_null_pair_is_preserved(env):
    participant_id = _first_participant(env)
    _submit(
        env,
        {"kind": "edit", "changes": [_electronic_state_change(participant_id, charge=None, multiplicity=None)]},
    )
    declared = next(
        participant
        for group in ("reactants", "reagents", "products")
        for participant in _reaction(env).get(group) or []
        if participant.get("participant_id") == participant_id
    )
    assert declared["electronic_state"] == {"charge": None, "multiplicity": None}


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "electronic_state", "value": {"charge": 0, "multiplicity": 1}},
        {"kind": "electronic_state", "target": {}, "value": {"charge": 0, "multiplicity": 1}},
        {"kind": "electronic_state", "target": {"participant_id": "pt_missing"}, "value": {"charge": 0, "multiplicity": 1}},
        {"kind": "electronic_state", "target": {"participant_id": "x"}, "value": "not-an-object"},
        {"kind": "electronic_state", "target": {"participant_id": "x"}, "value": {"charge": 0}},
        {"kind": "electronic_state", "target": {"participant_id": "x"}, "value": {"charge": True, "multiplicity": 1}},
        {"kind": "electronic_state", "target": {"participant_id": "x"}, "value": {"charge": 0, "multiplicity": 0}},
        {"kind": "electronic_state", "target": {"participant_id": "x"}, "value": {"charge": 0, "multiplicity": "1"}},
        {"kind": "electronic_state", "target": {"participant_id": "x"}, "value": {"charge": 0, "multiplicity": 1, "extra": 1}},
    ],
)
def test_electronic_state_shape_is_validated(env, change):
    if change.get("target", {}).get("participant_id") == "x":
        # Reuse the real participant where the shape otherwise passes validation.
        change = copy.deepcopy(change)
        change["target"]["participant_id"] = _first_participant(env)
    version = _reaction(env)["version"]
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "edit", "changes": [change]})
    assert error.value.code == "invalid_payload"
    assert _reaction(env)["version"] == version


def test_standard_state_declaration_is_applied(env):
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                _standard_state_change(
                    step_id="st_cycle_a", state="solution", concentration_molar=0.1
                ),
                _standard_state_change(step_id="st_cycle_b", state="gas"),
            ],
        },
    )
    reaction = _reaction(env)
    assert reaction["standard_states"]["st_cycle_a"] == {
        "state": "solution",
        "concentration_molar": 0.1,
        "declared_by": ACTOR["actor_id"],
    }
    assert reaction["standard_states"]["st_cycle_b"] == {
        "state": "gas",
        "declared_by": ACTOR["actor_id"],
    }
    # No step object exists on the RPH-E reaction: the declaration is a forward
    # channel, not a fabricated reaction-graph object.
    assert "steps" not in reaction


def test_standard_state_declared_by_is_preserved(env):
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                _standard_state_change(
                    state="solid", concentration_molar=1.5, declared_by="reviewer-9"
                )
            ],
        },
    )
    assert _reaction(env)["standard_states"]["st_cycle_a"]["declared_by"] == "reviewer-9"


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "standard_state", "value": {"state": "gas"}},
        {"kind": "standard_state", "target": {}, "value": {"state": "gas"}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": "gas"},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": ""}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": 3}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": "gas", "concentration_molar": "0.1"}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": "gas", "concentration_molar": 0}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": "gas", "concentration_molar": True}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": "gas", "declared_by": ""}},
        {"kind": "standard_state", "target": {"step_id": "s"}, "value": {"state": "gas", "extra": 1}},
    ],
)
def test_standard_state_shape_is_validated(env, change):
    version = _reaction(env)["version"]
    with pytest.raises(ReviewError) as error:
        _submit(env, {"kind": "edit", "changes": [change]})
    assert error.value.code == "invalid_payload"
    assert _reaction(env)["version"] == version
    assert "standard_states" not in _reaction(env)


def test_declarations_do_not_reset_a_verified_reaction(env):
    reaction = _reaction(env)
    evidence_id = reaction["evidence"][0]["evidence_id"]
    _submit(env, {"kind": "verify", "checks": _complete_checks(evidence_id)})
    verified = _reaction(env)
    assert verified["status"] == "verified"
    participant_id = _first_participant(env)
    _submit(
        env,
        {
            "kind": "edit",
            "changes": [
                _electronic_state_change(participant_id, charge=0, multiplicity=1),
                _standard_state_change(state="solution"),
            ],
        },
        op_id="op_decl",
    )
    after = _reaction(env)
    assert after["status"] == "verified"
    assert after["checks"] == verified["checks"]
    assert after["version"] == verified["version"] + 1


def test_declaration_edit_participant_must_exist(env):
    version = _reaction(env)["version"]
    with pytest.raises(ReviewError) as error:
        _submit(
            env,
            {"kind": "edit", "changes": [_electronic_state_change("pt_missing", charge=0, multiplicity=1)]},
        )
    assert error.value.code == "invalid_payload"
    assert _reaction(env)["version"] == version
