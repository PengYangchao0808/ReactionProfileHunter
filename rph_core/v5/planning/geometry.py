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

The geometry construction itself lives in :mod:`acp_chem_core.topology.embedding`
(single implementation since 2026-12-10).  This module re-exports it under the
names the executor uses, keeps the two file helpers, and keeps raising its own
:class:`GeometryError` (a subclass of the kernel's, so either name catches it).
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

# thin re-export of acp_chem_core.topology.embedding (single implementation since 2026-12-10)
from acp_chem_core.topology.embedding import (
    DEFAULT_SEED as DEFAULT_SEED,
    EmbeddedGeometry as EmbeddedGeometry,
    GeometryError as _KernelGeometryError,
    embed_species as _kernel_embed_species,
    linear_interpolation_guess as _kernel_linear_interpolation_guess,
    map_to_heavy_index as _map_to_heavy_index,
)

__all__ = [
    "DEFAULT_SEED",
    "EmbeddedGeometry",
    "GeometryError",
    "embed_species",
    "linear_interpolation_guess",
    "write_xyz",
    "xyz_atom_count",
]


class GeometryError(_KernelGeometryError):
    """Raised when a starting geometry cannot be built."""


def embed_species(mapped_smiles: str, *, seed: int = DEFAULT_SEED) -> EmbeddedGeometry:
    """Build a deterministic 3D structure for one mapped species.

    The returned XYZ keeps the heavy-atom order of ``mapped_smiles`` (RDKit's
    ``AddHs`` appends the hydrogens), so ``map_to_xyz`` is simply the atom's
    position in the mapped molecule.
    """

    # thin re-export of acp_chem_core.topology.embedding (single implementation since 2026-12-10)
    try:
        return _kernel_embed_species(mapped_smiles, seed=seed)
    except _KernelGeometryError as exc:
        raise GeometryError(str(exc)) from None


def write_xyz(text: str, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return path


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

    # thin re-export of acp_chem_core.topology.embedding (single implementation since 2026-12-10)
    try:
        return _kernel_linear_interpolation_guess(
            reactant_smiles, product_smiles, t=t, seed=seed
        )
    except _KernelGeometryError as exc:
        raise GeometryError(str(exc)) from None


def xyz_atom_count(path: Path) -> int:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return int(lines[0]) if lines else 0
