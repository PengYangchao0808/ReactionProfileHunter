"""Canonical helpers for unordered atom-index bond pairs."""

from __future__ import annotations

from typing import Iterable, Tuple

# thin re-export of acp_chem_core.mapping (single implementation since 2026-12-10)
from acp_chem_core.mapping import canonicalize_bond_pair as _canonicalize_bond_pair
from acp_chem_core.mapping import canonicalize_bond_pairs as _canonicalize_bond_pairs


BondPair = Tuple[int, int]


def canonicalize_bond_pair(atom_i: int, atom_j: int) -> BondPair:
    """Return one unordered bond pair in deterministic ascending order."""

    # thin re-export of acp_chem_core.mapping (single implementation since 2026-12-10)
    return _canonicalize_bond_pair(atom_i, atom_j)


def canonicalize_bond_pairs(pairs: Iterable[Iterable[int]]) -> Tuple[BondPair, ...]:
    """Validate, deduplicate and sort an iterable of unordered bond pairs."""

    # thin re-export of acp_chem_core.mapping (single implementation since 2026-12-10)
    return _canonicalize_bond_pairs(pairs)
