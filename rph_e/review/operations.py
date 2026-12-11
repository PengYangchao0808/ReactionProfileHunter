"""Frozen review operations applied to one reaction (TASKBOOK 3.2 ``Operation``).

These are the only mutations the HTTP surface allows — there is no arbitrary
JSON-Pointer write. Each function is pure: it takes a committed ``Reaction`` and
returns the next one, so the same code path serves the live command and the
journal replay.

Semantics pinned by the task book:

* ``verify`` needs all four checks complete — each with evidence **or** an
  explicit reason — before a reaction may become ``verified``;
* a substantive change to structure / conditions / outcomes resets the related
  check and pushes a verified record back to ``pending``;
* a ``pose`` edit (rotate/flip) bumps the version and the audit trail but leaves
  the review status untouched;
* ``flag``/``reject`` record a decision tag; ``undo`` is a compensation event
  handled by ``commands`` because it needs the event history;
* ``electronic_state`` / ``standard_state`` are the round-4 declaration channels
  of decisions D-040/D-051: ``edit`` changes that store the explicitly declared
  electronic-state pair on one participant and one step's standard state on the
  reaction (``standard_states``), without resetting any review check.
"""

from __future__ import annotations

import copy
import math
import uuid
from typing import Any

from rph_e.review.errors import ReviewError

__all__ = [
    "CHECKS_KEYS",
    "DECISION_TAGS",
    "EDIT_KINDS",
    "apply_operation",
    "apply_undo",
    "reset_checks_for_edit",
    "validate_operation",
]

CHECKS_KEYS = ("structures", "conditions", "outcomes", "provenance")
CHECK_RESULTS = ("unchecked", "matched", "not_reported", "needs_fix")
DECISION_TAGS = ("structure", "conditions", "outcome", "evidence", "out_of_scope", "other")
EDIT_KINDS = (
    "description",
    "conditions",
    "outcomes",
    "participants",
    "structure",
    "pose",
    "checks",
    # Round-4 declaration channels (approved contract increment, D-040/D-051):
    # ACP submits the human-declared electronic state of one participant and the
    # standard state of one reaction-graph step as ordinary ``edit`` changes.
    "electronic_state",
    "standard_state",
)
OPERATION_KINDS = (
    "edit",
    "verify",
    "flag",
    "reject",
    "undo",
    "adopt_proposal",
    "set_template",
)

#: ``edit.kind`` -> the check it invalidates (None: not a substantive change).
#: Declarations are additive provenance channels, not edits of the reported
#: experiment, so they never reset a review check.
EDIT_CHECK_RESET: dict[str, str | None] = {
    "description": None,
    "conditions": "conditions",
    "outcomes": "outcomes",
    "participants": "structures",
    "structure": "structures",
    "pose": None,
    "checks": None,
    "electronic_state": None,
    "standard_state": None,
}

#: Electronic-state declaration: exactly the D-040 pair (both nullable).
_ELECTRONIC_STATE_KEYS = ("charge", "multiplicity")
#: Standard-state declaration keys (D-022: ``state`` required, rest optional).
_STANDARD_STATE_KEYS = ("state", "concentration_molar", "declared_by")

_EMPTY_CHECK = {"result": "unchecked", "evidence_ids": [], "reason": None}


def _invalid(message: str) -> ReviewError:
    return ReviewError("invalid_payload", message)


def _require_string(value: object, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value):
        raise _invalid(f"{name} must be a non-empty string")
    return value


