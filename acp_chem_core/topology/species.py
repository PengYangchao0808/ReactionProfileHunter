"""RDKit species conventions (frozen) and the canonical <-> source order step.

Moved from the two modules that freeze RPH's species conventions:

* ``rph_core/v5/mechanism/minimal/molecule.py`` (RPH-P Minimal):
  ``parse_smiles``, ``canonical_smiles``, ``strip_atom_maps``,
  ``molecule_formula``, ``formal_charge``, ``is_stereo_defined``,
  ``atom_count``, ``atom_counts``, ``build_species``, ``assign_external_maps``,
  ``align_atom_maps`` and the ``_species_sequence`` helper;
* ``rph_core/v5/mechanism/checks.py`` (V5 mechanism):
  ``strip_atom_maps`` (molecule -> molecule), ``hill_formula``,
  ``map_number_to_index``;
* ``rph_core/utils/artifact_reconciler.py``: ``canonical_molecule_identity``.

One deliberate change -- no silent defaults
------------------------------------------
The original ``build_species`` *infers* the electronic state when the caller
omits it (formal charge from the structure, multiplicity 1).  Here
:func:`build_species` requires ``charge`` and ``multiplicity`` as keyword
arguments (each may be ``None`` = not resolved).  The former default path is
still available, but only by calling :func:`infer_species_state` explicitly.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from acp_chem_core._canonical import ContractError, stable_id
from acp_chem_core.atom_uid import atom_uid
from acp_chem_core.identity import (
    MoleculeIdentity,
    SpeciesIdentity,
    molecule_identity,
    species_identity,
)
from acp_chem_core.mapping import invert_permutation
from acp_chem_core.topology._rdkit import Chem, rdMolDescriptors

__all__ = [
    "SourceAlignment",
    "align_atom_maps",
    "assign_external_maps",
    "atom_count",
    "atom_counts",
    "build_species",
    "canonical_molecule_identity",
    "canonical_smiles",
    "canonical_to_source_permutation",
    "formal_charge",
    "hill_formula",
    "infer_species_state",
    "is_stereo_defined",
    "map_number_to_index",
    "molecule_formula",
    "molecule_identity_from_smiles",
    "parse_smiles",
    "species_identity_from_smiles",
    "strip_atom_maps",
    "unmapped_canonical_smiles",
]


def parse_smiles(smiles: str) -> Chem.Mol:
    """Parse ``smiles``, raising :class:`ValueError` on failure."""

    text = str(smiles).strip()
    if not text:
        raise ValueError("empty SMILES")
    molecule = Chem.MolFromSmiles(text)
    if molecule is None:
        raise ValueError(f"RDKit could not parse SMILES {text!r}")
    return molecule


def canonical_smiles(smiles: str) -> str:
    """Return the canonical isomeric SMILES of ``smiles``.

    Atom-map numbers are kept (RDKit writes them); use
    :func:`canonical_molecule_identity` for the map-stripped identity SMILES.
    """

    return Chem.MolToSmiles(parse_smiles(smiles), isomericSmiles=True)


def strip_atom_maps(molecule: Chem.Mol) -> Chem.Mol:
    """Return a copy of ``molecule`` with all atom-map numbers erased (``checks.py``)."""

    editable = Chem.RWMol(molecule)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    stripped = editable.GetMol()
    Chem.SanitizeMol(stripped)
    return stripped


def unmapped_canonical_smiles(molecule: Chem.Mol) -> str:
    """Canonical isomeric SMILES with all atom maps erased (``minimal/molecule.py::strip_atom_maps``)."""

    editable = Chem.RWMol(molecule)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    plain = editable.GetMol()
    Chem.SanitizeMol(plain)
    return Chem.MolToSmiles(plain, isomericSmiles=True)


def canonical_molecule_identity(smiles: str) -> str:
    """Map-stripped canonical isomeric SMILES (``artifact_reconciler.canonical_molecule_identity``)."""

    mol = Chem.MolFromSmiles(str(smiles))
    if mol is None:
        raise ValueError(f"Invalid SMILES in artifact provenance: {smiles}")
    for atom in mol.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)


def molecule_identity_from_smiles(smiles: str) -> MoleculeIdentity:
    """Molecule level for any valid SMILES (canonicalised here, identity built in the base)."""

    return molecule_identity(canonical_molecule_identity(smiles))


def molecule_formula(smiles: str) -> str:
    return rdMolDescriptors.CalcMolFormula(parse_smiles(smiles))


def formal_charge(smiles: str) -> int:
    return int(Chem.GetFormalCharge(parse_smiles(smiles)))


def is_stereo_defined(smiles: str) -> bool:
    molecule = parse_smiles(smiles)
    return Chem.MolToSmiles(molecule, isomericSmiles=True) != Chem.MolToSmiles(
        molecule, isomericSmiles=False
    )


def atom_count(smiles: str) -> int:
    return parse_smiles(smiles).GetNumAtoms()


def atom_counts(smiles: str) -> dict[str, int]:
    """Element counts including implicit hydrogens (Hill-independent)."""

    molecule = parse_smiles(smiles)
    counts: dict[str, int] = {}
    for atom in molecule.GetAtoms():
        symbol = atom.GetSymbol()
        if symbol == "H":
            continue
        counts[symbol] = counts.get(symbol, 0) + 1
    hydrogen = sum(atom.GetTotalNumHs() for atom in molecule.GetAtoms())
    if hydrogen:
        counts["H"] = counts.get("H", 0) + int(hydrogen)
    return counts


def hill_formula(counts: Mapping[str, int]) -> str:
    """Render element counts as a Hill-order formula (no charge suffix; ``checks.py``)."""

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


def _declared_identity_int(value: Any, *, label: str) -> int | None:
    """Parse one declared charge/multiplicity, keeping explicit ``None``."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise ContractError(f"{label} must be an integer or null, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(
            f"{label} must be an integer or null, got {value!r}"
        ) from exc


