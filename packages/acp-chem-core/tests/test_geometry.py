"""Unit tests: geometry, Kabsch (``allow_reflection=False`` default) and the mirror negatives."""

from __future__ import annotations

import warnings

import numpy as np
import pytest

from acp_chem_core import geometry as geo

# A tetrahedral centre with four different bond lengths: chiral as a labelled point set.
CHIRAL = np.array(
    [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.2, 0.0], [0.0, 0.0, 1.4], [-0.5, -0.6, -1.6]]
)
# A planar set: achiral (its mirror image is reached by a 180 degree proper rotation).
ACHIRAL = np.array([[0.0, 0.0, 0.0], [1.4, 0.0, 0.0], [1.4, 1.4, 0.0], [0.0, 1.4, 0.0], [0.7, 0.7, 0.0]])
TOLERANCE = 1e-8


def rigid(coords, seed=0, shift=(3.0, -2.0, 0.5)):
    rng = np.random.default_rng(seed)
    rotation = np.linalg.qr(rng.normal(size=(3, 3)))[0]
    rotation[:, 0] *= np.linalg.det(rotation)  # keep it proper
    return coords @ rotation.T + np.asarray(shift), rotation


def signed_volume(points):
    return float(np.linalg.det(np.asarray(points)[1:4] - np.asarray(points)[0]))


def test_fixtures_really_are_chiral_and_achiral():
    # Four different bond lengths -> no improper symmetry element -> chiral.
    assert len({float(np.linalg.norm(p)) for p in CHIRAL[1:]}) == 4
    assert signed_volume(CHIRAL) != 0.0 and signed_volume(geo.mirror(CHIRAL)) == -signed_volume(CHIRAL)
    # Planar: the mirror image through z is superposable by a proper rotation.
    assert abs(signed_volume(ACHIRAL)) < 1e-12


# ---------------------------------------------------------------------------
# distances / matrix / angles / dihedrals
# ---------------------------------------------------------------------------


def test_as_coordinates_validates_shape():
    assert geo.as_coordinates([[0, 0, 0], [1, 0, 0]]).shape == (2, 3)
    assert geo.as_coordinates(np.zeros((0, 3))).shape == (0, 3)
    assert geo.as_coordinates([[0, 0, 0]]).dtype == float
    for bad in ([], [[0, 0]], [[0, 0, 0, 0]], np.zeros(3), "abc", [[0, 0], [0, "x"], [1, 2]]):
        with pytest.raises((ValueError, TypeError)):
            geo.as_coordinates(bad)
    with pytest.raises(ValueError, match="at least 1 atoms"):
        geo.as_coordinates(np.zeros((0, 3)), min_atoms=1)
    with pytest.raises(ValueError, match="at least 4 atoms"):
        geo.as_coordinates(np.zeros((3, 3)), min_atoms=4)


def test_distance_known_values_and_index_errors():
    coords = np.array([[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [0.0, 4.0, 0.0]])
    assert geo.distance(coords, 0, 1) == 3.0
    assert geo.distance(coords, 0, 2) == 4.0
    assert geo.distance(coords, 1, 2) == 5.0
    assert geo.distance(coords, 0, 0) == 0.0
    assert isinstance(geo.distance(coords, 0, 1), float)
    for i, j in ((0, 3), (3, 0), (-1, 4)):
        with pytest.raises(IndexError):
            geo.distance(coords, i, j)
    # Negative indices keep numpy semantics (last atom).
    assert geo.distance(coords, 0, -1) == 4.0


def test_distance_matrix():
    coords = np.array([[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [0.0, 4.0, 0.0]])
    matrix = geo.distance_matrix(coords)
    assert matrix.shape == (3, 3)
    np.testing.assert_array_equal(np.diag(matrix), np.zeros(3))
    np.testing.assert_allclose(matrix, matrix.T)
    assert matrix[0, 1] == 3.0 and matrix[0, 2] == 4.0 and matrix[1, 2] == 5.0
    assert geo.distance_matrix(np.zeros((0, 3))).shape == (0, 0)
    assert geo.distance_matrix(np.zeros((1, 3))).tolist() == [[0.0]]


def test_angle():
    coords = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 1.0, 0.0], [2.0, 0.0, 0.0], [-1.0, 0.0, 0.0]])
    assert geo.angle(coords, 0, 1, 2) == pytest.approx(90.0)
    assert geo.angle(coords, 0, 1, 3) == 0.0            # same direction
    assert geo.angle(coords, 0, 1, 4) == pytest.approx(180.0)
    assert geo.angle(coords, 3, 1, 2) == pytest.approx(90.0)
    # Coincident atoms (0/0 cosine) give nan after the clip, as the original does.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert np.isnan(geo.angle(np.zeros((3, 3)), 0, 1, 2))


