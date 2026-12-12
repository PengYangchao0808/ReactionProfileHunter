"""Normal-mode vectors printed in an ORCA frequency output.

Three legacy parsers of the *same physics* live in three RPH modules; all are
moved here verbatim:

* ``rph_core.utils.orca_interface._parse_orca_displacement_vectors`` --
  ORCA 5 ``CARTESIAN DISPLACEMENTS`` blocks, imaginary modes only, Cartesian
  (already deweighted) displacement vectors keyed by an imaginary-mode ordinal;
* ``rph_core.utils.orca_interface.parse_orca6_normal_mode_vectors`` (+ its
  ``_ELEMENT_MASS`` table) -- ORCA 6 ``NORMAL MODES`` blocks, mass-weighted,
  deweighted by ``sqrt(m)`` and renormalised, keyed by ORCA's mode index;
* ``rph_core.v5.planning.executor._parse_normal_modes`` -- the same ORCA 6
  blocks kept *mass-weighted*, as plain lists;
* ``rph_core.steps.refinement.engine.RefinementEngine._demass_weight_mode_vectors``.

Deliberate differences from the legacy code (each has a two-test record in the
report):

* a missing section is ``failed`` / ``None`` / ``MISSING_*_SECTION``, never an
  empty mapping that looks like "no imaginary mode";
* an element without a table entry raises :class:`UnknownElementError` instead
  of silently receiving the carbon mass ``12.011``; pass
  ``unknown_element_mass=LEGACY_UNKNOWN_ELEMENT_MASS`` to reproduce the
  legacy numbers bit for bit.
"""

from __future__ import annotations

import re
from typing import Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

from acp_qc_io._core import build_result
from acp_qc_io.termination import output_diagnostics, output_document
from acp_qc_io.types import (
    MISSING_DISPLACEMENT_SECTION,
    MISSING_NORMAL_MODES_SECTION,
    NORMAL_MODES_INCOMPLETE,
    Diagnostic,
    ParseResult,
)

__all__ = [
    "ELEMENT_MASS",
    "LEGACY_UNKNOWN_ELEMENT_MASS",
    "UnknownElementError",
    "demass_weight_mode_vectors",
    "element_masses",
    "parse_displacement_vectors",
    "parse_mass_weighted_normal_modes",
    "parse_orca6_normal_mode_vectors",
]


class UnknownElementError(ValueError):
    """No mass is tabulated for an element symbol and no fallback was given."""


#: (legacy, verbatim) ``orca_interface._ELEMENT_MASS`` -- 25 elements only.
ELEMENT_MASS: Mapping[str, float] = {
    "H": 1.008, "He": 4.003, "Li": 6.941, "Be": 9.012, "B": 10.811, "C": 12.011,
    "N": 14.007, "O": 15.999, "F": 18.998, "Ne": 20.180, "Na": 22.990, "Mg": 24.305,
    "Al": 26.982, "Si": 28.086, "P": 30.974, "S": 32.065, "Cl": 35.453, "Ar": 39.948,
    "K": 39.098, "Ca": 40.078, "Fe": 55.845, "Cu": 63.546, "Zn": 65.380,
    "Br": 79.904, "I": 126.904,
}

#: The mass the legacy code substitutes for any symbol missing from the table
#: (the carbon mass).  Named, never applied silently.
LEGACY_UNKNOWN_ELEMENT_MASS = 12.011


def element_masses(
    element_symbols: Sequence[str], *, unknown_element_mass: float | None = None
) -> list[float]:
    """Tabulated masses (amu) of ``element_symbols``.

    ``unknown_element_mass=None`` (the default) makes an untabulated symbol an
    error.  The table covers 25 elements; e.g. ``Mn`` is *not* in it.
    """

    masses: list[float] = []
    for symbol in element_symbols:
        key = str(symbol).strip().capitalize()
        mass = ELEMENT_MASS.get(key)
        if mass is None:
            if unknown_element_mass is None:
                raise UnknownElementError(
                    f"no tabulated mass for element {symbol!r}; pass "
                    "unknown_element_mass=LEGACY_UNKNOWN_ELEMENT_MASS to reproduce the "
                    "legacy carbon-mass fallback"
                )
            mass = float(unknown_element_mass)
        masses.append(mass)
    return masses


