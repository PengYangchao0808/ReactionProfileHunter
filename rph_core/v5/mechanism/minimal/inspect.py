"""Missing-species diagnosis for RPH-P Minimal V1.0 (workstream B, ``rph-p/recovery``).

:func:`inspect_reaction` is the deterministic *diagnosis* half of the recovery
workstream.  It validates one ``rph_p_record.v1``, rebuilds every declared
compound as a content-addressed :class:`~rph_core.v5.mechanism.minimal.models.Species`,
and reports the gap between the declared reactants and the observed chemistry.

Design rules
------------
1. **No silent chemistry.**  Inspection never invents an active species or a
   product.  It only reports what is declared plus explicit diagnostics; the
   recovered structures are produced later by :mod:`transform` from a registered
   transform rule.
2. **Same chemistry in PREDICT and EXPLAIN.**  PREDICT records carry no result
   chemistry, so PREDICT inspects roles/stoichiometry only.  EXPLAIN compares the
   reactant totals with the observed product (and any declared byproducts).
   Both modes use the same species construction, the same rule selection and the
   same status semantics; only the observed-endpoint comparison differs.
3. **Frozen status semantics** (``models.py``): ``INVALID`` for unparsable or
   internally inconsistent structures, ``NEEDS_COMPLETION`` for a diagnosed gap
   that a registered bounded recovery can close, ``READY`` when every required
   role is present and the explain balance closes inside the registered reagent
   scope, ``REVIEW_REQUIRED`` for ambiguous chemistry and ``UNSUPPORTED`` when the
   record lies outside every registered rule's verified scope.
4. **Balance is bounded.**  An element/charge gap is only proposed as a missing
   reagent when it matches a leaving species declared by a *candidate* transform
   rule; arbitrary molecule hunts are never attempted.

Rule files
----------
Transform rules live in ``minimal/rules/``; ``RPH_P_RULES_DIR`` overrides the
directory (useful for tests).  The frozen loader accepts one YAML document per
file, so the workstream ships two family bundles (``activation.yaml`` and
``postprocessing.yaml``) that :func:`load_transform_rules` expands into normal
``rph_p_rule.v1`` envelopes.  See the contract-gap note in ``activation.yaml``.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models, molecule, rules

#: Executors implemented by :mod:`rph_core.v5.mechanism.minimal.transform`.
TRANSFORM_EXECUTORS = (
    "direct_passthrough",
    "condensation_water",
    "oxidation_dehydrogenation",
    "unsupported",
)

#: Transform rule stages.  Only ``activation`` rules are auto-selected from a
#: record; ``postprocessing`` rules must be requested explicitly (and are
#: registered-not-executed in Minimal V1.0).
TRANSFORM_STAGES = ("activation", "postprocessing")

#: Rule-body bundle discriminator (see ``rules/activation.yaml``).
BUNDLE_SCHEMA = "rph_p_transform_rule_bundle.v1"

#: Species roles that belong on the reactant side of the inspection balance.
REACTANT_ROLES = ("precursor", "active_species", "dipolarophile", "complex")

#: Metadata keys that live on a bundle rule body but not inside its content.
#: ``family`` stays in the content body too (the content schema names it).
_BUNDLE_META_KEYS = ("version", "description")


# ---------------------------------------------------------------------------
# Rule loading
# ---------------------------------------------------------------------------


def rules_directory() -> Path:
    """Return the active rule directory (``RPH_P_RULES_DIR`` override aware)."""

    override = os.environ.get("RPH_P_RULES_DIR")
    if override:
        return Path(override)
    return rules.default_rules_dir()


def _smarts_query(smarts: str, label: str) -> Chem.Mol:
    pattern = Chem.MolFromSmarts(str(smarts).strip())
    if pattern is None:
        raise contracts.ContractError(f"{label}: invalid SMARTS {smarts!r}")
    return pattern


def _validate_pattern(pattern: Any, *, label: str) -> None:
    contracts.require_mapping(pattern, label)
    contracts.require_keys(pattern, ("kind", "role", "smarts", "atom_labels"), label=label)
    if not str(pattern.get("kind") or "").strip():
        raise contracts.ContractError(f"{label}.kind must be non-empty")
    if str(pattern.get("role") or "") not in models.SPECIES_ROLES:
        raise contracts.ContractError(f"{label}.role is not a registered species role")
    query = _smarts_query(str(pattern.get("smarts") or ""), label)
    raw_labels = contracts.require_sequence(pattern.get("atom_labels"), f"{label}.atom_labels")
    labels = [str(item).strip() for item in raw_labels]
    if not labels or any(not item for item in labels):
        raise contracts.ContractError(f"{label}.atom_labels must be non-empty strings")
    if len(set(labels)) != len(labels):
        raise contracts.ContractError(f"{label}.atom_labels must be unique")
    if len(labels) != query.GetNumAtoms():
        raise contracts.ContractError(
            f"{label}.atom_labels must label every SMARTS atom in order "
            f"({len(labels)} labels for {query.GetNumAtoms()} atoms)"
        )


def _validate_product_pattern(pattern: Any, *, label: str) -> None:
    contracts.require_mapping(pattern, label)
    contracts.require_keys(pattern, ("role", "smarts", "atom_labels"), label=label)
    if str(pattern.get("role") or "") not in models.SPECIES_ROLES:
        raise contracts.ContractError(f"{label}.role is not a registered species role")
    query = _smarts_query(str(pattern.get("smarts") or ""), label)
    raw_labels = contracts.require_sequence(pattern.get("atom_labels"), f"{label}.atom_labels")
    labels = [str(item).strip() for item in raw_labels]
    if not labels or len(set(labels)) != len(labels):
        raise contracts.ContractError(f"{label}.atom_labels must be non-empty and unique")
    if len(labels) != query.GetNumAtoms():
        raise contracts.ContractError(
            f"{label}.atom_labels must label every SMARTS atom in order"
        )


def _validate_leaving_species(value: Any, *, label: str) -> None:
    for index, item in enumerate(contracts.require_sequence(value, label)):
        item_label = f"{label}[{index}]"
        contracts.require_mapping(item, item_label)
        contracts.require_keys(item, ("name", "formula"), label=item_label)
        if not str(item.get("name") or "").strip():
            raise contracts.ContractError(f"{item_label}.name must be non-empty")
        if not str(item.get("formula") or "").strip():
            raise contracts.ContractError(f"{item_label}.formula must be non-empty")
        smiles = str(item.get("smiles") or "").strip()
        if smiles:
            try:
                molecule.parse_smiles(smiles)
            except ValueError as exc:
                raise contracts.ContractError(f"{item_label}.smiles is invalid: {exc}") from exc
        elements = item.get("elements")
        contracts.require_mapping(elements, f"{item_label}.elements")
        for element, count in elements.items():
            if not str(element).strip():
                raise contracts.ContractError(f"{item_label}.elements has an empty element")
            try:
                if int(count) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise contracts.ContractError(
                    f"{item_label}.elements[{element!r}] must be a non-negative integer"
                ) from None


def validate_transform_rule_content(content: Mapping[str, Any], *, label: str = "transform rule") -> None:
    """Validate the workstream-owned content schema of one transform rule."""

    contracts.require_mapping(content, label)
    contracts.require_keys(
        content,
        (
            "stage",
            "family",
            "reaction_type",
            "activation_mode",
            "executor",
            "requires_roles",
            "precursor_patterns",
            "product_pattern",
            "leaving_species",
            "preconditions",
            "applicability",
            "verified",
            "verified_scope",
        ),
        label=label,
    )
    stage = str(content["stage"])
    if stage not in TRANSFORM_STAGES:
        raise contracts.ContractError(f"{label}.stage must be one of {list(TRANSFORM_STAGES)}")
    if str(content["reaction_type"]) not in models.REACTION_TYPES:
        raise contracts.ContractError(
            f"{label}.reaction_type must be one of {list(models.REACTION_TYPES)}"
        )
    activation_mode = content["activation_mode"]
    if stage == "activation":
        if str(activation_mode) not in models.ACTIVATION_MODES:
            raise contracts.ContractError(
                f"{label}.activation_mode must be one of {list(models.ACTIVATION_MODES)}"
            )
    elif activation_mode is not None and str(activation_mode) not in models.ACTIVATION_MODES:
        raise contracts.ContractError(
            f"{label}.activation_mode must be null or a registered activation mode"
        )
    if str(content["executor"]) not in TRANSFORM_EXECUTORS:
        raise contracts.ContractError(
            f"{label}.executor must be one of {list(TRANSFORM_EXECUTORS)}"
        )
    roles = contracts.require_sequence(content["requires_roles"], f"{label}.requires_roles")
    if not roles:
        raise contracts.ContractError(f"{label}.requires_roles must not be empty")
    for index, role in enumerate(roles):
        if str(role) not in models.SPECIES_ROLES:
            raise contracts.ContractError(
                f"{label}.requires_roles[{index}] is not a registered species role"
            )
    optional = content.get("optional_explain_roles") or []
    for index, role in enumerate(contracts.require_sequence(optional, f"{label}.optional_explain_roles")):
        if str(role) not in models.SPECIES_ROLES:
            raise contracts.ContractError(
                f"{label}.optional_explain_roles[{index}] is not a registered species role"
            )

    patterns = contracts.require_sequence(content["precursor_patterns"], f"{label}.precursor_patterns")
    for index, pattern in enumerate(patterns):
        _validate_pattern(pattern, label=f"{label}.precursor_patterns[{index}]")
    if stage == "activation" and str(content["executor"]) != "direct_passthrough" and not patterns:
        raise contracts.ContractError(
            f"{label}.precursor_patterns must not be empty for a precursor-activation executor"
        )

    _validate_product_pattern(content["product_pattern"], label=f"{label}.product_pattern")
    _validate_leaving_species(content["leaving_species"], label=f"{label}.leaving_species")

    for index, item in enumerate(contracts.require_sequence(content["preconditions"], f"{label}.preconditions")):
        item_label = f"{label}.preconditions[{index}]"
        contracts.require_mapping(item, item_label)
        contracts.require_keys(item, ("code", "description"), label=item_label)
        if not str(item.get("code") or "").strip():
            raise contracts.ContractError(f"{item_label}.code must be non-empty")
        if not str(item.get("description") or "").strip():
            raise contracts.ContractError(f"{item_label}.description must be non-empty")
        conditions = item.get("required_conditions")
        if conditions is not None:
            for condition in contracts.require_sequence(conditions, f"{item_label}.required_conditions"):
                if not str(condition).strip():
                    raise contracts.ContractError(
                        f"{item_label}.required_conditions entries must be non-empty"
                    )

    applicability = content["applicability"]
    contracts.require_mapping(applicability, f"{label}.applicability")
    contracts.require_keys(applicability, ("description", "counterexamples"), label=f"{label}.applicability")
    if not str(applicability.get("description") or "").strip():
        raise contracts.ContractError(f"{label}.applicability.description must be non-empty")
    contracts.require_sequence(
        applicability.get("counterexamples"), f"{label}.applicability.counterexamples"
    )
    if not isinstance(content["verified"], bool):
        raise contracts.ContractError(f"{label}.verified must be a boolean")
    if not str(content.get("verified_scope") or "").strip():
        raise contracts.ContractError(f"{label}.verified_scope must be non-empty")


def validate_transform_rule_document(document: Mapping[str, Any]) -> None:
    """Validate a loaded transform rule document (envelope + content schema).

    Accepts both the workstream family-bundle form (``content.rules``) and a
    plain single-rule ``rph_p_rule.v1`` document.
    """

    contracts.require_mapping(document, "transform rule document")
    if str(document.get("kind")) != "transform":
        raise contracts.ContractError(
            f"transform rule {document.get('rule_id')!r} must declare kind: transform"
        )
    contracts.require_keys(
        document,
        ("schema_version", "rule_id", "version", "kind", "family", "content"),
        label="transform rule document",
    )
    contracts.validate_schema_version(
        document, models.SCHEMA_RULE, label=f"transform rule {document.get('rule_id')}"
    )
    content = document["content"]
    contracts.require_mapping(content, f"transform rule {document.get('rule_id')}.content")
    if "rules" in content:
        if str(content.get("bundle_schema") or "") != BUNDLE_SCHEMA:
            raise contracts.ContractError(
                f"transform rule {document.get('rule_id')!r}: content.rules requires "
                f"bundle_schema {BUNDLE_SCHEMA!r}"
            )
        bodies = contracts.require_mapping(content["rules"], f"{document.get('rule_id')}.rules")
        if not bodies:
            raise contracts.ContractError(
                f"transform rule {document.get('rule_id')!r}: bundle carries no rules"
            )
        for rule_id, body in bodies.items():
            contracts.require_mapping(body, f"transform rule bundle entry {rule_id!r}")
            validate_transform_rule_content(
                _bundle_body_content(body), label=f"transform rule {rule_id}"
            )
    else:
        validate_transform_rule_content(content, label=f"transform rule {document.get('rule_id')}")


def _bundle_body_content(body: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in _BUNDLE_META_KEYS}


def _expand_rule_document(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Expand one loaded document into plain ``rph_p_rule.v1`` envelopes."""

    content = document["content"]
    if "rules" not in content:
        return [dict(document)]
    expanded: list[dict[str, Any]] = []
    for rule_id in sorted(content["rules"]):
        body = content["rules"][rule_id]
        envelope = rules.rule_document(
            rule_id=str(rule_id),
            version=str(body.get("version") or document.get("version") or ""),
            kind="transform",
            family=str(body.get("family") or content.get("family") or ""),
            content=_bundle_body_content(body),
            description=str(body.get("description") or ""),
            path=str(document.get("path") or ""),
        )
        expanded.append(envelope)
    return sorted(expanded, key=lambda item: str(item["rule_id"]))