def test_dihedral_and_torsion_have_opposite_signs():
    coords = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 0.0, 1.0]])
    legacy = geo.dihedral(coords, 0, 1, 2, 3)
    torsion = geo.torsion_deg(coords[0], coords[1], coords[2], coords[3])
    assert legacy == pytest.approx(-90.0)
    assert torsion == pytest.approx(90.0)
    assert legacy == pytest.approx(-torsion)
    # A proper rotation of the whole geometry changes neither value.
    rotated, _ = rigid(coords, seed=3)
    assert geo.dihedral(rotated, 0, 1, 2, 3) == pytest.approx(legacy)
    assert geo.torsion_deg(*rotated) == pytest.approx(torsion)
    # A mirror flips the handedness: both change sign.
    mirrored = geo.mirror(coords)
    assert geo.dihedral(mirrored, 0, 1, 2, 3) == pytest.approx(-legacy)
    assert geo.torsion_deg(*mirrored) == pytest.approx(-torsion)
    # Anti-perpendicular and eclipsed references.
    planar = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0]])
    assert geo.dihedral(planar, 0, 1, 2, 3) == pytest.approx(0.0)
    assert geo.torsion_deg(*planar) == pytest.approx(0.0)
    anti = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, -1.0, 0.0]])
    # +/-180 is the same torsion; the sign of exactly 180 is floating-point noise.
    assert abs(geo.dihedral(anti, 0, 1, 2, 3)) == pytest.approx(180.0)
    assert abs(geo.torsion_deg(*anti)) == pytest.approx(180.0)


def test_degenerate_dihedral_keeps_the_original_behaviour():
    collinear = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0], [2.0, 1.0, 0.0]])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        # Three collinear atoms: a zero normal vector -> nan (division by zero).
        assert np.isnan(geo.dihedral(collinear, 0, 1, 2, 3))
        # The torsion helper guards the zero middle-bond norm instead of dividing by zero.
        zero_bond = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [1.0, 0.0, 0.0]])
        value = geo.torsion_deg(*zero_bond)
    assert value == 0.0


# ---------------------------------------------------------------------------
# centring / RMSD
# ---------------------------------------------------------------------------


def test_center_and_centroid():
    shift = np.array([10.0, -4.0, 2.0])
    coords, rotation = rigid(CHIRAL, shift=(0.0, 0.0, 0.0))
    # centroid(R x + t) = R centroid(x) + t
    np.testing.assert_allclose(geo.centroid(coords + shift), geo.centroid(CHIRAL) @ rotation.T + shift, atol=1e-12)
    np.testing.assert_allclose(geo.centroid(coords + shift), geo.centroid(coords) + shift, atol=1e-12)
    np.testing.assert_allclose(geo.centroid(geo.center(coords)), np.zeros(3), atol=1e-14)
    assert geo.center(coords).shape == coords.shape
    assert geo.centroid(CHIRAL).shape == (3,)


def test_rmsd_without_superposition():
    a = np.zeros((3, 3))
    b = np.ones((3, 3)) * 2.0
    # sqrt(mean(sum((2)^2 over xyz))) = sqrt(12)
    assert geo.rmsd(a, b) == pytest.approx(np.sqrt(12.0))
    assert geo.rmsd(a, a) == 0.0
    with pytest.raises(ValueError):
        geo.rmsd(np.zeros((3, 3)), np.zeros((4, 3)))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert np.isnan(geo.rmsd(np.zeros((0, 3)), np.zeros((0, 3))))


# ---------------------------------------------------------------------------
# Kabsch
# ---------------------------------------------------------------------------


def test_kabsch_recovers_a_rigid_motion_exactly():
    mobile, rotation = rigid(CHIRAL, shift=(7.0, 1.0, -3.0))
    result = geo.kabsch(CHIRAL, mobile)
    assert result.rmsd < 1e-13
    assert not result.reflected
    np.testing.assert_allclose(np.linalg.det(result.rotation), 1.0, atol=1e-12)
    # ``rigid`` built mobile as coords @ rotation.T; the superposition stores the
    # matrix that maps mobile back (coords @ rotation.T -> coords), i.e. rotation.T.
    np.testing.assert_allclose(result.rotation, rotation.T, atol=1e-12)
    np.testing.assert_allclose(result.apply(mobile), CHIRAL, atol=1e-12)
    # Lists are accepted and the atom order is never permuted.
    np.testing.assert_allclose(geo.kabsch(CHIRAL.tolist(), mobile.tolist()).apply(mobile), CHIRAL, atol=1e-12)
    assert geo.kabsch_rmsd(CHIRAL, mobile) == result.rmsd


