"""White-listed PREDICT input builder (rule B1, design section 3 B1 / 6.4).

Rule B1 forbids PREDICT from reading the answer: a PREDICT input may carry only

* the reaction type,
* the participants whose role is a reactant (``substrate``), catalyst, reagent,
  solvent or additive, together with their *reported structure*, and
* the declared identity of those participants (charge / multiplicity, which may
  be ``null`` when the E layer does not declare an electronic state).  The
  declaration is the additive D-040 channel written by the review workbench
  (``participant.electronic_state = {charge, multiplicity}``, R4-1e); it is
  copied verbatim, never inferred.

Everything else is answer leakage and is rejected with the stable error code
``predict_input_leakage`` (B-2): products/byproducts, ``outcome``/yields/
selectivity, evidence quotes/crops, templates aligned to the real product,
review proposals/notes and observed atom mappings.  Experimental conditions are
deliberately **not** part of the whitelist either (decision D-014): conditions
are ML condition features (B6), never RPH-C planning inputs.

The builder is intentionally strict about *keys*: a mapping handed to
:func:`build_predict_input` may contain only the fields listed in
:data:`ALLOWED_PREDICT_INPUT_KEYS` / :data:`ALLOWED_PARTICIPANT_KEYS`.  The only
sanctioned way to turn a ChemEx V2 ``Reaction`` into a PREDICT input is
:func:`reaction_to_predict_input`, which extracts the whitelisted fields and never
copies anything else (it never even traverses the ``products`` group).

If the same species is declared twice with two different electronic states the
input is contradictory: :class:`rph_core.v5.contracts.IdentityConflict`
(``identity_conflict``) is raised instead of silently picking one.

The output is a JSON-safe ``predict_input.v1`` payload::

    {
      "schema_version": "predict_input.v1",
      "reaction_type": "nitrone_3_2",
      "participants": [
        {"role": "substrate", "p_role": "active_species", "label": "...",
         "smiles": "...", "charge": null, "multiplicity": null}
      ],
      "input_digest": "<sha256 hex of the JCS canonical whitelist content>",
      "hash_algorithm": "rfc8785-jcs+sha-256"
    }

The identity pair is normalized to the flat ``charge``/``multiplicity`` fields;
an explicit ``electronic_state`` declaration therefore changes ``input_digest``.
``input_digest`` is deterministic: it is the RFC 8785 (JCS) / SHA-256 digest of
the whitelist content only (identity and timestamp fields are excluded), so
editing the real product or the reported yield cannot change it — that is the
B-1 hand-off contract of :mod:`rph_e.mapping.record_builder`.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from rph_core.v5.contracts import IdentityConflict
from rph_core.v5.mechanism.minimal.models import REACTION_TYPES

from rph_e.contracts import HASH_ALGORITHM, ContractError, canonical_json, sha256_hex

__all__ = [
    "ALLOWED_PARTICIPANT_KEYS",
    "ALLOWED_PREDICT_INPUT_KEYS",
    "ELECTRONIC_STATE_KEYS",
    "PARTICIPANT_ROLES",
    "PARTICIPANT_ROLE_MAP",
    "PREDICT_INPUT_SCHEMA",
    "PREDICT_P_ROLES",
    "PredictInputError",
    "PredictInputLeakage",
    "build_predict_input",
    "check_identity_conflicts",
    "declared_participant_identity",
    "participant_identity_declarations",
    "predict_input_digest",
    "predict_participants_from_reaction",
    "reaction_to_predict_input",
    "reported_participant_smiles",
]

#: Frozen schema identifier of the PREDICT input object.
PREDICT_INPUT_SCHEMA = "predict_input.v1"

#: ChemEx V2 participant roles admitted by rule B1 (reactant / catalyst /
#: reagent / solvent / additive).  ``product``/``byproduct``/``other`` are never
#: admitted: the first two are the answer, ``other`` has no declared role.
PARTICIPANT_ROLES = ("substrate", "catalyst", "reagent", "solvent", "additive")

#: E-layer role -> frozen RPH-P species role, used when the E side does not
#: declare ``p_role`` explicitly.  The native V2 schema cannot express the
#: P-side active-species / dipolarophile distinction yet (reported as an
#: integration risk); an adapter that does know it may set ``p_role``.
PARTICIPANT_ROLE_MAP: dict[str, str] = {
    "substrate": "precursor",
    "catalyst": "spectator",
    "reagent": "spectator",
    "solvent": "spectator",
    "additive": "spectator",
}

#: Fields a ``predict_input.v1`` object may carry.  ``input_digest`` and
#: ``hash_algorithm`` are derived fields, never caller-supplied.
ALLOWED_PREDICT_INPUT_KEYS = ("schema_version", "reaction_type", "participants")

#: Fields one participant may carry.  ``role`` is the E-layer role; ``p_role`` is
#: the optional P-side role declaration (``active_species``/``dipolarophile``/
#: ``precursor``/``spectator``); ``electronic_state`` is the optional additive
#: D-040 declaration pair; ``charge``/``multiplicity`` are the declared identity
#: (flat spelling, normalized from either one) and may be ``null`` (6.5).
ALLOWED_PARTICIPANT_KEYS = (
    "role",
    "p_role",
    "label",
    "smiles",
    "electronic_state",
    "charge",
    "multiplicity",
)

#: Keys of the additive D-040 electronic-state declaration pair.
ELECTRONIC_STATE_KEYS = ("charge", "multiplicity")

#: P-side roles a PREDICT input may declare.  Products/byproducts are forbidden
#: by B1; the remaining frozen ``SPECIES_ROLES`` entries are input-side roles.
PREDICT_P_ROLES = (
    "precursor",
    "active_species",
    "dipolarophile",
    "complex",
    "intermediate",
    "ts",
    "spectator",
)

#: Answer-bearing field names B1 explicitly forbids.  The whitelist rejects every
#: unknown key already; this table only turns the important rejections into an
#: explicit, readable ``predict_input_leakage`` message.
FORBIDDEN_PREDICT_KEYS: dict[str, str] = {
    "products": "the real product chemistry",
    "byproducts": "the real byproduct chemistry",
    "outcome": "the observed outcome",
    "outcomes": "the observed outcomes (yield/selectivity)",
    "yield": "the reported yield",
    "selectivity": "the reported selectivity",
    "ee": "the reported enantiomeric excess",
    "dr": "the reported diastereomeric ratio",
    "rr": "the reported regioisomeric ratio",
    "conversion": "the reported conversion",
    "evidence": "the evidence quotes",
    "evidence_ids": "the evidence references",
    "source_crops": "the evidence crops",
    "crops": "the evidence crops",
    "template": "a template aligned to the real product",
    "templates": "templates aligned to the real product",
    "template_ref": "a template aligned to the real product",
    "proposal": "a review proposal",
    "proposals": "review proposals",
    "review": "review bookkeeping",
    "review_notes": "review notes",
    "notes": "free text that may contain the answer",
    "last_decision": "the review decision notes",
    "atom_maps": "observed atom mappings",
    "atom_mapping": "observed atom mappings",
    "mapped_smiles": "an atom mapping aligned to the real product",
    "observed": "the observed chemistry",
    "description": "free text that may contain the answer",
    "conditions": "experimental conditions (decision D-014)",
    "temperature": "experimental conditions (decision D-014)",
    "temperature_c": "experimental conditions (decision D-014)",
    "solvent": "experimental conditions (decision D-014)",
    "solvents": "experimental conditions (decision D-014)",
    "concentration": "experimental conditions (decision D-014)",
    "time": "experimental conditions (decision D-014)",
    "time_h": "experimental conditions (decision D-014)",
    "pressure": "experimental conditions (decision D-014)",
    "atmosphere": "experimental conditions (decision D-014)",
}

_DIGEST_EXCLUDE = ("input_digest", "hash_algorithm")


class PredictInputError(ContractError):
    """A value cannot become a whitelisted ``predict_input.v1`` object."""

    def __init__(self, code: str, message: str, path: str = "$") -> None:
        super().__init__(code, message, path)


class PredictInputLeakage(PredictInputError):
    """A PREDICT input carries a non-white-listed (answer-bearing) field (B-2).

    The stable error code is ``predict_input_leakage``.
    """

    def __init__(self, message: str, *, path: str = "$") -> None:
        super().__init__("predict_input_leakage", message, path)


# ---------------------------------------------------------------------------
# Whitelist construction
# ---------------------------------------------------------------------------


def _leak(key: Any, *, path: str) -> None:
    text = str(key)
    reason = FORBIDDEN_PREDICT_KEYS.get(text)
    if reason is None:
        raise PredictInputLeakage(
            f"field {text!r} is not part of the PREDICT white list (rule B1)", path=path
        )
    raise PredictInputLeakage(
        f"field {text!r} is not part of the PREDICT white list: it carries {reason}",
        path=path,
    )


def _optional_int(value: Any, *, path: str) -> int | None:
    """Parse a declared charge/multiplicity; ``None`` stays ``None`` (6.5)."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PredictInputError(
            "invalid_predict_input",
            f"declared identity must be an integer or null, got {value!r}",
            path,
        )
    return int(value)