def load_transform_rules(rule_id: str | None = None) -> list[dict[str, Any]]:
    """Load, expand and validate every transform rule in :func:`rules_directory`."""

    documents = rules.load_rule_dir(rules_directory(), kind="transform")
    expanded: list[dict[str, Any]] = []
    for document in documents:
        validate_transform_rule_document(document)
        expanded.extend(_expand_rule_document(document))
    if rule_id is not None:
        expanded = [item for item in expanded if str(item["rule_id"]) == str(rule_id)]
    return sorted(expanded, key=lambda item: str(item["rule_id"]))


def find_transform_rule(rule_id: str) -> dict[str, Any] | None:
    matches = load_transform_rules(rule_id)
    return matches[0] if matches else None


def rule_content(rule: Mapping[str, Any]) -> Mapping[str, Any]:
    content = rule.get("content")
    return content if isinstance(content, Mapping) else {}


# ---------------------------------------------------------------------------
# Component construction
# ---------------------------------------------------------------------------


def _strict_int(value: Any, *, label: str) -> int | None:
    """Parse a declared integer without silently coercing floats/booleans."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} must be an integer, not a boolean")
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{label} must be an integer, got {value!r}")
        return int(value)
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        raise ValueError(f"{label} must be an integer, got {value!r}")
    return int(text)


def _electron_count(smiles: str) -> int:
    """Total electron count (implicit hydrogens included) minus formal charge."""

    mol = molecule.parse_smiles(smiles)
    heavy_and_explicit_electrons = sum(atom.GetAtomicNum() for atom in mol.GetAtoms())
    implicit_hydrogens = sum(
        int(atom.GetTotalNumHs(includeNeighbors=False)) for atom in mol.GetAtoms()
    )
    return heavy_and_explicit_electrons + implicit_hydrogens - int(Chem.GetFormalCharge(mol))


def _adjust_multiplicity(species: Mapping[str, Any], multiplicity: int) -> dict[str, Any]:
    """Return a copy of ``species`` carrying the declared spin multiplicity."""

    adjusted = dict(species)
    multiplicity = int(multiplicity)
    current = adjusted.get("multiplicity")
    if current is not None and multiplicity == int(current):
        return adjusted
    species_id = models.species_id_for(
        str(adjusted["smiles"]), adjusted.get("charge"), multiplicity
    )
    atom_total = molecule.atom_count(str(adjusted["smiles"]))
    adjusted["multiplicity"] = multiplicity
    adjusted["species_id"] = species_id
    adjusted["atom_uids"] = [
        str(models.atom_uid(species_id, index)) for index in range(atom_total)
    ]
    return adjusted


def _parse_components(
    record: Mapping[str, Any],
) -> tuple[list[tuple[int, Mapping[str, Any], dict[str, Any]]], list[dict[str, Any]]]:
    """Build ``Species`` payloads for every record compound (parse errors reported)."""

    parsed: list[tuple[int, Mapping[str, Any], dict[str, Any]]] = []
    diagnostics: list[dict[str, Any]] = []
    compounds = record.get("compounds") or []
    for index, compound in enumerate(compounds):
        label = f"record.compounds[{index}]"
        role = str(compound.get("role") or "")
        smiles = str(compound.get("smiles") or "")
        try:
            species = molecule.build_species(
                smiles,
                role,
                declared_charge=compound.get("charge"),
                declared_multiplicity=compound.get("multiplicity"),
            )
        except (ValueError, contracts.ContractError) as exc:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_INVALID_STRUCTURE,
                    f"{label}: structure could not be parsed ({exc})",
                    severity="error",
                    scope=label,
                    evidence={"smiles": smiles, "role": role},
                )
            )
            continue
        parsed.append((index, compound, species))
    return parsed, diagnostics


def build_record_components(
    record: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Public helper: ``(species payloads in record order, invalid-structure diagnostics)``."""

    parsed, diagnostics = _parse_components(record)
    return [species for _index, _compound, species in parsed], diagnostics