def _require_mapping(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid(f"{name} must be an object")
    return value


def _validate_electronic_state(change: dict[str, Any]) -> None:
    """Validate one D-040 electronic-state declaration change.

    The pair is explicit and must be submitted together (``charge`` and
    ``multiplicity`` keys are both required, each nullable); the server never
    infers a value.  ``multiplicity`` must be ``>= 1`` when declared.
    """

    target = _require_mapping(change.get("target"), "electronic_state.target")
    _require_string(target.get("participant_id"), "electronic_state.target.participant_id")
    value = _require_mapping(change.get("value"), "electronic_state.value")
    unknown = set(value) - set(_ELECTRONIC_STATE_KEYS)
    if unknown:
        raise _invalid(f"unknown electronic_state fields: {sorted(unknown)}")
    missing = [key for key in _ELECTRONIC_STATE_KEYS if key not in value]
    if missing:
        raise _invalid(f"electronic_state.value is missing {missing} (the pair is submitted together)")
    charge = value.get("charge")
    if charge is not None and (not isinstance(charge, int) or isinstance(charge, bool)):
        raise _invalid("electronic_state.value.charge must be an integer or null")
    multiplicity = value.get("multiplicity")
    if multiplicity is not None:
        if (
            not isinstance(multiplicity, int)
            or isinstance(multiplicity, bool)
            or multiplicity < 1
        ):
            raise _invalid("electronic_state.value.multiplicity must be an integer >= 1 or null")


def _validate_standard_state(change: dict[str, Any]) -> None:
    """Validate one D-051 standard-state declaration change.

    ``state`` is an open vocabulary (non-empty string); ``concentration_molar``
    is an optional positive number and ``declared_by`` an optional non-empty
    actor id.  A reaction in the RPH-E projection has no step objects, so the
    ``step_id`` target is a forward channel for P/F and is not existence-checked
    here (the UI disables the input when no step projection exists).
    """

    target = _require_mapping(change.get("target"), "standard_state.target")
    _require_string(target.get("step_id"), "standard_state.target.step_id")
    value = _require_mapping(change.get("value"), "standard_state.value")
    unknown = set(value) - set(_STANDARD_STATE_KEYS)
    if unknown:
        raise _invalid(f"unknown standard_state fields: {sorted(unknown)}")
    state = value.get("state")
    if not isinstance(state, str) or not state.strip():
        raise _invalid("standard_state.value.state must be a non-empty string")
    concentration = value.get("concentration_molar")
    if concentration is not None:
        if (
            isinstance(concentration, bool)
            or not isinstance(concentration, (int, float))
            or not math.isfinite(float(concentration))
            or float(concentration) <= 0
        ):
            raise _invalid(
                "standard_state.value.concentration_molar must be a positive number or null"
            )
    declared_by = value.get("declared_by")
    if declared_by is not None and (not isinstance(declared_by, str) or not declared_by.strip()):
        raise _invalid("standard_state.value.declared_by must be a non-empty string or null")


def _validate_checks(checks: object, *, require_complete: bool) -> dict[str, Any]:
    if not isinstance(checks, dict):
        raise _invalid("checks must be an object")
    unknown = set(checks) - set(CHECKS_KEYS)
    if unknown:
        raise _invalid(f"unknown check keys: {sorted(unknown)}")
    for key in CHECKS_KEYS:
        if key not in checks:
            raise _invalid(f"checks.{key} is required")
        check = checks[key]
        if not isinstance(check, dict):
            raise _invalid(f"checks.{key} must be an object")
        if check.get("result") not in CHECK_RESULTS:
            raise _invalid(f"checks.{key}.result must be one of {list(CHECK_RESULTS)}")
        evidence_ids = check.get("evidence_ids")
        if not isinstance(evidence_ids, list) or any(not isinstance(item, str) for item in evidence_ids):
            raise _invalid(f"checks.{key}.evidence_ids must be a list of ids")
        reason = check.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise _invalid(f"checks.{key}.reason must be a string or null")
        if require_complete:
            if check["result"] == "unchecked":
                raise _invalid(f"verify requires checks.{key} to be explicitly resolved, not 'unchecked'")
            if check["result"] == "needs_fix":
                raise _invalid(f"verify is blocked while checks.{key} is 'needs_fix'")
            if not evidence_ids and not (isinstance(reason, str) and reason.strip()):
                raise _invalid(f"verify requires evidence or an explicit reason for checks.{key}")
    return copy.deepcopy(checks)


def validate_operation(operation: object) -> dict[str, Any]:
    """Validate the discriminator union; returns the operation unchanged."""
    if not isinstance(operation, dict):
        raise _invalid("operation must be an object")
    kind = operation.get("kind")
    if kind not in OPERATION_KINDS:
        raise _invalid(f"unknown operation kind {kind!r}")
    if kind == "edit":
        changes = operation.get("changes")
        if not isinstance(changes, list) or not changes:
            raise _invalid("edit.changes must contain at least one edit")
        for change in changes:
            if not isinstance(change, dict) or change.get("kind") not in EDIT_KINDS:
                raise _invalid(f"unknown edit kind in {change!r}")
            edit_kind = change["kind"]
            if edit_kind == "description" and "value" not in change:
                raise _invalid("description edit requires value")
            if edit_kind == "conditions" and not isinstance(change.get("value"), dict):
                raise _invalid("conditions edit requires an object value")
            if edit_kind == "outcomes" and not isinstance(change.get("value"), list):
                raise _invalid("outcomes edit requires a list value")
            if edit_kind == "participants":
                for key in ("reactants", "reagents", "products"):
                    if not isinstance(change.get(key), list):
                        raise _invalid(f"participants edit requires a {key} list")
            if edit_kind == "structure":
                _require_string(change.get("participant_id"), "structure.participant_id")
                if not isinstance(change.get("value"), dict):
                    raise _invalid("structure edit requires a Field<Mol> value")
            if edit_kind == "pose":
                _require_string(change.get("participant_id"), "pose.participant_id")
                if not isinstance(change.get("value"), dict):
                    raise _invalid("pose edit requires a depiction object")
            if edit_kind == "checks":
                _validate_checks(change.get("value"), require_complete=False)
            if edit_kind == "electronic_state":
                _validate_electronic_state(change)
            if edit_kind == "standard_state":
                _validate_standard_state(change)
        note = operation.get("note")
        if note is not None and not isinstance(note, str):
            raise _invalid("edit.note must be a string or null")
    elif kind == "verify":
        _validate_checks(operation.get("checks"), require_complete=True)
    elif kind in ("flag", "reject"):
        if operation.get("tag") not in DECISION_TAGS:
            raise _invalid(f"{kind}.tag must be one of {list(DECISION_TAGS)}")
        note = operation.get("note")
        if kind == "reject" and not (isinstance(note, str) and note.strip()):
            raise _invalid("reject requires a note")
        if note is not None and not isinstance(note, str):
            raise _invalid(f"{kind}.note must be a string or null")
    elif kind == "undo":
        _require_string(operation.get("target_event_id"), "undo.target_event_id")
    elif kind == "adopt_proposal":
        _require_string(operation.get("proposal_id"), "adopt_proposal.proposal_id")
    elif kind == "set_template":
        for key in ("participant_id", "crop_id", "scope_label"):
            _require_string(operation.get(key), f"set_template.{key}")
    return operation


def _decision(event_id: str, actor_id: str, at: str, tag: str | None, note: str | None) -> dict[str, Any]:
    return {"event_id": event_id, "actor_id": actor_id, "at": at, "tag": tag, "note": note}


def _find_participant(reaction: dict[str, Any], participant_id: str) -> dict[str, Any]:
    for group in ("reactants", "reagents", "products"):
        for participant in reaction.get(group) or []:
            if participant.get("participant_id") == participant_id:
                return participant
    raise _invalid(f"no participant {participant_id!r} on this reaction")


def _apply_edit(
    after: dict[str, Any],
    change: dict[str, Any],
    *,
    reset: set[str],
    actor_id: str,
) -> None:
    kind = change["kind"]
    if kind == "description":
        after["description"] = copy.deepcopy(change["value"])
    elif kind == "conditions":
        after["conditions"] = copy.deepcopy(change["value"])
    elif kind == "outcomes":
        after["outcomes"] = copy.deepcopy(change["value"])
    elif kind == "participants":
        for group in ("reactants", "reagents", "products"):
            after[group] = copy.deepcopy(change[group])
    elif kind == "structure":
        participant = _find_participant(after, change["participant_id"])
        participant["structure"] = copy.deepcopy(change["value"])
    elif kind == "pose":
        participant = _find_participant(after, change["participant_id"])
        structure = participant.get("structure") or {}
        mol = structure.get("value")
        if not isinstance(mol, dict):
            raise _invalid("a pose edit needs a reported structure to derive from")
        mol["depiction"] = copy.deepcopy(change["value"])
        structure["origin"] = "human"
        participant["structure"] = structure
    elif kind == "checks":
        after["checks"] = _validate_checks(change["value"], require_complete=False)
    elif kind == "electronic_state":
        # D-040 declaration channel: store the explicitly declared pair on the
        # participant; null stays null (never inferred).
        participant = _find_participant(
            after, change["target"]["participant_id"]
        )
        participant["electronic_state"] = {
            "charge": change["value"]["charge"],
            "multiplicity": change["value"]["multiplicity"],
        }
    elif kind == "standard_state":
        # D-051 declaration channel: a reaction-graph step id is a forward
        # reference (E has no step objects); store the declaration verbatim with
        # the declaring actor for provenance.
        value = change["value"]
        declaration: dict[str, Any] = {"state": str(value["state"])}
        concentration = value.get("concentration_molar")
        if concentration is not None:
            declaration["concentration_molar"] = float(concentration)
        declaration["declared_by"] = value.get("declared_by") or actor_id
        after.setdefault("standard_states", {})[str(change["target"]["step_id"])] = declaration
    check_key = EDIT_CHECK_RESET[kind]
    if check_key is not None:
        reset.add(check_key)


def apply_operation(
    reaction: dict[str, Any],
    operation: dict[str, Any],
    *,
    actor_id: str,
    event_id: str,
    at: str,
    proposal: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Apply *operation* and return ``(after, template_added)``."""
    operation = validate_operation(operation)
    kind = operation["kind"]
    after = copy.deepcopy(reaction)
    template_added: dict[str, Any] | None = None

    if kind == "undo":
        raise _invalid("undo is handled by the command layer")

    if kind == "edit":
        reset: set[str] = set()
        for change in operation["changes"]:
            _apply_edit(after, change, reset=reset, actor_id=actor_id)
        for check_key in reset:
            after["checks"][check_key] = copy.deepcopy(_EMPTY_CHECK)
        if reset and after.get("status") == "verified":
            # A substantive change invalidates the verification.
            after["status"] = "pending"
        after["last_decision"] = _decision(event_id, actor_id, at, None, operation.get("note"))

    elif kind == "verify":
        checks = _validate_checks(operation["checks"], require_complete=True)
        known_evidence = {
            item.get("evidence_id")
            for item in reaction.get("evidence") or []
            if isinstance(item, dict)
        }
        for check_key, check in checks.items():
            unknown = set(check["evidence_ids"]) - known_evidence
            if unknown:
                raise _invalid(
                    f"checks.{check_key} references evidence not present on this reaction: {sorted(unknown)}"
                )
        after["checks"] = checks
        after["status"] = "verified"
        after["last_decision"] = _decision(event_id, actor_id, at, None, None)

    elif kind in ("flag", "reject"):
        after["status"] = "flagged" if kind == "flag" else "rejected"
        after["last_decision"] = _decision(
            event_id, actor_id, at, operation["tag"], operation.get("note")
        )

    elif kind == "adopt_proposal":
        if proposal is None:
            raise ReviewError("not_found", f"proposal {operation['proposal_id']!r} does not exist")
        candidate = copy.deepcopy(proposal["candidate"])
        # Keep identity/version of the live row; the candidate supplies content.
        candidate["reaction_id"] = reaction["reaction_id"]
        candidate["project_id"] = reaction["project_id"]
        candidate["paper_id"] = reaction["paper_id"]
        candidate["legacy"] = copy.deepcopy(reaction.get("legacy"))
        candidate["checks"] = {key: copy.deepcopy(_EMPTY_CHECK) for key in CHECKS_KEYS}
        candidate["status"] = "pending"
        candidate["last_decision"] = _decision(event_id, actor_id, at, None, None)
        after = candidate

    elif kind == "set_template":
        participant = _find_participant(after, operation["participant_id"])
        structure = participant.get("structure") or {}
        mol = structure.get("value")
        molblock = mol.get("molblock_v3000") if isinstance(mol, dict) else None
        if not isinstance(molblock, str) or not molblock:
            raise _invalid("set_template needs a participant with a saved molblock")
        crops = {crop.get("crop_id") for crop in after.get("source_crops") or []}
        if operation["crop_id"] not in crops:
            raise _invalid(
                f"crop {operation['crop_id']!r} is not attached to this reaction; "
                "a template may only reference a checked crop of the same paper"
            )
        template_added = {
            "template_id": f"tpl_{uuid.uuid4().hex[:16]}",
            "revision": 1,
            "scope_label": operation["scope_label"],
            "role": participant.get("role"),
            "source_reaction_id": reaction["reaction_id"],
            "source_participant_id": operation["participant_id"],
            "source_crop_id": operation["crop_id"],
            "molblock_v3000": molblock,
            "created_by": actor_id,
            "created_at": at,
        }
        after["template_ref"] = template_added["template_id"]
        after["last_decision"] = _decision(event_id, actor_id, at, None, None)

    after["version"] = reaction["version"] + 1
    after["updated_at"] = at
    return after, template_added


def apply_undo(
    reaction: dict[str, Any],
    target_event: dict[str, Any],
    *,
    actor_id: str,
    event_id: str,
    at: str,
) -> dict[str, Any]:
    """Compensation event: restore the status and checks the undone decision saw.

    Only the decision is compensated — content edits that arrived afterwards stay
    in the audit trail and in the reaction, exactly as the task book requires
    ("恢复旧审核状态和核对项，再递增版本").
    """
    before = target_event.get("before") or {}
    after = copy.deepcopy(reaction)
    after["status"] = before.get("status", "pending")
    after["checks"] = copy.deepcopy(before.get("checks") or {})
    previous_decision = before.get("last_decision")
    after["last_decision"] = copy.deepcopy(previous_decision) if previous_decision else None
    after["version"] = reaction["version"] + 1
    after["updated_at"] = at
    return after
