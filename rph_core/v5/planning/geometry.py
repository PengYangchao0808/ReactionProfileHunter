"""Initial-geometry provider for the V5 real executor.

This is the V5 counterpart of the V4 ``[4+3]`` geometry chain: the old workflow
went mapped-SMILES -> curated 3D structure -> map-space / SMILES-space / XYZ-space
index resolution (:mod:`rph_core.utils.atom_mapping`).  V5 carries the same
three index spaces in :class:`rph_core.v5.mechanism.models.BondEdit`, so the
executor needs a provider that

* builds a starting 3D structure for a mapped species (RDKit ETKDG + MMFF/UFF),
* keeps **heavy-atom order identical to the mapped SMILES**, so
  ``map_number -> xyz index`` resolution is a pure lookup, and
* proposes a transition-state starting geometry for an intramolecular or
  bimolecular step from the mapped reactant(s) and mapped product
  (linear-interpolation guess, the cheapest thing that OptTS can refine).

Everything here is deterministic (fixed embedding seed) and local: no QC is
launched.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import AllChem, rdMolAlign
from rdkit.Geometry import Point3D

logger = logging.getLogger(__name__)

#: Fixed embedding seed: the same species always starts from the same conformer.
DEFAULT_SEED = 0xC0FFEE


class GeometryError(RuntimeError):
    """Raised when a starting geometry cannot be built."""


@dataclass(frozen=True)
class EmbeddedGeometry:
    """A 3D structure plus its map-number -> XYZ index resolution."""

    xyz_text: str
    map_to_xyz: Mapping[int, int]
    heavy_atom_count: int
    smiles: str

    def atom_count(self) -> int:
        return int(self.xyz_text.splitlines()[0]) if self.xyz_text else 0


def _embed_molecule(molecule: Chem.Mol, *, seed: int) -> Chem.Mol:
    """Return ``molecule`` with explicit hydrogens and a 3D conformer."""

    mol = Chem.AddHs(molecule)
    params = AllChem.ETKDGv3()
    params.randomSeed = int(seed)
    if AllChem.EmbedMolecule(mol, params) != 0:
        # Fall back to random coordinates for awkward charged/radical species.
        params.useRandomCoords = True
        if AllChem.EmbedMolecule(mol, params) != 0:
            raise GeometryError(f"RDKit could not embed {Chem.MolToSmiles(molecule)}")
    try:
        AllChem.MMFFOptimizeMolecule(mol, maxIters=2000)
    except Exception:  # pragma: no cover - MMFF lacks parameters for some elements
        try:
            AllChem.UFFOptimizeMolecule(mol, maxIters=2000)
        except Exception:
            logger.debug("no force field optimisation available for the embedded molecule")
    return mol


def _map_to_heavy_index(molecule: Chem.Mol) -> dict[int, int]:
    """``{atom_map_number: heavy-atom index}`` in the mapped molecule order."""

    table: dict[int, int] = {}
    for index, atom in enumerate(molecule.GetAtoms()):
        if atom.GetAtomicNum() == 1:
            continue
        number = int(atom.GetAtomMapNum())
        if number > 0:
            table[number] = index
    return table


def embed_species(mapped_smiles: str, *, seed: int = DEFAULT_SEED) -> EmbeddedGeometry:
    """Build a deterministic 3D structure for one mapped species.

    The returned XYZ keeps the heavy-atom order of ``mapped_smiles`` (RDKit's
    ``AddHs`` appends the hydrogens), so ``map_to_xyz`` is simply the atom's
    position in the mapped molecule.
    """

    molecule = Chem.MolFromSmiles(str(mapped_smiles or "").strip())
    if molecule is None:
        raise GeometryError(f"invalid mapped SMILES: {mapped_smiles!r}")
    heavy = Chem.RemoveHs(molecule)
    embedded = _embed_molecule(heavy, seed=seed)
    # AddHs(molecule) appends H in a fixed order after the heavy atoms, which
    # is exactly the order of ``heavy``; the map table indexes heavy atoms.
    map_table = _map_to_heavy_index(heavy)
    return EmbeddedGeometry(
        xyz_text=Chem.MolToXYZBlock(embedded),
        map_to_xyz=map_table,
        heavy_atom_count=heavy.GetNumAtoms(),
        smiles=str(mapped_smiles),
    )


def write_xyz(text: str, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return path


def _combine(molecules: Sequence[Chem.Mol]) -> Chem.Mol:
    combined = molecules[0]
    for extra in molecules[1:]:
        combined = Chem.CombineMols(combined, extra)
    return combined


def linear_interpolation_guess(
    reactant_smiles: str | Sequence[str],
    product_smiles: str,
    *,
    t: float = 0.5,
    seed: int = DEFAULT_SEED,
) -> EmbeddedGeometry:
    """Linear-interpolation transition-state guess between two mapped isomers.

    Reactant and product must describe the same heavy-atom composition (a
    cycloaddition step is an isomerisation).  The product is aligned onto the
    reactant through the shared atom-map numbers, then the heavy-atom
    coordinates are blended; hydrogens are re-added with coordinates afterwards.

    ``t=0`` is the reactant geometry, ``t=1`` the product geometry; ``t=0.5`` is
    the usual starting guess for a concerted cycloaddition.
    """

    reactant_list = (
        [part for part in str(reactant_smiles).split(".") if part]
        if isinstance(reactant_smiles, str)
        else [str(item) for item in reactant_smiles]
    )
    reactant_mols = [Chem.MolFromSmiles(item) for item in reactant_list]
    product_mol = Chem.MolFromSmiles(str(product_smiles))
    if any(molecule is None for molecule in reactant_mols) or product_mol is None:
        raise GeometryError("invalid mapped SMILES for the TS guess")

    reactant = Chem.RemoveHs(_combine([molecule for molecule in reactant_mols if molecule is not None]))
    product = Chem.RemoveHs(product_mol)
    if reactant.GetNumAtoms() != product.GetNumAtoms():
        raise GeometryError(
            "reactant and product heavy-atom counts differ; cannot interpolate "
            f"({reactant.GetNumAtoms()} vs {product.GetNumAtoms()})"
        )

    reactant = _embed_molecule(reactant, seed=seed)
    product = _embed_molecule(product, seed=seed + 1)
    reactant = Chem.RemoveHs(reactant)
    product = Chem.RemoveHs(product)

    reactant_index = _map_to_heavy_index(reactant)
    product_index = _map_to_heavy_index(product)
    shared = sorted(set(reactant_index) & set(product_index))
    if len(shared) != reactant.GetNumAtoms():
        raise GeometryError("atom-map numbers are not shared by reactant and product")

    atom_map = [(product_index[number], reactant_index[number]) for number in shared]
    try:
        rdMolAlign.AlignMol(product, reactant, atomMap=atom_map)
    except Exception as exc:  # pragma: no cover - alignment failure is rare
        raise GeometryError(f"could not align product onto reactant: {exc}") from exc

    blended = Chem.Conformer(reactant.GetNumAtoms())
    reactant_conf = reactant.GetConformer()
    product_conf = product.GetConformer()
    # Blend *the same atom*, i.e. through the shared map number, not through
    # the raw position index (the two SMILES orders differ).
    for number in shared:
        reactant_position = reactant_conf.GetAtomPosition(reactant_index[number])
        product_position = product_conf.GetAtomPosition(product_index[number])
        blended.SetAtomPosition(
            reactant_index[number],
            Point3D(
                (1.0 - t) * reactant_position.x + t * product_position.x,
                (1.0 - t) * reactant_position.y + t * product_position.y,
                (1.0 - t) * reactant_position.z + t * product_position.z,
            ),
        )
    template = Chem.Mol(reactant)
    template.RemoveAllConformers()
    template.AddConformer(blended, assignId=True)
    with_hydrogens = Chem.AddHs(template, addCoords=True)
    return EmbeddedGeometry(
        xyz_text=Chem.MolToXYZBlock(with_hydrogens),
        map_to_xyz=reactant_index,
        heavy_atom_count=reactant.GetNumAtoms(),
        smiles=f"LST({'.'.join(reactant_list)}>>{product_smiles})",
    )


def xyz_atom_count(path: Path) -> int:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return int(lines[0]) if lines else 0


__all__ = [
    "DEFAULT_SEED",
    "EmbeddedGeometry",
    "GeometryError",
    "embed_species",
    "linear_interpolation_guess",
    "write_xyz",
    "xyz_atom_count",
]