def _check_declared_metadata(
    compound: Mapping[str, Any],
    species: dict[str, Any],
    diagnostics: list[dict[str, Any]],
    *,
    label: str,
) -> tuple[dict[str, Any], bool]:
    """Cross-check the record's declared formula/charge/multiplicity.

    Returns ``(possibly multiplicity-adjusted species, invalid)``.  Declared
    metadata that contradicts the parsed structure is an ``INVALID`` record; a
    non-integer charge or an impossible multiplicity parity is ``INVALID`` too.
    """

    invalid = False
    try:
        declared_charge = _strict_int(compound.get("charge"), label=f"{label}.charge")
    except ValueError as exc:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_INVALID_STRUCTURE,
                f"{label}: non-integer declared charge ({exc})",
                severity="error",
                scope=label,
                evidence={"declared_charge": compound.get("charge")},
            )
        )
        declared_charge = None
        invalid = True
    species_charge = species.get("charge")
    if (
        declared_charge is not None
        and species_charge is not None
        and declared_charge != int(species_charge)
    ):
        diagnostics.append(
            models.diagnostic(
                models.DIAG_CHARGE_DIFFERENCE,
                f"{label}: declared charge {declared_charge} does not match the "
                f"structure charge {species_charge}",
                severity="error",
                scope=label,
                evidence={"declared_charge": declared_charge, "structure_charge": species_charge},
            )
        )
        invalid = True

    try:
        declared_multiplicity = _strict_int(
            compound.get("multiplicity"), label=f"{label}.multiplicity"
        )
    except ValueError as exc:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_INVALID_STRUCTURE,
                f"{label}: non-integer declared multiplicity ({exc})",
                severity="error",
                scope=label,
                evidence={"declared_multiplicity": compound.get("multiplicity")},
            )
        )
        declared_multiplicity = None
        invalid = True
    if declared_multiplicity is not None:
        if declared_multiplicity < 1:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_SPIN_DIFFERENCE,
                    f"{label}: multiplicity must be >= 1, got {declared_multiplicity}",
                    severity="error",
                    scope=label,
                    evidence={"declared_multiplicity": declared_multiplicity},
                )
            )
            invalid = True
        else:
            electrons = _electron_count(str(species["smiles"]))
            unpaired = declared_multiplicity - 1
            if unpaired % 2 != electrons % 2:
                diagnostics.append(
                    models.diagnostic(
                        models.DIAG_SPIN_DIFFERENCE,
                        f"{label}: multiplicity {declared_multiplicity} has impossible "
                        f"parity for {electrons} electrons",
                        severity="error",
                        scope=label,
                        evidence={
                            "declared_multiplicity": declared_multiplicity,
                            "electron_count": electrons,
                        },
                    )
                )
                invalid = True
            else:
                species = _adjust_multiplicity(species, declared_multiplicity)

    declared_formula = str(compound.get("formula") or "").strip()
    if declared_formula and declared_formula != str(species["formula"]):
        diagnostics.append(
            models.diagnostic(
                models.DIAG_ELEMENT_DIFFERENCE,
                f"{label}: declared formula {declared_formula!r} does not match the "
                f"structure formula {species['formula']!r}",
                severity="error",
                scope=label,
                evidence={
                    "declared_formula": declared_formula,
                    "structure_formula": species["formula"],
                },
            )
        )
        invalid = True
    unresolved = [
        field
        for field in ("charge", "multiplicity")
        if species.get(field) is None
    ]
    if unresolved:
        # Identity null semantics (design section 6.5): the structure is usable
        # but its electronic-state identity is not resolved.  This is an
        # informational note; the real-dispatch gate (rule A4) refuses it later.
        diagnostics.append(
            models.diagnostic(
                models.DIAG_IDENTITY_UNRESOLVED,
                f"{label}: {'/'.join(unresolved)} is null; the species identity is "
                "unresolved and a real QC dispatch is gated (rule A4)",
                severity="info",
                scope=label,
                evidence={
                    "unresolved_fields": unresolved,
                    "declared_charge": compound.get("charge"),
                    "declared_multiplicity": compound.get("multiplicity"),
                },
            )
        )
    return species, invalid