def _declared_pair(value: Any, *, path: str) -> tuple[int | None, int | None]:
    """Validate the D-040 ``{charge, multiplicity}`` declaration pair (R4-1e).

    The pair is submitted together (both keys present, values may be ``null``);
    ``multiplicity`` is >= 1 when declared.  A malformed declaration is rejected
    as ``invalid_predict_input`` — it is never silently normalized.
    """

    if not isinstance(value, Mapping):
        raise PredictInputError(
            "invalid_predict_input",
            f"electronic_state must be an object, got {type(value).__name__}",
            path,
        )
    unknown = sorted(set(value) - set(ELECTRONIC_STATE_KEYS))
    if unknown:
        raise PredictInputError(
            "invalid_predict_input",
            f"electronic_state has unknown fields {unknown}",
            path,
        )
    missing = [key for key in ELECTRONIC_STATE_KEYS if key not in value]
    if missing:
        raise PredictInputError(
            "invalid_predict_input",
            f"electronic_state is missing {missing} (the pair is declared together)",
            path,
        )
    charge = _optional_int(value["charge"], path=f"{path}.charge")
    multiplicity = _optional_int(value["multiplicity"], path=f"{path}.multiplicity")
    if multiplicity is not None and multiplicity < 1:
        raise PredictInputError(
            "invalid_predict_input",
            f"electronic_state.multiplicity must be >= 1, got {multiplicity}",
            path,
        )
    return charge, multiplicity


