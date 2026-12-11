"""Unit tests: pure atom-map handling (no RDKit)."""

from __future__ import annotations

import pytest

from acp_chem_core import mapping as am

# The atom-map numbers of "[CH3:1][CH2:2][OH:3]" in atom order, with atom 3 unmapped.
NUMBERED = [1, 2, 3, 0]


def test_unmapped_sentinel_is_the_rdkit_convention():
    assert am.UNMAPPED_SENTINEL == 0


def test_map_numbers_to_indices():
    assert am.map_numbers_to_indices(NUMBERED) == {1: 0, 2: 1, 3: 2}
    assert am.map_numbers_to_indices([]) == {}
    # Non-positive numbers are skipped exactly like checks.map_number_to_index.
    assert am.map_numbers_to_indices([0, -1, -7, 5]) == {5: 3}
    assert am.map_numbers_to_indices(["4", 9]) == {4: 0, 9: 1}
    with pytest.raises(ValueError, match="duplicate atom-map number 2"):
        am.map_numbers_to_indices([2, 1, 2])
    with pytest.raises(ValueError):
        am.map_numbers_to_indices([2, 2])            # same number on two atoms
    # A custom sentinel only changes what counts as "unmapped".
    assert am.map_numbers_to_indices([-1, 4, 0], sentinel=-1) == {4: 1, 0: 2}
    with pytest.raises(TypeError):
        am.map_numbers_to_indices([None])            # int(None): same failure as the original
    assert am.map_numbers_to_indices(iter(NUMBERED)) == {1: 0, 2: 1, 3: 2}


def test_map_numbers_complete():
    assert am.map_numbers_complete([1, 2, 3], expected_count=3)
    assert not am.map_numbers_complete([1, 2, 3], expected_count=4)       # wrong length
    assert not am.map_numbers_complete([1, None, 3], expected_count=3)    # a gap
    assert not am.map_numbers_complete([1, 2, 2], expected_count=3)       # a repeat
    assert am.map_numbers_complete([], expected_count=0)
    assert not am.map_numbers_complete([1, 2], expected_count=0)


def test_assign_map_numbers_is_consecutive_one_based_and_shifts_per_species():
    assert am.assign_map_numbers([3]) == [[1, 2, 3]]
    assert am.assign_map_numbers([2, 3]) == [[1, 2], [3, 4, 5]]
    assert am.assign_map_numbers([2, 0, 1], start=7) == [[7, 8], [], [9]]
    assert am.assign_map_numbers([]) == []
    # The order of the species fixes the numbers (deterministic for a fixed order).
    assert am.assign_map_numbers([1, 2]) != am.assign_map_numbers([2, 1])


@pytest.mark.parametrize("good", [[], [0], [1, 0], [2, 0, 1], (3, 1, 0, 2), range(4)])
def test_is_permutation_accepts_real_permutations(good):
    assert am.is_permutation(good)
    assert am.validate_permutation(good) == tuple(good)


@pytest.mark.parametrize("bad", [[1], [0, 0], [0, 2], [1, 0, 0], [0, 1, 3], [-1, 1], ["x"], [0.5, 1], [True, 0]])
def test_is_permutation_rejects_everything_else(bad):
    assert not am.is_permutation(bad)
    with pytest.raises((TypeError, ValueError)):
        am.validate_permutation(bad)


def test_validate_permutation_with_an_explicit_size():
    assert am.validate_permutation([3, 1, 0, 2], size=4) == (3, 1, 0, 2)
    with pytest.raises(ValueError, match="exactly 4 entries"):
        am.validate_permutation([3, 1, 0], size=4)
    with pytest.raises(ValueError, match="my-label is not a permutation"):
        am.validate_permutation([0, 0], label="my-label")
    # "2" is an integer-compatible entry (int coercion, as everywhere in the RPH sidecars).
    assert am.validate_permutation(["2", 0, 1]) == (2, 0, 1)


@pytest.mark.parametrize("permutation", [(0,), (1, 0), (3, 1, 0, 2, 4), (2, 1, 3, 0)])
def test_invert_permutation_is_an_involution(permutation):
    inverse = am.invert_permutation(permutation)
    for position, target in enumerate(permutation):
        assert inverse[target] == position
    assert am.invert_permutation(inverse) == tuple(permutation)
    assert am.is_permutation(inverse)


def test_invert_permutation_rejects_a_non_permutation():
    with pytest.raises(ValueError):
        am.invert_permutation([0, 0])


def test_permute_reindexes_values_and_checks_the_range():
    elements = ["Cl", "C", "Br", "F", "I"]
    assert am.permute(elements, (3, 1, 0, 2, 4)) == ("F", "C", "Cl", "Br", "I")
    assert am.permute(elements, (0, 1, 2, 3, 4)) == tuple(elements)
    assert am.permute([], ()) == ()
    assert am.permute(elements, (2, 2)) == ("Br", "Br")      # any in-range selection is allowed
    for bad in ((5,), (-1,), ("x",), (0.5,), (True,)):       # out of range / not an index
        with pytest.raises((IndexError, ValueError)):
            am.permute(elements, bad)
    assert am.permute(am.permute(elements, (3, 1, 0, 2, 4)), am.invert_permutation((3, 1, 0, 2, 4))) == (
        tuple(elements)
    )


def test_validate_index_range():
    assert am.validate_index_range(0, 1) == 0
    assert am.validate_index_range(4, 5) == 4
    assert am.validate_index_range("3", 5) == 3
    for index, count in ((5, 5), (-1, 5), (0, 0)):
        with pytest.raises(IndexError, match="out of range"):
            am.validate_index_range(index, count)
    with pytest.raises(IndexError, match="XYZ idx 9"):
        am.validate_index_range(9, 4)
    with pytest.raises(IndexError, match="bond atom 9"):
        am.validate_index_range(9, 4, label="bond atom")


def test_canonicalize_bond_pairs():
    assert am.canonicalize_bond_pair(3, 1) == (1, 3)
    assert am.canonicalize_bond_pair("2", 5) == (2, 5)
    for i, j in ((0, 0), (4, 4)):
        with pytest.raises(ValueError, match="two different atoms"):
            am.canonicalize_bond_pair(i, j)
    assert am.canonicalize_bond_pairs([[3, 1], [1, 3], (2, 0)]) == ((0, 2), (1, 3))
    assert am.canonicalize_bond_pairs([]) == ()
    assert am.canonicalize_bond_pairs([[5, 6]]) == ((5, 6),)
    for bad in ([[1, 2, 3]], [[]], [[1]], ["ab", "cd"]):
        with pytest.raises(ValueError):
            am.canonicalize_bond_pairs(bad)
    with pytest.raises(ValueError):
        am.canonicalize_bond_pairs([[2, 2]])
