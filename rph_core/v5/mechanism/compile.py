"""Compile curated chemical decisions into ``reaction_graph.v1.json``.

The compiler maintains the V5 role chain

    raw precursor -> active species -> elementary steps -> product

for every source row.  Inputs are the T-owned structure projection
(``structure_candidates.v1``) and the human/audit-approved chemical decisions
(``approved_edits.v1``).  Consumption rules (V5 plan section 4):

* Rows without an approved, template-matching edit are never invented; they go
  to ``review.unresolved`` (``no_approved_edit`` / ``reaction_type_mismatch``).
* Every elementary step must pass the chemistry checks in
  :mod:`rph_core.v5.mechanism.checks` (formula, total charge, spin parity,
  atom-map uniqueness, bond-change consistency, template local rule).  A failing
  step produces review entries and *no* graph edge.
* A pathway endpoint is only confirmed by an explicit product structure from the
  source row.  ``dr`` values, major/minor labels or automatic stereochemistry
  flips are never accepted as branch evidence; they land in
  ``review.pending_branches``.
* In-situ generation / deprotection / redox net changes (#33/#34 style) are
  expressed as a layered precursor -> active species relation
  (``origin.precursor_species_ids``).  Only the conserved active-species edge is
  compiled as a ``[3+2]`` step.
* Multiple explicit product structures for one source row (``#31`` style)
  produce one pathway per explicit product; a missing byproduct structure never
  causes the main product to be copied into a side branch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism import checks, provenance, templates
from rph_core.v5.mechanism.models import CompiledPathway, CompiledSpecies, CompiledStep
from rph_core.v5.mechanism.templates import MechanismTemplate

logger = logging.getLogger(__name__)

SCHEMA_CANDIDATES = "structure_candidates.v1"
SCHEMA_EDITS = "approved_edits.v1"

ACCEPTED_PRODUCT_ROLES = ("product", "byproduct")

REASON_NO_APPROVED_EDIT = "no_approved_edit"
REASON_EDIT_NOT_APPROVED = "edit_not_approved"
REASON_REACTION_TYPE_MISMATCH = "reaction_type_mismatch"
REASON_SOURCE_ROW_NOT_IN_CANDIDATES = "source_row_not_in_candidates"
REASON_INVALID_CANDIDATE_PRODUCT = "invalid_candidate_product_smiles"
REASON_CONFLICTING_SPECIES = "conflicting_species_definition"
REASON_UNKNOWN_PRECURSOR = "unknown_precursor_species"
REASON_DUPLICATE_STEP_ID = "duplicate_step_id"
REASON_DUPLICATE_PATHWAY_ID = "duplicate_pathway_id"
REASON_INVALID_PATHWAY = "invalid_pathway"
REASON_UNKNOWN_PATHWAY_SPECIES = "unknown_pathway_species"
REASON_PATHWAY_STEP_NOT_COMPILED = "pathway_step_not_compiled"
REASON_PATHWAY_PRODUCT_NOT_IN_FINAL_STEP = "pathway_product_not_in_final_step"
REASON_NO_CONSERVED_EDGE = "no_conserved_edge"
REASON_PATHWAY_NOT_APPROVED = "pathway_not_approved"
REASON_PRODUCT_NOT_IN_CANDIDATES = "product_struct_not_in_explicit_candidates"
REASON_NO_EXPLICIT_PRODUCT = "no_explicit_product_structure"
REASON_DR_NOT_EVIDENCE = "dr_value_not_evidence"
REASON_ENDPOINT_NOT_EXPLICIT = "endpoint_not_explicit_product"
REASON_EXPLICIT_PRODUCT_NOT_COMPILED = "explicit_product_not_compiled"
REASON_MISSING_BYPRODUCT = "missing_byproduct_structure"
REASON_BYPRODUCT_DUPLICATE = "byproduct_duplicates_main_product"


# ---------------------------------------------------------------------------
# Review bookkeeping
# ---------------------------------------------------------------------------


@dataclass
class _Review:
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    divergent_pairs: list[dict[str, Any]] = field(default_factory=list)
    pending_branches: list[dict[str, Any]] = field(default_factory=list)
    _seen: set[tuple[str, str]] = field(default_factory=set, repr=False)

    def _append(self, severity: str, entry: dict[str, Any]) -> None:
        key = (severity, contracts.canonical_json(entry))
        if key in self._seen:
            return
        self._seen.add(key)
        if severity == checks.DIVERGENT:
            self.divergent_pairs.append(entry)
        elif severity == "pending":
            self.pending_branches.append(entry)
        else:
            self.unresolved.append(entry)

    def add(
        self,
        severity: str,
        source_row_id: str,
        reason: str,
        *,
        step_id: str | None = None,
        detail: str = "",
        **fields: Any,
    ) -> None:
        entry: dict[str, Any] = {"source_row_id": str(source_row_id), "reason": str(reason)}
        if step_id:
            entry["step_id"] = str(step_id)
        if detail:
            entry["detail"] = str(detail)
        if severity == checks.DIVERGENT:
            entry["precursor_formula"] = str(fields.get("reactant_formula", ""))
            entry["product_formula"] = str(fields.get("product_formula", ""))
        self._append(severity, entry)

    def add_issue(
        self,
        source_row_id: str,
        issue: checks.ChemistryIssue,
        *,
        step_id: str | None = None,
    ) -> None:
        entry = issue.to_review_entry(source_row_id)
        if step_id and "step_id" not in entry:
            entry["step_id"] = str(step_id)
        self._append(issue.severity, entry)

    def has_entries(self, source_row_id: str) -> bool:
        text = str(source_row_id)
        return any(
            entry.get("source_row_id") == text
            for entry in (
                *self.unresolved,
                *self.divergent_pairs,
                *self.pending_branches,
            )
        )

    def to_dict(self) -> dict[str, list[dict[str, Any]]]:
        return {
            "unresolved": [dict(entry) for entry in self.unresolved],
            "divergent_pairs": [dict(entry) for entry in self.divergent_pairs],
            "pending_branches": [dict(entry) for entry in self.pending_branches],
        }


# ---------------------------------------------------------------------------
# Input normalization
# ---------------------------------------------------------------------------


@dataclass
class CandidateRow:
    """One source row projected to structures (labels/conditions are excluded)."""

    source_row_id: str
    experiment_ids: list[str]
    substrate_smiles: list[str]
    products: list[dict[str, Any]]
    dois: list[str]

    @property
    def product_keys(self) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
        isomeric = {(str(item["canonical_smiles"]), int(item["charge"])) for item in self.products}
        plain = {(str(item["canonical_no_stereo"]), int(item["charge"])) for item in self.products}
        return isomeric, plain


def normalize_candidates(
    payload: Mapping[str, Any],
    review: _Review,
) -> list[CandidateRow]:
    """Validate and group ``structure_candidates.v1`` rows by source row id."""

    contracts.require_mapping(payload, "structure candidates")
    schema = payload.get("schema_version")
    if schema is not None and schema != SCHEMA_CANDIDATES:
        raise contracts.ContractError(
            f"structure candidates schema_version={schema!r}, expected {SCHEMA_CANDIDATES!r}"
        )
    rows = contracts.require_sequence(payload.get("rows"), "structure candidates.rows")
    ordered: list[CandidateRow] = []
    index: dict[str, CandidateRow] = {}
    for position, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            raise contracts.ContractError(f"structure candidates.rows[{position}] must be an object")
        source_row_id = str(raw.get("source_row_id") or "").strip()
        if not source_row_id:
            raise contracts.ContractError(
                f"structure candidates.rows[{position}] is missing source_row_id"
            )
        row = index.get(source_row_id)
        if row is None:
            row = CandidateRow(
                source_row_id=source_row_id,
                experiment_ids=[],
                substrate_smiles=[],
                products=[],
                dois=[],
            )
            index[source_row_id] = row
            ordered.append(row)
        _append_unique(row.experiment_ids, raw.get("experiment_id"))
        _append_unique(row.dois, raw.get("doi"))
        _append_unique(row.substrate_smiles, raw.get("substrate_smiles"))
        product_smiles = str(raw.get("product_smiles") or "").strip()
        if not product_smiles:
            continue
        try:
            keys = checks.molecule_keys(product_smiles)
        except ValueError as exc:
            review.add(
                checks.UNRESOLVED,
                source_row_id,
                REASON_INVALID_CANDIDATE_PRODUCT,
                detail=str(exc),
            )
            continue
        canonical = (str(keys["canonical_smiles"]), int(keys["charge"]))
        if all((str(item["canonical_smiles"]), int(item["charge"])) != canonical for item in row.products):
            row.products.append(keys)
    return ordered


def _append_unique(bucket: list[str], value: Any) -> None:
    if value is None:
        return
    text = str(value).strip()
    if text and text not in bucket:
        bucket.append(text)


def normalize_edits(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Validate ``approved_edits.v1`` and return the raw edit objects in order."""

    contracts.require_mapping(payload, "approved edits")
    schema = payload.get("schema_version")
    if schema is not None and schema != SCHEMA_EDITS:
        raise contracts.ContractError(
            f"approved edits schema_version={schema!r}, expected {SCHEMA_EDITS!r}"
        )
    edits = contracts.require_sequence(payload.get("edits"), "approved edits.edits")
    result: list[dict[str, Any]] = []
    for position, raw in enumerate(edits):
        if not isinstance(raw, Mapping):
            raise contracts.ContractError(f"approved edits.edits[{position}] must be an object")
        result.append(dict(raw))
    return result


