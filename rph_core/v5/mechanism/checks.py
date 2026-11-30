"""Chemistry checks used by the V5 reaction-graph compiler.

Everything in this module is deterministic and RDKit-local: parse the curated
atom-mapped structures, canonicalize them, derive bond edits when they are not
given explicitly, and reject any step whose chemistry is not conserved.

The check taxonomy follows the V5 plan section 4.3: molecular formula, total
charge, electronic state (spin parity), atom-map uniqueness, and bond
formation/breaking/order changes.  Failing steps never produce graph edges; the
caller (:mod:`rph_core.v5.mechanism.compile`) turns the issues returned here
into ``review.unresolved`` / ``review.divergent_pairs`` entries.

Bond-edit sources
-----------------
``approved_edits.edits[].steps[].bond_edits`` may be

(a) explicit: ``{"op": "form|break|change_order", "a": <map#>, "b": <map#>,
    "order": 1.0}`` -- ``a``/``b`` are 1-based atom-map numbers in the shared
    map space of the edit's species, or
(b) omitted: the edits are derived from the shared atom-map space of the step
    reactants and products (form = new product bond, break = lost reactant
    bond, change_order = shared bond whose order changed).
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from rph_core.v5 import contracts
from rph_core.v5.mechanism.models import BondEdit, CompiledSpecies, CompiledStep
from rph_core.v5.mechanism.templates import MechanismTemplate

logger = logging.getLogger(__name__)

UNRESOLVED = "unresolved"
DIVERGENT = "divergent"

#: Review reason codes used when a source row cannot be compiled.
REASON_INVALID_SMILES = "invalid_smiles"
REASON_INVALID_MAPPED_SMILES = "invalid_mapped_smiles"
REASON_INVALID_SPECIES = "invalid_species"
REASON_UNKNOWN_ROLE = "unknown_species_role"
REASON_DECLARED_CHARGE_MISMATCH = "declared_charge_mismatch"
REASON_DECLARED_FORMULA_MISMATCH = "declared_formula_mismatch"
REASON_MULTIPLICITY_PARITY = "multiplicity_parity"
REASON_NON_UNIQUE_ATOM_MAPPING = "non_unique_atom_mapping"
REASON_MAPPED_SMILES_INCONSISTENT = "mapped_smiles_inconsistent"
REASON_MAPPING_MISSING = "mapped_smiles_without_map_numbers"
REASON_MISSING_ATOM_MAPPING = "missing_atom_mapping"
REASON_ATOM_MAPPING_MISMATCH = "atom_mapping_mismatch"
REASON_BOND_EDIT_INVALID = "invalid_bond_edit"
REASON_BOND_EDIT_INCONSISTENT = "bond_edit_inconsistent"
REASON_NO_BOND_CHANGE = "no_bond_change_derived"
REASON_FORMULA_MISMATCH = "formula_mismatch"
REASON_CHARGE_NOT_CONSERVED = "charge_not_conserved"
REASON_SPIN_NOT_CONSERVED = "spin_state_not_conserved"
REASON_TEMPLATE_VIOLATION = "template_rule_violation"
REASON_NON_SIGMA_FORMING_BOND = "non_sigma_forming_bond"
REASON_INVALID_ORIGIN = "invalid_origin"
REASON_UNKNOWN_TRANSITION_STATE = "unknown_transition_state"
REASON_UNKNOWN_SPECIES_IN_STEP = "unknown_species_in_step"
REASON_STEP_NOT_APPROVED = "step_not_approved"
REASON_MISSING_PATHWAY_ID = "missing_pathway_id"
REASON_INVALID_STEP = "invalid_step"


@dataclass(frozen=True)
class ChemistryIssue:
    """One failed chemistry check (mapped to a review list by the compiler)."""

    code: str
    severity: str
    message: str
    step_id: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_review_entry(self, source_row_id: str) -> dict[str, Any]:
        entry: dict[str, Any] = {"source_row_id": source_row_id, "reason": self.code}
        if self.step_id:
            entry["step_id"] = self.step_id
        if self.message:
            entry["detail"] = self.message
        if self.severity == DIVERGENT:
            entry["precursor_formula"] = str(self.details.get("reactant_formula", ""))
            entry["product_formula"] = str(self.details.get("product_formula", ""))
        return entry


def unresolved(code: str, message: str, **kwargs: Any) -> ChemistryIssue:
    return ChemistryIssue(code=code, severity=UNRESOLVED, message=message, **kwargs)


def divergent(code: str, message: str, **kwargs: Any) -> ChemistryIssue:
    return ChemistryIssue(code=code, severity=DIVERGENT, message=message, **kwargs)


# ---------------------------------------------------------------------------
# Molecule helpers
# ---------------------------------------------------------------------------


def parse_molecule(smiles: str) -> Chem.Mol:
    """Parse a SMILES string, raising :class:`ValueError` on failure."""

    text = str(smiles).strip()
    if not text:
        raise ValueError("empty SMILES")
    molecule = Chem.MolFromSmiles(text)
    if molecule is None:
        raise ValueError(f"RDKit could not parse SMILES {text!r}")
    return molecule


def strip_atom_maps(molecule: Chem.Mol) -> Chem.Mol:
    """Return a copy of ``molecule`` with all atom-map numbers erased."""

    editable = Chem.RWMol(molecule)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    stripped = editable.GetMol()
    Chem.SanitizeMol(stripped)
    return stripped


def canonical_smiles(molecule: Chem.Mol, *, isomeric: bool = True) -> str:
    return Chem.MolToSmiles(molecule, isomericSmiles=isomeric, canonical=True)


def stereo_defined(molecule: Chem.Mol) -> bool:
    return canonical_smiles(molecule, isomeric=True) != canonical_smiles(molecule, isomeric=False)


def atom_counts(molecule: Chem.Mol) -> dict[str, int]:
    """Return element counts including implicit and explicitly-written hydrogens."""

    counts: Counter[str] = Counter()
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() == 1:
            counts["H"] += 1
        else:
            counts[atom.GetSymbol()] += 1
    hydrogen = sum(atom.GetNumImplicitHs() for atom in molecule.GetAtoms())
    hydrogen += sum(atom.GetNumExplicitHs() for atom in molecule.GetAtoms())
    if hydrogen:
        counts["H"] += hydrogen
    return {symbol: int(number) for symbol, number in counts.items() if number}


def hill_formula(counts: Mapping[str, int]) -> str:
    """Render element counts as a Hill-order formula (no charge suffix)."""

    ordered: list[str] = []
    if "C" in counts:
        ordered.append("C")
    if "H" in counts:
        ordered.append("H")
    ordered.extend(sorted(symbol for symbol in counts if symbol not in ("C", "H")))
    parts = []
    for symbol in ordered:
        count = int(counts[symbol])
        if count <= 0:
            continue
        parts.append(symbol if count == 1 else f"{symbol}{count}")
    return "".join(parts)


def display_formula(molecule: Chem.Mol) -> str:
    return rdMolDescriptors.CalcMolFormula(molecule)


def electron_count(molecule: Chem.Mol) -> int:
    """Return the total electron count (heavy + hydrogen electrons - charge)."""

    periodic_table = Chem.GetPeriodicTable()
    electrons = 0
    for symbol, number in atom_counts(molecule).items():
        electrons += int(periodic_table.GetAtomicNumber(symbol)) * int(number)
    return electrons - Chem.GetFormalCharge(molecule)


def map_number_to_index(molecule: Chem.Mol) -> dict[int, int]:
    """Return ``{atom_map_number: 0-based atom index}``; raise on duplicates."""

    mapping: dict[int, int] = {}
    for atom in molecule.GetAtoms():
        number = int(atom.GetAtomMapNum())
        if number <= 0:
            continue
        if number in mapping:
            raise ValueError(f"duplicate atom-map number {number}")
        mapping[number] = atom.GetIdx()
    return mapping


def identity_payload(
    canonical: str,
    charge: int,
    multiplicity: int,
) -> dict[str, Any]:
    return {
        "canonical_smiles": canonical,
        "charge": int(charge),
        "multiplicity": int(multiplicity),
    }


def species_identity_hash(canonical: str, charge: int, multiplicity: int) -> str:
    return "sha256:" + contracts.hash_json(identity_payload(canonical, charge, multiplicity))


def molecule_keys(smiles: str) -> dict[str, Any]:
    """Return identity keys for an explicit (unmapped) structure.

    Used to decide whether a pathway endpoint is one of the explicitly given
    product structures of its source row.  The stereo-stripped canonical SMILES
    is kept separately so a stereo-unspecified table entry can still confirm
    connectivity.
    """

    molecule = parse_molecule(smiles)
    isomeric = canonical_smiles(molecule, isomeric=True)
    stripped = canonical_smiles(molecule, isomeric=False)
    return {
        "smiles": str(smiles).strip(),
        "canonical_smiles": isomeric,
        "canonical_no_stereo": stripped,
        "formula": display_formula(molecule),
        "charge": int(Chem.GetFormalCharge(molecule)),
        "multiplicity": 1,
    }


# ---------------------------------------------------------------------------
# Species compilation
# ---------------------------------------------------------------------------


def compile_species(
    raw: Mapping[str, Any],
    *,
    source_row_id: str,
    approved_edit_id: str,
) -> tuple[CompiledSpecies | None, list[ChemistryIssue]]:
    """Parse and validate one curated species entry."""

    issues: list[ChemistryIssue] = []
    if not isinstance(raw, Mapping):
        return None, [unresolved(REASON_INVALID_SPECIES, "species entry must be an object")]

    role = str(raw.get("role") or "").strip()
    if role not in contracts.SPECIES_ROLES:
        issues.append(
            unresolved(REASON_UNKNOWN_ROLE, f"species role {role!r} is not a V5 role")
        )

    smiles = str(raw.get("smiles") or raw.get("canonical_smiles") or "").strip()
    molecule: Chem.Mol | None = None
    if not smiles:
        issues.append(unresolved(REASON_INVALID_SMILES, "species has no SMILES"))
    else:
        try:
            molecule = parse_molecule(smiles)
        except ValueError as exc:
            issues.append(unresolved(REASON_INVALID_SMILES, str(exc)))

    if molecule is None:
        return None, issues

    charge = int(Chem.GetFormalCharge(molecule))
    declared_charge = raw.get("charge")
    if declared_charge is not None:
        try:
            declared_charge_int = int(declared_charge)
        except (TypeError, ValueError):
            issues.append(
                unresolved(REASON_INVALID_SPECIES, f"species charge {declared_charge!r} is not an integer")
            )
        else:
            if declared_charge_int != charge:
                issues.append(
                    unresolved(
                        REASON_DECLARED_CHARGE_MISMATCH,
                        f"declared charge {declared_charge_int} != RDKit formal charge {charge}",
                    )
                )

    multiplicity = 1
    raw_multiplicity = raw.get("multiplicity")
    if raw_multiplicity is not None:
        try:
            multiplicity = int(raw_multiplicity)
        except (TypeError, ValueError):
            issues.append(
                unresolved(
                    REASON_INVALID_SPECIES,
                    f"species multiplicity {raw_multiplicity!r} is not an integer",
                )
            )
            multiplicity = 1
    if multiplicity < 1:
        issues.append(unresolved(REASON_INVALID_SPECIES, "multiplicity must be >= 1"))
        multiplicity = 1
    total_electrons = electron_count(molecule)
    if (total_electrons - (multiplicity - 1)) % 2 != 0:
        issues.append(
            unresolved(
                REASON_MULTIPLICITY_PARITY,
                f"multiplicity {multiplicity} is inconsistent with {total_electrons} electrons",
            )
        )

    canonical = canonical_smiles(molecule, isomeric=True)
    canonical_plain = canonical_smiles(molecule, isomeric=False)
    formula = display_formula(molecule)
    declared_formula = str(raw.get("formula") or "").strip()
    if declared_formula and declared_formula != formula:
        issues.append(
            unresolved(
                REASON_DECLARED_FORMULA_MISMATCH,
                f"declared formula {declared_formula} != RDKit formula {formula}",
            )
        )

    mapped_smiles = str(raw.get("mapped_smiles") or raw.get("mapped_smiles_canonical") or "").strip()
    mapped_mol: Chem.Mol | None = None
    mapped_mapping: dict[int, int] = {}
    if mapped_smiles:
        try:
            mapped_mol = parse_molecule(mapped_smiles)
        except ValueError as exc:
            issues.append(unresolved(REASON_INVALID_MAPPED_SMILES, str(exc)))
        else:
            duplicate_maps = False
            try:
                mapped_mapping = map_number_to_index(mapped_mol)
            except ValueError as exc:
                issues.append(unresolved(REASON_NON_UNIQUE_ATOM_MAPPING, str(exc)))
                mapped_mapping = {}
                duplicate_maps = True
            if not duplicate_maps and not mapped_mapping:
                issues.append(
                    unresolved(
                        REASON_MAPPING_MISSING,
                        "mapped_smiles has no atom-map numbers",
                    )
                )
            try:
                stripped = strip_atom_maps(mapped_mol)
            except Exception as exc:  # pragma: no cover - RDKit hardening
                issues.append(unresolved(REASON_INVALID_MAPPED_SMILES, f"failed to strip atom maps: {exc}"))
            else:
                mapped_canonical = canonical_smiles(stripped, isomeric=True)
                if mapped_canonical != canonical:
                    issues.append(
                        unresolved(
                            REASON_MAPPED_SMILES_INCONSISTENT,
                            "mapped_smiles does not describe the declared smiles "
                            f"({mapped_canonical} != {canonical})",
                        )
                    )

    declared_id = str(raw.get("species_id") or "").strip()
    species_id = declared_id or contracts.stable_id(
        "sp", identity_payload(canonical, charge, multiplicity), length=12
    )

    origin_raw = raw.get("origin")
    origin: dict[str, Any] = {"precursor_species_ids": []}
    if origin_raw is not None:
        if not isinstance(origin_raw, Mapping):
            issues.append(unresolved(REASON_INVALID_ORIGIN, "species origin must be an object"))
        else:
            precursors = origin_raw.get("precursor_species_ids") or []
            if isinstance(precursors, (str, bytes)) or not isinstance(precursors, Sequence):
                issues.append(
                    unresolved(REASON_INVALID_ORIGIN, "precursor_species_ids must be a list")
                )
                precursors = []
            origin = {"precursor_species_ids": [str(item) for item in precursors]}

    compiled = CompiledSpecies(
        species_id=species_id,
        declared_id=declared_id or species_id,
        role=role,
        smiles=smiles,
        mapped_smiles=mapped_smiles,
        canonical_smiles=canonical,
        canonical_no_stereo=canonical_plain,
        formula=formula,
        charge=charge,
        multiplicity=multiplicity,
        stereo_defined=stereo_defined(molecule),
        identity_hash=species_identity_hash(canonical, charge, multiplicity),
        origin=origin,
        element_counts=atom_counts(molecule),
        mol=molecule,
        mapped_mol=mapped_mol,
        map_to_index=dict(mapped_mapping),
        index_to_map={int(index): int(number) for number, index in mapped_mapping.items()},
    )
    if issues:
        return None, issues
    return compiled, []


# ---------------------------------------------------------------------------
# Bond tables and step checks
# ---------------------------------------------------------------------------


@dataclass
class BondTable:
    """Combined bond/atom-map table for one side of an elementary step."""

    bonds: dict[tuple[int, int], float] = field(default_factory=dict)
    atom_maps: set[int] = field(default_factory=set)
    map_to_index: dict[int, int] = field(default_factory=dict)
    all_mapped: bool = True
    issues: list[ChemistryIssue] = field(default_factory=list)

    def order(self, pair: tuple[int, int]) -> float | None:
        return self.bonds.get(pair)


def side_bond_table(species_list: Sequence[CompiledSpecies], *, side: str) -> BondTable:
    """Combine mapped species of one step side into one bond table."""

    table = BondTable()
    for species in species_list:
        if species.mapped_mol is None:
            table.all_mapped = False
            table.issues.append(
                unresolved(
                    REASON_MISSING_ATOM_MAPPING,
                    f"{side} species {species.species_id} has no mapped_smiles; "
                    "cannot validate bond changes",
                )
            )
            continue
        for atom in species.mapped_mol.GetAtoms():
            number = int(atom.GetAtomMapNum())
            if number <= 0:
                table.all_mapped = False
                continue
            if number in table.atom_maps:
                table.issues.append(
                    unresolved(
                        REASON_NON_UNIQUE_ATOM_MAPPING,
                        f"atom-map number {number} appears more than once on the {side} side",
                    )
                )
                continue
            table.atom_maps.add(number)
            table.map_to_index[number] = atom.GetIdx()
        for bond in species.mapped_mol.GetBonds():
            left = int(bond.GetBeginAtom().GetAtomMapNum())
            right = int(bond.GetEndAtom().GetAtomMapNum())
            if left <= 0 or right <= 0:
                continue
            pair = (left, right) if left <= right else (right, left)
            order = round(float(bond.GetBondTypeAsDouble()), 3)
            if pair in table.bonds:
                table.issues.append(
                    unresolved(
                        REASON_NON_UNIQUE_ATOM_MAPPING,
                        f"bond between map atoms {pair} appears more than once on the {side} side",
                    )
                )
                continue
            table.bonds[pair] = order
    return table


def _species_formula_counts(species_list: Iterable[CompiledSpecies]) -> Counter[str]:
    total: Counter[str] = Counter()
    for species in species_list:
        total.update(species.element_counts)
    return total


def _side_formula(species_list: Sequence[CompiledSpecies]) -> str:
    if len(species_list) == 1:
        return species_list[0].formula
    return "+".join(species.formula for species in species_list)


def _side_charge(species_list: Sequence[CompiledSpecies]) -> int:
    return sum(int(species.charge) for species in species_list)


def _side_spin_units(species_list: Sequence[CompiledSpecies]) -> int:
    return sum(int(species.multiplicity) - 1 for species in species_list)


def derive_bond_edits(
    reactants: Sequence[CompiledSpecies],
    products: Sequence[CompiledSpecies],
) -> tuple[list[BondEdit], list[ChemistryIssue]]:
    """Derive bond edits from the shared atom-map space (source (b))."""

    reactant_table = side_bond_table(reactants, side="reactant")
    product_table = side_bond_table(products, side="product")
    issues = list(reactant_table.issues) + list(product_table.issues)
    if issues:
        return [], issues
    if not reactant_table.all_mapped or not product_table.all_mapped:
        issues.append(
            unresolved(
                REASON_MISSING_ATOM_MAPPING,
                "bond_edits are omitted but not every atom of the step species carries an atom-map number",
            )
        )
        return [], issues
    if reactant_table.atom_maps != product_table.atom_maps:
        missing_in_products = sorted(reactant_table.atom_maps - product_table.atom_maps)
        missing_in_reactants = sorted(product_table.atom_maps - reactant_table.atom_maps)
        issues.append(
            unresolved(
                REASON_ATOM_MAPPING_MISMATCH,
                "reactant and product atom-map sets differ; cannot derive bond edits",
                details={
                    "missing_in_products": missing_in_products,
                    "missing_in_reactants": missing_in_reactants,
                },
            )
        )
        return [], issues

    formed = sorted(set(product_table.bonds) - set(reactant_table.bonds))
    broken = sorted(set(reactant_table.bonds) - set(product_table.bonds))
    changed = sorted(
        pair
        for pair in set(reactant_table.bonds) & set(product_table.bonds)
        if abs(reactant_table.bonds[pair] - product_table.bonds[pair]) > 1e-6
    )
    if not formed and not broken and not changed:
        issues.append(
            unresolved(
                REASON_NO_BOND_CHANGE,
                "reactants and products have identical connectivity; no bond edit can be derived",
            )
        )
        return [], issues

    edits = [
        BondEdit(
            op="form",
            a=pair[0],
            b=pair[1],
            order=product_table.bonds[pair],
            a_smiles_idx=product_table.map_to_index.get(pair[0]),
            b_smiles_idx=product_table.map_to_index.get(pair[1]),
        )
        for pair in formed
    ]
    edits.extend(
        BondEdit(
            op="break",
            a=pair[0],
            b=pair[1],
            order=reactant_table.bonds[pair],
            a_smiles_idx=product_table.map_to_index.get(pair[0]),
            b_smiles_idx=product_table.map_to_index.get(pair[1]),
        )
        for pair in broken
    )
    edits.extend(
        BondEdit(
            op="change_order",
            a=pair[0],
            b=pair[1],
            order=product_table.bonds[pair],
            a_smiles_idx=product_table.map_to_index.get(pair[0]),
            b_smiles_idx=product_table.map_to_index.get(pair[1]),
        )
        for pair in changed
    )
    return edits, []


def _as_id_list(value: Any, label: str, issues: list[ChemistryIssue]) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        issues.append(unresolved(REASON_INVALID_STEP, f"{label} must be a list of species ids"))
        return []
    return [str(item) for item in value]


def _normalize_explicit_edit(
    raw: Any,
    *,
    product_table: BondTable,
    issues: list[ChemistryIssue],
) -> BondEdit | None:
    if not isinstance(raw, Mapping):
        issues.append(unresolved(REASON_BOND_EDIT_INVALID, "bond edit must be an object"))
        return None
    try:
        op = str(raw.get("op") or "").strip()
        a = int(raw.get("a"))
        b = int(raw.get("b"))
        order_raw = raw.get("order")
        order = float(order_raw) if order_raw is not None else None
        a_smiles_idx = raw.get("a_smiles_idx")
        b_smiles_idx = raw.get("b_smiles_idx")
        return BondEdit(
            op=op,
            a=a,
            b=b,
            order=order,
            a_smiles_idx=(
                int(a_smiles_idx) if a_smiles_idx is not None else product_table.map_to_index.get(a)
            ),
            b_smiles_idx=(
                int(b_smiles_idx) if b_smiles_idx is not None else product_table.map_to_index.get(b)
            ),
        )
    except (TypeError, ValueError) as exc:
        issues.append(unresolved(REASON_BOND_EDIT_INVALID, f"invalid bond edit {raw!r}: {exc}"))
        return None


def _check_bond_edits(
    edits: Sequence[BondEdit],
    reactant_table: BondTable,
    product_table: BondTable,
    *,
    template: MechanismTemplate,
    is_cycloaddition: bool,
) -> list[ChemistryIssue]:
    issues: list[ChemistryIssue] = []
    for edit in edits:
        pair = edit.pair
        if edit.op == "form":
            if pair in reactant_table.bonds:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"form {pair}: the bond already exists in the reactants",
                        details={"edit": edit.to_graph_dict(), "reactant_order": reactant_table.bonds[pair]},
                    )
                )
            if pair not in product_table.bonds:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"form {pair}: the bond is absent from the products",
                        details={"edit": edit.to_graph_dict()},
                    )
                )
            if edit.a not in product_table.atom_maps or edit.b not in product_table.atom_maps:
                issues.append(
                    unresolved(
                        REASON_ATOM_MAPPING_MISMATCH,
                        f"form {pair}: atom-map numbers are not both present in the products",
                    )
                )
            if (
                edit.order is not None
                and pair in product_table.bonds
                and abs(float(edit.order) - product_table.bonds[pair]) > 0.1
            ):
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"form {pair}: declared order {edit.order} != product order "
                        f"{product_table.bonds[pair]}",
                    )
                )
        elif edit.op == "break":
            if pair not in reactant_table.bonds:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"break {pair}: the bond does not exist in the reactants",
                        details={"edit": edit.to_graph_dict()},
                    )
                )
            if pair in product_table.bonds:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"break {pair}: the bond still exists in the products",
                        details={"edit": edit.to_graph_dict(), "product_order": product_table.bonds[pair]},
                    )
                )
            if edit.a not in reactant_table.atom_maps or edit.b not in reactant_table.atom_maps:
                issues.append(
                    unresolved(
                        REASON_ATOM_MAPPING_MISMATCH,
                        f"break {pair}: atom-map numbers are not both present in the reactants",
                    )
                )
        else:  # change_order
            if pair not in reactant_table.bonds or pair not in product_table.bonds:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"change_order {pair}: the bond must exist on both sides",
                        details={"edit": edit.to_graph_dict()},
                    )
                )
            elif abs(reactant_table.bonds[pair] - product_table.bonds[pair]) <= 1e-6:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"change_order {pair}: bond order did not change",
                        details={"edit": edit.to_graph_dict()},
                    )
                )
            elif edit.order is not None and abs(float(edit.order) - product_table.bonds[pair]) > 0.1:
                issues.append(
                    divergent(
                        REASON_BOND_EDIT_INCONSISTENT,
                        f"change_order {pair}: declared order {edit.order} != product order "
                        f"{product_table.bonds[pair]}",
                    )
                )

    if is_cycloaddition and template.bond_edits_per_step is not None:
        formed = [edit for edit in edits if edit.op == "form"]
        if len(formed) != int(template.bond_edits_per_step):
            issues.append(
                divergent(
                    REASON_TEMPLATE_VIOLATION,
                    f"template {template.name} requires {template.bond_edits_per_step} new bonds per "
                    f"cycloaddition step; found {len(formed)}",
                    details={
                        "template_rule": template.rule_id,
                        "expected": int(template.bond_edits_per_step),
                        "actual": len(formed),
                    },
                )
            )
        for edit in formed:
            if edit.order is not None and abs(float(edit.order) - 1.0) > 0.1:
                issues.append(
                    divergent(
                        REASON_NON_SIGMA_FORMING_BOND,
                        f"template {template.name} requires new sigma bonds; form {edit.pair} has "
                        f"order {edit.order}",
                        details={"edit": edit.to_graph_dict()},
                    )
                )
    return issues


def _check_conservation(
    reactants: Sequence[CompiledSpecies],
    products: Sequence[CompiledSpecies],
) -> list[ChemistryIssue]:
    issues: list[ChemistryIssue] = []
    reactant_formula = _side_formula(reactants)
    product_formula = _side_formula(products)
    reactant_counts = _species_formula_counts(reactants)
    product_counts = _species_formula_counts(products)
    if reactant_counts != product_counts:
        missing_in_products = {
            symbol: int(reactant_counts[symbol] - product_counts.get(symbol, 0))
            for symbol in reactant_counts
            if reactant_counts[symbol] > product_counts.get(symbol, 0)
        }
        extra_in_products = {
            symbol: int(product_counts[symbol] - reactant_counts.get(symbol, 0))
            for symbol in product_counts
            if product_counts[symbol] > reactant_counts.get(symbol, 0)
        }
        issues.append(
            divergent(
                REASON_FORMULA_MISMATCH,
                f"formula is not conserved: {reactant_formula} != {product_formula}",
                details={
                    "reactant_formula": reactant_formula,
                    "product_formula": product_formula,
                    "missing_in_products": missing_in_products,
                    "extra_in_products": extra_in_products,
                },
            )
        )
    reactant_charge = _side_charge(reactants)
    product_charge = _side_charge(products)
    if reactant_charge != product_charge:
        issues.append(
            divergent(
                REASON_CHARGE_NOT_CONSERVED,
                f"total charge is not conserved: {reactant_charge} != {product_charge}",
                details={
                    "reactant_formula": reactant_formula,
                    "product_formula": product_formula,
                    "reactant_charge": reactant_charge,
                    "product_charge": product_charge,
                },
            )
        )
    reactant_spin = _side_spin_units(reactants)
    product_spin = _side_spin_units(products)
    if (reactant_spin - product_spin) % 2 != 0:
        issues.append(
            divergent(
                REASON_SPIN_NOT_CONSERVED,
                f"unpaired-electron parity is not conserved: {reactant_spin} vs {product_spin}",
                details={
                    "reactant_formula": reactant_formula,
                    "product_formula": product_formula,
                    "reactant_spin_units": reactant_spin,
                    "product_spin_units": product_spin,
                },
            )
        )
    return issues


def compile_step(
    raw_step: Mapping[str, Any],
    species_by_id: Mapping[str, CompiledSpecies],
    *,
    template: MechanismTemplate,
    is_cycloaddition: bool,
    default_pathway_id: str | None,
) -> tuple[CompiledStep | None, list[ChemistryIssue]]:
    """Validate one curated elementary step and derive/echo its bond edits."""

    issues: list[ChemistryIssue] = []
    if not isinstance(raw_step, Mapping):
        return None, [unresolved(REASON_INVALID_STEP, "step entry must be an object")]

    reactants = _as_id_list(raw_step.get("reactants"), "step.reactants", issues)
    products = _as_id_list(raw_step.get("products"), "step.products", issues)
    if not reactants:
        issues.append(unresolved(REASON_INVALID_STEP, "step must declare reactants"))
    if not products:
        issues.append(unresolved(REASON_INVALID_STEP, "step must declare products"))
    reactant_species: list[CompiledSpecies] = []
    product_species: list[CompiledSpecies] = []
    for species_id in reactants:
        species = species_by_id.get(species_id)
        if species is None:
            issues.append(
                unresolved(REASON_UNKNOWN_SPECIES_IN_STEP, f"unknown reactant species {species_id!r}")
            )
        else:
            reactant_species.append(species)
    for species_id in products:
        species = species_by_id.get(species_id)
        if species is None:
            issues.append(
                unresolved(REASON_UNKNOWN_SPECIES_IN_STEP, f"unknown product species {species_id!r}")
            )
        else:
            product_species.append(species)
    if issues:
        return None, issues

    reactant_table = side_bond_table(reactant_species, side="reactant")
    product_table = side_bond_table(product_species, side="product")
    table_issues = list(reactant_table.issues) + list(product_table.issues)

    raw_edits = raw_step.get("bond_edits")
    edits: list[BondEdit] = []
    derivation = "explicit"
    if raw_edits is None or (isinstance(raw_edits, Sequence) and not isinstance(raw_edits, (str, bytes)) and len(raw_edits) == 0):
        derivation = "derived"
        edits, derive_issues = derive_bond_edits(reactant_species, product_species)
        table_issues.extend(derive_issues)
    elif isinstance(raw_edits, (str, bytes)) or not isinstance(raw_edits, Sequence):
        issues.append(unresolved(REASON_BOND_EDIT_INVALID, "step.bond_edits must be a list"))
    else:
        for raw_edit in raw_edits:
            edit = _normalize_explicit_edit(raw_edit, product_table=product_table, issues=issues)
            if edit is not None:
                edits.append(edit)
        if not edits and not issues:
            issues.append(unresolved(REASON_BOND_EDIT_INVALID, "step has no usable bond edits"))

    if table_issues:
        issues.extend(table_issues)
    if issues:
        return None, issues

    issues.extend(
        _check_bond_edits(
            edits,
            reactant_table,
            product_table,
            template=template,
            is_cycloaddition=is_cycloaddition,
        )
    )
    issues.extend(_check_conservation(reactant_species, product_species))

    transition_state_id = raw_step.get("transition_state_id")
    if transition_state_id is not None:
        transition_state_id = str(transition_state_id)
        ts_species = species_by_id.get(transition_state_id)
        if ts_species is None:
            issues.append(
                unresolved(
                    REASON_UNKNOWN_TRANSITION_STATE,
                    f"transition_state_id {transition_state_id!r} is not a declared species",
                )
            )
        elif ts_species.role != "ts":
            issues.append(
                unresolved(
                    REASON_UNKNOWN_TRANSITION_STATE,
                    f"species {transition_state_id!r} has role {ts_species.role!r}, not 'ts'",
                )
            )

    review_status = str(raw_step.get("review_status") or "approved")
    if review_status not in contracts.REVIEW_STATUSES:
        issues.append(
            unresolved(REASON_INVALID_STEP, f"unknown step review_status {review_status!r}")
        )
    elif review_status != "approved":
        issues.append(
            unresolved(REASON_STEP_NOT_APPROVED, f"step review_status is {review_status!r}")
        )

    pathway_id = str(raw_step.get("pathway_id") or default_pathway_id or "").strip()
    if not pathway_id:
        issues.append(unresolved(REASON_MISSING_PATHWAY_ID, "step has no pathway_id"))

    if issues:
        return None, issues

    step_id = str(raw_step.get("step_id") or "").strip() or contracts.stable_id(
        "st",
        {
            "pathway_id": pathway_id,
            "reactants": sorted(reactants),
            "products": sorted(products),
            "bond_edits": [edit.to_graph_dict() for edit in edits],
        },
        length=12,
    )
    template_rule = str(raw_step.get("template_rule") or "").strip() or (
        template.rule_id if is_cycloaddition else None
    )
    step_type = str(raw_step.get("step_type") or "").strip() or (
        "cycloaddition" if is_cycloaddition else "mixed"
    )
    compiled = CompiledStep(
        step_id=step_id,
        pathway_id=pathway_id,
        reactants=reactants,
        products=products,
        bond_edits=list(edits),
        transition_state_id=transition_state_id,
        template_rule=template_rule,
        step_type=step_type,
        derivation=derivation,
        review_status=review_status,
    )
    return compiled, []


__all__ = [
    "BondTable",
    "ChemistryIssue",
    "DIVERGENT",
    "REASON_ATOM_MAPPING_MISMATCH",
    "REASON_BOND_EDIT_INCONSISTENT",
    "REASON_BOND_EDIT_INVALID",
    "REASON_CHARGE_NOT_CONSERVED",
    "REASON_DECLARED_CHARGE_MISMATCH",
    "REASON_DECLARED_FORMULA_MISMATCH",
    "REASON_FORMULA_MISMATCH",
    "REASON_INVALID_MAPPED_SMILES",
    "REASON_INVALID_ORIGIN",
    "REASON_INVALID_SMILES",
    "REASON_INVALID_SPECIES",
    "REASON_INVALID_STEP",
    "REASON_MAPPED_SMILES_INCONSISTENT",
    "REASON_MAPPING_MISSING",
    "REASON_MISSING_ATOM_MAPPING",
    "REASON_MISSING_PATHWAY_ID",
    "REASON_MULTIPLICITY_PARITY",
    "REASON_NO_BOND_CHANGE",
    "REASON_NON_SIGMA_FORMING_BOND",
    "REASON_NON_UNIQUE_ATOM_MAPPING",
    "REASON_SPIN_NOT_CONSERVED",
    "REASON_STEP_NOT_APPROVED",
    "REASON_TEMPLATE_VIOLATION",
    "REASON_UNKNOWN_ROLE",
    "REASON_UNKNOWN_SPECIES_IN_STEP",
    "REASON_UNKNOWN_TRANSITION_STATE",
    "UNRESOLVED",
    "atom_counts",
    "canonical_smiles",
    "compile_species",
    "compile_step",
    "derive_bond_edits",
    "display_formula",
    "divergent",
    "electron_count",
    "hill_formula",
    "identity_payload",
    "map_number_to_index",
    "molecule_keys",
    "parse_molecule",
    "side_bond_table",
    "species_identity_hash",
    "stereo_defined",
    "strip_atom_maps",
    "unresolved",
]
