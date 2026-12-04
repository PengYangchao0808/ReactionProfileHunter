"""Read the population analysis tables ORCA prints at its default level.

The V5 executor keeps the numbers a downstream feature step needs *on the
asset* instead of forcing every consumer to re-parse the raw output.  ORCA 6.1
prints, after the SCF converges:

* ``ORBITAL ENERGIES`` -- occupation, eigenvalue (Eh), eV per MO;
* ``MULLIKEN ATOMIC CHARGES`` (and ``LOEWDIN ATOMIC CHARGES``);
* ``Mayer bond orders larger than 0.100000``.

This module is deliberately dependency-free and tolerant: a missing table is
reported as ``None`` rather than raising, because a single-point job may
legitimately run with a route that suppresses populations.

Indices in :func:`read_population` bond orders are **0-based atom indices in
the output's own atom order**, matching the XYZ the executor wrote for that
job.  Consumers must not confuse them with atom-map numbers.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

_ORCA_ATOMIC_CHARGE_RE = re.compile(
    r"^\s*\d+\s+([A-Z][a-z]?)\s*:\s*(-?\d+\.\d+)"
)
_ORCA_MAYER_BOND_ORDER_RE = re.compile(
    r"B\(\s*(\d+)\s*-\s*([A-Z][a-z]?)\s*,\s*(\d+)\s*-\s*([A-Z][a-z]?)\s*\)\s*:\s*(-?\d+\.\d+)"
)
_GENERIC_MAYER_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(-?\d+\.\d+)\s*$"
)
_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")


def _read_text(path: Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, OSError):
        return None


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def read_orbitals(path: Path) -> tuple[float | None, float | None]:
    """Return ``(homo, lumo)`` in hartree from the last orbital-energy table."""

    text = _read_text(path)
    if not text:
        return None, None
    lines = text.splitlines()
    header_index = None
    for index, line in enumerate(lines):
        if "ORBITAL ENERGIES" in line.upper():
            header_index = index  # keep the last table: optimizations print one per step
    if header_index is None:
        return None, None

    occupied: list[float] = []
    virtual: list[float] = []
    for line in lines[header_index + 1 :]:
        tokens = line.split()
        if len(tokens) < 4 or not tokens[0].isdigit():
            if occupied or virtual:
                break
            continue
        occupation = _as_float(tokens[1])
        energy = _as_float(tokens[2])
        if occupation is None or energy is None:
            continue
        if occupation > 0:
            occupied.append(energy)
        else:
            virtual.append(energy)
    if not occupied:
        return None, None
    return max(occupied), (min(virtual) if virtual else None)


def _read_charge_block(text: str, header: str) -> list[float] | None:
    lines = text.splitlines()
    wanted = header.upper()
    blocks: list[list[float]] = []
    for index, line in enumerate(lines):
        if wanted not in line.upper():
            continue
        charges: list[float] = []
        for candidate in lines[index + 1 :]:
            match = _ORCA_ATOMIC_CHARGE_RE.match(candidate)
            if match is not None:
                charges.append(float(match.group(2)))
                continue
            if charges:
                break
            if candidate.strip().startswith("-"):
                break
        if charges:
            blocks.append(charges)
    return blocks[-1] if blocks else None


def read_mayer_bond_orders(path: Path) -> list[list[float]] | None:
    """Return ``[[i, j, order], ...]`` with 0-based indices."""

    text = _read_text(path)
    if not text:
        return None
    orders: dict[tuple[int, int], float] = {}
    in_section = False
    for line in text.splitlines():
        lowered = line.lower()
        if "mayer" in lowered and "bond order" in lowered:
            in_section = True
            continue
        if not in_section:
            continue
        matches = list(_ORCA_MAYER_BOND_ORDER_RE.finditer(line))
        if matches:
            for match in matches:
                left, right = int(match.group(1)), int(match.group(3))
                order = _as_float(match.group(5))
                if order is not None:
                    orders[(left, right)] = order
            continue
        stripped = line.strip()
        if not stripped:
            if orders:
                break
            continue
        match = _GENERIC_MAYER_RE.match(stripped)
        if match is not None:
            left, right = int(match.group(1)) - 1, int(match.group(2)) - 1
            order = _as_float(match.group(3))
            if order is not None:
                orders[(left, right)] = order
    if not orders:
        return None
    return [[left, right, order] for (left, right), order in sorted(orders.items())]


def read_population(path: Path) -> dict[str, Any]:
    """Return the population payload for an ORCA output, or ``{}``.

    Keys are only present when the corresponding table was found, so a
    consumer can distinguish "not printed" from "zero".
    """

    text = _read_text(path)
    if not text:
        return {}
    payload: dict[str, Any] = {}
    homo, lumo = read_orbitals(Path(path))
    if homo is not None:
        payload["homo_hartree"] = homo
    if lumo is not None:
        payload["lumo_hartree"] = lumo

    mulliken = _read_charge_block(text, "MULLIKEN ATOMIC CHARGES")
    if mulliken:
        payload["charges"] = mulliken
        payload["charge_model"] = "Mulliken"
    else:
        loewdin = _read_charge_block(text, "LOEWDIN ATOMIC CHARGES")
        if loewdin:
            payload["charges"] = loewdin
            payload["charge_model"] = "Loewdin"

    bond_orders = read_mayer_bond_orders(Path(path))
    if bond_orders:
        payload["bond_orders"] = bond_orders
        payload["bond_order_model"] = "Mayer"
        payload["bond_order_index_space"] = "output_atom_order_0_based"
    return payload


def element_sequence(text: str) -> Sequence[str]:
    """Best-effort element list from a charge block (for length checks)."""

    elements: list[str] = []
    for line in str(text or "").splitlines():
        match = _ORCA_ATOMIC_CHARGE_RE.match(line)
        if match is not None:
            elements.append(match.group(1))
    return elements


__all__ = [
    "read_mayer_bond_orders",
    "read_orbitals",
    "read_population",
]
