"""Charge, orbital and bond-order readers used by the F1 feature family.

The contract makes the structured ``qc_asset.v1.json`` fields the primary data
source; raw program outputs are an *optional enhancement*.  Every resolver in
this module therefore follows the same order:

1. structured asset evidence (``evidence.homo_hartree``, ``evidence.charges``,
   ``evidence.bond_orders`` ...),
2. a readable QC output file declared by the asset (``fchk``/``NBO``/``out``),
3. ``missing`` with an explicit reason -- never a QC call, never an exception
   that would abort the whole extraction.

The charge-priority/fallback logic mirrors
:class:`rph_core.utils.charge_reader.ChargeReader` (NBO -> CM5 -> Mulliken by
default) and reuses its fchk parsing through
:class:`rph_core.utils.fchk_reader.FCHKReader`.  NBO natural charges and Wiberg
bond indices are parsed here because the NBO matrix sections are not part of the
charge reader's output contract.  Hirshfeld/Mayer quantities are only available
when a program output carries them; otherwise they are reported as ``missing``.
"""

from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rph_core.utils.charge_reader import ChargeReader
from rph_core.utils.constants import HARTREE_TO_EV
from rph_core.utils.fchk_reader import FCHKReader

from rph_features import sources

logger = logging.getLogger(__name__)

#: Canonical charge model names keyed by case-insensitive aliases.
CHARGE_MODEL_ALIASES: Mapping[str, str] = {
    "nbo": "NBO",
    "npa": "NBO",
    "natural": "NBO",
    "cm5": "CM5",
    "mulliken": "MULLIKEN",
    "mulliken_charges": "MULLIKEN",
    "loewdin": "Loewdin",
    "lowdin": "Loewdin",
    "loewdin_charges": "Loewdin",
    "hirshfeld": "Hirshfeld",
    "hirshfeld_i": "Hirshfeld",
    "mayer": "Mayer",
    "mayer_population": "Mayer",
}

_FCHK_KINDS = ("fchk", "formchk", "fchk_file")
_NBO_SUFFIXES = (".nbo", ".nbo7", ".37", ".47", ".log", ".out")
_LOG_SUFFIXES = (".log", ".out")
_FCHK_SUFFIXES = (".fchk",)

_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")
_INT_TOKEN_RE = re.compile(r"^\d+\.?$")
_FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\d*\.\d+)(?:[EeDd][+-]?\d+)?$")