def _edit_applicable(edit: Mapping[str, Any], template: MechanismTemplate) -> tuple[bool, str | None]:
    if not bool(edit.get("approved", False)):
        return False, REASON_EDIT_NOT_APPROVED
    edit_status = str(edit.get("review_status") or "approved")
    if edit_status != "approved":
        return False, REASON_EDIT_NOT_APPROVED
    declared_type = str(edit.get("reaction_type") or "").strip()
    if declared_type:
        accepted = {template.name, template.display_name, template.full_name}
        if template.rule_id:
            accepted.add(str(template.rule_id))
        if declared_type not in accepted:
            return False, REASON_REACTION_TYPE_MISMATCH
    return True, None


# ---------------------------------------------------------------------------
# Row compilation
# ---------------------------------------------------------------------------


@dataclass
class _RowOutput:
    species: list[CompiledSpecies] = field(default_factory=list)
    steps: list[CompiledStep] = field(default_factory=list)
    pathways: list[CompiledPathway] = field(default_factory=list)


@dataclass
class _EditUnit:
    edit: Mapping[str, Any]
    edit_id: str
    species: dict[str, CompiledSpecies]
    raw_steps: list[Mapping[str, Any]]
    raw_pathways: list[Mapping[str, Any]]
    step_pathway_ids: list[str | None]
    compiled_steps: list[CompiledStep] = field(default_factory=list)