def declared_participant_identity(
    participant: Mapping[str, Any], *, path: str = "participant"
) -> tuple[int | None, int | None]:
    """Return the *declared* ``(charge, multiplicity)`` of one E participant.

    Reads the additive D-040 declaration ``participant.electronic_state`` written
    by the review workbench (R4-1e); the flat ``charge``/``multiplicity`` spelling
    is accepted for callers that already normalized it.  ``(None, None)`` means
    "not declared" — nothing is inferred.  Two contradictory declarations on the
    same participant raise :class:`rph_core.v5.contracts.IdentityConflict`
    (``identity_conflict``).
    """

    raw = participant.get("electronic_state")
    nested = _declared_pair(raw, path=f"{path}.electronic_state") if raw is not None else None
    flat_present = "charge" in participant or "multiplicity" in participant
    flat = (
        (
            _optional_int(participant.get("charge"), path=f"{path}.charge"),
            _optional_int(participant.get("multiplicity"), path=f"{path}.multiplicity"),
        )
        if flat_present
        else None
    )
    if nested is not None and flat is not None and nested != flat:
        raise IdentityConflict(
            "identity_conflict: participant declares two different electronic states "
            f"(electronic_state={nested!r} vs flat charge/multiplicity={flat!r})"
        )
    if nested is not None:
        return nested
    if flat is not None:
        return flat
    return (None, None)


def check_identity_conflicts(declarations: Sequence[Mapping[str, Any]]) -> None:
    """Raise ``identity_conflict`` when one species carries two declared states.

    ``declarations`` entries need ``charge``/``multiplicity`` plus an identity key
    (``smiles`` and/or ``participant_id``).  An undeclared pair ``(None, None)``
    never conflicts (it simply carries no declaration).
    """

    owners: dict[str, tuple[Any, ...]] = {}
    for item in declarations:
        pair = (item.get("charge"), item.get("multiplicity"))
        if pair == (None, None):
            continue
        keys: list[str] = []
        participant_id = str(item.get("participant_id") or "").strip()
        if participant_id:
            keys.append(f"participant_id:{participant_id}")
        smiles = str(item.get("smiles") or "").strip()
        if smiles:
            keys.append(f"smiles:{smiles}")
        for key in keys:
            previous = owners.get(key)
            if previous is not None and previous != pair:
                raise IdentityConflict(
                    "identity_conflict: the same species is declared with two "
                    f"different electronic states ({previous!r} vs {pair!r}) at {key}",
                    members=[key],
                )
            owners.setdefault(key, pair)