def infer_species_state(smiles: str) -> tuple[int, int]:
    """The *legacy* default state of a structure: ``(formal charge, multiplicity 1)``.

    This is exactly what ``minimal/molecule.py::build_species`` assumed when a
    caller omitted the declared identity.  It is kept as an explicit function so
    no caller gets it by accident; it is a guess, not a declaration.
    """

    return int(Chem.GetFormalCharge(parse_smiles(smiles))), 1


def species_identity_from_smiles(
    smiles: str,
    *,
    charge: int | None,
    multiplicity: int | None,
) -> SpeciesIdentity:
    """Species level for any valid SMILES; the electronic state must be stated (or be ``None``)."""

    return species_identity(
        canonical_smiles(smiles), charge=charge, multiplicity=multiplicity
    )


def build_species(
    smiles: str,
    role: str,
    *,
    charge: int | None,
    multiplicity: int | None,
    atom_maps: Iterable[int | None] | None = None,
    activation_mode: str = "DIRECT",
    precursor_ids: Iterable[str] = (),
    source_rows: Iterable[str] = (),
    extras: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``Species`` payload of RPH-P Minimal from a SMILES.

    ``atom_maps`` are the external 1-based map numbers in the species'
    canonical atom order; omit them for species outside the projected core.
    ``charge=None`` / ``multiplicity=None`` mean "not declared": the field
    stays ``None`` and the derived ``species_id`` carries that null identity
    (design section 6.5, rule A4).  A declared charge must agree with the
    SMILES' formal charge; a declared multiplicity must be ``>= 1``.

    Unlike ``minimal/molecule.py::build_species`` this function never infers a
    state (see :func:`infer_species_state`) and does not run the contract-layer
    vocabulary checks of ``models.validate_species`` (role / activation-mode
    vocabularies belong to the contracts kernel).
    """

    molecule = parse_smiles(smiles)
    canonical = Chem.MolToSmiles(molecule, isomericSmiles=True)
    structure_charge = int(Chem.GetFormalCharge(molecule))
    charge_value = _declared_identity_int(
        charge, label=f"build_species({canonical}).declared_charge"
    )
    if charge_value is not None and int(charge_value) != structure_charge:
        raise ContractError(
            f"build_species({canonical}): declared charge {charge_value} does not match "
            f"the structure formal charge {structure_charge}"
        )
    multiplicity_value = _declared_identity_int(
        multiplicity, label=f"build_species({canonical}).declared_multiplicity"
    )
    if multiplicity_value is not None and int(multiplicity_value) < 1:
        raise ContractError(
            f"build_species({canonical}): declared multiplicity must be >= 1, "
            f"got {multiplicity_value}"
        )
    identity = {
        "smiles": canonical,
        "charge": charge_value,
        "multiplicity": multiplicity_value,
    }
    species_id = stable_id("sp", identity)
    maps: list[int | None]
    if atom_maps is None:
        maps = [None] * molecule.GetNumAtoms()
    else:
        maps = [None if item is None else int(item) for item in atom_maps]
        if len(maps) != molecule.GetNumAtoms():
            raise ContractError(
                f"build_species({canonical}): {len(maps)} atom maps for "
                f"{molecule.GetNumAtoms()} atoms"
            )
        seen: set[int] = set()
        for number in maps:
            if number is None:
                continue
            if number in seen:
                raise ContractError(
                    f"species {canonical} has duplicate atom-map number {number}"
                )
            seen.add(number)
    payload = {
        "species_id": species_id,
        "role": str(role),
        "smiles": canonical,
        "formula": rdMolDescriptors.CalcMolFormula(molecule),
        "charge": charge_value,
        "multiplicity": multiplicity_value,
        "stereo_defined": is_stereo_defined(canonical),
        "activation_mode": str(activation_mode),
        "atom_uids": [str(atom_uid(species_id, index)) for index in range(molecule.GetNumAtoms())],
        "atom_maps": maps,
        "precursor_ids": [str(item) for item in precursor_ids],
        "source_rows": [str(item) for item in source_rows],
        "extras": dict(extras or {}),
    }
    return payload


def _species_sequence(reactant_species: Any) -> list[Mapping[str, Any]]:
    """Coerce one species or a sequence of species to a non-empty list."""

    if isinstance(reactant_species, Mapping):
        return [reactant_species]
    if isinstance(reactant_species, (str, bytes)):
        raise ContractError(
            "reactant_species must be a species mapping or a sequence of species mappings"
        )
    try:
        items = list(reactant_species or [])
    except TypeError:
        raise ContractError(
            "reactant_species must be a species mapping or a sequence of species mappings"
        ) from None
    if not items:
        raise ContractError("at least one reactant species is required")
    species: list[Mapping[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ContractError(f"reactant_species[{index}] is not a species mapping")
        species.append(item)
    return species


def assign_external_maps(
    species: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    start: int = 1,
) -> list[int] | list[list[int]]:
    """Assign 1-based external atom-map numbers over species in the given order.

    A single species mapping returns a flat list; a sequence returns one list
    per species.  Numbers are allocated consecutively in the species' canonical
    SMILES parse order, so the result is invariant to input atom renumbering.
    """

    single = isinstance(species, Mapping)
    species_list = [species] if single else _species_sequence(species)
    counter = int(start)
    assigned: list[list[int]] = []
    for item in species_list:
        heavy = atom_count(str(item["smiles"]))
        numbers = list(range(counter, counter + heavy))
        counter += heavy
        assigned.append(numbers)
    return assigned[0] if single else assigned


@dataclass(frozen=True)
class SourceAlignment:
    """Result of aligning a source SMILES onto its re-parsed canonical order.

    ``canonical_to_source[c]`` is the position, in the *source* SMILES, of the
    atom at position ``c`` of the canonical, map-stripped SMILES.  ``match_count`` is the
    number of graph isomorphisms found; it is ``1`` when the source order is
    unambiguous and larger when the molecule has automorphisms (any one
    isomorphism is a valid, reversible mapping; the first is returned).
    """

    canonical_to_source: tuple[int, ...]
    match_count: int


def canonical_to_source_permutation(source_smiles: str) -> SourceAlignment:
    """Permutation between the re-parsed canonical order and the source file order.

    This is the RDKit step of the AtomUID ruling (``acp_chem_core.atom_uid``):
    it feeds :func:`acp_chem_core.atom_uid.atom_order`.  The graph isomorphism
    is found with the same substructure-match idiom that
    ``minimal/molecule.py::align_atom_maps`` uses (chirality first, then
    without).

    The target order is the canonical order of the **map-stripped** species
    SMILES (what ``Species.smiles`` is).  That distinction matters: RDKit orders
    the atoms of a *mapped* SMILES by atom-map number, so the "canonical"
    order of a mapped molecule is its map-number order, which is one more
    presentation order and not the identity order.
    """

    source = parse_smiles(source_smiles)
    target = parse_smiles(unmapped_canonical_smiles(source))
    matches: list[tuple[int, ...]] = []
    for use_chirality in (True, False):
        matches = list(
            target.GetSubstructMatches(
                source, uniquify=False, useChirality=use_chirality
            )
        )
        if matches:
            break
    if not matches:
        raise ContractError(
            "cannot align the source SMILES onto its canonical order: "
            "no graph isomorphism"
        )
    return SourceAlignment(
        canonical_to_source=invert_permutation(matches[0]),
        match_count=len(matches),
    )


def align_atom_maps(mapped_mol: Chem.Mol, smiles: str) -> list[int]:
    """Align a mapped product mol to the parse order of its canonical SMILES.

    Returns the external 1-based map numbers in the canonical SMILES order.
    """

    query_maps = [int(atom.GetAtomMapNum()) for atom in mapped_mol.GetAtoms()]
    if any(number <= 0 for number in query_maps):
        raise ContractError(
            "cannot align atom maps: the product molecule carries incomplete external maps"
        )
    plain = Chem.Mol(mapped_mol)
    for atom in plain.GetAtoms():
        atom.SetAtomMapNum(0)
    Chem.SanitizeMol(plain)
    canonical = Chem.MolToSmiles(plain, isomericSmiles=True)
    target = parse_smiles(smiles)
    if target.GetNumAtoms() != mapped_mol.GetNumAtoms():
        raise ContractError(
            f"cannot align atom maps: {target.GetNumAtoms()} product atoms for "
            f"{mapped_mol.GetNumAtoms()} mapped atoms"
        )
    matches: list[tuple[int, ...]] = []
    for use_chirality in (True, False):
        matches = list(
            target.GetSubstructMatches(
                Chem.Mol(mapped_mol), uniquify=False, useChirality=use_chirality
            )
        )
        if matches:
            break
    if not matches:
        raise ContractError(
            f"cannot align atom maps: no graph isomorphism between the product and {canonical!r}"
        )
    aligned = [0] * target.GetNumAtoms()
    for query_index, target_index in enumerate(matches[0]):
        aligned[target_index] = query_maps[query_index]
    if any(number <= 0 for number in aligned) or len(set(aligned)) != len(aligned):
        raise ContractError("cannot align atom maps: the mapping is not bijective")
    return aligned
