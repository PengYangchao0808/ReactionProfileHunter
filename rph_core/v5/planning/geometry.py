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
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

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


def _relaxed_nitrogen_copy(molecule: Chem.Mol) -> Chem.Mol | None:
    """Copy of ``molecule`` with tetrahedral nitrogen chirality unset.

    Fused polycyclic products can be infeasible under RDKit's chirality
    enforcement when a ring nitrogen carries an explicit stereocentre (the
    nitrone-derived N in a 5-ring, for instance).  Such a nitrogen is pyramidal
    but flips freely, so relaxing only that tag -- while every carbon
    stereocentre stays enforced -- makes the embedding feasible without
    changing the chemistry the pipeline cares about.  Returns ``None`` when the
    molecule has no tetrahedral nitrogen stereocentre to relax.
    """

    copy = Chem.Mol(molecule)
    changed = False
    for atom in copy.GetAtoms():
        if atom.GetAtomicNum() == 7 and atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
            atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
            changed = True
    return copy if changed else None


def _embed_molecule(molecule: Chem.Mol, *, seed: int) -> Chem.Mol:
    """Return ``molecule`` with explicit hydrogens and a 3D conformer."""

    mol = Chem.AddHs(molecule)
    params = AllChem.ETKDGv3()
    params.randomSeed = int(seed)
    if AllChem.EmbedMolecule(mol, params) != 0:
        # Fall back to random coordinates for awkward charged/radical species.
        params.useRandomCoords = True
        params.ignoreSmoothingFailures = True
        if AllChem.EmbedMolecule(mol, params) != 0:
            relaxed = _relaxed_nitrogen_copy(molecule)
            if relaxed is not None:
                mol = Chem.AddHs(relaxed)
                relaxed_params = AllChem.ETKDGv3()
                relaxed_params.randomSeed = int(seed)
                relaxed_params.useRandomCoords = True
                relaxed_params.ignoreSmoothingFailures = True
                if AllChem.EmbedMolecule(mol, relaxed_params) == 0:
                    logger.info(
                        "embedded %s with tetrahedral nitrogen chirality relaxed",
                        Chem.MolToSmiles(molecule),
                    )
                else:
                    raise GeometryError(f"RDKit could not embed {Chem.MolToSmiles(molecule)}")
            else:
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


# -- small vector helpers (numpy-free: this module stays import-light) -------
Vector = Sequence[float]
Matrix = Sequence[Sequence[float]]


def _vec_sub(a: Vector, b: Vector) -> list[float]:
    return [float(a[0]) - float(b[0]), float(a[1]) - float(b[1]), float(a[2]) - float(b[2])]


def _vec_add(a: Vector, b: Vector) -> list[float]:
    return [float(a[0]) + float(b[0]), float(a[1]) + float(b[1]), float(a[2]) + float(b[2])]


def _vec_scale(a: Vector, factor: float) -> list[float]:
    return [float(a[0]) * factor, float(a[1]) * factor, float(a[2]) * factor]


def _dot(a: Vector, b: Vector) -> float:
    return sum(float(x) * float(y) for x, y in zip(a, b))


def _cross(a: Vector, b: Vector) -> list[float]:
    return [
        float(a[1]) * float(b[2]) - float(a[2]) * float(b[1]),
        float(a[2]) * float(b[0]) - float(a[0]) * float(b[2]),
        float(a[0]) * float(b[1]) - float(a[1]) * float(b[0]),
    ]


def _norm(a: Vector) -> float:
    return math.sqrt(max(_dot(a, a), 0.0))


def _unit(a: Vector, *, fallback: Vector = (1.0, 0.0, 0.0)) -> list[float]:
    length = _norm(a)
    if length <= 1e-9:
        return [float(value) for value in fallback]
    return [float(value) / length for value in a]


def _mat_vec(matrix: Matrix, vector: Vector) -> list[float]:
    return [
        sum(float(matrix[row][column]) * float(vector[column]) for column in range(3))
        for row in range(3)
    ]


