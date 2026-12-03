"""Reaction-centre executor for RPH-P Minimal V1.0.

One family-agnostic executor implements every registered core rule: the rule
content (see :mod:`rph_core.v5.mechanism.minimal.models`
``validate_core_rule_content``) supplies the SMARTS fragments, the labelled
atoms, the bond/charge edits, the stereo modes and the regio policy; this
module only decides *where* those edits apply and emits a deterministic
``core_reaction_graph.v1`` payload.

Enumeration scope
-----------------
* every unique SMARTS match of ``active_species.smarts`` / ``dipolarophile.smarts``
  in every candidate of the matching role;
* intermolecular pairing (``molecularity`` contains 2) of matches from two
  different species, and intramolecular sites (contains 1) where both patterns
  match the same species on disjoint atoms;
* dipolarophile regio orientations (``identity`` / ``swapped``), filtered by
  ``regio.allowed_orientations``;
* every ``stereo.modes`` entry as an independent attack path — the executor
  never invents stereo modes.

Paths that are proven symmetric equivalents (same product and same
canonical, automorphism-aware bond-change signature) are collapsed to one
representative with ``degeneracy`` recorded.  Every other attack path to the
same product stays a separate path/step so that the legacy planner keeps one TS
work order per attack.

``PREDICT`` emits every sanitising enumerated path.  ``EXPLAIN`` additionally
matches the record's observed product and records ``path.evidence["match"]`` in
``{"exact", "connectivity", "none"}``; a non-reproducible endpoint downgrades
the graph to ``REVIEW_REQUIRED`` with a ``PRODUCT_MISMATCH`` diagnostic.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models, molecule, rules

#: Deterministic role ordering used for species/map assignment.
_ROLE_ORDER = {
    "active_species": 0,
    "dipolarophile": 1,
    "complex": 2,
    "intermediate": 3,
    "ts": 4,
    "product": 5,
    "byproduct": 6,
    "precursor": 7,
    "spectator": 8,
}

_REFERENCE_SIDES = ("active_species", "dipolarophile")


def _rules_dir() -> Path:
    """Directory the executor loads core rules from.

    ``RPH_P_RULES_DIR`` overrides the packaged default so tests and downstream
    workstreams can drive the executor with their own rule set.
    """

    override = os.environ.get("RPH_P_RULES_DIR")
    if override is not None and str(override).strip():
        return Path(override)
    return rules.default_rules_dir()


def _load_core_rules() -> list[dict[str, Any]]:
    documents = [dict(item) for item in rules.load_rule_dir(_rules_dir(), kind="core")]
    for document in documents:
        models.validate_core_rule_document(document)
    return documents


# ---------------------------------------------------------------------------
# Rule compilation
# ---------------------------------------------------------------------------


class _CompiledRule:
    """A validated core rule compiled into executable pattern/edits data."""

    __slots__ = (
        "document",
        "content",
        "rule_id",
        "family",
        "reaction_type",
        "site_id",
        "active_smarts",
        "dipolarophile_smarts",
        "active_labels",
        "dipolarophile_labels",
        "modes",
        "orientations",
        "molecularity",
    )

    def __init__(self, document: Mapping[str, Any]) -> None:
        content = document["content"]
        self.document = dict(document)
        self.content = content
        self.rule_id = str(document.get("rule_id") or "")
        self.family = str(document.get("family") or "")
        self.reaction_type = str(content["reaction_type"])
        self.site_id = str(content["site"]["site_id"])
        self.active_smarts = _compile_smarts(
            content["active_species"]["smarts"], self.rule_id, "active_species"
        )
        self.dipolarophile_smarts = _compile_smarts(
            content["dipolarophile"]["smarts"], self.rule_id, "dipolarophile"
        )
        self.active_labels = _atom_labels(
            content["active_species"]["atom_labels"], self.active_smarts, self.rule_id, "active_species"
        )
        self.dipolarophile_labels = _atom_labels(
            content["dipolarophile"]["atom_labels"],
            self.dipolarophile_smarts,
            self.rule_id,
            "dipolarophile",
        )
        self.modes = [str(item).strip() for item in content["stereo"]["modes"]]
        self.orientations = _orientations(content["regio"])
        self.molecularity = sorted({int(item) for item in content["molecularity"]})

    def label_index(self, side: str) -> list[str]:
        return self.active_labels if side == "active_species" else self.dipolarophile_labels

    def smarts(self, side: str) -> Chem.Mol:
        return self.active_smarts if side == "active_species" else self.dipolarophile_smarts


def _compile_smarts(smarts: Any, rule_id: str, side: str) -> Chem.Mol:
    text = str(smarts).strip()
    pattern = Chem.MolFromSmarts(text) if text else None
    if pattern is None:
        raise contracts.ContractError(
            f"core rule {rule_id!r} has an invalid {side} SMARTS pattern {smarts!r}"
        )
    return pattern


def _atom_labels(labels: Sequence[Any], pattern: Chem.Mol, rule_id: str, side: str) -> list[str]:
    texts = [str(item).strip() for item in labels]
    if len(texts) != pattern.GetNumAtoms():
        raise contracts.ContractError(
            f"core rule {rule_id!r}.{side}.atom_labels names {len(texts)} atoms but the "
            f"SMARTS has {pattern.GetNumAtoms()}; labels are matched positionally to SMARTS atoms"
        )
    return texts


def _orientations(regio: Mapping[str, Any]) -> list[str]:
    names = ["identity"]
    if bool(regio["enumerate_orientations"]):
        names.append("swapped")
    allowed = [str(item) for item in regio["allowed_orientations"]]
    if allowed:
        names = [name for name in names if name in allowed]
    return names


def _split_reference(reference: Any) -> tuple[str, str]:
    side, separator, label = str(reference).partition(":")
    if not separator or side not in _REFERENCE_SIDES or not label:
        raise contracts.ContractError(
            f"invalid atom reference {reference!r}; expected '<active_species|dipolarophile>:<label>'"
        )
    return side, label


# ---------------------------------------------------------------------------
# Candidate preparation and site enumeration
# ---------------------------------------------------------------------------


def _prepare_candidates(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Order candidates deterministically and give them complete external maps."""

    ordered = sorted(
        (dict(item) for item in candidates),
        key=lambda item: (
            _ROLE_ORDER.get(str(item.get("role")), len(_ROLE_ORDER)),
            str(item.get("species_id") or ""),
        ),
    )
    complete = True
    seen: set[int] = set()
    for species in ordered:
        atom_maps = list(species.get("atom_maps") or [])
        if len(atom_maps) != molecule.atom_count(str(species["smiles"])):
            complete = False
            break
        if any(item is None for item in atom_maps):
            complete = False
            break
        for item in atom_maps:
            number = int(item)
            if number in seen:
                complete = False
                break
            seen.add(number)
        if not complete:
            break
    if complete:
        return ordered
    assigned = molecule.assign_external_maps(ordered, start=1)
    prepared: list[dict[str, Any]] = []
    for species, atom_maps in zip(ordered, assigned, strict=True):
        copy = dict(species)
        copy["atom_maps"] = list(atom_maps)
        prepared.append(copy)
    return prepared


