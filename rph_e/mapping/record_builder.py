"""E -> P ``rph_p_record.v1`` builder (R3-2 S2-1; design section 6.4).

``rph_e.mapping.rph_p_record`` (R3-1a) already turns one verified ChemEx V2
reaction into a single ``rph_p_record.v1`` explain record and writes the E -> P
hand-off bundle.  This module adds the two pieces rule B1/D-028 require at the
*batch* boundary:

* an ``explain`` record may carry the observed outcome (``observed``);
* a ``predict`` record is built **only** through the white-list constructor
  :mod:`rph_e.mapping.predict_input` — no products, no outcome, no evidence, no
  conditions (rule B1, decision D-014) — and is therefore identical no matter how
  the real product or the reported yield is edited (B-1);
* a row without a reported structure never aborts the batch: it becomes an
  ``unresolved`` entry with reason ``no_structures`` (decision D-028), and every
  other row is still built;
* the round-4 declaration channels are read and projected (D-040/D-051, R4-1e):
  ``participant.electronic_state`` becomes the record compounds'
  ``charge``/``multiplicity`` and ``reaction.standard_states`` is carried into the
  record provenance keyed by its forward step id (the P-side step attachment is a
  follow-up consumer).  Nothing is inferred: an absent declaration stays
  ``null``/omitted.  Two conflicting declarations for the same species raise
  ``identity_conflict`` (``rph_core.v5.contracts.IdentityConflict``).

The builder is deterministic: record ids and digests are derived from content
only (no timestamps, no run ids), so two runs over the same input produce
byte-identical records.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from rph_core.v5.contracts import IdentityConflict
from rph_core.v5.mechanism.minimal.models import MODES, REACTION_TYPES, validate_record

from rph_e.contracts import HASH_ALGORITHM, canonical_json, sha256_hex
from rph_e.mapping.predict_input import (
    PARTICIPANT_ROLE_MAP,
    PREDICT_P_ROLES,
    PredictInputError,
    check_identity_conflicts,
    participant_identity_declarations,
    predict_participants_from_reaction,
    reaction_to_predict_input,
    reported_participant_smiles,
)
from rph_e.mapping.rph_p_record import (
    SCHEMA_RPH_P_RECORD,
    RphPRecordError,
    reaction_to_rph_p_record,
)

__all__ = [
    "REASON_IDENTITY_CONFLICT",
    "REASON_INVALID_RECORD",
    "REASON_NOT_VERIFIED",
    "REASON_NO_STRUCTURES",
    "SCHEMA_RECORD_BATCH",
    "SCHEMA_UNRESOLVED_RECORD",
    "STANDARD_STATE_KEYS",
    "build_explain_record",
    "build_predict_record",
    "build_record",
    "build_record_batch",
    "explain_input_digest",
    "is_unresolved",
]

#: Schema tag of an unresolved (never fabricated) E -> P row.
SCHEMA_UNRESOLVED_RECORD = "rph_p_record_unresolved.v1"

#: Schema tag of the batch result returned by :func:`build_record_batch`.
SCHEMA_RECORD_BATCH = "e2p_record_batch.v1"

STATUS_UNRESOLVED = "unresolved"
REASON_NO_STRUCTURES = "no_structures"
REASON_NOT_VERIFIED = "not_verified"
REASON_INVALID_RECORD = "invalid_record"
REASON_IDENTITY_CONFLICT = "identity_conflict"

VERIFIED_STATUS = "verified"

#: Keys of the D-051 per-step standard-state declaration (R4-1e shape).
STANDARD_STATE_KEYS = ("state", "concentration_molar", "declared_by")


def is_unresolved(entry: Mapping[str, Any]) -> bool:
    """True when :func:`build_record` returned an unresolved row instead of a record."""

    return str(entry.get("status") or "") == STATUS_UNRESOLVED


def _unresolved(
    reaction: Mapping[str, Any],
    *,
    reason: str,
    message: str,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_UNRESOLVED_RECORD,
        "status": STATUS_UNRESOLVED,
        "reason": reason,
        "source_reaction_id": str(reaction.get("reaction_id") or ""),
        "message": message,
    }


def _check_mode(mode: str) -> None:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {list(MODES)}, got {mode!r}")


def _check_reaction_type(reaction_type: str) -> None:
    if reaction_type not in REACTION_TYPES:
        raise ValueError(
            f"reaction_type must be one of {list(REACTION_TYPES)}, got {reaction_type!r}"
        )


# ---------------------------------------------------------------------------
# Round-4 declarations (D-040 electronic state / D-051 standard state)
# ---------------------------------------------------------------------------


def _standard_states(reaction: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalize the declared per-step standard states (D-051 / R4-1e shape).

    ``reaction.standard_states`` maps a forward step id to
    ``{state, concentration_molar?, declared_by?}``.  The declarations are copied
    (never inferred); a malformed declaration is rejected as
    ``invalid_predict_input`` instead of being silently dropped.  Keys are sorted
    so the carried mapping is byte-deterministic.
    """

    raw = reaction.get("standard_states")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise PredictInputError(
            "invalid_predict_input",
            f"reaction.standard_states must be an object, got {type(raw).__name__}",
            "reaction.standard_states",
        )
    declarations: dict[str, dict[str, Any]] = {}
    for raw_step_id in sorted(raw, key=lambda item: str(item)):
        step_id = str(raw_step_id or "").strip()
        if not step_id:
            raise PredictInputError(
                "invalid_predict_input",
                "reaction.standard_states keys must be non-empty step ids",
                "reaction.standard_states",
            )
        declaration = raw[raw_step_id]
        if not isinstance(declaration, Mapping):
            raise PredictInputError(
                "invalid_predict_input",
                f"standard_state for step {step_id!r} must be an object",
                f"reaction.standard_states[{step_id!r}]",
            )
        unknown = sorted(set(declaration) - set(STANDARD_STATE_KEYS))
        if unknown:
            raise PredictInputError(
                "invalid_predict_input",
                f"standard_state for step {step_id!r} has unknown fields {unknown}",
                f"reaction.standard_states[{step_id!r}]",
            )
        state = declaration.get("state")
        if not isinstance(state, str) or not state.strip():
            raise PredictInputError(
                "invalid_predict_input",
                f"standard_state for step {step_id!r} needs a non-empty state",
                f"reaction.standard_states[{step_id!r}].state",
            )
        normalized: dict[str, Any] = {"state": state.strip()}
        concentration = declaration.get("concentration_molar")
        if concentration is not None:
            if isinstance(concentration, bool) or not isinstance(concentration, (int, float)):
                raise PredictInputError(
                    "invalid_predict_input",
                    f"standard_state.concentration_molar for step {step_id!r} must be a "
                    f"positive number or null",
                    f"reaction.standard_states[{step_id!r}].concentration_molar",
                )
            if not float(concentration) > 0:
                raise PredictInputError(
                    "invalid_predict_input",
                    f"standard_state.concentration_molar for step {step_id!r} must be positive",
                    f"reaction.standard_states[{step_id!r}].concentration_molar",
                )
            normalized["concentration_molar"] = float(concentration)
        declared_by = declaration.get("declared_by")
        if declared_by is not None:
            if not isinstance(declared_by, str) or not declared_by.strip():
                raise PredictInputError(
                    "invalid_predict_input",
                    f"standard_state.declared_by for step {step_id!r} must be a non-empty "
                    "string or null",
                    f"reaction.standard_states[{step_id!r}].declared_by",
                )
            normalized["declared_by"] = declared_by.strip()
        declarations[step_id] = normalized
    return declarations