#: ``   0 O :   -0.610371`` — ORCA Mulliken/Loewdin atomic-charge row.
_ORCA_ATOMIC_CHARGE_RE = re.compile(
    r"^\s*(\d+)\s+([A-Za-z]{1,3})\s*:\s*([+-]?\d+\.\d+)\s*$"
)
#: ``B(  0-O ,  1-H ) :   0.9113`` — ORCA Mayer bond order (0-based atoms).
_ORCA_MAYER_BOND_ORDER_RE = re.compile(
    r"B\(\s*(\d+)-([A-Za-z]{1,3})\s*,\s*(\d+)-([A-Za-z]{1,3})\s*\)\s*:\s*([+-]?\d+\.\d+)",
    re.IGNORECASE,
)
#: ``ATOM       NA         ZA         QA`` — ORCA Mayer population table.
_ORCA_MAYER_TABLE_HEADER_RE = re.compile(
    r"^\s*ATOM\s+NA\s+ZA\s+QA\b", re.IGNORECASE
)


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_float_list(value: Any) -> list[float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    numbers: list[float] = []
    for item in value:
        number = _as_float(item)
        if number is None:
            return None
        numbers.append(number)
    return numbers


def canonical_charge_model(value: Any) -> str | None:
    text = str(value or "").strip().lower().replace(" ", "_")
    if not text:
        return None
    return CHARGE_MODEL_ALIASES.get(text, str(value).strip())


# ---------------------------------------------------------------------------
# Structured evidence accessors
# ---------------------------------------------------------------------------


def evidence_homo_lumo(evidence: Mapping[str, Any]) -> tuple[float | None, float | None, str | None]:
    """Read HOMO/LUMO in hartree from structured evidence (unit-tagged keys)."""

    homo = _as_float(evidence.get("homo_hartree"))
    lumo = _as_float(evidence.get("lumo_hartree"))
    if homo is None:
        homo = _as_float(evidence.get("homo"))
    if lumo is None:
        lumo = _as_float(evidence.get("lumo"))
    if homo is None and lumo is None:
        homo_ev = _as_float(evidence.get("homo_ev"))
        lumo_ev = _as_float(evidence.get("lumo_ev"))
        if homo_ev is not None:
            homo = homo_ev / HARTREE_TO_EV
        if lumo_ev is not None:
            lumo = lumo_ev / HARTREE_TO_EV
    if homo is None and lumo is None:
        energies = _as_float_list(evidence.get("orbital_energies_hartree"))
        occupied = evidence.get("n_occupied", evidence.get("n_occ"))
        if energies is not None and occupied is not None:
            try:
                n_occ = int(occupied)
            except (TypeError, ValueError):
                n_occ = 0
            if 0 < n_occ <= len(energies):
                homo = energies[n_occ - 1]
                if n_occ < len(energies):
                    lumo = energies[n_occ]
    return homo, lumo, "hartree"


def evidence_charge_map(evidence: Mapping[str, Any]) -> dict[str, list[float]]:
    """Extract every declared per-model charge list from structured evidence."""

    result: dict[str, list[float]] = {}
    mapping = evidence.get("charges")
    if isinstance(mapping, Mapping):
        for model, values in mapping.items():
            canonical = canonical_charge_model(model)
            numbers = _as_float_list(values)
            if canonical and numbers:
                result[canonical] = numbers
    list_values = _as_float_list(evidence.get("charges"))
    if list_values:
        model = canonical_charge_model(
            evidence.get("charge_model") or evidence.get("charge_type") or "MULLIKEN"
        )
        if model:
            result.setdefault(model, list_values)
    model_keys = {
        "nbo_charges": "NBO",
        "npa_charges": "NBO",
        "cm5_charges": "CM5",
        "mulliken_charges": "MULLIKEN",
        "hirshfeld_charges": "Hirshfeld",
        "mayer_charges": "Mayer",
        "atomic_charges": "MULLIKEN",
    }
    for key, model in model_keys.items():
        numbers = _as_float_list(evidence.get(key))
        if numbers:
            result.setdefault(model, numbers)
    return result


def evidence_bond_orders(evidence: Mapping[str, Any]) -> dict[tuple[int, int], float]:
    """Extract declared 0-based reaction-center bond orders from evidence.

    Accepted shapes:

    * ``{"0-4": 0.83, "1-4": 0.79}``,
    * ``[[0, 4, 0.83], [1, 4, 0.79]]``,
    * ``[{"i": 0, "j": 4, "order": 0.83}]``.
    """

    result: dict[tuple[int, int], float] = {}
    for key in ("bond_orders", "wiberg_bond_orders", "mayer_bond_orders"):
        value = evidence.get(key)
        if isinstance(value, Mapping):
            for raw_key, raw_order in value.items():
                numbers = [int(token) for token in re.findall(r"\d+", str(raw_key))]
                order = _as_float(raw_order)
                if len(numbers) >= 2 and order is not None:
                    result[(numbers[0], numbers[1])] = order
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for item in value:
                pair: tuple[int, int] | None = None
                order: float | None = None
                if isinstance(item, Mapping):
                    try:
                        pair = (int(item.get("i")), int(item.get("j")))
                    except (TypeError, ValueError):
                        pair = None
                    order = _as_float(item.get("order"))
                elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)) and len(item) >= 3:
                    try:
                        pair = (int(item[0]), int(item[1]))
                    except (TypeError, ValueError):
                        pair = None
                    order = _as_float(item[2])
                if pair is not None and pair[0] != pair[1] and order is not None:
                    result[pair] = order
    return result


# ---------------------------------------------------------------------------
# fchk parsing (reuses FCHKReader)
# ---------------------------------------------------------------------------


def read_fchk_orbital_energies(path: Path) -> tuple[float | None, float | None]:
    """Return ``(homo_hartree, lumo_hartree)`` from a Gaussian fchk file."""

    reader = FCHKReader(path)
    if not reader.parse():
        return None, None
    homo_ev, lumo_ev, _unit = reader.get_homo_lumo()
    homo = homo_ev / HARTREE_TO_EV if homo_ev is not None else None
    lumo = lumo_ev / HARTREE_TO_EV if lumo_ev is not None else None
    return homo, lumo