class _Site:
    """One matched reaction site (a pair of SMARTS matches)."""

    __slots__ = (
        "rule",
        "molecularity",
        "active_species",
        "active_match",
        "dipolarophile_species",
        "dipolarophile_match",
    )

    def __init__(
        self,
        rule: _CompiledRule,
        molecularity: int,
        active_species: Mapping[str, Any],
        active_match: tuple[int, ...],
        dipolarophile_species: Mapping[str, Any],
        dipolarophile_match: tuple[int, ...],
    ) -> None:
        self.rule = rule
        self.molecularity = molecularity
        self.active_species = active_species
        self.active_match = active_match
        self.dipolarophile_species = dipolarophile_species
        self.dipolarophile_match = dipolarophile_match

    @property
    def species_ids(self) -> tuple[str, ...]:
        if self.molecularity == 1:
            return (str(self.active_species["species_id"]),)
        return (
            str(self.active_species["species_id"]),
            str(self.dipolarophile_species["species_id"]),
        )

    def reactant_species(self) -> list[Mapping[str, Any]]:
        if self.molecularity == 1:
            return [self.active_species]
        return [self.active_species, self.dipolarophile_species]


def _enumerate_sites(
    rule: _CompiledRule,
    candidates: Sequence[Mapping[str, Any]],
    mol_by_id: Mapping[str, Chem.Mol],
) -> list[_Site]:
    sites: list[_Site] = []
    role_candidates: dict[str, list[Mapping[str, Any]]] = {
        "active_species": [item for item in candidates if str(item.get("role")) == "active_species"],
        "dipolarophile": [item for item in candidates if str(item.get("role")) == "dipolarophile"],
    }
    if 2 in rule.molecularity:
        active_matches: list[tuple[Mapping[str, Any], tuple[int, ...]]] = []
        for species in role_candidates["active_species"]:
            for match in _pattern_matches(
                mol_by_id[str(species["species_id"])], rule.smarts("active_species")
            ):
                active_matches.append((species, match))
        dipolarophile_matches: list[tuple[Mapping[str, Any], tuple[int, ...]]] = []
        for species in role_candidates["dipolarophile"]:
            for match in _pattern_matches(
                mol_by_id[str(species["species_id"])], rule.smarts("dipolarophile")
            ):
                dipolarophile_matches.append((species, match))
        for active_species, active_match in active_matches:
            for dipolarophile_species, dipolarophile_match in dipolarophile_matches:
                if str(active_species["species_id"]) == str(dipolarophile_species["species_id"]):
                    continue
                sites.append(
                    _Site(
                        rule,
                        2,
                        active_species,
                        active_match,
                        dipolarophile_species,
                        dipolarophile_match,
                    )
                )
    if 1 in rule.molecularity:
        for species in candidates:
            if str(species.get("role")) not in _REFERENCE_SIDES:
                continue
            species_mol = mol_by_id[str(species["species_id"])]
            active_matches = _pattern_matches(species_mol, rule.smarts("active_species"))
            dipolarophile_matches = _pattern_matches(species_mol, rule.smarts("dipolarophile"))
            for active_match in active_matches:
                active_atoms = set(active_match)
                for dipolarophile_match in dipolarophile_matches:
                    if active_atoms & set(dipolarophile_match):
                        continue
                    sites.append(
                        _Site(rule, 1, species, active_match, species, dipolarophile_match)
                    )
    return sites