def _attach_standard_states(
    record: dict[str, Any], reaction: Mapping[str, Any]
) -> dict[str, Any]:
    """Carry the D-051 declarations on the record for the P-side step consumer."""

    declarations = _standard_states(reaction)
    if not declarations:
        return record
    provenance = record.get("provenance")
    if not isinstance(provenance, dict):
        provenance = {}
        record["provenance"] = provenance
    provenance["standard_states"] = declarations
    return record


def _apply_declared_electronic_states(
    record: dict[str, Any], reaction: Mapping[str, Any]
) -> dict[str, Any]:
    """Write the declared D-040 identities onto the record compounds.

    Declarations are matched by ``participant_id`` first, then by reported SMILES;
    an absent declaration leaves the compound untouched (the P input then keeps
    the explicit null identity of section 6.5).  Contradictory declarations for
    the same species raise ``identity_conflict``.
    """

    declarations = participant_identity_declarations(
        reaction, groups=("reactants", "reagents", "products")
    )
    if not declarations:
        return record
    check_identity_conflicts(declarations)
    by_participant = {
        item["participant_id"]: (item["charge"], item["multiplicity"])
        for item in declarations
        if item["participant_id"]
    }
    by_smiles: dict[str, tuple[int | None, int | None]] = {}
    for item in declarations:
        if not item["smiles"]:
            continue
        pair = (item["charge"], item["multiplicity"])
        previous = by_smiles.get(item["smiles"])
        # Prefer a real declaration over an explicit null pair for the fallback
        # match; real-vs-real conflicts were already rejected above.
        if previous is None or (previous == (None, None) and pair != (None, None)):
            by_smiles[item["smiles"]] = pair
    for compound in record.get("compounds") or []:
        if not isinstance(compound, dict):
            continue
        pair = None
        participant_id = str(compound.get("participant_id") or "")
        if participant_id and participant_id in by_participant:
            pair = by_participant[participant_id]
        else:
            pair = by_smiles.get(str(compound.get("smiles") or ""))
        if pair is not None:
            compound["charge"] = pair[0]
            compound["multiplicity"] = pair[1]
    return record