def read_fchk_charges(path: Path, model: str) -> list[float] | None:
    """Read CM5 or Mulliken charges from an fchk file.

    Delegates to :class:`rph_core.utils.charge_reader.ChargeReader`, the V4
    charge-priority/fallback implementation, so the feature package reuses the
    repository's canonical fchk parsing logic.
    """

    canonical = canonical_charge_model(model)
    if canonical not in ("CM5", "MULLIKEN"):
        return None
    reader = ChargeReader({"charge_priority": [canonical]})
    charges, _charge_type = reader.read_charges(fchk_path=Path(path))
    if charges:
        return [float(value) for value in charges]
    return None


# ---------------------------------------------------------------------------
# NBO output parsing (natural charges + Wiberg bond indices)
# ---------------------------------------------------------------------------


def read_nbo_charges(path: Path) -> list[float] | None:
    """Parse NBO natural (NPA) charges from a Gaussian/NBO output file."""

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    header_index = None
    for index, line in enumerate(lines):
        if "Natural Population Analysis" in line and "Summary" in line:
            header_index = index
            break
    if header_index is None:
        for index, line in enumerate(lines):
            if "Natural Population Analysis" in line:
                header_index = index
                break
    if header_index is None:
        return None

    charges: list[float] = []
    for line in lines[header_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            if charges:
                break
            continue
        if set(stripped) <= {"-"}:
            continue
        tokens = stripped.split()
        if len(tokens) < 3:
            continue
        if not _ELEMENT_RE.match(tokens[0]):
            continue
        if not tokens[1].rstrip(".").isdigit():
            continue
        charge = _as_float(tokens[2])
        if charge is not None:
            charges.append(charge)
    return charges or None


def read_nbo_wiberg_bond_orders(path: Path) -> dict[tuple[int, int], float] | None:
    """Parse the NBO ``Wiberg bond index matrix`` (1-based -> 0-based pairs)."""

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    header_index = None
    for index, line in enumerate(lines):
        if "Wiberg bond index matrix" in line:
            header_index = index
            break
    if header_index is None:
        return None

    orders: dict[tuple[int, int], float] = {}
    started = False
    for line in lines[header_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            if started:
                break
            continue
        tokens = stripped.split()
        if not tokens or not _INT_TOKEN_RE.match(tokens[0]):
            continue
        row_index = int(tokens[0].rstrip("."))
        if row_index < 1:
            continue
        started = True
        values: list[float] = []
        for token in tokens[1:]:
            if _ELEMENT_RE.match(token):
                continue
            number = _as_float(token)
            if number is None:
                continue
            values.append(number)
        for column_offset, order in enumerate(values, start=1):
            column_index = column_offset
            if column_index == row_index:
                continue
            pair = (row_index - 1, column_index - 1)
            orders[pair] = order
    return orders or None


# ---------------------------------------------------------------------------
# ORCA / Gaussian output parsing (orbitals, Hirshfeld, Mayer)
# ---------------------------------------------------------------------------


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, OSError):
        return None


def read_orca_orbital_energies(path: Path) -> tuple[float | None, float | None]:
    """Parse an ORCA ``ORBITAL ENERGIES`` table (hartree column)."""

    content = _read_text(path)
    if content is None:
        return None, None
    lines = content.splitlines()
    header_index = None
    for index, line in enumerate(lines):
        if "ORBITAL ENERGIES" in line.upper():
            header_index = index
            break
    if header_index is None:
        return None, None

    occupied: list[float] = []
    virtual: list[float] = []
    for line in lines[header_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            if occupied or virtual:
                break
            continue
        tokens = stripped.split()
        if len(tokens) < 4 or not tokens[0].isdigit():
            continue
        occupancy = _as_float(tokens[1])
        energy_hartree = _as_float(tokens[2])
        if occupancy is None or energy_hartree is None:
            continue
        if occupancy > 0:
            occupied.append(energy_hartree)
        else:
            virtual.append(energy_hartree)
    if not occupied:
        return None, None
    homo = max(occupied)
    lumo = min(virtual) if virtual else None
    return homo, lumo


def _read_orca_charge_block(path: Path, header: str) -> list[float] | None:
    """Read the last ORCA ``<header>`` atomic-charge table in ``path``."""

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    upper_header = header.upper()
    blocks: list[list[float]] = []
    for index, line in enumerate(lines):
        if upper_header not in line.upper():
            continue
        charges: list[float] = []
        for candidate in lines[index + 1 :]:
            match = _ORCA_ATOMIC_CHARGE_RE.match(candidate)
            if match is not None:
                charges.append(float(match.group(3)))
                continue
            if charges:
                break
            if candidate.strip().startswith("-"):
                continue
            if candidate.strip():
                break
        if charges:
            blocks.append(charges)
    return blocks[-1] if blocks else None


def read_orca_mulliken_charges(path: Path) -> list[float] | None:
    """Parse an ORCA ``MULLIKEN ATOMIC CHARGES`` table (default print level)."""

    return _read_orca_charge_block(path, "MULLIKEN ATOMIC CHARGES")


def read_orca_loewdin_charges(path: Path) -> list[float] | None:
    """Parse an ORCA ``LOEWDIN ATOMIC CHARGES`` table."""

    return _read_orca_charge_block(path, "LOEWDIN ATOMIC CHARGES")


def read_orca_mayer_charges(path: Path) -> list[float] | None:
    """Parse the ``QA`` column of an ORCA Mayer population table."""

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    blocks: list[list[float]] = []
    for index, line in enumerate(lines):
        if _ORCA_MAYER_TABLE_HEADER_RE.match(line) is None:
            continue
        charges: list[float] = []
        for candidate in lines[index + 1 :]:
            tokens = candidate.split()
            if len(tokens) >= 5 and tokens[0].rstrip(".").isdigit():
                value = _as_float(tokens[4])
                if value is not None:
                    charges.append(value)
                    continue
            if charges:
                break
            if candidate.strip():
                break
        if charges:
            blocks.append(charges)
    return blocks[-1] if blocks else None


def read_hirshfeld_charges(path: Path) -> list[float] | None:
    """Parse a Hirshfeld charge table when the program output contains one."""

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    for index, line in enumerate(lines):
        lowered = line.lower()
        if "hirshfeld" not in lowered or "charge" not in lowered:
            continue
        charges = _parse_charge_table(lines[index + 1 :])
        if charges:
            return charges
    return None


def read_mayer_charges(path: Path) -> list[float] | None:
    """Parse a Mayer population charge table when present (often absent)."""

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    for index, line in enumerate(lines):
        lowered = line.lower()
        if "mayer" in lowered and "charge" in lowered:
            charges = _parse_charge_table(lines[index + 1 :])
            if charges:
                return charges
    return None


def _parse_charge_table(lines: Sequence[str]) -> list[float] | None:
    """Parse ``Atom  Charge`` style rows following a table header."""

    charges: list[float] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if charges:
                break
            continue
        tokens = stripped.split()
        if len(tokens) < 2:
            continue
        if _ELEMENT_RE.match(tokens[0]) and len(tokens) >= 3:
            charge = _as_float(tokens[2])
        elif tokens[0].rstrip(".").isdigit() and _ELEMENT_RE.match(tokens[1]) and len(tokens) >= 3:
            charge = _as_float(tokens[2])
        elif tokens[0].rstrip(".").isdigit():
            charge = _as_float(tokens[-1])
        else:
            continue
        if charge is not None:
            charges.append(charge)
    return charges or None


def read_mayer_bond_orders(path: Path) -> dict[tuple[int, int], float] | None:
    """Parse a Mayer bond-order table.

    Handles ORCA's ``B(  0-O ,  1-H ) :   0.9113`` lines (the indices are
    already 0-based) as well as a generic ``i j order`` form (1-based atoms).
    Only bonds above the program's reporting threshold are listed, which is
    sufficient for reaction-centre bonds in the TS.
    """

    content = _read_text(path)
    if content is None:
        return None
    lines = content.splitlines()
    orders: dict[tuple[int, int], float] = {}
    in_section = False
    for line in lines:
        lowered = line.lower()
        if "mayer" in lowered and "bond order" in lowered:
            in_section = True
            continue
        if not in_section:
            continue
        stripped = line.strip()
        orca_matches = list(_ORCA_MAYER_BOND_ORDER_RE.finditer(line))
        if orca_matches:
            for match in orca_matches:
                left, right = int(match.group(1)), int(match.group(3))
                order = _as_float(match.group(5))
                if order is not None:
                    orders[(left, right)] = order
            continue
        if not stripped:
            if orders:
                break
            continue
        tokens = stripped.split()
        if len(tokens) < 3:
            if orders:
                break
            continue
        pair: tuple[int, int] | None = None
        order: float | None = None
        if tokens[0].rstrip(".").isdigit() and tokens[1].rstrip(".").isdigit():
            pair = (int(tokens[0].rstrip(".")) - 1, int(tokens[1].rstrip(".")) - 1)
            order = _as_float(tokens[2])
        if pair is None or order is None:
            if orders:
                break
            continue
        orders[pair] = order
    return orders or None


def _candidate_files(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    *,
    kinds: Sequence[str] = (),
    suffixes: Sequence[str] = (),
) -> list[Path]:
    """Return declared file paths matching a kind OR a filename suffix."""

    kind_set = {item.lower() for item in kinds}
    suffix_set = {item.lower() for item in suffixes}
    found: list[Path] = []
    for kind, raw, _unused in sources.iter_asset_files(asset):
        path = sources.resolve_asset_path(ctx, asset, raw)
        if path is None:
            continue
        basename = path.name.lower()
        matched = kind in kind_set
        if not matched and suffix_set:
            matched = any(basename.endswith(suffix) for suffix in suffix_set)
        if (kind_set or suffix_set) and not matched:
            continue
        found.append(path)
    return found


def resolve_orbitals(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
) -> tuple[float | None, float | None, str | None]:
    """Resolve HOMO/LUMO (hartree) from one asset; returns ``(homo, lumo, source)``."""

    evidence = sources.asset_evidence(asset)
    homo, lumo, _unit = evidence_homo_lumo(evidence)
    if homo is not None and lumo is not None:
        return homo, lumo, "evidence"

    for path in _candidate_files(ctx, asset, kinds=_FCHK_KINDS, suffixes=_FCHK_SUFFIXES):
        if not path.is_file():
            continue
        homo, lumo = read_fchk_orbital_energies(path)
        if homo is not None and lumo is not None:
            return homo, lumo, str(path)

    for path in _candidate_files(ctx, asset, kinds=("sp_out", "log", "freq_out", "ts_out"), suffixes=_LOG_SUFFIXES):
        if not path.is_file():
            continue
        homo, lumo = read_orca_orbital_energies(path)
        if homo is not None and lumo is not None:
            return homo, lumo, str(path)
    return None, None, None


def resolve_charges(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    priority: Sequence[str],
) -> tuple[list[float] | None, str | None, str | None]:
    """Resolve atomic charges from one asset following the priority list.

    Returns ``(charges, model, source)``.
    """

    declared = evidence_charge_map(sources.asset_evidence(asset))
    normalized_priority = [
        canonical_charge_model(model) or str(model) for model in priority
    ]
    for model in normalized_priority:
        if model in declared:
            return list(declared[model]), model, "evidence"

    for model in normalized_priority:
        if model == "MULLIKEN":
            # ORCA prints these at the default print level; an fchk is only a
            # fallback for Gaussian-shaped assets.
            output_kinds = ("sp_out", "log", "freq_out", "ts_out", "out")
            for path in _candidate_files(
                ctx, asset, kinds=output_kinds, suffixes=_LOG_SUFFIXES
            ):
                if not path.is_file():
                    continue
                charges = read_orca_mulliken_charges(path)
                if charges:
                    return charges, model, str(path)
            for path in _candidate_files(
                ctx, asset, kinds=output_kinds, suffixes=_LOG_SUFFIXES
            ):
                if not path.is_file():
                    continue
                charges = read_orca_loewdin_charges(path)
                if charges:
                    return charges, "Loewdin", str(path)
            for path in _candidate_files(
                ctx, asset, kinds=_FCHK_KINDS, suffixes=_FCHK_SUFFIXES
            ):
                if not path.is_file():
                    continue
                charges = read_fchk_charges(path, model)
                if charges:
                    return charges, model, str(path)
        elif model == "CM5":
            for path in _candidate_files(ctx, asset, kinds=_FCHK_KINDS, suffixes=_FCHK_SUFFIXES):
                if not path.is_file():
                    continue
                charges = read_fchk_charges(path, model)
                if charges:
                    return charges, model, str(path)
        elif model == "NBO":
            candidates = _candidate_files(ctx, asset, kinds=("nbo", "log", "sp_out", "freq_out"), suffixes=_NBO_SUFFIXES)
            for path in candidates:
                if not path.is_file():
                    continue
                charges = read_nbo_charges(path)
                if charges:
                    return charges, model, str(path)
        elif model == "Hirshfeld":
            for path in _candidate_files(ctx, asset, kinds=("log", "sp_out", "freq_out", "out"), suffixes=_LOG_SUFFIXES):
                if not path.is_file():
                    continue
                charges = read_hirshfeld_charges(path)
                if charges:
                    return charges, model, str(path)
        elif model == "Mayer":
            for path in _candidate_files(ctx, asset, kinds=("log", "sp_out", "freq_out", "out"), suffixes=_LOG_SUFFIXES):
                if not path.is_file():
                    continue
                charges = read_mayer_charges(path)
                if charges:
                    return charges, model, str(path)
    return None, None, None


def resolve_bond_orders(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    priority: Sequence[str],
) -> tuple[dict[tuple[int, int], float] | None, str | None, str | None]:
    """Resolve reaction-center bond orders from one asset (0-based pairs)."""

    declared = evidence_bond_orders(sources.asset_evidence(asset))
    for model in priority:
        canonical = str(model or "").strip()
        if canonical.lower() in ("evidence", "declared"):
            if declared:
                return dict(declared), "evidence", "evidence"
        elif canonical.lower() in ("nbo_wiberg", "wiberg", "nbo"):
            for path in _candidate_files(
                ctx,
                asset,
                kinds=("nbo", "log", "sp_out", "freq_out"),
                suffixes=_NBO_SUFFIXES,
            ):
                if not path.is_file():
                    continue
                orders = read_nbo_wiberg_bond_orders(path)
                if orders:
                    return orders, "NBO_Wiberg", str(path)
        elif canonical.lower() in ("mayer", "mayer_bond_orders"):
            for path in _candidate_files(ctx, asset, kinds=("log", "sp_out", "freq_out", "out"), suffixes=_LOG_SUFFIXES):
                if not path.is_file():
                    continue
                orders = read_mayer_bond_orders(path)
                if orders:
                    return orders, "Mayer", str(path)
    return None, None, None


def sum_center_charge(
    charges: Sequence[float],
    center_atoms: Sequence[int],
) -> float | None:
    """Sum the charges on the reaction-center atoms (validates indices)."""

    if not charges or not center_atoms:
        return None
    total = 0.0
    for index in center_atoms:
        if index < 0 or index >= len(charges):
            return None
        total += float(charges[index])
    return total


def mean_bond_order(
    orders: Mapping[tuple[int, int], float],
    pairs: Sequence[tuple[int, int]],
) -> float | None:
    """Mean bond order over the declared center pairs (all must be present)."""

    values: list[float] = []
    for pair in pairs:
        value = orders.get(pair)
        if value is None:
            value = orders.get((pair[1], pair[0]))
        if value is None:
            return None
        values.append(float(value))
    if not values:
        return None
    return sum(values) / len(values)


__all__ = [
    "CHARGE_MODEL_ALIASES",
    "canonical_charge_model",
    "evidence_bond_orders",
    "evidence_charge_map",
    "evidence_homo_lumo",
    "mean_bond_order",
    "read_fchk_charges",
    "read_fchk_orbital_energies",
    "read_hirshfeld_charges",
    "read_mayer_bond_orders",
    "read_mayer_charges",
    "read_nbo_charges",
    "read_nbo_wiberg_bond_orders",
    "read_orca_loewdin_charges",
    "read_orca_mayer_charges",
    "read_orca_mulliken_charges",
    "read_orca_orbital_energies",
    "resolve_bond_orders",
    "resolve_charges",
    "resolve_orbitals",
    "sum_center_charge",
]
