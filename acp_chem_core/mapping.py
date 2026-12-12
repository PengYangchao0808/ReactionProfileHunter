"""Pure atom-map handling that needs no RDKit.

Moved from the RDKit modules that carry the logic today, with the molecule
object replaced by the plain sequence of map numbers / indices it was read
from:

* :func:`map_numbers_to_indices` -- ``rph_core/v5/mechanism/checks.py::
  map_number_to_index`` (``{atom_map_number: atom index}``, duplicates raise).
* :func:`map_numbers_complete` -- the completeness test of
  ``rph_core/v5/mechanism/minimal/molecule.py::_with_complete_maps``.
* :func:`assign_map_numbers` -- the numbering of
  ``minimal/molecule.py::assign_external_maps`` (consecutive, 1-based).
* :func:`validate_index_range` -- ``rph_core/utils/atom_mapping.py::
  _validate_xyz_index``.
* :func:`is_permutation` / :func:`validate_permutation` /
  :func:`invert_permutation` / :func:`permute` -- the permutation algebra that
  ``molecule.py::align_atom_maps`` and ``minimal/models.py::AtomUID`` need to
  move between atom orders; it existed only as inline bijection checks.

Sentinel
--------
RDKit uses atom-map number ``0`` for "not mapped" and ignores negative numbers
in ``GetAtomMapNum``-based tables; :data:`UNMAPPED_SENTINEL` names that value.
A sentinel is never a key of a map-number table and never becomes an identity.

Exception types: ``ValueError`` for malformed input (same type as
``checks.map_number_to_index``), ``IndexError`` for an index outside a
geometry (the original ``_validate_xyz_index`` raised its own
``PebResolutionError``; see the ledger).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

__all__ = [
    "UNMAPPED_SENTINEL",
    "assign_map_numbers",
    "canonicalize_bond_pair",
    "canonicalize_bond_pairs",
    "invert_permutation",
    "is_permutation",
    "map_numbers_complete",
    "map_numbers_to_indices",
    "permute",
    "validate_index_range",
    "validate_permutation",
]

#: One unordered atom-index bond pair.
BondPair = tuple[int, int]

def _as_index(item: Any, label: str) -> int:
    """Coerce one index / map number to ``int`` without truncating a non-integral number.

    ``int(0.5)`` is ``0``; silently turning a declared 0.5 into atom 0 would be a
    wrong-atom mapping, so floats must be integral and booleans are rejected.
    Integer-compatible strings (``"4"`` in JSON sidecars) are accepted.
    """

    if isinstance(item, bool) or (isinstance(item, float) and not item.is_integer()):
        raise ValueError(f"{label} must be an integer, got {item!r}")
    return int(item)


#: Atom-map number meaning "this atom is not mapped" (RDKit convention).
UNMAPPED_SENTINEL = 0


def map_numbers_to_indices(
    map_numbers: Iterable[Any],
    *,
    sentinel: int = UNMAPPED_SENTINEL,
) -> dict[int, int]:
    """Return ``{atom_map_number: 0-based atom position}``; duplicates raise ``ValueError``.

    ``map_numbers`` are the map numbers in atom order.  Numbers ``<= sentinel``
    are skipped exactly as ``checks.map_number_to_index`` skips them.
    """

    mapping: dict[int, int] = {}
    for position, raw_number in enumerate(map_numbers):
        number = _as_index(raw_number, "map number")
        if number <= sentinel:
            continue
        if number in mapping:
            raise ValueError(f"duplicate atom-map number {number}")
        mapping[number] = position
    return mapping


def map_numbers_complete(map_numbers: Sequence[Any], *, expected_count: int) -> bool:
    """True when ``map_numbers`` is a complete, unique, non-sentinel assignment.

    Mirrors the loop of ``minimal/molecule.py::_with_complete_maps``: the
    length must equal ``expected_count``, no entry may be ``None`` and no
    number may repeat.
    """

    numbers = list(map_numbers)
    if len(numbers) != int(expected_count):
        return False
    seen: set[int] = set()
    for item in numbers:
        if item is None:
            return False
        number = _as_index(item, "map number")
        if number in seen:
            return False
        seen.add(number)
    return True


def assign_map_numbers(atom_counts: Iterable[int], *, start: int = 1) -> list[list[int]]:
    """Consecutive 1-based map numbers, one list per species (``assign_external_maps`` numbering)."""

    counter = int(start)
    assigned: list[list[int]] = []
    for count in atom_counts:
        numbers = list(range(counter, counter + int(count)))
        counter += int(count)
        assigned.append(numbers)
    return assigned


def is_permutation(sequence: Iterable[int], *, size: int | None = None) -> bool:
    """True when ``sequence`` is a permutation of ``range(size)`` (default: its own length)."""

    try:
        validate_permutation(sequence, size=size)
    except (TypeError, ValueError):
        return False
    return True


def validate_permutation(
    sequence: Iterable[int],
    *,
    size: int | None = None,
    label: str = "permutation",
) -> tuple[int, ...]:
    """Return ``sequence`` as a tuple of ints, proving it is a permutation of ``range(size)``."""

    values = tuple(_as_index(item, label) for item in sequence)
    length = len(values) if size is None else int(size)
    if size is not None and len(values) != length:
        raise ValueError(
            f"{label} must contain exactly {length} entries, got {len(values)}"
        )
    if sorted(values) != list(range(length)):
        raise ValueError(f"{label} is not a permutation of range({length}): {list(values)}")
    return values


def invert_permutation(permutation: Iterable[int]) -> tuple[int, ...]:
    """Inverse of ``permutation``: ``inverse[permutation[i]] == i``."""

    values = validate_permutation(permutation)
    inverse = [0] * len(values)
    for position, target in enumerate(values):
        inverse[target] = position
    return tuple(inverse)


def permute(values: Sequence[Any], permutation: Iterable[int]) -> tuple[Any, ...]:
    """Return ``tuple(values[p] for p in permutation)`` (raises ``IndexError`` when out of range)."""

    order = tuple(_as_index(item, "permutation") for item in permutation)
    if any(item < 0 or item >= len(values) for item in order):
        raise IndexError(
            f"permutation {list(order)} indexes outside a sequence of length {len(values)}"
        )
    return tuple(values[item] for item in order)


def validate_index_range(index: int, atom_count: int, *, label: str = "XYZ idx") -> int:
    """Return ``index`` when ``0 <= index < atom_count``; raise ``IndexError`` otherwise."""

    value = _as_index(index, label)
    if value < 0 or value >= int(atom_count):
        raise IndexError(
            f"{label} {value} out of range (atom_count={int(atom_count)})"
        )
    return value


# ---------------------------------------------------------------------------
# unordered bond pairs  (rph_core/utils/bond_pairs.py, verbatim)
# ---------------------------------------------------------------------------


def canonicalize_bond_pair(atom_i: int, atom_j: int) -> BondPair:
    """Return one unordered bond pair in deterministic ascending order."""

    i = int(atom_i)
    j = int(atom_j)
    if i == j:
        raise ValueError(f"A bond pair must contain two different atoms: {(i, j)!r}")
    return (i, j) if i < j else (j, i)


def canonicalize_bond_pairs(pairs: Iterable[Iterable[int]]) -> tuple[BondPair, ...]:
    """Validate, deduplicate and sort an iterable of unordered bond pairs."""

    normalized = set()
    for raw_pair in pairs:
        pair = tuple(raw_pair)
        if len(pair) != 2:
            raise ValueError(f"A bond pair must contain exactly two indices: {pair!r}")
        normalized.add(canonicalize_bond_pair(pair[0], pair[1]))
    return tuple(sorted(normalized))