# ---------------------------------------------------------------------------
# PREDICT: the white-listed record
# ---------------------------------------------------------------------------


def _predict_compounds(predict_input: Mapping[str, Any]) -> list[dict[str, Any]]:
    compounds: list[dict[str, Any]] = []
    for participant in predict_input.get("participants") or []:
        source_role = str(participant.get("role") or "")
        p_role = str(
            participant.get("p_role") or PARTICIPANT_ROLE_MAP.get(source_role, "spectator")
        )
        compound: dict[str, Any] = {
            "role": p_role,
            "smiles": str(participant["smiles"]),
            # Identity null semantics (design section 6.5): the value is the
            # *declared* D-040 electronic state when the E layer has one, and an
            # explicit ``null`` otherwise -- 0/1 is never invented (rule A4 then
            # refuses a real dispatch, which is the honest outcome).
            "charge": participant.get("charge"),
            "multiplicity": participant.get("multiplicity"),
        }
        label = participant.get("label")
        if isinstance(label, str) and label:
            compound["label"] = label
        compounds.append(compound)
    return compounds


def _predict_record_id(reaction: Mapping[str, Any], input_digest: str) -> str:
    identity = {
        "reaction_id": str(reaction.get("reaction_id") or ""),
        "mode": "predict",
        "input_digest": input_digest,
    }
    return "e2p_" + sha256_hex(canonical_json(identity))[:16]