def test_kabsch_is_invariant_to_translation_and_rotation_of_both_sides():
    left, _ = rigid(CHIRAL, seed=1, shift=(1, 2, 3))
    right, _ = rigid(CHIRAL, seed=2, shift=(-5, 0.5, 9))
    assert geo.kabsch_rmsd(left, right) < 1e-13
    # A non-trivial RMSD is stable under global rigid motions of the pair.
    perturbed = CHIRAL + np.linspace(0.0, 0.3, CHIRAL.shape[0])[:, None]
    base = geo.kabsch_rmsd(CHIRAL, perturbed)
    assert base > 0.05
    assert geo.kabsch_rmsd(left, perturbed @ rigid(CHIRAL, seed=2)[1].T + np.array([-5, 0.5, 9])) == (
        pytest.approx(base, abs=1e-12)
    )


def test_mirror_negative_chiral_geometry_is_not_alignable_without_reflection():
    """Expected result for the CHIRAL fixture: NOT alignable when reflections are disallowed."""
    chiral, _ = rigid(CHIRAL, shift=(0.0, 0.0, 0.0))
    mirrored = geo.mirror(chiral)
    without = geo.kabsch_rmsd(chiral, mirrored, allow_reflection=False)
    with_default = geo.kabsch_rmsd(chiral, mirrored)          # the default
    with_reflection = geo.kabsch_rmsd(chiral, mirrored, allow_reflection=True)
    assert without > 0.5                       # a genuinely different shape
    assert with_default == without             # False is the default
    assert with_reflection < TOLERANCE         # only an improper transform aligns it
    result = geo.kabsch(chiral, mirrored)
    assert result.rmsd == without and not result.reflected
    np.testing.assert_allclose(np.linalg.det(result.rotation), 1.0, atol=1e-12)
    improper = geo.kabsch(chiral, mirrored, allow_reflection=True)
    assert improper.reflected
    np.testing.assert_allclose(np.linalg.det(improper.rotation), -1.0, atol=1e-12)
    np.testing.assert_allclose(improper.apply(mirrored), chiral, atol=1e-12)


def test_mirror_negative_achiral_geometry_is_alignable_without_reflection():
    """Expected result for the ACHIRAL fixture: alignable (a proper rotation reaches the mirror)."""
    achiral, _ = rigid(ACHIRAL, seed=5, shift=(0.0, 0.0, 0.0))
    mirrored = geo.mirror(achiral)
    result = geo.kabsch(achiral, mirrored)
    assert result.rmsd < TOLERANCE
    assert not result.reflected
    assert geo.kabsch_rmsd(achiral, mirrored) < TOLERANCE


def test_allow_reflection_only_matters_for_a_mirror_image():
    mobile, _ = rigid(CHIRAL, seed=9)
    assert geo.kabsch(CHIRAL, mobile, allow_reflection=True).rmsd == geo.kabsch(CHIRAL, mobile).rmsd
    assert not geo.kabsch(CHIRAL, mobile, allow_reflection=True).reflected


def test_empty_and_single_atom_geometries():
    empty = np.zeros((0, 3))
    single = np.zeros((1, 3))
    assert geo.kabsch_rmsd(single, np.array([[4.0, 5.0, 6.0]])) == 0.0
    with pytest.warns(RuntimeWarning):
        assert np.isnan(geo.kabsch_rmsd(empty, empty))
    # The new superposition API refuses them explicitly instead of returning nan.
    with pytest.raises(ValueError):
        geo.kabsch(empty, empty)
    assert geo.kabsch(single, single).rmsd == 0.0


def test_mismatched_shapes_raise_value_error():
    with pytest.raises(ValueError, match="Shape mismatch"):
        geo.kabsch_rmsd(np.zeros((3, 3)), np.zeros((4, 3)))
    with pytest.raises(ValueError, match="Shape mismatch"):
        geo.kabsch(np.zeros((3, 3)), np.zeros((4, 3)))
    # A non-(N, 3) array is rejected earlier, by the coordinate validation of kabsch.
    with pytest.raises(ValueError, match=r"shape \(N, 3\)"):
        geo.kabsch(np.zeros((3, 3)), np.zeros((3, 4)))