# ---------------------------------------------------------------------------
# Pattern matching / rule selection
# ---------------------------------------------------------------------------


def record_activation_mode(record: Mapping[str, Any]) -> str:
    return str(record.get("activation_mode") or "DIRECT").strip().upper()


def rule_applies_to_record(rule: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """True when an *activation* rule matches the record's declared route."""

    content = rule_content(rule)
    if str(content.get("stage")) != "activation":
        return False
    if str(content.get("reaction_type")) != str(record.get("reaction_type") or ""):
        return False
    return str(content.get("activation_mode") or "") == record_activation_mode(record)


def match_precursor_patterns(
    rule: Mapping[str, Any], components: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Match every declared precursor pattern against the record components.

    Returns ``{pattern_kind: {kind, smarts, role, present, match_count,
    matches: [{component_index, species_id, match, atom_labels}]}}``.
    """

    report: dict[str, dict[str, Any]] = {}
    for pattern in rule_content(rule).get("precursor_patterns") or []:
        kind = str(pattern.get("kind") or "")
        entry = report.setdefault(
            kind,
            {
                "kind": kind,
                "smarts": str(pattern.get("smarts") or ""),
                "role": str(pattern.get("role") or "precursor"),
                "matches": [],
            },
        )
        query = _smarts_query(str(pattern.get("smarts") or ""), f"rule pattern {kind}")
        labels = [str(item) for item in pattern.get("atom_labels") or []]
        for component_index, component in enumerate(components):
            if str(component.get("role")) != entry["role"]:
                continue
            mol = molecule.parse_smiles(str(component["smiles"]))
            for match in sorted(mol.GetSubstructMatches(query)):
                label_map = {
                    label: int(match[position])
                    for position, label in enumerate(labels)
                    if position < len(match)
                }
                entry["matches"].append(
                    {
                        "component_index": int(component_index),
                        "species_id": str(component["species_id"]),
                        "smiles": str(component["smiles"]),
                        "match": [int(item) for item in match],
                        "atom_labels": label_map,
                    }
                )
    for entry in report.values():
        entry["match_count"] = len(entry["matches"])
        entry["present"] = bool(entry["matches"])
    return report


def select_candidate_rules(
    rule_documents: Iterable[Mapping[str, Any]],
    record: Mapping[str, Any],
    components: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Preselect activation rules that match the record's route and patterns."""

    selected: list[dict[str, Any]] = []
    for rule in rule_documents:
        if not rule_applies_to_record(rule, record):
            continue
        patterns = rule_content(rule).get("precursor_patterns") or []
        if not patterns:
            selected.append(dict(rule))
            continue
        report = match_precursor_patterns(rule, components)
        if any(entry["present"] for entry in report.values()):
            selected.append(dict(rule))
    return sorted(selected, key=lambda item: str(item["rule_id"]))


def _required_role_counts(rule_documents: Sequence[Mapping[str, Any]]) -> Counter:
    counts: Counter = Counter()
    for rule in rule_documents:
        for role in rule_content(rule).get("requires_roles") or []:
            counts[str(role)] += 1
    if not counts:
        counts.update({"active_species": 1, "dipolarophile": 1})
    return counts


def _recoverable_roles(rule_documents: Sequence[Mapping[str, Any]]) -> set[str]:
    recoverable: set[str] = set()
    for rule in rule_documents:
        content = rule_content(rule)
        if str(content.get("executor")) in ("condensation_water", "oxidation_dehydrogenation"):
            recoverable.add("active_species")
    return recoverable


def missing_required_conditions(
    rule: Mapping[str, Any], record: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Return the rule preconditions whose declared conditions the record omits.

    Required conditions are looked up in ``record["conditions"]`` and in a
    top-level ``record["reagents"]`` list (``{"role": <condition>, ...}``).
    """

    conditions = record.get("conditions") if isinstance(record.get("conditions"), Mapping) else {}
    reagents = record.get("reagents")
    unmet: list[dict[str, Any]] = []
    for precondition in rule_content(rule).get("preconditions") or []:
        for key in precondition.get("required_conditions") or []:
            condition = str(key)
            value = conditions.get(condition)
            if not value and isinstance(reagents, Sequence) and not isinstance(
                reagents, (str, bytes)
            ):
                for item in reagents:
                    if isinstance(item, Mapping) and str(item.get("role") or "") == condition:
                        value = item.get("name") or item.get("smiles") or True
                        break
            if not value:
                unmet.append(
                    {
                        "condition": condition,
                        "precondition": str(precondition.get("code") or ""),
                        "description": str(precondition.get("description") or ""),
                        "rule_id": str(rule.get("rule_id") or ""),
                    }
                )
    return unmet


# ---------------------------------------------------------------------------
# Element / charge / spin balance
# ---------------------------------------------------------------------------


def _element_totals(species_list: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for species in species_list:
        for element, count in molecule.species_element_counts(species).items():
            totals[element] = totals.get(element, 0) + int(count)
    return totals


def _charge_total(species_list: Sequence[Mapping[str, Any]]) -> int:
    return sum(int(species.get("charge") or 0) for species in species_list)


def _spin_units(species_list: Sequence[Mapping[str, Any]]) -> int:
    return sum(int(species.get("multiplicity") or 1) - 1 for species in species_list)


def _element_delta(
    left: Mapping[str, int], right: Mapping[str, int]
) -> dict[str, int]:
    delta: dict[str, int] = {}
    for element in sorted(set(left) | set(right)):
        value = int(left.get(element, 0)) - int(right.get(element, 0))
        if value:
            delta[element] = value
    return delta


def _subtract_totals(
    left: Mapping[str, int], right: Mapping[str, int]
) -> dict[str, int]:
    return _element_delta(left, right)


def _observed_species(
    observed: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Build the observed product + byproducts from an EXPLAIN record."""

    diagnostics: list[dict[str, Any]] = []
    invalid = False
    product: dict[str, Any] | None = None
    product_smiles = observed.get("product_smiles") or observed.get("product_smiles_main")
    if not product_smiles:
        products = observed.get("products")
        if isinstance(products, Sequence) and not isinstance(products, (str, bytes)):
            for item in products:
                if isinstance(item, Mapping):
                    product_smiles = item.get("smiles")
                elif isinstance(item, str):
                    product_smiles = item
                if product_smiles:
                    break
    if product_smiles:
        try:
            product = molecule.build_species(str(product_smiles), "product")
        except (ValueError, contracts.ContractError) as exc:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_INVALID_STRUCTURE,
                    f"observed product could not be parsed ({exc})",
                    severity="error",
                    scope="observed.product",
                    evidence={"product_smiles": str(product_smiles)},
                )
            )
            invalid = True
        else:
            declared_product_id = str(observed.get("product_id") or "").strip()
            if declared_product_id and declared_product_id != str(product["species_id"]):
                diagnostics.append(
                    models.diagnostic(
                        models.DIAG_PRODUCT_MISMATCH,
                        "declared observed product_id does not match the product structure",
                        severity="warning",
                        scope="observed.product_id",
                        evidence={
                            "declared_product_id": declared_product_id,
                            "computed_product_id": product["species_id"],
                        },
                    )
                )

    byproducts: list[dict[str, Any]] = []
    for index, item in enumerate(observed.get("byproducts") or []):
        label = f"observed.byproducts[{index}]"
        smiles: Any = None
        if isinstance(item, Mapping):
            smiles = item.get("smiles")
        elif isinstance(item, str):
            smiles = item
        if not smiles:
            continue
        try:
            byproducts.append(molecule.build_species(str(smiles), "byproduct"))
        except (ValueError, contracts.ContractError) as exc:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_INVALID_STRUCTURE,
                    f"{label}: byproduct could not be parsed ({exc})",
                    severity="error",
                    scope=label,
                    evidence={"smiles": str(smiles)},
                )
            )
            invalid = True
    return product, byproducts, diagnostics, invalid