def build_predict_record(
    reaction: Mapping[str, Any],
    *,
    reaction_type: str = "nitrone_3_2",
) -> dict[str, Any]:
    """Build a white-listed PREDICT ``rph_p_record.v1``.

    Returns an unresolved entry (``status == "unresolved"``, reason
    ``no_structures``) when the reaction has no reported input-side structure
    (decision D-028); it never invents a structure and never raises for that case.
    """

    _check_mode("predict")
    _check_reaction_type(reaction_type)
    if not isinstance(reaction, Mapping):
        raise PredictInputError("invalid_predict_input", "reaction must be an object", "$")
    if reaction.get("status") != VERIFIED_STATUS:
        return _unresolved(
            reaction,
            reason=REASON_NOT_VERIFIED,
            message=f"only verified reactions may become P records, got {reaction.get('status')!r}",
        )
    participants = predict_participants_from_reaction(reaction)
    if not participants:
        return _unresolved(
            reaction,
            reason=REASON_NO_STRUCTURES,
            message=(
                "reaction has no reported reactant/catalyst/reagent/solvent/additive "
                "structure; refusing to fabricate a PREDICT input"
            ),
        )
    predict_input = reaction_to_predict_input(reaction, reaction_type=reaction_type)
    input_digest = str(predict_input["input_digest"])
    reaction_id = reaction.get("reaction_id")
    record: dict[str, Any] = {
        "schema_version": SCHEMA_RPH_P_RECORD,
        "record_id": _predict_record_id(reaction, input_digest),
        "reaction_type": reaction_type,
        "mode": "predict",
        "compounds": _predict_compounds(predict_input),
        # Decision D-014: experimental conditions never enter a PREDICT input.
        "conditions": {},
        "observed": {},
        "source_rows": [str(reaction_id)] if reaction_id else [],
        "provenance": {
            "source": "chemex_v2_verified_reaction",
            "reaction_id": reaction_id,
            "paper_id": reaction.get("paper_id"),
            "project_id": reaction.get("project_id"),
            "hash_algorithm": HASH_ALGORITHM,
            "projection": "rph_e_predict_input",
        },
        "derivation": {
            "research_mode": "predict",
            "input_digest": input_digest,
        },
    }
    record = _attach_standard_states(record, reaction)
    validate_record(record)
    return record


def _declared_p_roles(reaction: Mapping[str, Any]) -> dict[str, str]:
    """Declared E->P role overrides (``p_role``) keyed by reported SMILES.

    The native V2 schema cannot express the P-side active-species/dipolarophile
    distinction; an adapter that knows it may declare ``p_role`` on a participant.
    The role is then *projected* verbatim (never guessed): without a declaration
    the frozen ``PARTICIPANT_ROLE_MAP`` default is used.
    """

    roles: dict[str, str] = {}
    for group in ("reactants", "reagents"):
        raw = reaction.get(group)
        if isinstance(raw, (str, bytes)) or not isinstance(raw, (list, tuple)):
            continue
        for participant in raw:
            if not isinstance(participant, Mapping):
                continue
            p_role = participant.get("p_role")
            if not isinstance(p_role, str) or p_role.strip() not in PREDICT_P_ROLES:
                continue
            smiles = reported_participant_smiles(participant)
            if smiles:
                roles[smiles] = p_role.strip()
    return roles


def _apply_declared_p_roles(
    record: dict[str, Any], reaction: Mapping[str, Any]
) -> dict[str, Any]:
    roles = _declared_p_roles(reaction)
    if not roles:
        return record
    for compound in record.get("compounds") or []:
        if not isinstance(compound, dict) or str(compound.get("role")) in ("product", "byproduct"):
            continue
        declared = roles.get(str(compound.get("smiles") or ""))
        if declared:
            compound["role"] = declared
    return record


# ---------------------------------------------------------------------------
# EXPLAIN: the observed record
# ---------------------------------------------------------------------------


def explain_input_digest(record: Mapping[str, Any]) -> str:
    """Deterministic digest of an explain record (the answer *is* an input here).

    Uses the E-layer hash family (RFC 8785 JCS + SHA-256, lowercase hex, as
    tagged by ``rph_e.contracts.HASH_ALGORITHM``), the same family as the
    ``predict_input.v1`` digest.
    """

    content = {key: value for key, value in record.items() if key != "derivation"}
    return sha256_hex(canonical_json(content))