def _participant(payload: Mapping[str, Any], *, index: int) -> dict[str, Any]:
    path = f"$.participants[{index}]"
    for key in payload:
        if key not in ALLOWED_PARTICIPANT_KEYS:
            _leak(key, path=path)
    role = str(payload.get("role") or "").strip()
    if role in ("product", "byproduct"):
        raise PredictInputLeakage(
            f"PREDICT input must not carry a {role!r} participant (rule B1)", path=path
        )
    if role not in PARTICIPANT_ROLES:
        raise PredictInputLeakage(
            f"participant role {role!r} is not part of the PREDICT white list "
            f"(allowed: {list(PARTICIPANT_ROLES)})",
            path=path,
        )
    smiles = payload.get("smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        raise PredictInputError(
            "invalid_predict_input", "participant must carry a reported SMILES", path
        )
    p_role = payload.get("p_role")
    if p_role is not None:
        p_role = str(p_role)
        if p_role in ("product", "byproduct"):
            raise PredictInputLeakage(
                f"PREDICT input must not declare a {p_role!r} participant (rule B1)", path=path
            )
        if p_role not in PREDICT_P_ROLES:
            raise PredictInputError(
                "invalid_predict_input",
                f"unknown P-side role {p_role!r}; expected one of {list(PREDICT_P_ROLES)}",
                path,
            )
    label = payload.get("label")
    if label is not None and not isinstance(label, str):
        label = str(label)
    charge, multiplicity = declared_participant_identity(payload, path=path)
    entry: dict[str, Any] = {
        "role": role,
        "label": label if label else None,
        "smiles": smiles.strip(),
        "charge": charge,
        "multiplicity": multiplicity,
    }
    if p_role:
        entry = {**entry, "p_role": p_role}
    return entry


def _digest_payload(reaction_type: str, participants: Sequence[Mapping[str, Any]]) -> str:
    content = {
        "schema_version": PREDICT_INPUT_SCHEMA,
        "reaction_type": reaction_type,
        "participants": [dict(item) for item in participants],
    }
    return sha256_hex(canonical_json(content))