def _compile_row(
    row: CandidateRow,
    edits: Sequence[Mapping[str, Any]],
    template: MechanismTemplate,
    review: _Review,
    prov: provenance.ProvenanceBuilder,
) -> _RowOutput:
    source_row_id = row.source_row_id
    valid_species: dict[str, CompiledSpecies] = {}
    species_order: list[str] = []
    units: list[_EditUnit] = []

    for edit in edits:
        edit_id = str(edit.get("edit_id") or "").strip() or contracts.stable_id(
            "ed", {"source_row_id": source_row_id, "reaction_type": template.name}, length=12
        )
        prov.add_edit(
            source_row_id,
            edit_id,
            notes=str(edit.get("notes") or ""),
            review_status=str(edit.get("review_status") or "approved"),
        )
        edit_species: dict[str, CompiledSpecies] = {}
        for raw_species in edit.get("species") or []:
            species, issues = checks.compile_species(
                raw_species,
                source_row_id=source_row_id,
                approved_edit_id=edit_id,
            )
            if issues:
                for issue in issues:
                    review.add_issue(source_row_id, issue)
                continue
            if species is None:
                continue
            merged = valid_species.get(species.species_id)
            if merged is None:
                valid_species[species.species_id] = species
                species_order.append(species.species_id)
                merged = species
            elif merged.identity_hash != species.identity_hash:
                review.add(
                    checks.UNRESOLVED,
                    source_row_id,
                    REASON_CONFLICTING_SPECIES,
                    detail=(
                        f"species id {species.species_id!r} is declared with different chemistry "
                        "in the same source row"
                    ),
                )
                continue
            edit_species[species.species_id] = merged
            prov.add_species(
                species.species_id,
                source_row_id=source_row_id,
                approved_edit_id=edit_id,
                declared_id=species.declared_id,
            )

        raw_steps = [item for item in (edit.get("steps") or []) if isinstance(item, Mapping)]
        raw_pathways = [item for item in (edit.get("pathways") or []) if isinstance(item, Mapping)]
        default_pathway_id = (
            str(raw_pathways[0].get("pathway_id"))
            if len(raw_pathways) == 1 and raw_pathways[0].get("pathway_id")
            else None
        )
        step_pathway_ids: list[str | None] = []
        for raw_step in raw_steps:
            declared = str(raw_step.get("pathway_id") or "").strip()
            step_pathway_ids.append(declared or default_pathway_id)
        units.append(
            _EditUnit(
                edit=edit,
                edit_id=edit_id,
                species=edit_species,
                raw_steps=raw_steps,
                raw_pathways=raw_pathways,
                step_pathway_ids=step_pathway_ids,
            )
        )

    _drop_species_with_unknown_precursors(valid_species, species_order, source_row_id, review)

    steps_by_id: dict[str, CompiledStep] = {}
    for unit in units:
        last_index: dict[str | None, int] = {}
        for position, pathway_id in enumerate(unit.step_pathway_ids):
            last_index[pathway_id] = position
        for position, raw_step in enumerate(unit.raw_steps):
            pathway_id = unit.step_pathway_ids[position]
            explicit_type = str(raw_step.get("step_type") or "").strip()
            explicit_rule = str(raw_step.get("template_rule") or "").strip()
            if explicit_type:
                is_cycloaddition = explicit_type == "cycloaddition"
            elif explicit_rule:
                is_cycloaddition = template.rule_id is not None and explicit_rule == template.rule_id
            else:
                is_cycloaddition = last_index.get(pathway_id) == position
            step, issues = checks.compile_step(
                raw_step,
                valid_species,
                template=template,
                is_cycloaddition=is_cycloaddition,
                default_pathway_id=pathway_id,
            )
            if issues:
                raw_id = str(raw_step.get("step_id") or "").strip() or None
                for issue in issues:
                    review.add_issue(source_row_id, issue, step_id=raw_id)
                continue
            if step is None:  # pragma: no cover - defensive
                continue
            if step.step_id in steps_by_id:
                review.add(
                    checks.UNRESOLVED,
                    source_row_id,
                    REASON_DUPLICATE_STEP_ID,
                    step_id=step.step_id,
                    detail="duplicate step_id; the first declaration is kept",
                )
                continue
            steps_by_id[step.step_id] = step
            unit.compiled_steps.append(step)

    candidates: list[CompiledPathway] = []
    for unit in units:
        for raw_pathway in unit.raw_pathways:
            pathway = _compile_pathway(
                row,
                raw_pathway,
                unit,
                valid_species,
                steps_by_id,
                review,
            )
            if pathway is not None:
                candidates.append(pathway)

    kept_pathways = _filter_row_pathways(row, candidates, valid_species, review)
    kept_steps = _collect_kept_steps(kept_pathways, steps_by_id)
    kept_species = _retain_species(valid_species, species_order, kept_steps, kept_pathways)
    for step in kept_steps:
        prov.add_step(
            step.step_id,
            source_row_id=source_row_id,
            approved_edit_id=_edit_id_for_step(step, units),
            derivation=step.derivation,
            step_type=step.step_type,
        )
    for pathway in kept_pathways:
        unit = _unit_for_pathway(pathway.pathway_id, units)
        prov.add_pathway(
            pathway.pathway_id,
            source_row_id=source_row_id,
            approved_edit_id=unit.edit_id if unit is not None else "",
            kind=pathway.kind,
            notes=str(unit.edit.get("notes") or "") if unit is not None else "",
        )
    for species in kept_species:
        precursors = [
            precursor_id
            for precursor_id in species.origin.get("precursor_species_ids", [])
            if precursor_id in valid_species
        ]
        if precursors:
            prov.add_precursor_layer(species.species_id, precursors)
            for precursor_id in precursors:
                precursor = valid_species[precursor_id]
                if precursor.identity_hash != species.identity_hash:
                    prov.add_net_change_note(
                        f"{source_row_id}: {species.species_id} ({species.formula}) is derived from "
                        f"precursor {precursor_id} ({precursor.formula}); the net change is layered "
                        "through the active species and is not a conserved [3+2] edge"
                    )
    if not kept_pathways:
        if not review.has_entries(source_row_id):
            review.add(
                checks.UNRESOLVED,
                source_row_id,
                REASON_NO_CONSERVED_EDGE,
                detail="no approved pathway produced a conserved edge",
            )
    elif len(row.products) > 1:
        compiled_product_ids = {pathway.product_species_id for pathway in kept_pathways}
        compiled_keys = {
            (species.canonical_smiles, species.charge)
            for species in kept_species
            if species.species_id in compiled_product_ids
        }
        for product in row.products:
            key = (str(product["canonical_smiles"]), int(product["charge"]))
            if key not in compiled_keys:
                review.add(
                    "pending",
                    source_row_id,
                    REASON_EXPLICIT_PRODUCT_NOT_COMPILED,
                    detail=f"explicit product {product['smiles']!r} has no compiled conserved pathway",
                )
    return _RowOutput(species=kept_species, steps=kept_steps, pathways=kept_pathways)