def build_explain_record(
    reaction: Mapping[str, Any],
    *,
    reaction_type: str = "nitrone_3_2",
    literature_graph: Mapping[str, Any] | None = None,
    observation_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an EXPLAIN ``rph_p_record.v1`` carrying ``observed`` (rule 6.4).

    Returns an unresolved entry for a reaction without reported structures
    (decision D-028) instead of raising, so a batch never aborts.
    """

    _check_mode("explain")
    _check_reaction_type(reaction_type)
    if not isinstance(reaction, Mapping):
        raise PredictInputError("invalid_predict_input", "reaction must be an object", "$")
    if reaction.get("status") != VERIFIED_STATUS:
        return _unresolved(
            reaction,
            reason=REASON_NOT_VERIFIED,
            message=f"only verified reactions may become P records, got {reaction.get('status')!r}",
        )
    try:
        record = reaction_to_rph_p_record(
            reaction,
            mode="explain",
            reaction_type=reaction_type,
            literature_graph=literature_graph,
            observation_evidence=observation_evidence,
        )
    except RphPRecordError as exc:
        reason = REASON_NO_STRUCTURES if exc.code == "no_structures" else str(exc.code)
        return _unresolved(reaction, reason=reason, message=str(exc))
    record = _apply_declared_p_roles(record, reaction)
    # D-040: the declared electronic state is projected onto the record compounds
    # (input side and, for EXPLAIN, the observed product endpoint); an absent
    # declaration leaves the compound unchanged.  D-051: step standard states are
    # carried in provenance for the P-side step consumer.
    record = _apply_declared_electronic_states(record, reaction)
    record = _attach_standard_states(record, reaction)
    record["derivation"] = {
        "research_mode": "explain",
        "input_digest": explain_input_digest(record),
        "source_reaction_id": str(reaction.get("reaction_id") or ""),
    }
    validate_record(record)
    return record


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------


def build_record(
    reaction: Mapping[str, Any],
    *,
    mode: str = "explain",
    reaction_type: str = "nitrone_3_2",
    literature_graph: Mapping[str, Any] | None = None,
    observation_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one P record; return an unresolved entry instead of raising per row.

    The returned mapping is either a validated ``rph_p_record.v1`` object or an
    unresolved entry (``status == "unresolved"``; see :func:`is_unresolved`).
    """

    _check_mode(mode)
    _check_reaction_type(reaction_type)
    if not isinstance(reaction, Mapping):
        raise PredictInputError("invalid_predict_input", "reaction must be an object", "$")
    if mode == "predict":
        return build_predict_record(reaction, reaction_type=reaction_type)
    return build_explain_record(
        reaction,
        reaction_type=reaction_type,
        literature_graph=literature_graph,
        observation_evidence=observation_evidence,
    )


def build_record_batch(
    reactions: Iterable[Mapping[str, Any]],
    *,
    mode: str = "explain",
    reaction_type: str = "nitrone_3_2",
    literature_graph: Mapping[str, Any] | None = None,
    observation_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a batch of records; unresolved rows are reported, never fabricated.

    An unverified, structure-less or otherwise unconvertible row is collected in
    ``unresolved`` with its reason and does not interrupt the remaining rows
    (decision D-028).
    """

    _check_mode(mode)
    _check_reaction_type(reaction_type)
    records: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for reaction in reactions:
        if not isinstance(reaction, Mapping):
            unresolved.append(
                {
                    "schema_version": SCHEMA_UNRESOLVED_RECORD,
                    "status": STATUS_UNRESOLVED,
                    "reason": REASON_INVALID_RECORD,
                    "source_reaction_id": "",
                    "message": f"reaction row must be an object, got {type(reaction).__name__}",
                }
            )
            continue
        try:
            entry = build_record(
                reaction,
                mode=mode,
                reaction_type=reaction_type,
                literature_graph=literature_graph,
                observation_evidence=observation_evidence,
            )
        except (RphPRecordError, PredictInputError) as exc:
            unresolved.append(
                _unresolved(reaction, reason=REASON_INVALID_RECORD, message=str(exc))
            )
            continue
        except IdentityConflict as exc:
            # D-040: contradictory electronic-state declarations are reported, not
            # silently resolved; the rest of the batch continues (D-028 spirit).
            unresolved.append(
                _unresolved(reaction, reason=REASON_IDENTITY_CONFLICT, message=str(exc))
            )
            continue
        if is_unresolved(entry):
            unresolved.append(entry)
        else:
            records.append(entry)
    return {
        "schema_version": SCHEMA_RECORD_BATCH,
        "mode": mode,
        "reaction_type": reaction_type,
        "records": records,
        "unresolved": unresolved,
        "counts": {
            "records": len(records),
            "unresolved": len(unresolved),
            "total": len(records) + len(unresolved),
        },
    }