def _pattern_matches(molecule_obj: Chem.Mol, pattern: Chem.Mol) -> list[tuple[int, ...]]:
    """Unique SMARTS matches as sorted atom-index tuples (deterministic)."""

    try:
        matches = molecule_obj.GetSubstructMatches(pattern, uniquify=True)
    except Exception as exc:  # pragma: no cover - defensive
        raise contracts.ContractError(f"SMARTS matching failed: {exc}") from exc
    return [tuple(int(index) for index in match) for match in sorted(matches)]


def _label_atoms(site: _Site, *, swapped: bool) -> dict[str, dict[str, models.AtomUID]]:
    rule = site.rule
    active_id = str(site.active_species["species_id"])
    dipolarophile_id = str(site.dipolarophile_species["species_id"])
    labels: dict[str, dict[str, models.AtomUID]] = {
        "active_species": {
            label: models.atom_uid(active_id, site.active_match[index])
            for index, label in enumerate(rule.active_labels)
        },
        "dipolarophile": {
            label: models.atom_uid(dipolarophile_id, site.dipolarophile_match[index])
            for index, label in enumerate(rule.dipolarophile_labels)
        },
    }
    if swapped:
        swap_labels = _regio_swap_labels(rule.content)
        if len(swap_labels) < 2:
            return labels
        first, second = swap_labels[0], swap_labels[1]
        dipolarophile = labels["dipolarophile"]
        dipolarophile[first], dipolarophile[second] = dipolarophile[second], dipolarophile[first]
    return labels