def _drop_species_with_unknown_precursors(
    valid_species: dict[str, CompiledSpecies],
    species_order: list[str],
    source_row_id: str,
    review: _Review,
) -> None:
    invalid: set[str] = set()
    for species_id in list(species_order):
        species = valid_species.get(species_id)
        if species is None:
            continue
        for precursor_id in species.origin.get("precursor_species_ids", []):
            if precursor_id not in valid_species:
                review.add(
                    checks.UNRESOLVED,
                    source_row_id,
                    REASON_UNKNOWN_PRECURSOR,
                    detail=f"species {species_id!r} references unknown precursor {precursor_id!r}",
                )
                invalid.add(species_id)
    for species_id in invalid:
        valid_species.pop(species_id, None)
        if species_id in species_order:
            species_order.remove(species_id)


def _compile_pathway(
    row: CandidateRow,
    raw_pathway: Mapping[str, Any],
    unit: _EditUnit,
    valid_species: Mapping[str, CompiledSpecies],
    steps_by_id: Mapping[str, CompiledStep],
    review: _Review,
) -> CompiledPathway | None:
    source_row_id = row.source_row_id
    pathway_id = str(raw_pathway.get("pathway_id") or "").strip()
    if not pathway_id:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_INVALID_PATHWAY,
            detail="pathway has no pathway_id",
        )
        return None
    kind = str(raw_pathway.get("kind") or "main")
    if kind not in contracts.PATHWAY_KINDS:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_INVALID_PATHWAY,
            detail=f"pathway {pathway_id!r} has unknown kind {kind!r}",
        )
        return None
    review_status = str(raw_pathway.get("review_status") or "approved")
    if review_status != "approved":
        review.add(
            "pending",
            source_row_id,
            REASON_PATHWAY_NOT_APPROVED,
            detail=f"pathway {pathway_id!r} has review_status {review_status!r}",
        )
        return None
    endpoint_basis = str(raw_pathway.get("endpoint_basis") or "explicit_product")
    if endpoint_basis != "explicit_product":
        branch_basis = str(raw_pathway.get("branch_basis") or "").lower()
        reason = (
            REASON_DR_NOT_EVIDENCE
            if ("dr" in endpoint_basis.lower() or "dr" in branch_basis)
            else REASON_ENDPOINT_NOT_EXPLICIT
        )
        review.add(
            "pending",
            source_row_id,
            reason,
            detail=(
                f"pathway {pathway_id!r} endpoint_basis={endpoint_basis!r}; branches require an "
                "explicit product structure, never a dr value or automatic flip"
            ),
        )
        return None

    product_id = str(raw_pathway.get("product_species_id") or "").strip()
    product_species = valid_species.get(product_id)
    if product_species is None:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_UNKNOWN_PATHWAY_SPECIES,
            detail=f"pathway {pathway_id!r} references unknown product species {product_id!r}",
        )
        return None
    if product_species.role not in ACCEPTED_PRODUCT_ROLES:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_INVALID_PATHWAY,
            detail=(
                f"pathway {pathway_id!r} product species has role {product_species.role!r}; "
                f"expected one of {ACCEPTED_PRODUCT_ROLES}"
            ),
        )
        return None

    raw_step_ids = raw_pathway.get("step_ids")
    if raw_step_ids is None:
        step_ids = [step.step_id for step in unit.compiled_steps if step.pathway_id == pathway_id]
    elif isinstance(raw_step_ids, (str, bytes)) or not isinstance(raw_step_ids, Sequence):
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_INVALID_PATHWAY,
            detail=f"pathway {pathway_id!r} step_ids must be a list",
        )
        return None
    else:
        step_ids = [str(item) for item in raw_step_ids]
    if not step_ids:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_INVALID_PATHWAY,
            detail=f"pathway {pathway_id!r} has no steps",
        )
        return None
    missing = [step_id for step_id in step_ids if step_id not in steps_by_id]
    if missing:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_PATHWAY_STEP_NOT_COMPILED,
            detail=f"pathway {pathway_id!r} references uncompiled steps {missing}",
        )
        return None
    ordered_steps = [steps_by_id[step_id] for step_id in step_ids]
    if product_id not in ordered_steps[-1].products:
        review.add(
            checks.UNRESOLVED,
            source_row_id,
            REASON_PATHWAY_PRODUCT_NOT_IN_FINAL_STEP,
            detail=(
                f"pathway {pathway_id!r} product {product_id!r} is not produced by the last step "
                f"{ordered_steps[-1].step_id!r}"
            ),
        )
        return None

    match = _match_candidate_product(row, product_species)
    if not row.products:
        review.add(
            "pending",
            source_row_id,
            REASON_NO_EXPLICIT_PRODUCT,
            detail=f"pathway {pathway_id!r} has no explicit product structure in the source row",
        )
        return None
    if match is None:
        review.add(
            "pending",
            source_row_id,
            REASON_PRODUCT_NOT_IN_CANDIDATES,
            detail=(
                f"pathway {pathway_id!r} product {product_species.canonical_smiles!r} is not an "
                "explicit product structure of its source row"
            ),
        )
        return None

    return CompiledPathway(
        pathway_id=pathway_id,
        kind=kind,
        product_species_id=product_id,
        step_ids=step_ids,
        endpoint_basis=endpoint_basis,
        review_status=review_status,
    )


