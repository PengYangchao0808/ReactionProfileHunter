"""RDKit helpers shared by every RPH-P Minimal tool.

The Wave-0 contract freezes the *identity conventions* here so that the
inspection/recovery, reaction-centre, compilation and audit workstreams all
build the same :class:`~rph_core.v5.mechanism.minimal.models.Species` payloads:

* ``Species.smiles`` is the RDKit **canonical isomeric SMILES**;
* ``atom_index == i`` labels the atom at position ``i`` of parsing that
  canonical SMILES (so input SMILES atom order never leaks into ``AtomUID``);
* ``species_id`` is derived from canonical SMILES + charge + multiplicity only;
* external atom-map numbers are 1-based and live in ``Species.atom_maps`` in the
  same canonical order (``None`` when a species is not projected).

The reaction-centre executor extends this module with matching/replay/product
construction; the functions frozen here must keep their signatures.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models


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
    """Return the canonical isomeric SMILES of ``smiles``."""

    return Chem.MolToSmiles(parse_smiles(smiles), isomericSmiles=True)


def strip_atom_maps(molecule: Chem.Mol) -> str:
    """Return the canonical isomeric SMILES with all atom maps erased."""

    editable = Chem.RWMol(molecule)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    plain = editable.GetMol()
    Chem.SanitizeMol(plain)
    return Chem.MolToSmiles(plain, isomericSmiles=True)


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


def build_species(
    smiles: str,
    role: str,
    *,
    atom_maps: Iterable[int | None] | None = None,
    activation_mode: str = "DIRECT",
    precursor_ids: Iterable[str] = (),
    source_rows: Iterable[str] = (),
    extras: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a validated ``Species`` payload from a SMILES.

    ``atom_maps`` are the external 1-based map numbers in the species'
    canonical atom order; omit them for species outside the projected core.
    """

    molecule = parse_smiles(smiles)
    canonical = Chem.MolToSmiles(molecule, isomericSmiles=True)
    charge = int(Chem.GetFormalCharge(molecule))
    identity = {
        "smiles": canonical,
        "charge": charge,
        "multiplicity": 1,
    }
    species_id = models.make_id("sp", identity)
    maps: list[int | None]
    if atom_maps is None:
        maps = [None] * molecule.GetNumAtoms()
    else:
        maps = [None if item is None else int(item) for item in atom_maps]
        if len(maps) != molecule.GetNumAtoms():
            raise contracts.ContractError(
                f"build_species({canonical}): {len(maps)} atom maps for "
                f"{molecule.GetNumAtoms()} atoms"
            )
    payload = {
        "species_id": species_id,
        "role": str(role),
        "smiles": canonical,
        "formula": rdMolDescriptors.CalcMolFormula(molecule),
        "charge": charge,
        "multiplicity": 1,
        "stereo_defined": is_stereo_defined(canonical),
        "activation_mode": str(activation_mode),
        "atom_uids": [str(models.atom_uid(species_id, index)) for index in range(molecule.GetNumAtoms())],
        "atom_maps": maps,
        "precursor_ids": [str(item) for item in precursor_ids],
        "source_rows": [str(item) for item in source_rows],
        "extras": dict(extras or {}),
    }
    models.validate_species(payload, label=f"species {canonical}")
    return payload


def species_mol(species: Mapping[str, Any]) -> Chem.Mol:
    """Return a copy of the species molecule with external atom maps applied."""

    molecule = parse_smiles(str(species["smiles"]))
    atom_maps = list(species.get("atom_maps") or [])
    if not atom_maps:
        return molecule
    if len(atom_maps) != molecule.GetNumAtoms():
        raise contracts.ContractError(
            f"species {species.get('species_id')!r}: atom_maps length mismatch"
        )
    if any(map_number is not None for map_number in atom_maps):
        for atom, map_number in zip(molecule.GetAtoms(), atom_maps, strict=True):
            if map_number is not None:
                atom.SetAtomMapNum(int(map_number))
    return molecule


def mapped_smiles(species: Mapping[str, Any]) -> str | None:
    """Mapped canonical SMILES for a species with complete external maps."""

    atom_maps = list(species.get("atom_maps") or [])
    if not atom_maps or any(item is None for item in atom_maps):
        return None
    return Chem.MolToSmiles(species_mol(species), isomericSmiles=True)


def species_element_counts(species: Mapping[str, Any]) -> dict[str, int]:
    return atom_counts(str(species["smiles"]))


__all__ = [
    "atom_count",
    "atom_counts",
    "build_species",
    "canonical_smiles",
    "formal_charge",
    "is_stereo_defined",
    "mapped_smiles",
    "molecule_formula",
    "parse_smiles",
    "species_element_counts",
    "species_mol",
    "strip_atom_maps",
]