def _regio_swap_labels(content: Mapping[str, Any]) -> list[str]:
    """Dipolarophile labels referenced by bond formation, in appearance order."""

    labels: list[str] = []
    for item in content["bond_formation"]:
        for reference in item["between"]:
            side, label = _split_reference(reference)
            if side == "dipolarophile" and label not in labels:
                labels.append(label)
    return labels


def _build_edits(
    site: _Site, labels: Mapping[str, Mapping[str, models.AtomUID]]
) -> list[dict[str, Any]]:
    content = site.rule.content
    edits: list[dict[str, Any]] = []
    for item in content["bond_formation"]:
        endpoints = [_resolve_label(labels, reference) for reference in item["between"]]
        edits.append(
            models.BondChange(
                op="form", a=endpoints[0], b=endpoints[1], order=float(item["order"])
            ).to_dict()
        )
    for item in content["bond_order_changes"]:
        endpoints = [_resolve_label(labels, reference) for reference in item["between"]]
        edits.append(
            models.BondChange(
                op="change_order", a=endpoints[0], b=endpoints[1], order=float(item["order"])
            ).to_dict()
        )
    return edits


def _build_charge_changes(
    site: _Site, labels: Mapping[str, Mapping[str, models.AtomUID]]
) -> list[dict[str, Any]]:
    charge_changes: list[dict[str, Any]] = []
    for item in site.rule.content["charge_changes"]:
        atom = _resolve_label(labels, item["atom"])
        charge_changes.append({"atom": str(atom), "to": int(item["to"])})
    return charge_changes


def _resolve_label(
    labels: Mapping[str, Mapping[str, models.AtomUID]], reference: Any
) -> models.AtomUID:
    side, label = _split_reference(reference)
    try:
        return labels[side][label]
    except KeyError:
        raise contracts.ContractError(f"atom reference {reference!r} could not be resolved") from None


# ---------------------------------------------------------------------------
# Path construction
# ---------------------------------------------------------------------------


def _evidence_match(product: Mapping[str, Any], observed_smiles: str) -> str:
    if not observed_smiles:
        return "none"
    try:
        observed = molecule.parse_smiles(observed_smiles)
        observed_canonical = molecule.canonical_smiles(observed_smiles)
    except ValueError:
        return "none"
    product_smiles = str(product.get("smiles") or "")
    if observed_canonical == product_smiles and bool(product.get("stereo_defined")):
        # "exact" is reserved for a full isomeric match of a stereo-defined
        # product; otherwise the honest verdict is a connectivity match.
        return "exact"
    # A constructed product may carry defined stereo inherited from the
    # substrate while newly formed centres stay unspecified (the rule declares
    # ``product_stereo: unspecified``).  The connectivity match is therefore
    # attempted regardless of the constructed product's stereo flag; an
    # observed stereo configuration that the rule does not enumerate is a
    # coverage question, not a "wrong product" verdict.
    product_connectivity = Chem.MolToSmiles(
        molecule.parse_smiles(product_smiles), isomericSmiles=False
    )
    observed_connectivity = Chem.MolToSmiles(observed, isomericSmiles=False)
    return "connectivity" if product_connectivity == observed_connectivity else "none"


def _path_kind(has_product_path: bool) -> str:
    return "stereo_branch" if has_product_path else "main"