def _match_candidate_product(row: CandidateRow, species: CompiledSpecies) -> str | None:
    isomeric, plain = row.product_keys
    if (species.canonical_smiles, int(species.charge)) in isomeric:
        return "isomeric"
    if (species.canonical_no_stereo, int(species.charge)) in plain:
        return "stereo_stripped"
    return None


def _filter_row_pathways(
    row: CandidateRow,
    candidates: Sequence[CompiledPathway],
    valid_species: Mapping[str, CompiledSpecies],
    review: _Review,
) -> list[CompiledPathway]:
    source_row_id = row.source_row_id
    main_identities = {
        valid_species[pathway.product_species_id].identity_hash
        for pathway in candidates
        if pathway.kind == "main" and pathway.product_species_id in valid_species
    }
    product_role_identities = {
        species.identity_hash
        for species in valid_species.values()
        if species.role == "product"
    }
    kept: list[CompiledPathway] = []
    seen_pathways: set[str] = set()
    for pathway in candidates:
        if pathway.pathway_id in seen_pathways:
            review.add(
                checks.UNRESOLVED,
                source_row_id,
                REASON_DUPLICATE_PATHWAY_ID,
                detail=f"duplicate pathway_id {pathway.pathway_id!r}; the first declaration is kept",
            )
            continue
        product = valid_species.get(pathway.product_species_id)
        if product is None:
            continue
        if product.role == "byproduct" and product.identity_hash in product_role_identities:
            review.add(
                checks.UNRESOLVED,
                source_row_id,
                REASON_BYPRODUCT_DUPLICATE,
                detail=(
                    f"byproduct species {product.species_id!r} duplicates a main product structure; "
                    "the main product must not be copied into a side branch"
                ),
            )
            continue
        if pathway.kind in ("side_reaction", "competitive") and product.identity_hash in main_identities:
            review.add(
                "pending",
                source_row_id,
                REASON_MISSING_BYPRODUCT,
                detail=(
                    f"pathway {pathway.pathway_id!r} ({pathway.kind}) reuses a main product structure; "
                    "a missing byproduct structure is not invented"
                ),
            )
            continue
        seen_pathways.add(pathway.pathway_id)
        kept.append(pathway)
    return kept