def build_predict_input(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Build and validate a ``predict_input.v1`` object from a white-listed mapping.

    Raises :class:`PredictInputLeakage` (``predict_input_leakage``) when the
    mapping contains any field outside the B1 whitelist.
    """

    if not isinstance(payload, Mapping):
        raise PredictInputError(
            "invalid_predict_input", f"PredictInput must be an object, got {type(payload).__name__}"
        )
    for key in payload:
        if key not in ALLOWED_PREDICT_INPUT_KEYS:
            _leak(key, path="$")
    schema = payload.get("schema_version")
    if schema is not None and schema != PREDICT_INPUT_SCHEMA:
        raise PredictInputError(
            "invalid_predict_input",
            f"unexpected schema_version {schema!r}; expected {PREDICT_INPUT_SCHEMA!r}",
            "$.schema_version",
        )
    reaction_type = payload.get("reaction_type")
    if reaction_type not in REACTION_TYPES:
        raise PredictInputError(
            "invalid_predict_input",
            f"reaction_type must be one of {list(REACTION_TYPES)}, got {reaction_type!r}",
            "$.reaction_type",
        )
    raw_participants = payload.get("participants")
    if isinstance(raw_participants, (str, bytes)) or not isinstance(raw_participants, Sequence):
        raise PredictInputError(
            "invalid_predict_input", "participants must be a JSON array", "$.participants"
        )
    participants: list[dict[str, Any]] = []
    for index, item in enumerate(raw_participants):
        if not isinstance(item, Mapping):
            raise PredictInputError(
                "invalid_predict_input",
                f"participant must be an object, got {type(item).__name__}",
                f"$.participants[{index}]",
            )
        participants.append(_participant(item, index=index))
    if not participants:
        raise PredictInputError(
            "invalid_predict_input",
            "PREDICT input needs at least one reported reactant/catalyst/reagent/solvent/additive "
            "structure",
            "$.participants",
        )
    check_identity_conflicts(participants)
    digest = _digest_payload(str(reaction_type), participants)
    return {
        "schema_version": PREDICT_INPUT_SCHEMA,
        "reaction_type": str(reaction_type),
        "participants": participants,
        "input_digest": digest,
        "hash_algorithm": HASH_ALGORITHM,
    }


def predict_input_digest(value: Mapping[str, Any]) -> str:
    """Recompute the deterministic digest of a ``predict_input.v1`` value."""

    if not isinstance(value, Mapping):
        raise PredictInputError(
            "invalid_predict_input", "PredictInput must be an object", "$"
        )
    built = build_predict_input({key: value[key] for key in ALLOWED_PREDICT_INPUT_KEYS if key in value})
    return str(built["input_digest"])


# ---------------------------------------------------------------------------
# Native V2 Reaction extraction
# ---------------------------------------------------------------------------


def _reported_smiles(participant: Mapping[str, Any]) -> str | None:
    """Reported canonical SMILES of one V2 participant, or ``None`` (unresolved).

    The structure payload carries more than chemistry (molblock, crop id,
    depiction/template coordinates); none of it is copied: B1 only admits the
    reported molecular structure.
    """

    structure = participant.get("structure")
    if not isinstance(structure, Mapping) or structure.get("state") != "reported":
        return None
    value = structure.get("value")
    if not isinstance(value, Mapping):
        return None
    smiles = value.get("canonical_smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    return smiles.strip()


def _participant_identity(participant: Mapping[str, Any], *, path: str) -> tuple[int | None, int | None]:
    """Declared electronic state of one participant (D-040; never inferred)."""

    return declared_participant_identity(participant, path=path)


def reported_participant_smiles(participant: Mapping[str, Any]) -> str | None:
    """Public accessor for the reported canonical SMILES of one V2 participant."""

    return _reported_smiles(participant)


def participant_identity_declarations(
    reaction: Mapping[str, Any], *, groups: Sequence[str] = ("reactants", "reagents")
) -> list[dict[str, Any]]:
    """Collect the declared identities of a reaction's participants (D-040).

    Used by PREDICT (input groups only — never ``products``) and by the EXPLAIN
    record builder (all groups, because the observed endpoint is part of an
    explain input).  The result keeps ``participant_id``/``smiles`` so the caller
    can both attach the declaration to a record compound and run
    :func:`check_identity_conflicts`.
    """

    if not isinstance(reaction, Mapping):
        raise PredictInputError("invalid_predict_input", "reaction must be an object", "$")
    declarations: list[dict[str, Any]] = []
    for group in groups:
        raw_group = reaction.get(group)
        if isinstance(raw_group, (str, bytes)) or not isinstance(raw_group, Sequence):
            continue
        for index, participant in enumerate(raw_group):
            if not isinstance(participant, Mapping):
                continue
            declared_present = (
                "electronic_state" in participant
                or "charge" in participant
                or "multiplicity" in participant
            )
            if not declared_present:
                continue
            pair = _participant_identity(
                participant, path=f"reaction.{group}[{index}]"
            )
            declarations.append(
                {
                    "participant_id": str(participant.get("participant_id") or ""),
                    "smiles": _reported_smiles(participant) or "",
                    "group": group,
                    "charge": pair[0],
                    "multiplicity": pair[1],
                }
            )
    return declarations


def predict_participants_from_reaction(reaction: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract the whitelisted participants of one ChemEx V2 reaction.

    Only the ``reactants`` and ``reagents`` participant groups are traversed, only
    whitelisted roles are kept, and only the reported structure + declared
    identity are copied.  ``products``, ``conditions``, ``outcomes``,
    ``evidence`` and every other reaction-level field are never read — that is
    what makes the B-1 digest independent of the answer.
    """

    if not isinstance(reaction, Mapping):
        raise PredictInputError("invalid_predict_input", "reaction must be an object", "$")
    participants: list[dict[str, Any]] = []
    for group in ("reactants", "reagents"):
        raw_group = reaction.get(group)
        if isinstance(raw_group, (str, bytes)) or not isinstance(raw_group, Sequence):
            continue
        for index, item in enumerate(raw_group):
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role") or "").strip()
            if role not in PARTICIPANT_ROLES:
                continue
            smiles = _reported_smiles(item)
            if smiles is None:
                # A structure that is not reported cannot enter PREDICT; it is
                # simply absent (no structure is invented, decision D-028).
                continue
            charge, multiplicity = _participant_identity(
                item, path=f"reaction.{group}[{index}]"
            )
            entry: dict[str, Any] = {
                "role": role,
                "label": str(item["label"]) if isinstance(item.get("label"), str) else None,
                "smiles": smiles,
                "charge": charge,
                "multiplicity": multiplicity,
            }
            p_role = item.get("p_role")
            if isinstance(p_role, str) and p_role.strip():
                entry["p_role"] = p_role.strip()
            participants.append(entry)
    check_identity_conflicts(participants)
    return participants


def reaction_to_predict_input(
    reaction: Mapping[str, Any],
    *,
    reaction_type: str = "nitrone_3_2",
) -> dict[str, Any]:
    """Turn one verified ChemEx V2 reaction into a ``predict_input.v1`` object.

    This adapter is the only sanctioned bridge from the E reaction record to the
    whitelist constructor; it does not validate the review status (the caller,
    :mod:`rph_e.mapping.record_builder`, decides what an unverified row means).
    """

    participants = predict_participants_from_reaction(reaction)
    return build_predict_input(
        {"reaction_type": reaction_type, "participants": participants}
    )