def identify_center(
    species_candidates: Mapping[str, Any],
    *,
    mode: str,
) -> dict[str, Any]:
    """Enumerate the rule-supported core reaction paths of a candidates payload.

    Returns a validated ``core_reaction_graph.v1`` payload.  The enumeration is
    deterministic: identical candidates + mode + rule directory produce a
    byte-identical payload.
    """

    models.validate_species_candidates(species_candidates)
    if mode not in models.MODES:
        raise contracts.ContractError(f"mode must be one of {list(models.MODES)}, got {mode!r}")

    candidates = _prepare_candidates(list(species_candidates.get("candidates") or []))
    observed = dict(species_candidates.get("observed") or {})
    observed_smiles = str(observed.get("product_smiles") or "").strip()

    diagnostics: list[dict[str, Any]] = []
    unsupported_sites: list[dict[str, Any]] = []
    documents = _load_core_rules()
    declared_reaction_type = str(species_candidates.get("reaction_type") or "").strip()
    if declared_reaction_type:
        documents = [
            document
            for document in documents
            if str((document.get("content") or {}).get("reaction_type") or "")
            == declared_reaction_type
        ]
        if not documents:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_NO_COMPATIBLE_RULE,
                    f"no registered core rule matches reaction_type {declared_reaction_type!r}",
                    severity="blocker",
                    scope="rules",
                    evidence={"reaction_type": declared_reaction_type},
                )
            )

    mol_by_id: dict[str, Chem.Mol] = {}
    for species in candidates:
        species_id = str(species["species_id"])
        try:
            mol_by_id[species_id] = molecule.species_mol(species)
        except (ValueError, contracts.ContractError) as exc:
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_INVALID_STRUCTURE,
                    f"candidate {species_id!r} cannot be parsed: {exc}",
                    severity="error",
                    scope="candidate",
                    evidence={"species_id": species_id},
                )
            )
    candidates = [item for item in candidates if str(item["species_id"]) in mol_by_id]

    species_registry: dict[str, dict[str, Any]] = {
        str(item["species_id"]): dict(item) for item in candidates
    }
    steps: list[dict[str, Any]] = []
    pathways: list[dict[str, Any]] = []
    path_ids: set[str] = set()
    step_ids: set[str] = set()
    applied_rules: dict[str, Mapping[str, Any]] = {}
    path_products: dict[str, dict[str, Any]] = {}
    matched_sites = 0
    product_attempts = 0
    invalid_attempts = 0

    compiled_rules = [_CompiledRule(document) for document in documents]

    for rule in compiled_rules:
        sites = _enumerate_sites(rule, candidates, mol_by_id)
        matched_sites += len(sites)
        if not sites:
            continue
        for site in sites:
            orientation_results: list[dict[str, Any]] = []
            for orientation in rule.orientations:
                if orientation == "swapped" and len(_regio_swap_labels(rule.content)) < 2:
                    unsupported_sites.append(
                        {
                            "rule_id": rule.rule_id,
                            "site_id": rule.site_id,
                            "species_ids": list(site.species_ids),
                            "orientation": "swapped",
                            "reason": "regio swap requires two dipolarophile labels in bond_formation",
                            "code": models.DIAG_COVERAGE_TRUNCATED,
                        }
                    )
                    continue
                labels = _label_atoms(site, swapped=(orientation == "swapped"))
                edits = _build_edits(site, labels)
                charge_changes = _build_charge_changes(site, labels)
                product_attempts += 1
                product, issues = molecule.product_from_changes(
                    site.reactant_species(),
                    edits,
                    charge_changes=charge_changes,
                    repair_charges=False,
                )
                error_issues = [
                    item
                    for item in issues
                    if str(item.get("severity")) in ("error", "blocker")
                ]
                if product is None or error_issues:
                    invalid_attempts += 1
                    diagnostics.extend(issues)
                    unsupported_sites.append(
                        {
                            "rule_id": rule.rule_id,
                            "site_id": rule.site_id,
                            "species_ids": list(site.species_ids),
                            "orientation": orientation,
                            "reason": "product construction failed",
                            "code": models.DIAG_COVERAGE_TRUNCATED,
                        }
                    )
                    continue
                diagnostics.extend(issues)
                signature = molecule.canonical_change_signature(
                    site.reactant_species(), edits, charge_changes=charge_changes
                )
                orientation_results.append(
                    {
                        "orientation": orientation,
                        "product": product,
                        "edits": edits,
                        "charge_changes": charge_changes,
                        "signature": signature,
                    }
                )

            # Collapse only proven symmetric equivalents (same product, same
            # automorphism-aware edit signature); everything else stays separate.
            groups: list[dict[str, Any]] = []
            group_index: dict[tuple[str, str], int] = {}
            for result in orientation_results:
                key = (str(result["product"]["species_id"]), str(result["signature"]))
                if key in group_index:
                    group = groups[group_index[key]]
                    group["members"].append(result)
                    if result["orientation"] == "identity":
                        group["representative"] = result
                else:
                    group_index[key] = len(groups)
                    groups.append({"representative": result, "members": [result]})
            for group in groups:
                representative = group["representative"]
                product = representative["product"]
                species_id = str(product["species_id"])
                existing = species_registry.get(species_id)
                if existing is not None and existing != product:
                    # The candidates payload may already carry the product species
                    # (e.g. recovery/transform supplies the observed endpoint with
                    # its own atom-map numbering).  Equal species_id means the same
                    # chemical species, so the constructed representation (whose
                    # maps are inherited from the reactants) is authoritative and
                    # the two views are merged instead of rejected.
                    if _same_species_identity(existing, product):
                        merged = dict(product)
                        merged["extras"] = {
                            **dict(existing.get("extras") or {}),
                            **dict(product.get("extras") or {}),
                        }
                        merged["precursor_ids"] = sorted(
                            set(existing.get("precursor_ids") or [])
                            | set(product.get("precursor_ids") or [])
                        )
                        merged["source_rows"] = sorted(
                            set(existing.get("source_rows") or [])
                            | set(product.get("source_rows") or [])
                        )
                        diagnostics.append(
                            models.diagnostic(
                                "PRODUCT_SPECIES_MERGED",
                                f"candidate product {species_id!r} was re-keyed onto the "
                                "constructed reactant-derived atom maps",
                                severity="info",
                                scope="product",
                                evidence={"species_id": species_id},
                            )
                        )
                        product = merged
                        species_registry[species_id] = merged
                    else:
                        diagnostics.append(
                            models.diagnostic(
                                models.DIAG_INVALID_STRUCTURE,
                                f"product {species_id!r} was constructed with inconsistent atom maps",
                                severity="error",
                                scope="product",
                                evidence={"species_id": species_id},
                            )
                        )
                        continue
                species_registry.setdefault(species_id, product)
                path_products.setdefault(species_id, product)
                applied_rules[rule.rule_id] = rule.document
                if (
                    str(rule.content["stereo"]["product_stereo"]) == "defined"
                    and not bool(product.get("stereo_defined"))
                ):
                    diagnostics.append(
                        models.diagnostic(
                            models.DIAG_UNDEFINED_STEREOCHEMISTRY,
                            "the rule requires a stereo-defined product but the constructed "
                            "product leaves its stereo descriptors unspecified",
                            severity="warning",
                            scope="path",
                            evidence={
                                "rule_id": rule.rule_id,
                                "product_species_id": species_id,
                            },
                        )
                    )
                product_has_path = any(
                    pathway["product_species_id"] == species_id for pathway in pathways
                )
                for stereo_id in rule.modes:
                    kind = _path_kind(product_has_path)
                    pathway_id = models.make_id(
                        "path",
                        {
                            "product_species_id": species_id,
                            "kind": kind,
                            "site_id": rule.site_id,
                            "regio_id": representative["orientation"],
                            "stereo_id": stereo_id,
                            "change_signature": representative["signature"],
                        },
                    )
                    if pathway_id in path_ids:
                        # A different site matched the same product with an
                        # automorphism-equivalent edit set: proven symmetry, fold
                        # it into the representative and record the degeneracy.
                        existing = next(
                            item for item in pathways if str(item["path_id"]) == pathway_id
                        )
                        existing["degeneracy"] = int(existing["degeneracy"]) + len(
                            group["members"]
                        )
                        continue
                    step_id = models.make_id(
                        "st",
                        {
                            "pathway_id": pathway_id,
                            "reactants": sorted(site.species_ids),
                            "products": [species_id],
                            "changes": representative["edits"],
                            "charge_changes": representative["charge_changes"],
                        },
                    )
                    step: dict[str, Any] = {
                        "step_id": step_id,
                        "pathway_id": pathway_id,
                        "reactants": list(site.species_ids),
                        "products": [species_id],
                        "bond_changes": [dict(change) for change in representative["edits"]],
                        "site_id": rule.site_id,
                        "regio_id": representative["orientation"],
                        "stereo_id": stereo_id,
                        "template_rule": rule.rule_id,
                        "transition_state_id": None,
                        "review_status": "approved",
                        "description": (
                            f"concerted cycloaddition via {rule.site_id}, "
                            f"{representative['orientation']} regio, {stereo_id} approach"
                        ),
                    }
                    if representative["charge_changes"]:
                        # Extension: the frozen BondChange vocabulary cannot carry
                        # charge changes, so the step records them explicitly for
                        # exact independent replay.  The frozen validators ignore
                        # unknown step keys and the content hash excludes them.
                        step["charge_changes"] = [
                            dict(change) for change in representative["charge_changes"]
                        ]
                    if step_id in step_ids:
                        raise contracts.ContractError(
                            f"duplicate step id {step_id!r} during core enumeration"
                        )
                    step_ids.add(step_id)
                    evidence = {"rule_id": rule.rule_id}
                    if mode == "explain":
                        evidence["match"] = _evidence_match(product, observed_smiles)
                    pathway = {
                        "path_id": pathway_id,
                        "kind": kind,
                        "product_species_id": species_id,
                        "step_ids": [step_id],
                        "site_id": rule.site_id,
                        "regio_id": representative["orientation"],
                        "stereo_id": stereo_id,
                        "degeneracy": len(group["members"]),
                        "constraints": {"faces": [stereo_id]},
                        "review_status": "approved",
                        "coverage": "complete",
                        "evidence": evidence,
                    }
                    path_ids.add(pathway_id)
                    steps.append(step)
                    pathways.append(pathway)
                    product_has_path = True

    # ------------------------------------------------------------------
    # Status, EXPLAIN filtering, coverage
    # ------------------------------------------------------------------
    coverage_complete = not unsupported_sites
    if matched_sites == 0:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_NO_COMPATIBLE_RULE,
                "no registered core rule matches the species candidates",
                severity="warning",
                scope="core_graph",
                evidence={
                    "rules_evaluated": [rule.rule_id for rule in compiled_rules],
                    "roles_present": sorted({str(item.get("role")) for item in candidates}),
                },
            )
        )

    status = "READY"
    if not pathways:
        if product_attempts and invalid_attempts == product_attempts:
            status = "INVALID"
        else:
            status = "UNSUPPORTED"
    elif mode == "explain":
        matched_pathways = [
            pathway
            for pathway in pathways
            if str((pathway.get("evidence") or {}).get("match") or "none") != "none"
        ]
        if not matched_pathways:
            status = "REVIEW_REQUIRED"
            diagnostics.append(
                models.diagnostic(
                    models.DIAG_PRODUCT_MISMATCH,
                    "the observed product is not reproduced by any enumerated core path",
                    severity="warning",
                    scope="core_graph",
                    evidence={
                        "observed_product_smiles": observed_smiles,
                        "enumerated_products": sorted(path_products),
                    },
                )
            )
        else:
            kept_path_ids = {str(pathway["path_id"]) for pathway in matched_pathways}
            pathways = [
                pathway for pathway in pathways if str(pathway["path_id"]) in kept_path_ids
            ]
            steps = [step for step in steps if str(step["pathway_id"]) in kept_path_ids]

    if mode == "explain" and not observed_smiles:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_PRODUCT_MISMATCH,
                "explain mode requires an observed product; none was supplied",
                severity="warning",
                scope="core_graph",
                evidence={"record_id": str(species_candidates.get("record_id") or "")},
            )
        )
        if pathways and status == "READY":
            status = "REVIEW_REQUIRED"

    if not coverage_complete:
        diagnostics.append(
            models.diagnostic(
                models.DIAG_COVERAGE_TRUNCATED,
                "coverage is incomplete: some matched sites/regio orientations were not supported",
                severity="warning",
                scope="core_graph",
                evidence={"unsupported_sites": len(unsupported_sites)},
            )
        )

    # Drop product species that no surviving step references (EXPLAIN filtering).
    if pathways:
        referenced_products = {
            str(step["products"][0]) for step in steps if step.get("products")
        }
        for species_id in list(species_registry):
            if (
                str(species_registry[species_id].get("role")) == "product"
                and species_id not in referenced_products
            ):
                del species_registry[species_id]
                path_products.pop(species_id, None)

    pathways.sort(key=lambda item: str(item["path_id"]))
    steps.sort(key=lambda item: str(item["step_id"]))
    diagnostics = _sorted_diagnostics(diagnostics)
    unsupported_sites = sorted(
        unsupported_sites,
        key=lambda item: contracts.canonical_json(item),
    )
    species_payload = _ordered_species(species_registry)
    rule_refs = rules.rule_refs(
        [document for document in documents if document.get("rule_id") in applied_rules]
    )
    if not rule_refs and documents:
        rule_refs = rules.rule_refs(documents)
    reaction_type = declared_reaction_type or _graph_reaction_type(compiled_rules, applied_rules)
    template_rule = sorted(applied_rules)[0] if applied_rules else ""

    coverage = {
        "complete": bool(coverage_complete),
        "enumerated_paths": len(pathways),
        "unsupported_sites": unsupported_sites,
        "matched_sites": int(matched_sites),
        "products": sorted(path_products),
    }
    payload: dict[str, Any] = {
        "schema_version": models.SCHEMA_CORE_GRAPH,
        "graph_id": "",
        "core_graph_hash": "",
        "reaction_type": reaction_type,
        "template_rule": template_rule,
        "activation_mode": str(species_candidates.get("activation_mode") or "DIRECT"),
        "mode": mode,
        "status": status,
        "species": species_payload,
        "steps": steps,
        "pathways": pathways,
        "rules": rule_refs,
        "diagnostics": diagnostics,
        "coverage": coverage,
        "source": {
            "record_id": str(species_candidates.get("record_id") or ""),
            "candidates_id": str(species_candidates.get("candidates_id") or ""),
        },
    }
    payload["core_graph_hash"] = models.core_graph_hash(payload)
    payload["graph_id"] = models.make_id(
        "cg", {"core_graph_hash": payload["core_graph_hash"]}
    )
    models.validate_core_graph(payload)
    return payload