def _collect_kept_steps(
    pathways: Sequence[CompiledPathway],
    steps_by_id: Mapping[str, CompiledStep],
) -> list[CompiledStep]:
    ordered: list[CompiledStep] = []
    seen: set[str] = set()
    for pathway in pathways:
        for step_id in pathway.step_ids:
            if step_id in seen:
                continue
            step = steps_by_id.get(step_id)
            if step is None:  # pragma: no cover - already validated
                continue
            seen.add(step_id)
            ordered.append(step)
    return ordered


def _retain_species(
    valid_species: Mapping[str, CompiledSpecies],
    species_order: Sequence[str],
    steps: Sequence[CompiledStep],
    pathways: Sequence[CompiledPathway],
) -> list[CompiledSpecies]:
    referenced: set[str] = set()
    for step in steps:
        referenced.update(step.reactants)
        referenced.update(step.products)
        if step.transition_state_id:
            referenced.add(step.transition_state_id)
    for pathway in pathways:
        referenced.add(pathway.product_species_id)
    changed = True
    while changed:
        changed = False
        for species_id in list(referenced):
            species = valid_species.get(species_id)
            if species is None:
                continue
            for precursor_id in species.origin.get("precursor_species_ids", []):
                if precursor_id in valid_species and precursor_id not in referenced:
                    referenced.add(precursor_id)
                    changed = True
    return [valid_species[species_id] for species_id in species_order if species_id in referenced]


