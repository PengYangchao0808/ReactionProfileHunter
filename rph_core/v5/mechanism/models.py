"""Typed intermediate models for reaction-graph compilation.

The V5 exchange format (:data:`rph_core.v5.contracts.SCHEMA_REACTION_GRAPH`) is
plain JSON, but compiling it from curated atom-mapped structures needs richer
in-memory objects:

* :class:`CompiledSpecies` keeps the RDKit molecules (``mol``/``mapped_mol``)
  used for conservation checks *and* the JSON projection written to
  ``reaction_graph.v1.json``.
* :class:`BondEdit` records one bond change in three independent index spaces
  (atom-map numbers, product-SMILES indices, product-XYZ indices).  Only the
  atom-map pair is authoritative inside the graph; SMILES/XYZ indices are
  derived when possible and are bound to real geometry later by Agent C via
  :func:`rph_core.v5.mechanism.peb_inputs.build_peb_inputs`.
* The ``to_graph_dict`` methods are deliberately *content only*: source rows,
  edit ids and labels never enter the hashed graph payload, so the content hash
  is stable against provenance edits (see :mod:`rph_core.v5.mechanism.provenance`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from rdkit import Chem

BOND_EDITS_PER_STEP_HINT = 2


@dataclass(frozen=True)
class BondEdit:
    """One bond change between two atom-map numbers.

    Attributes:
        op: ``form``, ``break`` or ``change_order``.
        a: 1-based atom-map number of the first atom.
        b: 1-based atom-map number of the second atom.
        order: Bond order after the edit (product-side order for ``form`` /
            ``change_order``, reactant-side order for ``break``).
        a_smiles_idx: 0-based index of atom ``a`` in a product species SMILES,
            when it can be resolved.
        b_smiles_idx: Same for atom ``b``.
        a_xyz_idx: 0-based geometry index; ``None`` until Agent C resolves it
            through the PEB pipeline.
        b_xyz_idx: Same for atom ``b``.
    """

    op: str
    a: int
    b: int
    order: float | None = None
    a_smiles_idx: int | None = None
    b_smiles_idx: int | None = None
    a_xyz_idx: int | None = None
    b_xyz_idx: int | None = None

    def __post_init__(self) -> None:
        if self.op not in ("form", "break", "change_order"):
            raise ValueError(f"unknown bond-edit op {self.op!r}")
        if int(self.a) == int(self.b):
            raise ValueError("bond edit atoms must differ")
        if int(self.a) < 1 or int(self.b) < 1:
            raise ValueError("bond edit atoms must use positive 1-based atom-map numbers")

    @property
    def pair(self) -> tuple[int, int]:
        left, right = int(self.a), int(self.b)
        return (left, right) if left <= right else (right, left)

    def to_graph_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "a": int(self.a),
            "b": int(self.b),
            "order": self.order,
            "a_smiles_idx": self.a_smiles_idx,
            "b_smiles_idx": self.b_smiles_idx,
            "a_xyz_idx": self.a_xyz_idx,
            "b_xyz_idx": self.b_xyz_idx,
        }


@dataclass
class CompiledSpecies:
    """A chemically identified species plus its RDKit handles."""

    species_id: str
    declared_id: str
    role: str
    smiles: str
    mapped_smiles: str
    canonical_smiles: str
    canonical_no_stereo: str
    formula: str
    charge: int
    multiplicity: int
    stereo_defined: bool
    identity_hash: str
    origin: dict[str, Any]
    element_counts: dict[str, int]
    mol: Chem.Mol = field(repr=False, compare=False)
    mapped_mol: Chem.Mol | None = field(default=None, repr=False, compare=False)
    map_to_index: dict[int, int] = field(default_factory=dict, repr=False, compare=False)
    index_to_map: dict[int, int] = field(default_factory=dict, repr=False, compare=False)

    def to_graph_dict(self) -> dict[str, Any]:
        """Return the hashed, content-only JSON projection of the species."""

        return {
            "species_id": self.species_id,
            "role": self.role,
            "smiles": self.smiles,
            "mapped_smiles": self.mapped_smiles,
            "canonical_smiles": self.canonical_smiles,
            "formula": self.formula,
            "charge": int(self.charge),
            "multiplicity": int(self.multiplicity),
            "stereo_defined": bool(self.stereo_defined),
            "identity_hash": self.identity_hash,
            "origin": {"precursor_species_ids": list(self.origin.get("precursor_species_ids", []))},
        }


@dataclass
class CompiledStep:
    """A validated elementary step of one pathway."""

    step_id: str
    pathway_id: str
    reactants: list[str]
    products: list[str]
    bond_edits: list[BondEdit]
    transition_state_id: str | None
    template_rule: str | None
    step_type: str
    derivation: str = "explicit"
    review_status: str = "approved"

    @property
    def forming_bonds(self) -> list[BondEdit]:
        return [edit for edit in self.bond_edits if edit.op == "form"]

    def to_graph_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "pathway_id": self.pathway_id,
            "reactants": list(self.reactants),
            "products": list(self.products),
            "bond_edits": [edit.to_graph_dict() for edit in self.bond_edits],
            "atom_map_pairs": [[edit.a, edit.b] for edit in self.forming_bonds],
            "transition_state_id": self.transition_state_id,
            "template_rule": self.template_rule,
            "review_status": self.review_status,
        }


@dataclass
class CompiledPathway:
    """A pathway: an ordered chain of elementary steps ending at one product."""

    pathway_id: str
    kind: str
    product_species_id: str
    step_ids: list[str]
    endpoint_basis: str = "explicit_product"
    review_status: str = "approved"

    def to_graph_dict(self) -> dict[str, Any]:
        return {
            "pathway_id": self.pathway_id,
            "kind": self.kind,
            "product_species_id": self.product_species_id,
            "step_ids": list(self.step_ids),
            "endpoint_basis": self.endpoint_basis,
            "review_status": self.review_status,
        }


@dataclass
class SpeciesProvenance:
    """Non-hashed provenance entry for one species (source rows/edit ids)."""

    declared_id: str
    source_rows: list[str] = field(default_factory=list)
    approved_edit_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "declared_id": self.declared_id,
            "source_rows": list(self.source_rows),
            "approved_edit_ids": list(self.approved_edit_ids),
        }


__all__ = [
    "BOND_EDITS_PER_STEP_HINT",
    "BondEdit",
    "CompiledPathway",
    "CompiledSpecies",
    "CompiledStep",
    "SpeciesProvenance",
]
