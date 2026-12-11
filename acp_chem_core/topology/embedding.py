"""Deterministic 3D starting geometries (RDKit ETKDG) and map-number -> XYZ order.

Moved from ``rph_core/v5/planning/geometry.py``:

* ``DEFAULT_SEED``, ``GeometryError``, ``EmbeddedGeometry``, ``_embed_molecule``,
  ``map_to_heavy_index`` (there: ``_map_to_heavy_index``), ``embed_species``,
  ``_combine`` and ``linear_interpolation_guess`` -- verbatim, with fixed seeds,
  so the returned XYZ blocks are byte-identical with the existing provider.

Not moved (file IO belongs to the qc-io kernel): ``write_xyz`` and
``xyz_atom_count``.

Atom order of an embedded species: **heavy atoms keep the order of the mapped
SMILES** and ``Chem.AddHs`` appends the hydrogens after them.  For the AtomUID
ruling that means ``source_to_xyz = (0, 1, ..., n_heavy - 1)`` for the heavy
atoms and XYZ lines ``>= n_heavy`` are hydrogens without a source position.

One documented difference: the original logged a debug message when no force
field was available; a kernel does not log, so the message is not emitted (it
never affected the returned geometry).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from acp_chem_core.topology._rdkit import AllChem, Chem, Point3D, rdMolAlign

__all__ = [
    "DEFAULT_SEED",
    "EmbeddedGeometry",
    "GeometryError",
    "embed_species",
    "linear_interpolation_guess",
    "map_to_heavy_index",
]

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
            pass
    return mol


def map_to_heavy_index(molecule: Chem.Mol) -> dict[int, int]:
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
    map_table = map_to_heavy_index(heavy)
    return EmbeddedGeometry(
        xyz_text=Chem.MolToXYZBlock(embedded),
        map_to_xyz=map_table,
        heavy_atom_count=heavy.GetNumAtoms(),
        smiles=str(mapped_smiles),
    )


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

    reactant_index = map_to_heavy_index(reactant)
    product_index = map_to_heavy_index(product)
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