def _edit_id_for_step(step: CompiledStep, units: Sequence[_EditUnit]) -> str:
    for unit in units:
        if any(compiled.step_id == step.step_id for compiled in unit.compiled_steps):
            return unit.edit_id
    return ""


def _unit_for_pathway(pathway_id: str, units: Sequence[_EditUnit]) -> _EditUnit | None:
    for unit in units:
        if any(str(raw.get("pathway_id")) == pathway_id for raw in unit.raw_pathways):
            return unit
    return None


# ---------------------------------------------------------------------------
# Graph assembly
# ---------------------------------------------------------------------------


def compile_reaction_graph(
    structure_candidates: Mapping[str, Any],
    approved_edits: Mapping[str, Any],
    template: MechanismTemplate | str | Mapping[str, Any] = "[3+2]",
    *,
    revision: int = 1,
) -> dict[str, Any]:
    """Compile candidates + approved edits into a ``reaction_graph.v1`` payload."""

    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise contracts.ContractError("reaction graph revision must be a positive integer")
    resolved_template = (
        template if isinstance(template, MechanismTemplate) else templates.resolve_template(template)
    )
    contracts.require_mapping(structure_candidates, "structure candidates")
    contracts.require_mapping(approved_edits, "approved edits")

    review = _Review()
    rows = normalize_candidates(structure_candidates, review)
    edits = normalize_edits(approved_edits)
    prov = provenance.ProvenanceBuilder(
        template_name=resolved_template.name,
        revision=revision,
        candidates_schema_version=structure_candidates.get("schema_version"),
        edits_schema_version=approved_edits.get("schema_version"),
    )

    edits_by_row: dict[str, list[Mapping[str, Any]]] = {}
    for edit in edits:
        source_row_id = str(edit.get("source_row_id") or "").strip()
        if not source_row_id:
            review.add(
                checks.UNRESOLVED,
                "<missing>",
                REASON_INVALID_PATHWAY,
                detail="approved edit has no source_row_id",
            )
            continue
        edits_by_row.setdefault(source_row_id, []).append(edit)

    all_species: list[CompiledSpecies] = []
    all_steps: list[CompiledStep] = []
    all_pathways: list[CompiledPathway] = []
    known_rows = {row.source_row_id for row in rows}
    for row in rows:
        prov.add_source_row(row.source_row_id)
        row_edits = edits_by_row.get(row.source_row_id, [])
        applicable: list[Mapping[str, Any]] = []
        rejection_reason: str | None = None
        for edit in row_edits:
            accepted, reason = _edit_applicable(edit, resolved_template)
            if accepted:
                applicable.append(edit)
            elif rejection_reason is None:
                rejection_reason = reason
        if not applicable:
            review.add(
                checks.UNRESOLVED,
                row.source_row_id,
                rejection_reason or REASON_NO_APPROVED_EDIT,
                detail=(
                    "no approved edit matches this source row and template"
                    if rejection_reason is None
                    else "the edit for this source row was rejected"
                ),
            )
            continue
        output = _compile_row(row, applicable, resolved_template, review, prov)
        all_species.extend(output.species)
        all_steps.extend(output.steps)
        all_pathways.extend(output.pathways)

    for source_row_id in edits_by_row:
        if source_row_id not in known_rows:
            review.add(
                checks.UNRESOLVED,
                source_row_id,
                REASON_SOURCE_ROW_NOT_IN_CANDIDATES,
                detail="approved edit references a source row absent from structure candidates",
            )

    content_payload: dict[str, Any] = {
        "schema_version": contracts.SCHEMA_REACTION_GRAPH,
        "revision": int(revision),
        "reaction_type": resolved_template.name,
        "template": resolved_template.to_graph_payload(),
        "species": [species.to_graph_dict() for species in all_species],
        "steps": [step.to_graph_dict() for step in all_steps],
        "pathways": [pathway.to_graph_dict() for pathway in all_pathways],
    }
    graph: dict[str, Any] = {
        "schema_version": contracts.SCHEMA_REACTION_GRAPH,
        "graph_id": provenance.stable_graph_id(content_payload),
        "revision": int(revision),
        "created_utc": contracts.utc_now_iso(),
        "reaction_type": resolved_template.name,
        "template": content_payload["template"],
        "source": {"rows": list(prov.source_rows)},
        "species": content_payload["species"],
        "steps": content_payload["steps"],
        "pathways": content_payload["pathways"],
        "review": review.to_dict(),
        "provenance": prov.to_dict(),
    }
    graph["content_hash"] = provenance.graph_content_hash(graph)
    if not graph["species"]:
        reasons = sorted(
            {str(entry.get("reason")) for entry in (*review.unresolved, *review.divergent_pairs)}
        )
        raise contracts.ContractError(
            "no approved pathway could be compiled into a conserved reaction graph; "
            f"review contains {len(review.unresolved)} unresolved, "
            f"{len(review.divergent_pairs)} divergent and {len(review.pending_branches)} pending "
            f"entries (reasons: {reasons})"
        )
    contracts.validate_reaction_graph(graph)
    logger.debug(
        "compiled reaction graph %s with %d species, %d steps, %d pathways",
        graph["graph_id"],
        len(graph["species"]),
        len(graph["steps"]),
        len(graph["pathways"]),
    )
    return graph


__all__ = [
    "CandidateRow",
    "SCHEMA_CANDIDATES",
    "SCHEMA_EDITS",
    "compile_reaction_graph",
    "normalize_candidates",
    "normalize_edits",
]
