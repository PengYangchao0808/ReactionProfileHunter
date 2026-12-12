"""Pure numpy geometry: distances, angles, RMSD, Kabsch superposition, mirroring.

Moved from ``rph_core/utils/geometry_tools.py`` (``GeometryUtils`` static
methods and the module function ``kabsch_rmsd``), with two additions that the
existing code only had inline: the explicit superposition transform and the
mirror.  No RDKit, no file IO.

Conventions
-----------
* Coordinates are ``(N, 3)`` arrays in Angstrom, points stored as rows.
* ``kabsch`` / ``kabsch_rmsd`` rotate ``mobile`` onto ``reference`` using the
  standard Kabsch algorithm exactly as ``geometry_tools.kabsch_rmsd`` does
  (``H = c1.T @ c2``, ``R = U @ Vt`` from ``svd(H)``), *without* permuting
  atoms: atom ``i`` of ``mobile`` corresponds to atom ``i`` of ``reference``.
* ``allow_reflection`` (default ``False``): when the unconstrained optimum is
  an improper transformation (``det(R) < 0``) the last right singular vector is
  flipped so the result is a proper rotation.  This is what the existing
  ``kabsch_rmsd`` always did, so the default is bit-identical with it.  With
  ``allow_reflection=True`` the improper optimum is kept (``reflected=True``).

Documented differences from the original (``kabsch_rmsd`` is verbatim)
--------------------------------------------------------------------
* ``kabsch_rmsd`` keeps *every* behaviour of the original, including the
  awkward ones: an empty ``(0, 3)`` input returns ``nan`` (with numpy's
  "Mean of empty slice" warnings), non-finite coordinates raise
  ``numpy.linalg.LinAlgError`` from the SVD, a plain ``list`` raises
  ``AttributeError`` and a non-``(N, 3)`` array such as ``(3, 4)`` is
  processed silently.
* ``kabsch`` (new) validates its input with :func:`as_coordinates` and raises
  ``ValueError`` for those cases instead, because it returns a transform a
  consumer applies to other coordinates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import numpy as np

__all__ = [
    "COVALENT_RADII",
    "Superposition",
    "angle",
    "as_coordinates",
    "bond_graph",
    "center",
    "centroid",
    "connected_components",
    "dihedral",
    "distance",
    "distance_matrix",
    "kabsch",
    "kabsch_rmsd",
    "mirror",
    "rmsd",
    "torsion_deg",
]


def as_coordinates(
    coordinates: Sequence[Sequence[float]] | np.ndarray,
    *,
    min_atoms: int | None = None,
) -> np.ndarray:
    """Return ``coordinates`` as a float ``(N, 3)`` array (``identity._as_coordinate_array``).

    ``min_atoms`` additionally rejects geometries with fewer atoms.
    """

    array = np.asarray(coordinates, dtype=float)
    if array.ndim != 2 or array.shape[1] != 3:
        raise ValueError("Coordinates must have shape (N, 3)")
    if min_atoms is not None and array.shape[0] < int(min_atoms):
        raise ValueError(
            f"Coordinates must contain at least {int(min_atoms)} atoms, got {array.shape[0]}"
        )
    return array


def distance(coords: np.ndarray, atom_i: int, atom_j: int) -> float:
    """Distance between two atoms (``GeometryUtils.calculate_distance``).

    Negative indices follow numpy semantics; an index ``>= N`` raises
    ``IndexError``.
    """

    if atom_i >= len(coords) or atom_j >= len(coords):
        raise IndexError(f"原子索引超出范围: {atom_i}, {atom_j}")

    vec = coords[atom_i] - coords[atom_j]
    return float(np.linalg.norm(vec))


def distance_matrix(coords: np.ndarray) -> np.ndarray:
    """All pairwise distances as an ``(N, N)`` matrix (``compute_distance_matrix``)."""

    diff = coords[:, None, :] - coords[None, :, :]
    return np.linalg.norm(diff, axis=2)


def angle(coords: np.ndarray, atom_i: int, atom_j: int, atom_k: int) -> float:
    """Bond angle i-j-k in degrees (``GeometryUtils.calculate_angle``)."""

    vec_ji = coords[atom_i] - coords[atom_j]
    vec_jk = coords[atom_k] - coords[atom_j]

    cosine = np.dot(vec_ji, vec_jk) / (
        np.linalg.norm(vec_ji) * np.linalg.norm(vec_jk)
    )

    cosine = np.clip(cosine, -1.0, 1.0)

    angle_rad = np.arccos(cosine)
    angle_deg = np.degrees(angle_rad)

    return float(angle_deg)


def dihedral(coords: np.ndarray, atom_i: int, atom_j: int, atom_k: int, atom_l: int) -> float:
    """Signed dihedral i-j-k-l in degrees (``GeometryUtils.calculate_dihedral``).

    Sign convention: negative when ``cross(cross(b1, b2), b2) . cross(b2, b3)``
    is negative.  It is **opposite in sign** to :func:`torsion_deg` (the
    convention of ``torsion_signature._dihedral``); the magnitudes agree.
    Three collinear atoms give ``nan`` (division by a zero norm), as before.
    """

    b1 = coords[atom_j] - coords[atom_i]
    b2 = coords[atom_k] - coords[atom_j]
    b3 = coords[atom_l] - coords[atom_k]

    n1 = np.cross(b1, b2)
    n2 = np.cross(b2, b3)

    cosine = np.dot(n1, n2) / (
        np.linalg.norm(n1) * np.linalg.norm(n2)
    )
    cosine = np.clip(cosine, -1.0, 1.0)

    angle_rad = np.arccos(cosine)
    angle_deg = np.degrees(angle_rad)

    m = np.cross(n1, b2)
    x = np.dot(m, n2)

    if x < 0:
        angle_deg = -angle_deg

    return float(angle_deg)


def torsion_deg(
    p0: Sequence[float],
    p1: Sequence[float],
    p2: Sequence[float],
    p3: Sequence[float],
) -> float:
    """Signed torsion p0-p1-p2-p3 in degrees (``torsion_signature._dihedral``).

    ``atan2`` formulation, range ``(-180, 180]``; the sign is opposite to
    :func:`dihedral`.  A zero middle bond length is guarded (``norm or 1.0``).
    """

    p0_array = np.asarray(p0, dtype=float)
    p1_array = np.asarray(p1, dtype=float)
    p2_array = np.asarray(p2, dtype=float)
    p3_array = np.asarray(p3, dtype=float)
    b0 = -(p1_array - p0_array)
    b1 = p2_array - p1_array
    b2 = p3_array - p2_array
    b1 /= np.linalg.norm(b1) or 1.0
    v = b0 - np.dot(b0, b1) * b1
    w = b2 - np.dot(b2, b1) * b1
    return math.degrees(math.atan2(np.dot(np.cross(b1, v), w), np.dot(v, w)))


def centroid(coords: np.ndarray) -> np.ndarray:
    """Geometric centre ``mean(coords, axis=0)`` (the inline centroid of ``kabsch_rmsd``)."""

    return np.mean(np.asarray(coords, dtype=float), axis=0)


def center(coords: np.ndarray) -> np.ndarray:
    """Translate ``coords`` so that its centroid is the origin."""

    array = np.asarray(coords, dtype=float)
    return array - array.mean(axis=0)


def rmsd(coords1: np.ndarray, coords2: np.ndarray) -> float:
    """Root-mean-square deviation without superposition (``GeometryUtils.calculate_rmsd``)."""

    if coords1.shape != coords2.shape:
        raise ValueError("坐标数组形状不匹配")

    diff = coords1 - coords2
    mse = np.mean(np.sum(diff**2, axis=1))
    rmsd = np.sqrt(mse)

    return float(rmsd)


@dataclass(frozen=True)
class Superposition:
    """Rigid transform that superposes ``mobile`` onto ``reference``.

    ``apply(coords)`` returns ``coords @ rotation.T + translation``.  For the
    mobile geometry itself that equals the Kabsch-aligned coordinates in the
    reference frame.  ``rotation`` has determinant +1 unless ``reflected`` is
    set (only possible with ``allow_reflection=True``).
    """

    rotation: np.ndarray
    translation: np.ndarray
    rmsd: float
    reflected: bool

    def apply(self, coords: Sequence[Sequence[float]] | np.ndarray) -> np.ndarray:
        return np.asarray(coords, dtype=float) @ self.rotation.T + self.translation


def kabsch(
    reference: Sequence[Sequence[float]] | np.ndarray,
    mobile: Sequence[Sequence[float]] | np.ndarray,
    *,
    allow_reflection: bool = False,
) -> Superposition:
    """Optimal rigid superposition of ``mobile`` onto ``reference``.

    Translations and the rotation are chosen to minimise the RMSD; the
    centroids are removed first.  With ``allow_reflection=False`` (default)
    the rotation is always proper, so the mirror image of a *chiral* geometry
    is not alignable (its RMSD stays large) while an *achiral* geometry still
    aligns onto its mirror image through a proper rotation.
    """

    ref = as_coordinates(reference, min_atoms=1)
    mob = as_coordinates(mobile, min_atoms=1)
    if ref.shape != mob.shape:
        raise ValueError(f"Shape mismatch: {ref.shape} vs {mob.shape}")

    c1 = ref - ref.mean(axis=0)
    c2 = mob - mob.mean(axis=0)

    cov = c1.T @ c2
    u, _, vt = np.linalg.svd(cov)
    rot = u @ vt
    reflected = False
    if np.linalg.det(rot) < 0:
        if allow_reflection:
            reflected = True
        else:
            vt[-1, :] *= -1
            rot = u @ vt

    aligned = c2 @ rot.T
    diff = c1 - aligned
    rmsd_value = float(np.sqrt(np.mean(np.sum(diff ** 2, axis=1))))
    translation = ref.mean(axis=0) - mob.mean(axis=0) @ rot.T
    return Superposition(
        rotation=rot, translation=translation, rmsd=rmsd_value, reflected=reflected
    )


def kabsch_rmsd(
    coords1: np.ndarray,
    coords2: np.ndarray,
    *,
    allow_reflection: bool = False,
) -> float:
    """Kabsch-aligned RMSD between two coordinate sets (``geometry_tools.kabsch_rmsd``).

    ``coords1`` is the reference, ``coords2`` is rotated onto it.  The body is
    the original one; the ``allow_reflection`` flag only guards the
    determinant correction the original always applied, so the default call is
    bit-identical with the existing function (see the module docstring for the
    awkward-input behaviour that is kept on purpose).
    """

    if coords1.shape != coords2.shape:
        raise ValueError(f"Shape mismatch: {coords1.shape} vs {coords2.shape}")

    c1 = coords1 - coords1.mean(axis=0)
    c2 = coords2 - coords2.mean(axis=0)

    cov = c1.T @ c2
    u, _, vt = np.linalg.svd(cov)
    rot = u @ vt
    if np.linalg.det(rot) < 0 and not allow_reflection:
        vt[-1, :] *= -1
        rot = u @ vt

    aligned = c2 @ rot.T
    diff = c1 - aligned
    return float(np.sqrt(np.mean(np.sum(diff ** 2, axis=1))))


def mirror(coords: Sequence[Sequence[float]] | np.ndarray, axis: int = 2) -> np.ndarray:
    """Reflect ``coords`` through the plane perpendicular to ``axis`` (0=x, 1=y, 2=z).

    The returned copy has the handedness of the geometry reversed
    (determinant -1); the input is not modified.  There was no previous helper:
    the mirrored geometries used by the tests were built inline.
    """

    if axis not in (0, 1, 2):
        raise ValueError(f"axis must be 0, 1 or 2, got {axis!r}")
    array = np.array(as_coordinates(coords), copy=True)
    array[:, axis] *= -1.0
    return array


# ---------------------------------------------------------------------------
# bond perception from coordinates  (rph_core/utils/molecular_graph.py, verbatim)
# ---------------------------------------------------------------------------

#: Covalent radii table (Angstrom) of ``molecular_graph.COVALENT_RADII``.
COVALENT_RADII = {
    'H': 0.31, 'B': 0.85, 'C': 0.76, 'N': 0.71, 'O': 0.66,
    'F': 0.57, 'Si': 1.11, 'P': 1.07, 'S': 1.05,
    'Cl': 1.02, 'Br': 1.20, 'I': 1.39,
    'Li': 1.28, 'Mg': 1.41, 'Al': 1.21, 'Zn': 1.22,
}


def bond_graph(
    coords: np.ndarray,
    symbols: Sequence[str],
    scale: float = 1.25,
    min_dist: float = 0.6,
) -> dict[int, list[int]]:
    """Adjacency list from a covalent-radius bond heuristic (``molecular_graph.build_bond_graph``).

    ``coords`` are (N, 3) Angstrom; pairs closer than ``min_dist`` are treated
    as pathological overlaps and skipped; an element missing from
    :data:`COVALENT_RADII` raises ``ValueError`` (as before).
    """

    n_atoms = len(coords)
    graph = {i: [] for i in range(n_atoms)}

    for i in range(n_atoms):
        for j in range(i + 1, n_atoms):
            d_ij = distance(coords, i, j)

            if d_ij < min_dist:
                continue

            r_i = COVALENT_RADII.get(symbols[i])
            r_j = COVALENT_RADII.get(symbols[j])

            if r_i is None or r_j is None:
                raise ValueError(f"Unknown element radius: {symbols[i]}, {symbols[j]}")

            threshold = scale * (r_i + r_j)

            if d_ij <= threshold:
                graph[i].append(j)
                graph[j].append(i)

    return graph


def connected_components(graph: dict[int, Sequence[int]]) -> list[list[int]]:
    """Connected components of an adjacency list, by BFS (``molecular_graph.get_connected_components``)."""

    visited = set()
    components = []

    for atom in graph:
        if atom not in visited:
            component = []
            queue = [atom]
            visited.add(atom)

            while queue:
                node = queue.pop(0)
                component.append(node)

                for neighbor in graph[node]:
                    if neighbor not in visited:
                        visited.add(neighbor)
                        queue.append(neighbor)

            components.append(component)

    return components
