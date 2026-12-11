"""Bounded missing-species recovery for RPH-P Minimal V1.0 (workstream B).

:func:`transform_species` is the *recovery* half of the workstream.  It consumes
the diagnosis produced by :func:`rph_core.v5.mechanism.minimal.inspect.inspect_reaction`
together with the original ``rph_p_record.v1`` and reconstructs the active
species (plus the dipolarophile and, for EXPLAIN, the observed product endpoint)
as content-addressed ``Species`` payloads.

Rules, not magic
----------------
The chemistry lives in ``minimal/rules/{activation,postprocessing}.yaml``; the
executors here are family agnostic and only honour the rule content:

``direct_passthrough``
    DIRECT records already declare the active species; the executor rebuilds it
    (atom provenance empty) and attaches the observed product for EXPLAIN.
``condensation_water``
    N-alkyl/aryl hydroxylamine + aldehyde -> nitrone + water.  The nitrone
    inherits the hydroxylamine N/O atoms and the aldehyde carbonyl carbon; the
    aldehyde oxygen becomes the water byproduct.  Atom provenance is recorded on
    the recovered species (``extras.atom_provenance``) and in ``recovery``.
``oxidation_dehydrogenation``
    N-alkyl hydroxylamine -> nitrone with an external oxidant recorded as a
    bounded *condition*.  A record without the declared oxidant stays
    ``NEEDS_COMPLETION``; the oxidant is never turned into a guessed species.
``unsupported``
    Registered postprocessing rules are intentionally not executed in Minimal
    V1.0; they return ``UNSUPPORTED`` with the declared preconditions/reason.

Guarantees
----------
* PREDICT never reads result chemistry and EXPLAIN never guesses a product: the
  observed product species is built verbatim from the record.
* The recovered active species is content-identical to the core rule's active
  species (``species_id`` equality is asserted by the Wave-2 fixture test).
* Two runs on the same record/rule set produce byte-identical payloads.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import inspect as inspection_tools
from rph_core.v5.mechanism.minimal import models, molecule, rules

#: Role ordering used when projecting declared compounds into a candidate list.
_ROLE_ORDER = {
    "active_species": 0,
    "dipolarophile": 1,
    "precursor": 2,
    "product": 8,
    "byproduct": 9,
}


def _check_mode(mode: str) -> None:
    if mode not in models.MODES:
        raise contracts.ContractError(f"mode must be one of {list(models.MODES)}, got {mode!r}")


def _observed_mapping(record: Mapping[str, Any]) -> dict[str, Any]:
    observed = record.get("observed")
    return dict(observed) if isinstance(observed, Mapping) else {}


def _rule_condition_value(
    record: Mapping[str, Any], key: str
) -> Any:
    conditions = record.get("conditions") if isinstance(record.get("conditions"), Mapping) else {}
    value = conditions.get(key)
    if value:
        return value
    # Some records register the oxidant as a top-level reagent list entry.
    reagents = record.get("reagents")
    if isinstance(reagents, Sequence) and not isinstance(reagents, (str, bytes)):
        for item in reagents:
            if isinstance(item, Mapping) and str(item.get("role") or "") == key:
                return item.get("name") or item.get("smiles") or True
    return None


# ---------------------------------------------------------------------------
# Atom provenance / canonicalisation helpers
# ---------------------------------------------------------------------------


def _canonical_with_provenance(
    mol: Chem.Mol, sources: Sequence[tuple[str, int]]
) -> tuple[str, list[tuple[str, int]]]:
    """Canonicalise ``mol`` and return per-canonical-atom ``(species_id, atom_index)``.

    ``sources[i]`` names the original occurrence at position ``i`` of ``mol``.
    Unique atom-map numbers carry the occurrence through canonical SMILES
    generation; the canonical parse order is then read back from the mapped
    SMILES.  A substructure fallback keeps the mapping correct even if a future
    RDKit ranker ever let map numbers perturb canonical order.
    """

    if len(sources) != mol.GetNumAtoms():
        raise contracts.ContractError(
            f"atom provenance length {len(sources)} does not match {mol.GetNumAtoms()} atoms"
        )
    mapped = Chem.Mol(mol)
    for index, atom in enumerate(mapped.GetAtoms()):
        atom.SetAtomMapNum(index + 1)
    mapped_smiles = Chem.MolToSmiles(mapped, isomericSmiles=True)
    mapped_mol = Chem.MolFromSmiles(mapped_smiles)
    if mapped_mol is None:
        raise contracts.ContractError("could not re-parse the mapped canonical SMILES")
    order: list[int] = []
    for atom in mapped_mol.GetAtoms():
        map_number = int(atom.GetAtomMapNum())
        if map_number < 1 or map_number > len(sources):
            raise contracts.ContractError("mapped canonical SMILES lost atom provenance")
        order.append(map_number - 1)
    by_position = [sources[index] for index in order]

    plain_mol = Chem.Mol(mapped_mol)
    for atom in plain_mol.GetAtoms():
        atom.SetAtomMapNum(0)
    plain_smiles = Chem.MolToSmiles(plain_mol, isomericSmiles=True)
    reparsed = Chem.MolFromSmiles(plain_smiles)
    if reparsed is None:
        raise contracts.ContractError("could not re-parse the canonical product SMILES")
    if reparsed.GetNumAtoms() == len(by_position) and all(
        reparsed.GetAtomWithIdx(index).GetSymbol()
        == plain_mol.GetAtomWithIdx(index).GetSymbol()
        for index in range(len(by_position))
    ):
        return plain_smiles, list(by_position)
    # Fallback: canonical order changed when maps were stripped.
    match = reparsed.GetSubstructMatch(plain_mol)
    if not match or len(match) != len(by_position):
        raise contracts.ContractError("could not align canonical product atoms to provenance")
    provenance: list[tuple[str, int] | None] = [None] * len(by_position)
    for query_index, target_index in enumerate(match):
        provenance[int(target_index)] = by_position[query_index]
    if any(item is None for item in provenance):
        raise contracts.ContractError("incomplete atom provenance after canonicalisation")
    return plain_smiles, [item for item in provenance if item is not None]


def _source_uid(species_id: str, atom_index: int) -> str:
    return str(models.atom_uid(species_id, atom_index))


def _provenance_extras(
    provenance: Sequence[tuple[str, int]],
) -> dict[str, str]:
    return {
        str(index): _source_uid(species_id, atom_index)
        for index, (species_id, atom_index) in enumerate(provenance)
    }


def _reverse_atom_lookup(
    provenance: Sequence[tuple[str, int]],
) -> dict[str, int]:
    return {
        _source_uid(species_id, atom_index): index
        for index, (species_id, atom_index) in enumerate(provenance)
    }


def _assign_reactant_maps(species_list: Sequence[dict[str, Any]]) -> None:
    """Assign deterministic 1-based external atom maps across reactant species."""

    next_map = 1
    for species in species_list:
        atom_total = molecule.atom_count(str(species["smiles"]))
        species["atom_maps"] = list(range(next_map, next_map + atom_total))
        next_map += atom_total


def _assign_species_maps(species: dict[str, Any]) -> None:
    atom_total = molecule.atom_count(str(species["smiles"]))
    species["atom_maps"] = list(range(1, atom_total + 1))


# ---------------------------------------------------------------------------
# Payload assembly
# ---------------------------------------------------------------------------


def _payload(
    *,
    record: Mapping[str, Any],
    mode: str,
    status: str,
    activation_mode: str,
    candidates: Sequence[Mapping[str, Any]],
    role_assignments: Mapping[str, Any],
    recovery: Mapping[str, Any],
    alternatives: Sequence[Mapping[str, Any]] = (),
    diagnostics: Sequence[Mapping[str, Any]] = (),
    coverage: Mapping[str, Any] | None = None,
    rule_documents: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    reaction_type = str(record.get("reaction_type") or "")
    base_kwargs: dict[str, Any] = {
        "candidates_id": "",
        "record_id": str(record.get("record_id") or ""),
        "mode": mode,
        "status": status,
        "activation_mode": activation_mode,
        "candidates": tuple(models.Species.from_dict(dict(item)) for item in candidates),
        "role_assignments": dict(role_assignments),
        "recovery": dict(recovery),
        "alternatives": tuple(dict(item) for item in alternatives),
        "diagnostics": tuple(dict(item) for item in diagnostics),
        "coverage": dict(coverage or {}),
        "rules": tuple(rules.rule_ref(item) for item in rule_documents),
        # Rule B1 (S2-5): a PREDICT artifact never carries the observed answer;
        # EXPLAIN keeps the endpoint identify_center matches against.
        "observed": {} if mode == "predict" else _observed_mapping(record),
    }
    # Wave-0 contract revision 2 adds an optional ``reaction_type`` field so
    # ``identify_center`` can scope core-rule matching to the recorded family.
    # The field is injected compatibly: this worktree branches from the Wave-0
    # contract (no dataclass field) while the integration branch already has it.
    try:
        payload = models.SpeciesCandidates(  # type: ignore[call-arg]
            reaction_type=reaction_type, **base_kwargs
        )
    except TypeError:  # pragma: no cover - Wave-0 contract without the field
        payload = models.SpeciesCandidates(**base_kwargs)
    output = payload.to_dict()
    output["reaction_type"] = reaction_type
    models.validate_species_candidates(output)
    return output


def _diagnostic(
    code: str,
    message: str,
    *,
    severity: str = "warning",
    scope: str = "recovery",
    evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return models.diagnostic(code, message, severity=severity, scope=scope, evidence=evidence)


def _coverage(
    *,
    mode: str,
    status: str,
    missing_roles: Sequence[str],
    alternatives: Sequence[Mapping[str, Any]],
    rules_considered: Sequence[str],
) -> dict[str, Any]:
    return {
        "complete": status == "READY",
        "mode": mode,
        "missing_roles": [str(item) for item in missing_roles],
        "alternatives": len(alternatives),
        "rules_considered": [str(item) for item in rules_considered],
    }


def _roles_from_candidates(candidates: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    assignments: dict[str, list[str]] = {}
    for species in candidates:
        role = str(species.get("role") or "")
        assignments.setdefault(role, []).append(str(species["species_id"]))
    return {role: assignments[role] for role in sorted(assignments)}


def _product_balance_diagnostics(
    reactant_species: Sequence[Mapping[str, Any]],
    product: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], bool]:
    if product is None:
        return [], True
    reactant_elements = inspection_tools._element_totals(list(reactant_species))
    product_elements = inspection_tools._element_totals([product])
    element_delta = inspection_tools._element_delta(reactant_elements, product_elements)
    charge_delta = inspection_tools._charge_total(list(reactant_species)) - int(
        product.get("charge") or 0
    )
    spin_delta = inspection_tools._spin_units(list(reactant_species)) - inspection_tools._spin_units(
        [product]
    )
    if not element_delta and not charge_delta and not spin_delta:
        return [], True
    diagnostics = [
        _diagnostic(
            models.DIAG_PRODUCT_MISMATCH,
            "the observed product does not close the reactant stoichiometry of the "
            "recovered active species; no product is guessed",
            severity="error",
            scope="observed.product",
            evidence={
                "reactant_elements": reactant_elements,
                "product_elements": product_elements,
                "element_delta": element_delta,
                "charge_delta": int(charge_delta),
                "spin_delta": int(spin_delta),
            },
        )
    ]
    return diagnostics, False


def _observed_product(
    record: Mapping[str, Any],
    mode: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], bool]:
    if mode != "explain":
        return None, [], [], False
    product, byproducts, diagnostics, invalid = inspection_tools._observed_species(
        _observed_mapping(record)
    )
    return product, diagnostics, byproducts, invalid


# ---------------------------------------------------------------------------
# Executors
# ---------------------------------------------------------------------------


def _direct_passthrough(
    record: Mapping[str, Any],
    components: Sequence[Mapping[str, Any]],
    rule: Mapping[str, Any],
    mode: str,
) -> dict[str, Any]:
    content = inspection_tools.rule_content(rule)
    diagnostics: list[dict[str, Any]] = []
    missing_roles: list[str] = []
    active = [dict(item) for item in components if str(item.get("role")) == "active_species"]
    dipolarophile = [dict(item) for item in components if str(item.get("role")) == "dipolarophile"]

    if not active:
        missing_roles.append("active_species")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ACTIVE_SPECIES,
                "direct activation requires the record to declare the active species",
                severity="blocker",
                scope="roles.active_species",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )
    if not dipolarophile:
        missing_roles.append("dipolarophile")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "direct activation requires the record to declare the dipolarophile",
                severity="error",
                scope="roles.dipolarophile",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )

    product, product_diagnostics, _byproducts, product_invalid = _observed_product(record, mode)
    diagnostics.extend(product_diagnostics)
    if mode == "explain" and product is None:
        missing_roles.append("product")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "EXPLAIN transformation requires the observed final product",
                severity="error",
                scope="observed.product",
                evidence={"mode": mode},
            )
        )

    # Optional motif check: the declared active species should present the
    # registered nitrone pattern; otherwise this record is outside DIRECT scope.
    status = "NEEDS_COMPLETION" if missing_roles else "READY"
    pattern_smarts = str((content.get("product_pattern") or {}).get("smarts") or "")
    if active and pattern_smarts:
        pattern = Chem.MolFromSmarts(pattern_smarts)
        if pattern is None:
            raise contracts.ContractError(f"rule {rule['rule_id']} has an invalid product SMARTS")
        for species in active:
            mol = molecule.parse_smiles(str(species["smiles"]))
            if mol.GetSubstructMatches(pattern) == ():
                diagnostics.append(
                    _diagnostic(
                        models.DIAG_NO_COMPATIBLE_RULE,
                        "declared active species does not match the registered nitrone motif",
                        severity="warning",
                        scope="roles.active_species",
                        evidence={
                            "species_id": str(species["species_id"]),
                            "smiles": str(species["smiles"]),
                            "product_pattern": pattern_smarts,
                        },
                    )
                )
                if status == "READY":
                    status = "REVIEW_REQUIRED"

    candidates: list[dict[str, Any]] = []
    candidates.extend(active)
    candidates.extend(dipolarophile)
    _assign_reactant_maps(candidates)
    if product is not None:
        _assign_species_maps(product)
        candidates.append(product)
        balance_diagnostics, product_balanced = _product_balance_diagnostics(
            active + dipolarophile, product
        )
        diagnostics.extend(balance_diagnostics)
        if not product_balanced and status == "READY":
            status = "REVIEW_REQUIRED"
    if product_invalid:
        status = "INVALID"

    recovery = {
        "rule_id": str(rule["rule_id"]),
        "rule_version": str(rule["version"]),
        "rule_content_hash": str(rule["content_hash"]),
        "activation_mode": "DIRECT",
        "family": str(rule.get("family") or ""),
        "verified": bool(content.get("verified")),
        "steps": [],
        "conditions": dict(record.get("conditions") or {}),
    }
    return {
        "status": status,
        "activation_mode": "DIRECT",
        "candidates": candidates,
        "role_assignments": _roles_from_candidates(candidates),
        "recovery": recovery,
        "alternatives": [],
        "diagnostics": diagnostics,
        "missing_roles": missing_roles,
        "rules": [rule],
    }


def _condense(
    *,
    hydroxylamine: Mapping[str, Any],
    hydroxylamine_match: Mapping[str, Any],
    aldehyde: Mapping[str, Any],
    aldehyde_match: Mapping[str, Any],
    rule: Mapping[str, Any],
) -> dict[str, Any]:
    """Construct the nitrone + water pair from one precursor pairing."""

    content = inspection_tools.rule_content(rule)
    ha_labels = hydroxylamine_match["atom_labels"]
    ald_labels = aldehyde_match["atom_labels"]
    if "N" not in ha_labels or "O" not in ha_labels:
        raise contracts.ContractError("hydroxylamine pattern must label N and O atoms")
    if "C" not in ald_labels or "O" not in ald_labels:
        raise contracts.ContractError("aldehyde pattern must label the carbonyl C and O atoms")
    n_index = int(ha_labels["N"])
    o_ha_index = int(ha_labels["O"])
    c_ald_index = int(ald_labels["C"])
    o_ald_index = int(ald_labels["O"])

    ha_mol = molecule.parse_smiles(str(hydroxylamine["smiles"]))
    ald_mol = molecule.parse_smiles(str(aldehyde["smiles"]))
    ha_id = str(hydroxylamine["species_id"])
    ald_id = str(aldehyde["species_id"])
    ha_atoms = ha_mol.GetNumAtoms()

    combined = Chem.CombineMols(ha_mol, ald_mol)
    rw_mol = Chem.RWMol(combined)
    sources: list[tuple[str, int]] = [
        (ha_id, index) for index in range(ha_atoms)
    ] + [(ald_id, index) for index in range(ald_mol.GetNumAtoms())]
    n_combined = n_index
    o_ha_combined = o_ha_index
    c_combined = ha_atoms + c_ald_index
    o_ald_combined = ha_atoms + o_ald_index

    rw_mol.GetAtomWithIdx(n_combined).SetFormalCharge(1)
    rw_mol.GetAtomWithIdx(o_ha_combined).SetFormalCharge(-1)
    del sources[o_ald_combined]
    rw_mol.RemoveAtom(o_ald_combined)
    c_after_removal = c_combined if c_combined < o_ald_combined else c_combined - 1
    rw_mol.AddBond(n_combined, c_after_removal, Chem.BondType.DOUBLE)
    product_mol = rw_mol.GetMol()
    try:
        Chem.SanitizeMol(product_mol)
    except Exception as exc:  # pragma: no cover - defensive
        raise contracts.ContractError(f"condensation edit failed sanitisation: {exc}") from exc

    plain_smiles, provenance = _canonical_with_provenance(product_mol, sources)
    product_pattern = str((content.get("product_pattern") or {}).get("smarts") or "")
    pattern_query = Chem.MolFromSmarts(product_pattern)
    if pattern_query is None or not molecule.parse_smiles(plain_smiles).HasSubstructMatch(
        pattern_query
    ):
        raise contracts.ContractError(
            "condensation product does not match the registered active-species pattern"
        )

    leaving_species = list(content.get("leaving_species") or [])
    if not leaving_species:
        raise contracts.ContractError("condensation rule declares no leaving species")
    leaving = leaving_species[0]
    leaving_smiles = str(leaving.get("smiles") or "")
    if not leaving_smiles:
        raise contracts.ContractError("condensation leaving species has no SMILES")
    if molecule.canonical_smiles(leaving_smiles) != molecule.canonical_smiles("O"):
        raise contracts.ContractError(
            "condensation_water executor only supports water as the leaving species"
        )

    atom_provenance = _provenance_extras(provenance)
    nitrone = molecule.build_species(
        plain_smiles,
        "active_species",
        precursor_ids=(ha_id, ald_id),
        extras={
            "atom_provenance": atom_provenance,
            "constructed_by": str(rule["rule_id"]),
            "leaving_species": "water",
        },
    )
    reverse_lookup = _reverse_atom_lookup(provenance)

    water = molecule.build_species(
        "O",
        "byproduct",
        precursor_ids=(ald_id,),
        extras={
            "atom_provenance": {
                "0": _source_uid(ald_id, o_ald_index),
            },
            "leaving_species": "water",
            "constructed_by": str(rule["rule_id"]),
        },
    )
    water_uid = _source_uid(ald_id, o_ald_index)
    water_atom_index = 0
    water_atom_uid = str(models.atom_uid(str(water["species_id"]), water_atom_index))

    nitrone_n_uid = _source_uid(ha_id, n_index)
    nitrone_o_uid = _source_uid(ha_id, o_ha_index)
    nitrone_c_uid = _source_uid(ald_id, c_ald_index)
    nitrone_id = str(nitrone["species_id"])

    def product_atom_uid(source_uid: str) -> str:
        index = reverse_lookup.get(source_uid)
        if index is None:
            raise contracts.ContractError(f"source atom {source_uid} not present in the product")
        return str(models.atom_uid(nitrone_id, index))

    steps = [
        {
            "op": "match_precursor",
            "pattern_kind": "hydroxylamine",
            "species_id": ha_id,
            "atom_labels": {str(key): int(value) for key, value in ha_labels.items()},
        },
        {
            "op": "match_precursor",
            "pattern_kind": "aldehyde",
            "species_id": ald_id,
            "atom_labels": {str(key): int(value) for key, value in ald_labels.items()},
        },
        {
            "op": "form",
            "a": nitrone_n_uid,
            "b": nitrone_c_uid,
            "order": 2.0,
            "product_atoms": [product_atom_uid(nitrone_n_uid), product_atom_uid(nitrone_c_uid)],
            "description": "new nitrone C=N double bond",
        },
        {
            "op": "break",
            "a": nitrone_c_uid,
            "b": water_uid,
            "order": 2.0,
            "leaving_species_id": str(water["species_id"]),
            "leaving_atom": water_atom_uid,
            "description": "carbonyl C=O broken; the aldehyde oxygen leaves as water",
        },
        {
            "op": "proton_transfer",
            "from": nitrone_n_uid,
            "to": water_atom_uid,
            "description": "hydroxylamine N-H proton transferred to the leaving oxygen",
        },
        {
            "op": "proton_transfer",
            "from": nitrone_o_uid,
            "to": water_atom_uid,
            "description": "hydroxylamine O-H proton transferred to the leaving oxygen",
        },
        {
            "op": "change_charge",
            "atom": nitrone_n_uid,
            "to": 1,
            "product_atom": product_atom_uid(nitrone_n_uid),
        },
        {
            "op": "change_charge",
            "atom": nitrone_o_uid,
            "to": -1,
            "product_atom": product_atom_uid(nitrone_o_uid),
        },
    ]
    return {
        "nitrone": nitrone,
        "water": water,
        "precursors": [dict(hydroxylamine), dict(aldehyde)],
        "steps": steps,
        "atom_provenance": {
            nitrone_id: atom_provenance,
            str(water["species_id"]): {"0": water_uid},
        },
        "precursor_ids": [ha_id, ald_id],
        "pair_key": (
            int(hydroxylamine_match["component_index"]),
            tuple(hydroxylamine_match["match"]),
            int(aldehyde_match["component_index"]),
            tuple(aldehyde_match["match"]),
        ),
    }


def _condensation_water(
    record: Mapping[str, Any],
    components: Sequence[Mapping[str, Any]],
    rule: Mapping[str, Any],
    mode: str,
) -> dict[str, Any]:
    content = inspection_tools.rule_content(rule)
    diagnostics: list[dict[str, Any]] = []
    alternatives: list[dict[str, Any]] = []
    missing_roles: list[str] = []

    dipolarophile = [dict(item) for item in components if str(item.get("role")) == "dipolarophile"]
    precursors = [dict(item) for item in components if str(item.get("role")) == "precursor"]
    if not dipolarophile:
        missing_roles.append("dipolarophile")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "condensation recovery still requires the declared dipolarophile",
                severity="error",
                scope="roles.dipolarophile",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )
    report = inspection_tools.match_precursor_patterns(rule, components)
    pattern_kinds = [str(item["kind"]) for item in content.get("precursor_patterns") or []]
    hydroxylamine_kind = next(
        (kind for kind in pattern_kinds if kind in ("hydroxylamine", "hydroxylamines")), None
    )
    aldehyde_kind = next(
        (kind for kind in pattern_kinds if kind in ("aldehyde", "carbonyl", "aldehydes")), None
    )
    if hydroxylamine_kind is None or aldehyde_kind is None:
        raise contracts.ContractError(
            f"rule {rule['rule_id']} must register hydroxylamine and aldehyde precursor patterns"
        )
    unmatched = [
        kind
        for kind in (hydroxylamine_kind, aldehyde_kind)
        if not report.get(kind, {}).get("present")
    ]

    if not precursors:
        missing_roles.append("precursor")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "condensation recovery requires at least two precursors "
                "(hydroxylamine + aldehyde)",
                severity="error",
                scope="roles.precursor",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )
        candidates = list(precursors) + dipolarophile
        _assign_reactant_maps(candidates)
        return _recovery_result(
            status="NEEDS_COMPLETION",
            activation_mode="CONDENSATION",
            candidates=candidates,
            recovery=_blocked_recovery(rule, record),
            alternatives=alternatives,
            diagnostics=diagnostics,
            missing_roles=missing_roles,
            rule_documents=[rule],
            mode=mode,
        )

    if unmatched:
        for kind in unmatched:
            entry = report.get(kind, {})
            diagnostics.append(
                _diagnostic(
                    models.DIAG_NO_COMPATIBLE_RULE,
                    f"no declared precursor matches the registered {kind!r} pattern; "
                    "condensation recovery is outside its verified scope",
                    severity="error",
                    scope=f"roles.precursor.{kind}",
                    evidence={
                        "pattern_kind": kind,
                        "smarts": str(entry.get("smarts") or ""),
                        "rule_id": str(rule["rule_id"]),
                    },
                )
            )
        matched_any = any(
            report.get(kind, {}).get("present")
            for kind in (hydroxylamine_kind, aldehyde_kind)
        )
        candidates = list(precursors) + dipolarophile
        _assign_reactant_maps(candidates)
        return _recovery_result(
            status="NEEDS_COMPLETION" if matched_any else "UNSUPPORTED",
            activation_mode="CONDENSATION",
            candidates=candidates,
            recovery=_blocked_recovery(rule, record),
            alternatives=alternatives,
            diagnostics=diagnostics,
            missing_roles=missing_roles,
            rule_documents=[rule],
            mode=mode,
        )

    constructions: list[dict[str, Any]] = []
    for hydroxylamine_match in report[hydroxylamine_kind]["matches"]:
        for aldehyde_match in report[aldehyde_kind]["matches"]:
            if int(hydroxylamine_match["component_index"]) == int(
                aldehyde_match["component_index"]
            ):
                continue
            hydroxylamine = components[int(hydroxylamine_match["component_index"])]
            aldehyde = components[int(aldehyde_match["component_index"])]
            try:
                construction = _condense(
                    hydroxylamine=hydroxylamine,
                    hydroxylamine_match=hydroxylamine_match,
                    aldehyde=aldehyde,
                    aldehyde_match=aldehyde_match,
                    rule=rule,
                )
            except contracts.ContractError as exc:
                diagnostics.append(
                    _diagnostic(
                        models.DIAG_NO_COMPATIBLE_RULE,
                        f"registered condensation could not construct the nitrone for "
                        f"one precursor pairing ({exc})",
                        severity="warning",
                        scope="recovery",
                        evidence={
                            "precursor_ids": [
                                str(hydroxylamine["species_id"]),
                                str(aldehyde["species_id"]),
                            ]
                        },
                    )
                )
                continue
            constructions.append(construction)

    if not constructions:
        diagnostics.append(
            _diagnostic(
                models.DIAG_NO_COMPATIBLE_RULE,
                "no precursor pairing produced a nitrone matching the registered "
                "active-species pattern",
                severity="error",
                scope="recovery",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )
        candidates = list(precursors) + dipolarophile
        _assign_reactant_maps(candidates)
        return _recovery_result(
            status="UNSUPPORTED",
            activation_mode="CONDENSATION",
            candidates=candidates,
            recovery=_blocked_recovery(rule, record),
            alternatives=alternatives,
            diagnostics=diagnostics,
            missing_roles=missing_roles,
            rule_documents=[rule],
            mode=mode,
        )

    constructions.sort(key=lambda item: item["pair_key"])
    primary = constructions[0]
    if len(constructions) > 1:
        for index, alternative in enumerate(constructions[1:], start=1):
            alternatives.append(
                {
                    "kind": "precursor_pairing",
                    "alternative_id": f"pairing_{index}",
                    "precursor_ids": list(alternative["precursor_ids"]),
                    "product_species_id": str(alternative["nitrone"]["species_id"]),
                    "leaving_species_id": str(alternative["water"]["species_id"]),
                    "reason": (
                        "multiple compatible hydroxylamine/aldehyde pairings exist; "
                        "precursor provenance would change the atom mapping"
                    ),
                    "rule_id": str(rule["rule_id"]),
                }
            )
        diagnostics.append(
            _diagnostic(
                models.DIAG_MULTIPLE_CANDIDATES,
                "multiple compatible precursor pairings were found; a human choice is "
                "required before the atom provenance can be fixed",
                severity="warning",
                scope="recovery",
                evidence={
                    "alternative_count": len(constructions) - 1,
                    "primary_precursor_ids": list(primary["precursor_ids"]),
                },
            )
        )

    nitrone = primary["nitrone"]
    water = primary["water"]
    _assign_reactant_maps([nitrone] + dipolarophile)

    candidates = [nitrone] + dipolarophile + [water] + list(primary.get("precursors") or [])
    product, product_diagnostics, _byproducts, product_invalid = _observed_product(record, mode)
    diagnostics.extend(product_diagnostics)
    if mode == "explain" and product is None:
        missing_roles.append("product")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "EXPLAIN transformation requires the observed final product",
                severity="error",
                scope="observed.product",
                evidence={"mode": mode},
            )
        )
    if product is not None:
        _assign_species_maps(product)
        candidates.append(product)
        balance_diagnostics, product_balanced = _product_balance_diagnostics(
            [nitrone] + dipolarophile, product
        )
        diagnostics.extend(balance_diagnostics)
        if not product_balanced:
            pass
    else:
        product_balanced = True
    if product_invalid:
        product_balanced = False

    diagnostics.append(
        _diagnostic(
            models.DIAG_UNDEFINED_STEREOCHEMISTRY,
            "the recovered nitrone C=N geometry (E/Z) is not assigned at species "
            "construction; the core executor enumerates the allowed approaches",
            severity="info",
            scope="recovery.stereo",
            evidence={"species_id": str(nitrone["species_id"])},
        )
    )

    status = "READY"
    if product_invalid:
        status = "INVALID"
    elif missing_roles:
        status = "NEEDS_COMPLETION"
    elif len(constructions) > 1:
        status = "REVIEW_REQUIRED"
    elif not product_balanced:
        status = "REVIEW_REQUIRED"

    recovery = {
        "rule_id": str(rule["rule_id"]),
        "rule_version": str(rule["version"]),
        "rule_content_hash": str(rule["content_hash"]),
        "activation_mode": "CONDENSATION",
        "family": str(rule.get("family") or ""),
        "verified": bool(content.get("verified")),
        "verified_scope": str(content.get("verified_scope") or ""),
        "steps": primary["steps"],
        "leaving_species": [
            {
                "species_id": str(water["species_id"]),
                "formula": str(water["formula"]),
                "role": "byproduct",
            }
        ],
        "precursor_ids": list(primary["precursor_ids"]),
        "atom_provenance": primary["atom_provenance"],
        "conditions": dict(record.get("conditions") or {}),
    }
    return _recovery_result(
        status=status,
        activation_mode="CONDENSATION",
        candidates=candidates,
        recovery=recovery,
        alternatives=alternatives,
        diagnostics=diagnostics,
        missing_roles=missing_roles,
        rule_documents=[rule],
        mode=mode,
    )


def _oxidize(
    *,
    hydroxylamine: Mapping[str, Any],
    hydroxylamine_match: Mapping[str, Any],
    rule: Mapping[str, Any],
) -> dict[str, Any]:
    """Dehydrogenate one N-alkyl hydroxylamine to the nitrone (no guessed oxidant)."""

    content = inspection_tools.rule_content(rule)
    labels = hydroxylamine_match["atom_labels"]
    if "N" not in labels or "O" not in labels:
        raise contracts.ContractError("hydroxylamine pattern must label N and O atoms")
    n_index = int(labels["N"])
    o_index = int(labels["O"])
    species_id = str(hydroxylamine["species_id"])
    mol = molecule.parse_smiles(str(hydroxylamine["smiles"]))
    rw_mol = Chem.RWMol(mol)
    donor_carbons = sorted(
        int(neighbor.GetIdx())
        for neighbor in rw_mol.GetAtomWithIdx(n_index).GetNeighbors()
        if neighbor.GetSymbol() == "C" and int(neighbor.GetTotalNumHs()) >= 1
    )
    if not donor_carbons:
        raise contracts.ContractError(
            "hydroxylamine N-substituent has no C-H that could become the nitrone C=N carbon"
        )
    carbon_index = donor_carbons[0]
    rw_mol.GetAtomWithIdx(n_index).SetFormalCharge(1)
    rw_mol.GetAtomWithIdx(o_index).SetFormalCharge(-1)
    bond = rw_mol.GetBondBetweenAtoms(n_index, carbon_index)
    if bond is None:
        raise contracts.ContractError("hydroxylamine N is not bonded to the selected carbon")
    bond.SetBondType(Chem.BondType.DOUBLE)
    product_mol = rw_mol.GetMol()
    try:
        Chem.SanitizeMol(product_mol)
    except Exception as exc:  # pragma: no cover - defensive
        raise contracts.ContractError(f"oxidation edit failed sanitisation: {exc}") from exc

    sources = [(species_id, index) for index in range(mol.GetNumAtoms())]
    plain_smiles, provenance = _canonical_with_provenance(product_mol, sources)
    product_pattern = str((content.get("product_pattern") or {}).get("smarts") or "")
    pattern_query = Chem.MolFromSmarts(product_pattern)
    if pattern_query is None or not molecule.parse_smiles(plain_smiles).HasSubstructMatch(
        pattern_query
    ):
        raise contracts.ContractError(
            "oxidation product does not match the registered active-species pattern"
        )
    nitrone = molecule.build_species(
        plain_smiles,
        "active_species",
        precursor_ids=(species_id,),
        extras={
            "atom_provenance": _provenance_extras(provenance),
            "constructed_by": str(rule["rule_id"]),
            "hydrogens_lost": 2,
            "oxidant": "external",
        },
    )
    return {
        "nitrone": nitrone,
        "steps": [
            {
                "op": "match_precursor",
                "pattern_kind": "hydroxylamine",
                "species_id": species_id,
                "atom_labels": {str(key): int(value) for key, value in labels.items()},
            },
            {
                "op": "change_order",
                "a": _source_uid(species_id, n_index),
                "b": _source_uid(species_id, carbon_index),
                "order": 2.0,
                "description": "N-C single bond becomes the nitrone C=N double bond",
            },
            {
                "op": "change_charge",
                "atom": _source_uid(species_id, n_index),
                "to": 1,
            },
            {
                "op": "change_charge",
                "atom": _source_uid(species_id, o_index),
                "to": -1,
            },
            {
                "op": "hydrogen_loss",
                "atoms": [
                    _source_uid(species_id, carbon_index),
                    _source_uid(species_id, o_index),
                ],
                "count": 2,
                "acceptor": "external_oxidant",
            },
        ],
        "precursor_ids": [species_id],
    }


def _oxidation_dehydrogenation(
    record: Mapping[str, Any],
    components: Sequence[Mapping[str, Any]],
    rule: Mapping[str, Any],
    mode: str,
) -> dict[str, Any]:
    content = inspection_tools.rule_content(rule)
    diagnostics: list[dict[str, Any]] = []
    alternatives: list[dict[str, Any]] = []
    missing_roles: list[str] = []

    dipolarophile = [dict(item) for item in components if str(item.get("role")) == "dipolarophile"]
    if not dipolarophile:
        missing_roles.append("dipolarophile")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "oxidation recovery still requires the declared dipolarophile",
                severity="error",
                scope="roles.dipolarophile",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )
    report = inspection_tools.match_precursor_patterns(rule, components)
    hydroxylamine_kind = next(
        (kind for kind in report if kind in ("hydroxylamine", "hydroxylamines")), None
    )
    if hydroxylamine_kind is None:
        raise contracts.ContractError(
            f"rule {rule['rule_id']} must register a hydroxylamine precursor pattern"
        )
    matches = report.get(hydroxylamine_kind, {}).get("matches") or []
    if not matches:
        diagnostics.append(
            _diagnostic(
                models.DIAG_NO_COMPATIBLE_RULE,
                "no declared precursor matches the registered hydroxylamine pattern",
                severity="error",
                scope="roles.precursor.hydroxylamine",
                evidence={
                    "smarts": str(report.get(hydroxylamine_kind, {}).get("smarts") or ""),
                    "rule_id": str(rule["rule_id"]),
                },
            )
        )
        candidates = [dict(item) for item in components]
        _assign_reactant_maps(candidates)
        return _recovery_result(
            status="UNSUPPORTED",
            activation_mode="OXIDATION",
            candidates=candidates,
            recovery=_blocked_recovery(rule, record),
            alternatives=alternatives,
            diagnostics=diagnostics,
            missing_roles=missing_roles,
            rule_documents=[rule],
            mode=mode,
        )

    unmet: list[dict[str, Any]] = inspection_tools.missing_required_conditions(rule, record)
    if unmet:
        for item in unmet:
            diagnostics.append(
                _diagnostic(
                    models.DIAG_SUSPECTED_MISSING_REAGENT,
                    f"oxidation recovery requires the bounded condition "
                    f"{item['condition']!r} ({item['precondition']}); the oxidant is "
                    "never guessed from the product",
                    severity="error",
                    scope="recovery.preconditions",
                    evidence={
                        "missing_condition": item["condition"],
                        "precondition": item["precondition"],
                        "rule_id": str(rule["rule_id"]),
                    },
                )
            )
        candidates = list(dipolarophile) + [
            dict(components[int(match["component_index"])]) for match in matches
        ]
        _assign_reactant_maps(candidates)
        return _recovery_result(
            status="NEEDS_COMPLETION",
            activation_mode="OXIDATION",
            candidates=candidates,
            recovery=_blocked_recovery(rule, record, blocked_by=unmet),
            alternatives=alternatives,
            diagnostics=diagnostics,
            missing_roles=missing_roles + ["active_species"],
            rule_documents=[rule],
            mode=mode,
        )

    constructions: list[dict[str, Any]] = []
    for match in matches:
        hydroxylamine = components[int(match["component_index"])]
        try:
            constructions.append(
                _oxidize(hydroxylamine=hydroxylamine, hydroxylamine_match=match, rule=rule)
            )
        except contracts.ContractError as exc:
            diagnostics.append(
                _diagnostic(
                    models.DIAG_NO_COMPATIBLE_RULE,
                    f"registered oxidation could not construct the nitrone ({exc})",
                    severity="warning",
                    scope="recovery",
                    evidence={"species_id": str(hydroxylamine["species_id"])},
                )
            )
    if not constructions:
        candidates = list(dipolarophile)
        _assign_reactant_maps(candidates)
        return _recovery_result(
            status="UNSUPPORTED",
            activation_mode="OXIDATION",
            candidates=candidates,
            recovery=_blocked_recovery(rule, record),
            alternatives=alternatives,
            diagnostics=diagnostics,
            missing_roles=missing_roles,
            rule_documents=[rule],
            mode=mode,
        )

    constructions.sort(key=lambda item: str(item["nitrone"]["species_id"]))
    primary = constructions[0]
    if len(constructions) > 1:
        for index, alternative in enumerate(constructions[1:], start=1):
            alternatives.append(
                {
                    "kind": "oxidation_site",
                    "alternative_id": f"site_{index}",
                    "precursor_ids": list(alternative["precursor_ids"]),
                    "product_species_id": str(alternative["nitrone"]["species_id"]),
                    "reason": "more than one C-H site can be dehydrogenated; the site "
                    "choice changes the active-species identity",
                    "rule_id": str(rule["rule_id"]),
                }
            )
        diagnostics.append(
            _diagnostic(
                models.DIAG_MULTIPLE_CANDIDATES,
                "multiple oxidisable sites were found; a human decision is required",
                severity="warning",
                scope="recovery",
                evidence={"alternative_count": len(constructions) - 1},
            )
        )

    nitrone = primary["nitrone"]
    _assign_reactant_maps([nitrone] + dipolarophile)
    candidates = [nitrone] + dipolarophile
    product, product_diagnostics, _byproducts, product_invalid = _observed_product(record, mode)
    diagnostics.extend(product_diagnostics)
    product_balanced = True
    if mode == "explain" and product is None:
        missing_roles.append("product")
        diagnostics.append(
            _diagnostic(
                models.DIAG_MISSING_ROLE,
                "EXPLAIN transformation requires the observed final product",
                severity="error",
                scope="observed.product",
                evidence={"mode": mode},
            )
        )
    if product is not None:
        _assign_species_maps(product)
        candidates.append(product)
        balance_diagnostics, product_balanced = _product_balance_diagnostics(
            [nitrone] + dipolarophile, product
        )
        diagnostics.extend(balance_diagnostics)
    if product_invalid:
        product_balanced = False
    diagnostics.append(
        _diagnostic(
            models.DIAG_UNDEFINED_STEREOCHEMISTRY,
            "the recovered nitrone C=N geometry (E/Z) is not assigned at species "
            "construction; the core executor enumerates the allowed approaches",
            severity="info",
            scope="recovery.stereo",
            evidence={"species_id": str(nitrone["species_id"])},
        )
    )

    status = "READY"
    if product_invalid:
        status = "INVALID"
    elif missing_roles:
        status = "NEEDS_COMPLETION"
    elif len(constructions) > 1 or not product_balanced:
        status = "REVIEW_REQUIRED"
    recovery = {
        "rule_id": str(rule["rule_id"]),
        "rule_version": str(rule["version"]),
        "rule_content_hash": str(rule["content_hash"]),
        "activation_mode": "OXIDATION",
        "family": str(rule.get("family") or ""),
        "verified": bool(content.get("verified")),
        "verified_scope": str(content.get("verified_scope") or ""),
        "steps": primary["steps"],
        "precursor_ids": list(primary["precursor_ids"]),
        "atom_provenance": {
            str(nitrone["species_id"]): dict(nitrone.get("extras", {}).get("atom_provenance") or {})
        },
        "conditions": dict(record.get("conditions") or {}),
        "bounded_conditions": {
            str(key): _rule_condition_value(record, str(key))
            for precondition in content.get("preconditions") or []
            for key in precondition.get("required_conditions") or []
        },
    }
    return _recovery_result(
        status=status,
        activation_mode="OXIDATION",
        candidates=candidates,
        recovery=recovery,
        alternatives=alternatives,
        diagnostics=diagnostics,
        missing_roles=missing_roles,
        rule_documents=[rule],
        mode=mode,
    )


# ---------------------------------------------------------------------------
# Shared payload builders for non-READY outcomes
# ---------------------------------------------------------------------------


def _blocked_recovery(
    rule: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    blocked_by: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    content = inspection_tools.rule_content(rule)
    return {
        "rule_id": str(rule["rule_id"]),
        "rule_version": str(rule["version"]),
        "rule_content_hash": str(rule["content_hash"]),
        "activation_mode": str(content.get("activation_mode") or "DIRECT"),
        "family": str(rule.get("family") or ""),
        "verified": bool(content.get("verified")),
        "steps": [],
        "blocked_by": [dict(item) for item in blocked_by],
        "conditions": dict(record.get("conditions") or {}),
    }


def _recovery_result(
    *,
    status: str,
    activation_mode: str,
    candidates: Sequence[Mapping[str, Any]],
    recovery: Mapping[str, Any],
    alternatives: Sequence[Mapping[str, Any]],
    diagnostics: Sequence[Mapping[str, Any]],
    missing_roles: Sequence[str],
    rule_documents: Sequence[Mapping[str, Any]],
    mode: str,
) -> dict[str, Any]:
    return {
        "status": status,
        "activation_mode": activation_mode,
        "candidates": list(candidates),
        "role_assignments": _roles_from_candidates(candidates),
        "recovery": dict(recovery),
        "alternatives": [dict(item) for item in alternatives],
        "diagnostics": [dict(item) for item in diagnostics],
        "missing_roles": [str(item) for item in missing_roles],
        "rules": list(rule_documents),
        "mode": mode,
    }


def _unsupported_rule_result(
    record: Mapping[str, Any],
    components: Sequence[Mapping[str, Any]],
    rule: Mapping[str, Any],
    mode: str,
    *,
    reason: str,
) -> dict[str, Any]:
    content = inspection_tools.rule_content(rule)
    diagnostics = [
        _diagnostic(
            models.DIAG_NO_COMPATIBLE_RULE,
            reason,
            severity="error",
            scope="rules",
            evidence={
                "rule_id": str(rule["rule_id"]),
                "rule_version": str(rule["version"]),
                "stage": str(content.get("stage") or ""),
                "executor": str(content.get("executor") or ""),
                "verified": bool(content.get("verified")),
                "preconditions": [
                    str(item.get("code") or "")
                    for item in content.get("preconditions") or []
                ],
            },
        )
    ]
    if str(content.get("stage")) == "postprocessing":
        diagnostics.append(
            _diagnostic(
                models.DIAG_UNRECOVERABLE_POSTPROCESSING,
                "postprocessing requirement is registered but not executable in "
                "Minimal V1.0; the final product must not be back-assigned to the "
                "core reaction",
                severity="error",
                scope="recovery",
                evidence={"rule_id": str(rule["rule_id"])},
            )
        )
    candidates = [dict(item) for item in components]
    if candidates:
        _assign_reactant_maps(candidates)
    return _recovery_result(
        status="UNSUPPORTED",
        activation_mode=str(content.get("activation_mode") or inspection_tools.record_activation_mode(record)),
        candidates=candidates,
        recovery=_blocked_recovery(rule, record),
        alternatives=[],
        diagnostics=diagnostics,
        missing_roles=[],
        rule_documents=[rule],
        mode=mode,
    )


# ---------------------------------------------------------------------------
# Public recovery tool
# ---------------------------------------------------------------------------


def transform_species(
    record: Mapping[str, Any],
    inspection: Mapping[str, Any] | None = None,
    *,
    mode: str = "predict",
    rule_id: str | None = None,
) -> dict[str, Any]:
    """Reconstruct active-species candidates and return ``rph_p_species_candidates.v1``.

    The returned payload always carries the record's ``observed`` block verbatim,
    the used rule references (id/version/content hash), atom provenance for every
    recovered species and explicit diagnostics for every gap.
    """

    _check_mode(mode)
    contracts.require_mapping(record, "record")
    # Mode/declared-mode consistency plus the frozen contract and the rule-B1
    # PREDICT white list (single implementation, see inspect._enforce_mode_consistency
    # -> models.validate_record; dropped the duplicated local gate in S2-2).
    inspection_tools._enforce_mode_consistency(record, mode)
    if inspection is not None:
        contracts.require_mapping(inspection, "inspection")
        models.validate_inspection(inspection)

    rule_documents = inspection_tools.load_transform_rules()
    activation_mode = inspection_tools.record_activation_mode(record)
    parsed, diagnostics = inspection_tools._parse_components(record)
    components: list[dict[str, Any]] = []
    invalid = bool(diagnostics)
    for compound_index, compound, species in parsed:
        label = f"record.compounds[{compound_index}]"
        species, metadata_invalid = inspection_tools._check_declared_metadata(
            compound, species, diagnostics, label=label
        )
        invalid = invalid or metadata_invalid
        components.append(species)

    if invalid:
        if not any(
            str(item.get("code")) == models.DIAG_INVALID_STRUCTURE for item in diagnostics
        ):
            diagnostics.append(
                _diagnostic(
                    models.DIAG_INVALID_STRUCTURE,
                    "the record contains invalid or internally inconsistent structures; "
                    "no recovery is attempted",
                    severity="error",
                    scope="record",
                    evidence={"record_id": str(record.get("record_id") or "")},
                )
            )
        candidates = list(components)
        return _payload(
            record=record,
            mode=mode,
            status="INVALID",
            activation_mode=activation_mode,
            candidates=candidates,
            role_assignments=_roles_from_candidates(candidates),
            recovery={},
            diagnostics=diagnostics,
            coverage=_coverage(
                mode=mode,
                status="INVALID",
                missing_roles=[],
                alternatives=[],
                rules_considered=[str(item["rule_id"]) for item in rule_documents],
            ),
            rule_documents=[],
        )

    if activation_mode not in models.ACTIVATION_MODES:
        diagnostics.append(
            _diagnostic(
                models.DIAG_NO_COMPATIBLE_RULE,
                f"unknown activation_mode {activation_mode!r}",
                severity="error",
                scope="record",
                evidence={"activation_mode": activation_mode},
            )
        )
        candidates = list(components)
        return _payload(
            record=record,
            mode=mode,
            status="UNSUPPORTED",
            activation_mode="DIRECT",
            candidates=candidates,
            role_assignments=_roles_from_candidates(candidates),
            recovery={},
            diagnostics=diagnostics,
            coverage=_coverage(
                mode=mode,
                status="UNSUPPORTED",
                missing_roles=[],
                alternatives=[],
                rules_considered=[str(item["rule_id"]) for item in rule_documents],
            ),
            rule_documents=[],
        )

    if rule_id is not None:
        rule = inspection_tools.find_transform_rule(str(rule_id))
        if rule is None:
            raise contracts.ContractError(
                f"unknown transform rule {rule_id!r}; registered transform rules are "
                f"{[str(item['rule_id']) for item in rule_documents]}"
            )
        if not inspection_tools.rule_applies_to_record(rule, record):
            return _payload_from_result(
                record=record,
                mode=mode,
                result=_unsupported_rule_result(
                    record,
                    components,
                    rule,
                    mode,
                    reason=(
                        f"rule {rule_id!r} does not match this record's activation_mode "
                        f"({activation_mode!r}) / reaction_type "
                        f"({record.get('reaction_type')!r})"
                    ),
                ),
                rule_documents=[rule],
            )
    else:
        applicable = inspection_tools.select_candidate_rules(
            rule_documents, record, components
        )
        if not applicable:
            diagnostics.append(
                _diagnostic(
                    models.DIAG_NO_COMPATIBLE_RULE,
                    f"no registered transform rule matches activation_mode "
                    f"{activation_mode!r} and reaction_type "
                    f"{record.get('reaction_type')!r}",
                    severity="error",
                    scope="rules",
                    evidence={
                        "activation_mode": activation_mode,
                        "reaction_type": str(record.get("reaction_type") or ""),
                        "registered_rule_ids": [
                            str(item["rule_id"]) for item in rule_documents
                        ],
                    },
                )
            )
            candidates = list(components)
            _assign_reactant_maps(candidates)
            return _payload(
                record=record,
                mode=mode,
                status="UNSUPPORTED",
                activation_mode=activation_mode,
                candidates=candidates,
                role_assignments=_roles_from_candidates(candidates),
                recovery={},
                diagnostics=diagnostics,
                coverage=_coverage(
                    mode=mode,
                    status="UNSUPPORTED",
                    missing_roles=[],
                    alternatives=[],
                    rules_considered=[str(item["rule_id"]) for item in rule_documents],
                ),
                rule_documents=[],
            )
        if len(applicable) > 1:
            diagnostics.append(
                _diagnostic(
                    models.DIAG_MULTIPLE_CANDIDATES,
                    "more than one registered transform rule matches the record; the "
                    "deterministically first rule is used and the alternatives are "
                    "reported",
                    severity="warning",
                    scope="rules",
                    evidence={
                        "applicable_rule_ids": [str(item["rule_id"]) for item in applicable]
                    },
                )
            )
        rule = applicable[0]

    content = inspection_tools.rule_content(rule)
    executor = str(content.get("executor") or "")
    if executor == "direct_passthrough":
        result = _direct_passthrough(record, components, rule, mode)
    elif executor == "condensation_water":
        result = _condensation_water(record, components, rule, mode)
    elif executor == "oxidation_dehydrogenation":
        result = _oxidation_dehydrogenation(record, components, rule, mode)
    elif executor == "unsupported":
        result = _unsupported_rule_result(
            record,
            components,
            rule,
            mode,
            reason=(
                f"registered transform rule {rule['rule_id']!r} is not executable in "
                "Minimal V1.0 (verified scope not implemented); no chemistry is guessed"
            ),
        )
    else:  # pragma: no cover - content validation already rejects this
        raise contracts.ContractError(f"unimplemented transform executor {executor!r}")

    # Any diagnostics produced while selecting the rule stay in front.
    result["diagnostics"] = diagnostics + list(result.get("diagnostics") or [])
    return _payload_from_result(record=record, mode=mode, result=result, rule_documents=result["rules"])


def _payload_from_result(
    *,
    record: Mapping[str, Any],
    mode: str,
    result: Mapping[str, Any],
    rule_documents: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    status = str(result["status"])
    alternatives = list(result.get("alternatives") or [])
    return _payload(
        record=record,
        mode=mode,
        status=status,
        activation_mode=str(result["activation_mode"]),
        candidates=result.get("candidates") or [],
        role_assignments=result.get("role_assignments") or {},
        recovery=result.get("recovery") or {},
        alternatives=alternatives,
        diagnostics=result.get("diagnostics") or [],
        coverage=_coverage(
            mode=mode,
            status=status,
            missing_roles=result.get("missing_roles") or [],
            alternatives=alternatives,
            rules_considered=[str(item["rule_id"]) for item in rule_documents],
        ),
        rule_documents=rule_documents,
    )


__all__ = ["transform_species"]