def _rotation_matrix(axis: Vector, angle: float) -> list[list[float]]:
    """Rodrigues rotation about ``axis`` (right-handed, radians)."""

    x, y, z = _unit(axis)
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    one_c = 1.0 - cos_a
    return [
        [cos_a + x * x * one_c, x * y * one_c - z * sin_a, x * z * one_c + y * sin_a],
        [y * x * one_c + z * sin_a, cos_a + y * y * one_c, y * z * one_c - x * sin_a],
        [z * x * one_c - y * sin_a, z * y * one_c + x * sin_a, cos_a + z * z * one_c],
    ]


def _rotation_between(source: Vector, target: Vector) -> list[list[float]]:
    """Smallest rotation taking the direction ``source`` onto ``target``."""

    start = _unit(source)
    end = _unit(target)
    cosine = max(-1.0, min(1.0, _dot(start, end)))
    if cosine >= 1.0 - 1e-9:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    if cosine <= -1.0 + 1e-9:
        guide = (1.0, 0.0, 0.0) if abs(start[0]) < 0.9 else (0.0, 1.0, 0.0)
        return _rotation_matrix(_cross(start, guide), math.pi)
    return _rotation_matrix(_cross(start, end), math.acos(cosine))


def _parse_xyz(text: str) -> tuple[list[str], list[list[float]]]:
    lines = str(text or "").strip().splitlines()
    if len(lines) < 2:
        return [], []
    count = int(lines[0])
    rows = [line.split() for line in lines[2 : 2 + count]]
    symbols = [row[0] for row in rows]
    coords = [[float(value) for value in row[1:4]] for row in rows]
    return symbols, coords


def _xyz_text(symbols: Sequence[str], coords: Sequence[Vector], comment: str) -> str:
    body = "\n".join(
        f"{symbol:<2s} {coords[index][0]:12.6f} {coords[index][1]:12.6f} {coords[index][2]:12.6f}"
        for index, symbol in enumerate(symbols)
    )
    return f"{len(symbols)}\n{comment}\n{body}\n"


def _min_interfragment_distance(
    coords_a: Sequence[Vector],
    heavy_a: int,
    coords_b: Sequence[Vector],
    heavy_b: int,
) -> float:
    best = float("inf")
    for left in range(heavy_a):
        for right in range(heavy_b):
            distance = _norm(_vec_sub(coords_a[left], coords_b[right]))
            if distance < best:
                best = distance
    return best