def _declared_leaving_species(
    rule_documents: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    leaving: list[dict[str, Any]] = []
    for rule in rule_documents:
        for item in rule_content(rule).get("leaving_species") or []:
            entry = dict(item)
            entry["rule_id"] = str(rule["rule_id"])
            leaving.append(entry)
    return leaving


def _elements_of(item: Mapping[str, Any]) -> dict[str, int]:
    elements = item.get("elements") or {}
    return {
        str(element): int(count)
        for element, count in elements.items()
        if int(count)
    }


def _match_reagent_delta(
    delta: Mapping[str, int], leaving: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Find registered leaving species (single or two-reagent sums) matching ``delta``."""

    if not delta:
        return []
    matches: list[dict[str, Any]] = []
    for item in leaving:
        if _elements_of(item) == dict(delta):
            matches.append(
                {
                    "name": str(item.get("name") or ""),
                    "formula": str(item.get("formula") or ""),
                    "smiles": str(item.get("smiles") or ""),
                    "elements": _elements_of(item),
                    "rule_id": str(item.get("rule_id") or ""),
                    "combination": "single",
                }
            )
    if matches or len(leaving) < 2:
        return matches
    for left_index in range(len(leaving)):
        for right_index in range(left_index + 1, len(leaving)):
            left = _elements_of(leaving[left_index])
            right = _elements_of(leaving[right_index])
            combined: dict[str, int] = {}
            for element in set(left) | set(right):
                combined[element] = int(left.get(element, 0)) + int(right.get(element, 0))
            if combined == dict(delta):
                matches.append(
                    {
                        "name": " + ".join(
                            str(leaving[index].get("name") or "")
                            for index in (left_index, right_index)
                        ),
                        "elements": combined,
                        "rule_ids": sorted(
                            {
                                str(leaving[left_index].get("rule_id") or ""),
                                str(leaving[right_index].get("rule_id") or ""),
                            }
                        ),
                        "combination": "pair",
                    }
                )
    return matches


def _build_balance(
    *,
    mode: str,
    components: Sequence[Mapping[str, Any]],
    product: Mapping[str, Any] | None,
    byproducts: Sequence[Mapping[str, Any]],
    candidate_rules: Sequence[Mapping[str, Any]],
    diagnostics: list[dict[str, Any]],
) -> dict[str, Any]:
    reactant_species = [item for item in components if str(item.get("role")) in REACTANT_ROLES]
    reactant_elements = _element_totals(reactant_species)
    balance: dict[str, Any] = {
        "mode": mode,
        "reactant_roles": list(REACTANT_ROLES),
        "reactant_elements": reactant_elements,
        "reactant_charge": _charge_total(reactant_species),
        "reactant_spin_units": _spin_units(reactant_species),
        "observed_product": {},
        "declared_byproducts": [],
        "element_delta": {},
        "declared_byproduct_elements": {},
        "adjusted_element_delta": {},
        "charge_delta": 0,
        "spin_delta": 0,
        "balanced": None,
        "state": "not_applicable",
        "missing_reagent_candidates": [],
    }
    if mode != "explain":
        return balance
    if product is None:
        balance["state"] = "missing_observed_product"
        return balance

    product_elements = _element_totals([product])
    byproduct_elements = _element_totals(byproducts)
    raw_delta = _element_delta(reactant_elements, product_elements)
    adjusted_delta = _element_delta(
        _element_delta(reactant_elements, product_elements), byproduct_elements
    )
    # Identity null semantics (design section 6.5): an undeclared reactant
    # charge/spin makes the charge/spin balance unknowable.  Report it instead of
    # pretending the null is neutral (the species layer already emitted the
    # IDENTITY_UNRESOLVED info diagnostics).
    charge_unresolved = any(item.get("charge") is None for item in reactant_species)
    spin_unresolved = any(item.get("multiplicity") is None for item in reactant_species)
    if charge_unresolved:
        charge_delta: int | None = None
    else:
        charge_delta = _charge_total(reactant_species) - _charge_total([product]) - _charge_total(byproducts)
    if spin_unresolved:
        spin_delta: int | None = None
    else:
        spin_delta = _spin_units(reactant_species) - _spin_units([product]) - _spin_units(byproducts)

    leaving = _declared_leaving_species(candidate_rules)
    candidates = _match_reagent_delta(raw_delta, leaving)
    declared_elements = [
        {
            "species_id": str(item["species_id"]),
            "elements": _element_totals([item]),
            "matches_registered_leaving_species": any(
                _elements_of(candidate) == _element_totals([item]) for candidate in leaving
            ),
        }
        for item in byproducts
    ]
    balanced: bool | None
    if charge_delta is None or spin_delta is None:
        balanced = None
        state = "identity_unresolved"
    else:
        balanced = (
            not adjusted_delta
            and int(charge_delta) == 0
            and int(spin_delta) == 0
        )
        if balanced and raw_delta:
            state = "explained_by_declared_byproducts"
        elif balanced:
            state = "closed"
        else:
            state = "open"
    balance.update(
        {
            "observed_product": {
                "species_id": str(product["species_id"]),
                "smiles": str(product["smiles"]),
                "formula": str(product["formula"]),
                "elements": product_elements,
                "charge": int(product.get("charge") or 0),
                "spin_units": _spin_units([product]),
            },
            "declared_byproducts": declared_elements,
            "element_delta": raw_delta,
            "declared_byproduct_elements": byproduct_elements,
            "adjusted_element_delta": adjusted_delta,
            "charge_delta": None if charge_delta is None else int(charge_delta),
            "spin_delta": None if spin_delta is None else int(spin_delta),
            "balanced": None if balanced is None else bool(balanced),
            "state": state,
            "missing_reagent_candidates": candidates,
        }
    )

    if raw_delta:
        if candidates:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_SUSPECTED_MISSING_REAGENT,
                    "reactant/product element gap matches a registered leaving species; "
                    "a bounded recovery may close it",
                    severity="warning",
                    scope="balance",
                    evidence={
                        "element_delta": raw_delta,
                        "candidate_leaving_species": candidates,
                        "rule_ids": sorted(
                            {
                                rule_id
                                for candidate in candidates
                                for rule_id in (
                                    candidate.get("rule_ids")
                                    or [candidate.get("rule_id")]
                                )
                                if rule_id
                            }
                        ),
                        "declared_byproducts": declared_elements,
                        "declared_byproduct_match": any(
                            item["matches_registered_leaving_species"] for item in declared_elements
                        ),
                    },
                )
            )
        else:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_ELEMENT_DIFFERENCE,
                    "reactant/product element gap is not explainable by any registered "
                    "candidate rule",
                    severity="error",
                    scope="balance",
                    evidence={"element_delta": raw_delta},
                )
            )
    if adjusted_delta and not raw_delta:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_ELEMENT_DIFFERENCE,
                "declared byproducts over-explain the reactant/product element balance",
                severity="error",
                scope="balance",
                evidence={"adjusted_element_delta": adjusted_delta},
            )
        )
    if charge_delta:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_CHARGE_DIFFERENCE,
                f"reactant/product charge balance is off by {charge_delta}",
                severity="error",
                scope="balance",
                evidence={"charge_delta": int(charge_delta)},
            )
        )
    if spin_delta:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_SPIN_DIFFERENCE,
                f"reactant/product spin-unit balance is off by {spin_delta}",
                severity="error",
                scope="balance",
                evidence={"spin_delta": int(spin_delta)},
            )
        )
    return balance


# ---------------------------------------------------------------------------
# Public inspection tool
# ---------------------------------------------------------------------------


def inspect_reaction(record: Mapping[str, Any], *, mode: str = "predict") -> dict[str, Any]:
    """Diagnose one ``rph_p_record.v1`` and return an ``rph_p_inspection.v1`` payload."""

    if mode not in models.MODES:
        raise contracts.ContractError(f"mode must be one of {list(models.MODES)}, got {mode!r}")
    contracts.require_mapping(record, "record")
    # Mode/declared-mode consistency plus the frozen contract and the rule-B1
    # PREDICT white list (single implementation, see models.validate_record).
    _enforce_mode_consistency(record, mode)

    diagnostics: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    parsed, parse_diagnostics = _parse_components(record)
    diagnostics.extend(parse_diagnostics)
    invalid = any(item["code"] == models.DIAG_INVALID_STRUCTURE for item in parse_diagnostics)

    components: list[dict[str, Any]] = []
    for compound_index, compound, species in parsed:
        label = f"record.compounds[{compound_index}]"
        species, metadata_invalid = _check_declared_metadata(
            compound, species, diagnostics, label=label
        )
        invalid = invalid or metadata_invalid
        components.append(species)

    rule_documents = load_transform_rules()
    candidate_rules = select_candidate_rules(rule_documents, record, components)
    candidate_rule_ids = [str(item["rule_id"]) for item in candidate_rules]
    activation_mode = record_activation_mode(record)

    observed = record.get("observed") if isinstance(record.get("observed"), Mapping) else {}
    product: dict[str, Any] | None = None
    byproducts: list[dict[str, Any]] = []
    if mode == "explain":
        product, byproducts, observed_diagnostics, observed_invalid = _observed_species(observed)
        diagnostics.extend(observed_diagnostics)
        invalid = invalid or observed_invalid
        if product is None:
            missing.append(
                models.diagnostic(
                    models.DIAG_MISSING_ROLE,
                    "EXPLAIN inspection requires the observed final product",
                    severity="error",
                    scope="observed.product",
                    evidence={"mode": mode},
                )
            )

    # -- roles and precursor patterns --------------------------------------
    role_counts = Counter(str(item.get("role")) for item in components)
    required_counts = _required_role_counts(candidate_rules)
    recoverable = _recoverable_roles(candidate_rules)
    missing_roles: list[str] = []
    for role, count in sorted(required_counts.items()):
        if role_counts.get(role, 0) < count:
            missing_roles.append(role)
    if "active_species" in recoverable and role_counts.get("active_species", 0) == 0:
        if "active_species" not in missing_roles:
            missing_roles.append("active_species")

    pattern_report: dict[str, dict[str, Any]] = {}
    for rule in candidate_rules:
        for kind, entry in match_precursor_patterns(rule, components).items():
            merged = pattern_report.setdefault(
                kind,
                {
                    "kind": kind,
                    "smarts": entry["smarts"],
                    "role": entry["role"],
                    "present": False,
                    "match_count": 0,
                    "species_ids": [],
                },
            )
            merged["present"] = merged["present"] or entry["present"]
            merged["match_count"] += entry["match_count"]
            for match in entry["matches"]:
                if match["species_id"] not in merged["species_ids"]:
                    merged["species_ids"].append(match["species_id"])
    missing_patterns = [kind for kind, entry in sorted(pattern_report.items()) if not entry["present"]]

    for role in missing_roles:
        if invalid:
            break
        if role == "active_species" and role in recoverable:
            missing.append(
                models.diagnostic(
                    models.DIAG_MISSING_ACTIVE_SPECIES,
                    "the record declares no active species; a registered bounded "
                    "recovery rule can construct it from the declared precursors",
                    severity="blocker",
                    scope="roles.active_species",
                    evidence={
                        "candidate_rule_ids": candidate_rule_ids,
                        "recoverable_by": sorted(
                            str(rule["rule_id"])
                            for rule in candidate_rules
                            if str(rule_content(rule).get("executor"))
                            in ("condensation_water", "oxidation_dehydrogenation")
                        ),
                    },
                )
            )
        else:
            missing.append(
                models.diagnostic(
                    models.DIAG_MISSING_ROLE,
                    f"required species role {role!r} is absent",
                    severity="error",
                    scope=f"roles.{role}",
                    evidence={"required_count": int(required_counts.get(role, 0))},
                )
            )
    for kind in missing_patterns:
        if invalid:
            break
        entry = pattern_report[kind]
        missing.append(
            models.diagnostic(
                models.DIAG_MISSING_ROLE,
                f"required precursor pattern {kind!r} matched no declared compound",
                severity="error",
                scope=f"roles.precursor.{kind}",
                evidence={"pattern_kind": kind, "smarts": entry["smarts"]},
            )
        )

    # -- bounded preconditions (e.g. external oxidant) ----------------------
    unmet_conditions: list[dict[str, Any]] = []
    if not invalid:
        for rule in candidate_rules:
            for item in missing_required_conditions(rule, record):
                unmet_conditions.append(item)
                missing.append(
                    models.diagnostic(
                        models.DIAG_SUSPECTED_MISSING_REAGENT,
                        f"bounded recovery precondition {item['precondition']!r} requires the "
                        f"declared condition {item['condition']!r}; it is never guessed",
                        severity="error",
                        scope="recovery.preconditions",
                        evidence=dict(item),
                    )
                )

    # -- explain balance ----------------------------------------------------
    balance = _build_balance(
        mode=mode,
        components=components,
        product=product,
        byproducts=byproducts,
        candidate_rules=candidate_rules,
        diagnostics=diagnostics,
    )

    # -- ambiguity ----------------------------------------------------------
    ambiguous = any(
        entry["match_count"] > 1 for entry in pattern_report.values()
    )
    if ambiguous:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_MULTIPLE_CANDIDATES,
                "a precursor pattern matches more than one declared compound/site; "
                "recovery would need a human choice",
                severity="warning",
                scope="roles.precursor",
                evidence={
                    "pattern_kinds": sorted(
                        kind
                        for kind, entry in pattern_report.items()
                        if entry["match_count"] > 1
                    )
                },
            )
        )

    # -- status -------------------------------------------------------------
    # The `missing` entries are the actionable diagnosis; mirror them into
    # `diagnostics` so both the fixture manifest's expected_diagnostics and the
    # structured gap list carry them.
    diagnostics.extend(dict(item) for item in missing)
    unexplained_gap = bool(
        mode == "explain"
        and product is not None
        and (
            balance["state"] == "open"
            or int(balance.get("charge_delta") or 0) != 0
            or int(balance.get("spin_delta") or 0) != 0
        )
    )
    status = "READY"
    if invalid:
        status = "INVALID"
    elif not candidate_rules:
        status = "UNSUPPORTED"
        diagnostics.append(
            models.diagnostic(
                models.DIAG_NO_COMPATIBLE_RULE,
                f"no registered transform rule matches activation_mode "
                f"{activation_mode!r} and reaction_type {record.get('reaction_type')!r}",
                severity="error",
                scope="rules",
                evidence={
                    "activation_mode": activation_mode,
                    "reaction_type": str(record.get("reaction_type") or ""),
                    "registered_rule_ids": [str(item["rule_id"]) for item in rule_documents],
                },
            )
        )
    elif unexplained_gap:
        status = "UNSUPPORTED"
    elif missing or missing_patterns:
        status = "NEEDS_COMPLETION"
    elif ambiguous:
        status = "REVIEW_REQUIRED"
    elif mode == "explain" and not bool(balance.get("balanced")):
        status = "REVIEW_REQUIRED"

    coverage = {
        "complete": status == "READY",
        "mode": mode,
        "components": {
            "declared": len(record.get("compounds") or []),
            "parsed": len(components),
        },
        "roles_complete": not missing_roles and not missing_patterns,
        "balance": str(balance.get("state") or "not_applicable"),
        "applicable_rule_ids": candidate_rule_ids,
        "registered_rule_ids": [str(item["rule_id"]) for item in rule_documents],
        "ambiguous": bool(ambiguous),
        "unmet_conditions": [
            str(item["condition"]) for item in unmet_conditions
        ],
    }

    report = models.InspectionReport(
        report_id="",
        record_id=str(record.get("record_id") or ""),
        mode=mode,
        status=status,
        record=dict(record),
        components=tuple(models.Species.from_dict(item) for item in components),
        balance=balance,
        roles={
            "activation_mode": activation_mode,
            "present": {
                role: [str(item["species_id"]) for item in components if str(item["role"]) == role]
                for role in sorted(role_counts)
            },
            "missing": missing_roles,
            "required": dict(sorted(required_counts.items())),
            "recoverable": sorted(recoverable),
            "precursor_patterns": pattern_report,
            "ambiguous": bool(ambiguous),
        },
        missing=tuple(missing),
        candidate_rule_ids=tuple(candidate_rule_ids),
        diagnostics=tuple(diagnostics),
        coverage=coverage,
    )
    payload = report.to_dict()
    models.validate_inspection(payload)
    return payload


def _enforce_mode_consistency(record: Mapping[str, Any], mode: str) -> None:
    """Check the requested mode against the record and run the shared B1 gate.

    The rule-B1 whitelist lives in :func:`models.validate_record`; this helper
    only adds the "requested mode == declared mode" check and then calls the one
    implementation, so inspection and transformation can never drift apart into
    two different leakage rules (S2-2).
    """

    declared_mode = str(record.get("mode") or "").strip()
    if declared_mode and declared_mode != mode:
        raise contracts.ContractError(
            f"record mode {declared_mode!r} does not match requested mode {mode!r}"
        )
    # Frozen contract validation, including the rule-B1 PREDICT white list.
    models.validate_record(record)


__all__ = [
    "BUNDLE_SCHEMA",
    "REACTANT_ROLES",
    "TRANSFORM_EXECUTORS",
    "TRANSFORM_STAGES",
    "build_record_components",
    "find_transform_rule",
    "inspect_reaction",
    "load_transform_rules",
    "match_precursor_patterns",
    "record_activation_mode",
    "rule_applies_to_record",
    "rule_content",
    "rules_directory",
    "select_candidate_rules",
    "validate_transform_rule_content",
    "validate_transform_rule_document",
]