# ---------------------------------------------------------------------------
# ORCA 5: CARTESIAN DISPLACEMENTS (imaginary modes)
# ---------------------------------------------------------------------------

_DISPLACEMENT_HEADER_RE = re.compile(r"CARTESIAN DISPLACEMENTS\s*\n\s*-+\s*\n")
#: (legacy, verbatim)
_MODE_SPLIT_RE = r"\n\s*(?=Mode:\s*\d+\s*\n)"
_MODE_INDEX_RE = re.compile(r"Mode:\s*(\d+)")
_FREQ_RE = re.compile(r"Freq:\s*([\d\.\-+Ee]+)")
_ATOM_ROW_RE = re.compile(r"\s*Atom\s+\d+\s*:\s+(.*)")


def parse_displacement_vectors(source: str | bytes) -> ParseResult[dict[int, NDArray[np.float64]]]:
    """Imaginary-mode Cartesian displacement vectors of the final job.

    Returns ``{imaginary_ordinal: (N_atoms, 3) array}`` exactly as the legacy
    function (ordinal 0 = first imaginary mode).  An empty mapping is a real
    result -- the section exists and every frequency is real -- and is
    reported ``complete``; a *missing* section is ``failed`` / ``None`` /
    ``MISSING_DISPLACEMENT_SECTION``.
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    content = document.final_text
    section_match = _DISPLACEMENT_HEADER_RE.search(content)
    if not section_match:
        diagnostics.append(
            Diagnostic(
                MISSING_DISPLACEMENT_SECTION,
                message="no CARTESIAN DISPLACEMENTS section in the final job",
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)

    result: dict[int, NDArray[np.float64]] = {}
    section = content[section_match.end():]
    imaginary_count = 0
    incomplete_blocks = 0
    for mode_block in re.split(_MODE_SPLIT_RE, section):
        mode_match = _MODE_INDEX_RE.search(mode_block)
        freq_match = _FREQ_RE.search(mode_block)
        if not mode_match or not freq_match:
            continue
        try:
            freq = float(freq_match.group(1))
        except ValueError:
            continue
        if freq >= 0:
            continue
        disp_lines: list[tuple[float, float, float]] = []
        for line in mode_block.split("\n"):
            atom_match = _ATOM_ROW_RE.match(line)
            if not atom_match:
                continue
            parts = atom_match.group(1).split()
            if len(parts) < 3:
                continue
            try:
                dx, dy, dz = float(parts[0]), float(parts[1]), float(parts[2])
            except ValueError:
                continue
            disp_lines.append((dx, dy, dz))
        if not disp_lines:
            incomplete_blocks += 1
            continue
        array = np.zeros((len(disp_lines), 3))
        for atom_j, (dx, dy, dz) in enumerate(disp_lines):
            array[atom_j, 0] = dx
            array[atom_j, 1] = dy
            array[atom_j, 2] = dz
        result[imaginary_count] = array
        imaginary_count += 1
    if incomplete_blocks:
        diagnostics.append(
            Diagnostic(
                NORMAL_MODES_INCOMPLETE,
                message=(
                    f"{incomplete_blocks} imaginary-mode block(s) carry no displacement vector "
                    "(the section is cut off or malformed)"
                ),
            )
        )
    return build_result(result, diagnostics, source=document.source, termination=document.termination)


# ---------------------------------------------------------------------------
# ORCA 6: NORMAL MODES (mass-weighted -> deweighted Cartesian)
# ---------------------------------------------------------------------------

_HEADER_ROW_RE = re.compile(r"^\s*\d+(\s+\d+)*\s*$")
_NORMAL_MODES_TITLE = "NORMAL MODES"
#: an ORCA section rule (a line of dashes) ends the NORMAL MODES section
_SECTION_RULE_RE = re.compile(r"-{10,}")


def _deweight(modes: dict[int, list[float]], masses: Sequence[float]) -> dict[int, NDArray[np.float64]]:
    """(legacy, verbatim) mass-deweight, renormalise, drop unusable modes."""

    n_atoms = len(masses)
    mass_array = np.asarray(masses, dtype=np.float64)
    result: dict[int, NDArray[np.float64]] = {}
    for mode_index, values in modes.items():
        if len(values) != 3 * n_atoms:
            continue
        raw = np.asarray(values, dtype=np.float64).reshape((n_atoms, 3))
        deweighted = raw * np.sqrt(mass_array)[:, None]
        norm = float(np.linalg.norm(deweighted))
        if norm <= 1e-12:
            continue
        result[mode_index] = deweighted / norm
    return result


def _parse_normal_mode_rows(
    lines: Sequence[str], start: int
) -> tuple[dict[int, list[float]], int]:
    """(legacy loop, verbatim) read the blocks after the ``NORMAL MODES`` title.

    Returns the raw mass-weighted modes and the number of malformed numeric
    tokens (the legacy loop raises ``ValueError`` on them; they are skipped
    and reported here instead).
    """

    modes: dict[int, list[float]] = {}
    active_modes: list[int] = []
    bad_tokens = 0
    for line in lines[start + 1:]:
        if _HEADER_ROW_RE.match(line):
            active_modes = [int(token) for token in line.split()]
            continue
        tokens = line.split()
        if not tokens or not tokens[0].isdigit():
            continue
        row = int(tokens[0])
        if active_modes and row == 0 and not modes:
            modes = {mode: [] for mode in active_modes}
            for offset, value in enumerate(tokens[1:]):
                if offset < len(active_modes):
                    try:
                        modes[active_modes[offset]].append(float(value))
                    except ValueError:
                        bad_tokens += 1
            continue
        if not active_modes:
            continue
        for offset, value in enumerate(tokens[1:]):
            if offset < len(active_modes):
                try:
                    modes.setdefault(active_modes[offset], []).append(float(value))
                except ValueError:
                    bad_tokens += 1
    return modes, bad_tokens


def parse_orca6_normal_mode_vectors(
    source: str | bytes,
    element_symbols: Sequence[str],
    *,
    unknown_element_mass: float | None = None,
) -> ParseResult[dict[int, NDArray[np.float64]]]:
    """ORCA 6 ``NORMAL MODES`` as deweighted Cartesian displacement vectors.

    ``{mode_index: (N_atoms, 3) unit vector}``, identical to the legacy
    function for tabulated elements.  The mass table is the legacy 25-element
    table; an untabulated symbol raises :class:`UnknownElementError` unless
    ``unknown_element_mass`` is given explicitly.
    """

    masses = element_masses(element_symbols, unknown_element_mass=unknown_element_mass)
    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    lines = document.final_text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if line.strip() == _NORMAL_MODES_TITLE), None
    )
    if start is None:
        diagnostics.append(
            Diagnostic(
                MISSING_NORMAL_MODES_SECTION,
                message="no NORMAL MODES title in the final job",
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    raw_modes, bad_tokens = _parse_normal_mode_rows(lines, start)
    title_line = document.final_job.first_line + start
    value = _deweight(raw_modes, masses)
    dropped = sorted(set(raw_modes) - set(value))
    if not value:
        diagnostics.append(
            Diagnostic(
                NORMAL_MODES_INCOMPLETE,
                message=(
                    "the NORMAL MODES block holds no complete mode with 3 values per atom "
                    f"({len(raw_modes)} raw mode(s), {bad_tokens} non-numeric value(s); a "
                    "truncated block or an element list that does not match the output)"
                ),
                line_number=title_line,
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    if dropped or bad_tokens:
        diagnostics.append(
            Diagnostic(
                NORMAL_MODES_INCOMPLETE,
                message=(
                    f"{len(value)} of {len(raw_modes)} normal mode(s) could be deweighted; "
                    f"absent: {dropped or 'none'}; non-numeric values skipped: {bad_tokens}"
                ),
                line_number=title_line,
            )
        )
    return build_result(value, diagnostics, source=document.source, termination=document.termination)


def parse_mass_weighted_normal_modes(
    source: str | bytes, n_atoms: int
) -> ParseResult[dict[int, list[float]]]:
    """ORCA 6 ``NORMAL MODES`` kept mass-weighted (legacy executor parser).

    ``{mode_index: [3*n_atoms floats]}``; blocks that do not carry exactly
    ``3 * n_atoms`` rows of six values are ignored by the legacy loop.  The
    kernel reports such a block as ``NORMAL_MODES_INCOMPLETE``: ``failed`` when
    nothing could be read, ``partial`` when only some modes were.
    """

    if not isinstance(n_atoms, int) or isinstance(n_atoms, bool) or n_atoms <= 0:
        raise ValueError("n_atoms must be a positive integer")
    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    lines = document.final_text.splitlines()
    try:
        start = next(index for index, line in enumerate(lines) if line.strip() == _NORMAL_MODES_TITLE)
    except StopIteration:
        diagnostics.append(
            Diagnostic(MISSING_NORMAL_MODES_SECTION, message="no NORMAL MODES title in the final job")
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)

    n_coords = 3 * n_atoms
    modes: dict[int, list[float]] = {}
    cursor = start + 1
    rejected_blocks = 0
    header_blocks = 0
    complete_blocks = 0
    in_section = True
    underline_seen = False
    while cursor < len(lines):
        stripped = lines[cursor].strip()
        if in_section and _SECTION_RULE_RE.fullmatch(stripped):
            if underline_seen:
                in_section = False  # counting stops at the next section; parsing does not
            else:
                underline_seen = True  # the rule right under the title
        header = lines[cursor].split()
        if (
            in_section
            and underline_seen
            and 1 <= len(header) <= 6
            and all(token.isdigit() for token in header)
        ):
            header_blocks += 1
        if len(header) == 6 and all(token.isdigit() for token in header):
            indices = [int(token) for token in header]
            rows: list[list[float]] = []
            probe = cursor + 1
            while probe < len(lines) and len(rows) < n_coords:
                parts = lines[probe].split()
                if len(parts) != 7 or not parts[0].isdigit():
                    break
                try:
                    rows.append([float(value) for value in parts[1:]])
                except ValueError:
                    break
                probe += 1
            if len(rows) == n_coords:
                for column, mode_index in enumerate(indices):
                    modes[mode_index] = [rows[coordinate][column] for coordinate in range(n_coords)]
                cursor = probe
                complete_blocks += 1
                continue
            rejected_blocks += 1
        cursor += 1

    title_line = document.final_job.first_line + start
    if not modes:
        diagnostics.append(
            Diagnostic(
                NORMAL_MODES_INCOMPLETE,
                message=(
                    f"no NORMAL MODES block carries the {n_coords} coordinate rows expected "
                    f"for {n_atoms} atom(s)"
                ),
                line_number=title_line,
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    if rejected_blocks or header_blocks > complete_blocks:
        diagnostics.append(
            Diagnostic(
                NORMAL_MODES_INCOMPLETE,
                message=(
                    f"{header_blocks - complete_blocks} NORMAL MODES block(s) were skipped: "
                    f"{rejected_blocks} do not carry {n_coords} coordinate rows, and a block "
                    "with fewer than six modes is dropped (legacy rule); the returned modes are "
                    "not the full spectrum"
                ),
                line_number=title_line,
            )
        )
    return build_result(modes, diagnostics, source=document.source, termination=document.termination)


def demass_weight_mode_vectors(
    displacements: NDArray[np.float64],
    symbols: Sequence[str],
    *,
    unknown_element_mass: float | None = None,
) -> NDArray[np.float64] | None:
    """Deweight mass-weighted mode vectors by ``sqrt(m)`` and renormalise.

    (legacy, verbatim; ``RefinementEngine._demass_weight_mode_vectors``).
    Returns ``None`` when the shape does not match the symbol list or the
    mode is a zero vector; an untabulated symbol raises unless
    ``unknown_element_mass`` is given.
    """

    masses = element_masses(symbols, unknown_element_mass=unknown_element_mass)
    if displacements.ndim != 2 or displacements.shape[0] != len(symbols):
        return None
    mass_array = np.asarray(masses, dtype=float)
    deweighted = displacements * np.sqrt(mass_array)[:, None]
    norm = float(np.linalg.norm(deweighted))
    if norm <= 1e-12:
        return None
    return deweighted / norm