def _graph_reaction_type(
    compiled_rules: Sequence[_CompiledRule],
    applied_rules: Mapping[str, Mapping[str, Any]],
) -> str:
    if applied_rules:
        candidates = [
            str(rule.content["reaction_type"])
            for rule in compiled_rules
            if rule.rule_id in applied_rules
        ]
        if candidates:
            return sorted(candidates)[0]
    if compiled_rules:
        return sorted(str(rule.reaction_type) for rule in compiled_rules)[0]
    return models.REACTION_TYPES[0]


def _same_species_identity(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """True when two species payloads describe the same chemical species.

    ``species_id`` is the content identity (canonical SMILES + charge +
    multiplicity), so an equal id is sufficient; the remaining fields guard
    against a producer that broke the id convention.
    """

    for key in ("species_id", "smiles", "charge", "multiplicity"):
        if left.get(key) != right.get(key):
            return False
    return True


def _ordered_species(registry: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        dict(registry[species_id])
        for species_id in sorted(
            registry,
            key=lambda species_id: (
                _ROLE_ORDER.get(str(registry[species_id].get("role")), len(_ROLE_ORDER)),
                str(species_id),
            ),
        )
    ]


def _sorted_diagnostics(
    diagnostics: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for item in diagnostics:
        payload = dict(item)
        unique.setdefault(contracts.canonical_json(payload), payload)
    return [unique[key] for key in sorted(unique)]


__all__ = ["identify_center"]