def test_non_finite_coordinates_raise_the_same_linalg_error():
    nan = np.zeros((3, 3))
    nan[1, 1] = float("nan")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(np.linalg.LinAlgError):
            geo.kabsch_rmsd(nan, np.zeros((3, 3)))
        with pytest.raises(np.linalg.LinAlgError):
            geo.kabsch(nan, np.zeros((3, 3)))
        inf = np.zeros((3, 3))
        inf[1, 1] = float("inf")
        with pytest.raises(np.linalg.LinAlgError):
            geo.kabsch_rmsd(inf, np.zeros((3, 3)))


def test_kabsch_rmsd_keeps_the_verbatim_input_handling_kabsch_validates():
    # Plain lists: the verbatim function fails like the original (no .shape attribute).
    with pytest.raises(AttributeError):
        geo.kabsch_rmsd([[0, 0, 0]], [[0, 0, 0]])  # type: ignore[arg-type]
    # A (3, 4) array is processed silently by the verbatim function ...
    four_d = geo.kabsch_rmsd(np.eye(4)[:3], 2.0 * np.eye(4)[:3])
    assert four_d == pytest.approx(np.sqrt(2.0 / 3.0))
    # ... but rejected by the transform-returning API (documented difference).
    with pytest.raises(ValueError, match="shape \\(N, 3\\)"):
        geo.kabsch(np.eye(4)[:3], 2.0 * np.eye(4)[:3])


def test_mirror_returns_a_copy_and_validates_its_axis():
    coords = CHIRAL.copy()
    mirrored = geo.mirror(coords)
    np.testing.assert_allclose(mirrored[:, :2], coords[:, :2])
    np.testing.assert_allclose(mirrored[:, 2], -coords[:, 2])
    np.testing.assert_array_equal(coords, CHIRAL)          # input untouched
    np.testing.assert_allclose(geo.mirror(coords, axis=0)[:, 0], -coords[:, 0])
    np.testing.assert_allclose(geo.mirror(coords, axis=1)[:, 1], -coords[:, 1])
    assert geo.mirror(np.zeros((0, 3))).shape == (0, 3)
    for axis in (3, -1):
        with pytest.raises(ValueError):
            geo.mirror(coords, axis=axis)
    with pytest.raises(ValueError):
        geo.mirror(np.zeros(3))
    # Mirroring twice restores the geometry.
    np.testing.assert_array_equal(geo.mirror(geo.mirror(coords)), coords)


def test_bond_graph_and_connected_components():
    water = np.array([[0.0, 0.0, 0.0], [0.96, 0.0, 0.0], [-0.24, 0.93, 0.0]])
    graph = geo.bond_graph(water, ["O", "H", "H"])
    assert graph == {0: [1, 2], 1: [0], 2: [0]}
    assert geo.connected_components(graph) == [[0, 1, 2]]
    # Two fragments: C-C 1.5 A inside each, 4.0 A between them.
    two = np.array([[0.0, 0, 0], [1.5, 0, 0], [5.5, 0, 0], [7.0, 0, 0]])
    split = geo.bond_graph(two, ["C"] * 4)
    assert split == {0: [1], 1: [0], 2: [3], 3: [2]}
    assert sorted(geo.connected_components(split)) == [[0, 1], [2, 3]]
    # The radius threshold is scaled: the same C-C pair is "bonded" at scale 1.25 and not at 0.9.
    pair = np.array([[0.0, 0, 0], [1.80, 0, 0]])
    assert geo.bond_graph(pair, ["C", "C"]) == {0: [1], 1: [0]}
    assert geo.bond_graph(pair, ["C", "C"], scale=0.9) == {0: [], 1: []}
    # Overlapping atoms are skipped, unknown elements are rejected, empty input is fine.
    assert geo.bond_graph(np.zeros((2, 3)), ["H", "H"]) == {0: [], 1: []}
    # (An unknown element on overlapping atoms is never reached: overlaps are skipped first.)
    with pytest.raises(ValueError, match="Unknown element radius: Xe, H"):
        geo.bond_graph(np.array([[0.0, 0, 0], [1.0, 0, 0]]), ["Xe", "H"])
    assert geo.bond_graph(np.zeros((0, 3)), []) == {} and geo.connected_components({}) == []
    assert geo.COVALENT_RADII["C"] == 0.76 and "H" in geo.COVALENT_RADII