def embed_multi_species(
    mapped_smiles: Sequence[str],
    forming_pairs: Sequence[Sequence[int]] = (),
    *,
    seed: int = DEFAULT_SEED,
    target_distance: float = 3.4,
) -> EmbeddedGeometry:
    """Embed the reactants of a bimolecular step and place them for a scan.

    A plain ``embed_species("A.B")`` lets RDKit embed the disconnected fragments
    wherever the ETKDG attempt lands; on real substrates that can be a heavy-atom
    clash of a few tenths of an angstrom, which no SCF can start from and which
    makes a relaxed scan meaningless.  This builder instead embeds every
    reactant separately and places the partner as a *ladder*: the two forming
    bond pairs are made parallel, both at ``target_distance``, with the azimuth
    chosen (deterministically, 10 degree grid) to maximise the closest
    inter-fragment contact.

    Falls back to the historical dot-embed whenever the inputs do not describe a
    two-fragment step with at least two resolvable cross-fragment bonds.
    """

    smiles = [str(item or "").strip() for item in mapped_smiles]
    smiles = [item for item in smiles if item]
    fallback_smiles = ".".join(smiles)
    if len(smiles) < 2:
        raise GeometryError("embed_multi_species needs at least two reactants")

    fragments: list[dict[str, Any]] = []
    for item in smiles:
        molecule = Chem.MolFromSmiles(item)
        if molecule is None:
            return embed_species(fallback_smiles, seed=seed)
        heavy = Chem.RemoveHs(molecule)
        try:
            embedded = _embed_molecule(heavy, seed=seed)
        except GeometryError:
            return embed_species(fallback_smiles, seed=seed)
        symbols, coords = _parse_xyz(Chem.MolToXYZBlock(embedded))
        fragments.append(
            {
                "symbols": symbols,
                "coords": coords,
                "maps": _map_to_heavy_index(heavy),
                "heavy": heavy.GetNumAtoms(),
            }
        )

    if len(fragments) != 2:
        # The ladder placement is derived for exactly two partners; anything
        # else keeps the historical behaviour instead of guessing.
        return embed_species(fallback_smiles, seed=seed)

    fragment_a, fragment_b = fragments
    maps_a = fragment_a["maps"]
    maps_b = fragment_b["maps"]
    pairs: list[tuple[int, int]] = []
    for pair in forming_pairs:
        try:
            left, right = int(pair[0]), int(pair[1])
        except (TypeError, ValueError, IndexError):
            continue
        if left in maps_a and right in maps_b:
            candidate = (left, right)
        elif right in maps_a and left in maps_b:
            candidate = (right, left)
        else:
            continue
        if candidate not in pairs:
            pairs.append(candidate)
    if len(pairs) < 2:
        return embed_species(fallback_smiles, seed=seed)

    (a1, b1), (a2, b2) = pairs[0], pairs[1]
    coords_a = [list(point) for point in fragment_a["coords"]]
    coords_b = [list(point) for point in fragment_b["coords"]]
    index_a1, index_a2 = int(maps_a[a1]), int(maps_a[a2])
    index_b1, index_b2 = int(maps_b[b1]), int(maps_b[b2])

    anchor_1 = coords_a[index_a1]
    anchor_2 = coords_a[index_a2]
    axis = _unit(_vec_sub(anchor_2, anchor_1))
    span_a = _norm(_vec_sub(anchor_2, anchor_1))
    span_b = _norm(_vec_sub(coords_b[index_b2], coords_b[index_b1]))
    if span_a <= 1e-6 or span_b <= 1e-6:
        return embed_species(fallback_smiles, seed=seed)
    midpoint_a = _vec_scale(_vec_add(anchor_1, anchor_2), 0.5)
    guide = (0.0, 0.0, 1.0) if abs(axis[2]) < 0.9 else (1.0, 0.0, 0.0)
    normal_1 = _unit(_cross(axis, guide))
    normal_2 = _cross(axis, normal_1)

    rotation = _rotation_between(_vec_sub(coords_b[index_b2], coords_b[index_b1]), axis)
    rotated = [_mat_vec(rotation, point) for point in coords_b]
    # Keep the b1 end on the a1 end of the ladder: a 180 degree turn about a
    # normal is a rigid motion, so the internal fragment geometry is preserved.
    if _dot(_vec_sub(rotated[index_b2], rotated[index_b1]), axis) < 0.0:
        flip = _rotation_matrix(normal_1, math.pi)
        rotated = [_mat_vec(flip, point) for point in rotated]
    midpoint_b = _vec_scale(_vec_add(rotated[index_b1], rotated[index_b2]), 0.5)
    rotated = [_vec_sub(point, midpoint_b) for point in rotated]

    offset = (span_a - span_b) / 2.0
    height_sq = target_distance * target_distance - offset * offset
    height = math.sqrt(height_sq) if height_sq > 0.25 else 0.5

    best: tuple[float, list[list[float]]] | None = None
    for degrees in range(0, 360, 10):
        theta = math.radians(degrees)
        direction = _vec_add(
            _vec_scale(normal_1, math.cos(theta)), _vec_scale(normal_2, math.sin(theta))
        )
        target_midpoint = _vec_add(midpoint_a, _vec_scale(direction, height))
        placed = [_vec_add(point, target_midpoint) for point in rotated]
        clearance = _min_interfragment_distance(
            coords_a, int(fragment_a["heavy"]), placed, int(fragment_b["heavy"])
        )
        if best is None or clearance > best[0]:
            best = (clearance, placed)
    placed = best[1] if best is not None else rotated

    combined_coords = coords_a + [list(point) for point in placed]
    symbols = list(fragment_a["symbols"]) + list(fragment_b["symbols"])
    map_table: dict[int, int] = {int(number): int(index) for number, index in maps_a.items()}
    shift = len(coords_a)
    for number, index in maps_b.items():
        map_table[int(number)] = shift + int(index)
    return EmbeddedGeometry(
        xyz_text=_xyz_text(symbols, combined_coords, f"bimolecular complex ({fallback_smiles})"),
        map_to_xyz=map_table,
        heavy_atom_count=int(fragment_a["heavy"]) + int(fragment_b["heavy"]),
        smiles=fallback_smiles,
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
    "embed_multi_species",
    "embed_species",
    "linear_interpolation_guess",
    "write_xyz",
    "xyz_atom_count",
]
