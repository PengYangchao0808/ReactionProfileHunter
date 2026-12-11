"""ORCA Hessian file sections (``$atoms`` / ``$hessian`` / frequencies / modes).

Moved verbatim from ``rph_core.steps.refinement.engine.RefinementEngine``:

* ``_parse_orca_hessian_vibrations`` -- ``$vibrational_frequencies`` and
  ``$normal_modes`` of a ``.hess`` file (consumer: ``_build_ts_normal_mode_payload``);
* ``_recover_normal_modes_from_hessian_section`` -- diagonalisation of the
  mass-weighted ``$hessian`` used when ORCA 6.1.1 writes an all-zero
  ``$normal_modes`` block.

The legacy pair returns ``([], None)`` for a file without these sections --
indistinguishable from "no vibrational data".  The kernel reports the missing
section, and it checks what the legacy code never checked: the declared
Hessian dimension against the atom count, and the shape of the mode matrix
against ``3 * N_atoms`` and the number of frequencies.

Section names follow the legacy ``$section`` format.  No real ORCA ``.hess``
file exists in the repository; the format assumption is inherited from the
legacy code and its tests and is listed as NOT_VERIFIED in the report.

Row-to-column rule (legacy, verbatim): inside a block a line ``<row> v1 v2...``
fills the block's active columns *from the first one*, so a row that prints
fewer values than the block has columns fills the leading columns.  The
fixtures therefore print every value of a block on every row.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

import numpy as np
from numpy.typing import NDArray

from acp_qc_io._core import build_result
from acp_qc_io.termination import data_diagnostics, data_document
from acp_qc_io.types import (
    ATOM_COUNT_MISMATCH,
    HESSIAN_DIMENSION_MISMATCH,
    MALFORMED_NUMERIC_VALUE,
    MISSING_HESSIAN_SECTION,
    MISSING_NORMAL_MODES_SECTION,
    NORMAL_MODES_RECOVERED,
    NORMAL_MODES_UNAVAILABLE,
    Diagnostic,
    ParseResult,
)

__all__ = ["HessianData", "parse_hessian", "recover_normal_modes"]

#: (legacy, verbatim) a ``$name`` section of a Hessian file.
_SECTION_TEMPLATE = r"(?ms)^\${name}\s*$\n(.*?)(?=^\$|\Z)"
_INTEGER_TOKEN_RE = re.compile(r"[+-]?\d+")


@dataclass(frozen=True)
class HessianData:
    """What a Hessian file declares, with unavailable pieces set to ``None``."""

    #: all printed vibrational frequencies (cm\\ :sup:`-1`), ascending index
    frequencies_cm1: tuple[float, ...]
    #: mass-weighted normal modes, one column per frequency index
    normal_modes: NDArray[np.float64] | None
    #: ``normal_modes_section`` | ``recovered_from_hessian`` | ``unavailable``
    mode_source: str
    #: ``(atomic number, mass)`` per atom, or ``None`` when absent
    atoms: NDArray[np.float64] | None
    #: symmetrised force-constant matrix as read, or ``None`` when unusable
    hessian: NDArray[np.float64] | None


def _section_lines(content: str, name: str) -> list[str]:
    match = re.search(_SECTION_TEMPLATE.format(name=re.escape(name)), content)
    return match.group(1).splitlines() if match else []


def _read_atoms(atoms_lines: Sequence[str]) -> tuple[int, list[float]]:
    """(legacy, verbatim) ``<count>`` then ``<Z> <mass>`` lines."""

    atom_lines = list(atoms_lines)
    n_atoms = int(atom_lines[0].strip())
    masses = [float(line.split()[1]) for line in atom_lines[1 : 1 + n_atoms]]
    return n_atoms, masses


def _read_dense_matrix(
    matrix_lines: Sequence[str], *, square: bool
) -> tuple[int, int, NDArray[np.float64]]:
    """(legacy loop, verbatim) read a blocked matrix.

    The first line is the header: one number (``<size>``, ``$hessian``) or two
    (``<rows> <columns>``, ``$normal_modes``).  A line whose tokens are all
    integers opens a block of active columns; each following line is
    ``<row> v1 v2 ...`` whose values fill the active columns from the first
    one.  Fortran ``D`` exponents are accepted.  Returns ``(rows, columns,
    matrix)``; a malformed header raises ``ValueError``.
    """

    lines = list(matrix_lines)
    header = [int(token) for token in lines[0].split()[:2]]
    if square:
        if len(header) != 1:
            raise ValueError("the Hessian header must be a single size")
        dimensions = [header[0], header[0]]
    else:
        dimensions = header
    rows, columns = dimensions
    if rows <= 0 or columns <= 0:
        raise ValueError("non-positive matrix dimensions")
    matrix = np.zeros((rows, columns), dtype=float)
    active_columns: list[int] = []
    for line in lines[1:]:
        tokens = line.split()
        if not tokens:
            continue
        if all(_INTEGER_TOKEN_RE.fullmatch(token) for token in tokens):
            active_columns = [int(token) for token in tokens]
            continue
        if not active_columns or len(tokens) != len(active_columns) + 1:
            continue
        try:
            row = int(tokens[0])
            values = [float(token.replace("D", "E")) for token in tokens[1:]]
        except ValueError:
            continue
        if 0 <= row < rows:
            for column, value in zip(active_columns, values):
                if 0 <= column < columns:
                    matrix[row, column] = value
    return rows, columns, matrix


def _read_frequencies(frequency_lines: Sequence[str]) -> tuple[dict[int, float], int]:
    """(legacy, verbatim) ``<index> <value>`` lines after the count line."""

    frequencies: dict[int, float] = {}
    bad = 0
    for line in list(frequency_lines)[1:]:
        tokens = line.split()
        if len(tokens) < 2:
            continue
        try:
            frequencies[int(tokens[0])] = float(tokens[1].replace("D", "E"))
        except ValueError:
            bad += 1
    return frequencies, bad


def _mass_weighted_eigenvectors(masses: Sequence[float], matrix: NDArray[np.float64]) -> NDArray[np.float64]:
    """(legacy, verbatim) symmetrise, mass-weight, diagonalise."""

    size = matrix.shape[0]
    matrix = (matrix + matrix.T) / 2.0
    inv_sqrt_m = np.repeat(1.0 / np.sqrt(np.asarray(masses, dtype=float)), 3)
    mass_weighted = matrix * inv_sqrt_m[:, None] * inv_sqrt_m[None, :]
    try:
        _eigenvalues, eigenvectors = np.linalg.eigh(mass_weighted)
    except np.linalg.LinAlgError:
        raise ValueError("the mass-weighted Hessian could not be diagonalised") from None
    if eigenvectors.shape[1] != size:
        raise ValueError("unexpected eigenvector shape")
    return eigenvectors


def recover_normal_modes(source: str | bytes) -> ParseResult[NDArray[np.float64]]:
    """Mass-weighted normal modes from ``$atoms`` + ``$hessian`` (legacy recovery).

    Columns are eigenvectors sorted ascending by eigenvalue, so column ``i``
    belongs to frequency index ``i``.  The legacy function returns ``None`` for
    every problem (missing section, bad count, dimension ``!= 3 * N``); the
    kernel keeps ``None`` as the value and names the cause.
    """

    document = data_document(source)
    diagnostics = data_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    content = document.final_text
    atoms_lines = _section_lines(content, "atoms")
    hessian_lines = _section_lines(content, "hessian")
    value = None
    if not atoms_lines or not hessian_lines:
        diagnostics.append(
            Diagnostic(
                MISSING_HESSIAN_SECTION,
                message=(
                    "the Hessian file needs both an $atoms and a $hessian section "
                    f"(found: atoms={'yes' if atoms_lines else 'no'}, hessian={'yes' if hessian_lines else 'no'})"
                ),
            )
        )
    else:
        try:
            n_atoms, masses = _read_atoms(atoms_lines)
            if n_atoms <= 0:
                raise ValueError("non-positive atom count")
            size, _columns, matrix = _read_dense_matrix(hessian_lines, square=True)
        except (ValueError, IndexError):
            diagnostics.append(
                Diagnostic(
                    MISSING_HESSIAN_SECTION,
                    message="the $atoms or $hessian section is malformed (count line or numeric value)",
                )
            )
        else:
            if size != 3 * n_atoms or size <= 0:
                diagnostics.append(
                    Diagnostic(
                        HESSIAN_DIMENSION_MISMATCH,
                        message=(
                            f"the Hessian declares {size} rows but 3 * {n_atoms} atom(s) = "
                            f"{3 * n_atoms} are required"
                        ),
                    )
                )
            elif not np.any(matrix):
                diagnostics.append(
                    Diagnostic(
                        NORMAL_MODES_UNAVAILABLE,
                        message="the $hessian section holds no non-zero value",
                    )
                )
            else:
                try:
                    value = _mass_weighted_eigenvectors(masses, matrix)
                except ValueError as exc:
                    diagnostics.append(Diagnostic(NORMAL_MODES_UNAVAILABLE, message=str(exc)))
    return build_result(value, diagnostics, source=document.source, termination=document.termination)


def parse_hessian(
    source: str | bytes, *, expected_atoms: int | None = None
) -> ParseResult[HessianData]:
    """Frequencies, normal modes, atoms and Hessian of a ``.hess`` file.

    * no ``$vibrational_frequencies`` section -> ``failed`` / ``None`` /
      ``MISSING_HESSIAN_SECTION``;
    * ``expected_atoms`` given and different from ``$atoms`` -> ``failed`` /
      ``None`` / ``ATOM_COUNT_MISMATCH`` (the file describes another molecule);
    * ``$hessian`` dimension ``!= 3 * N`` or a mode matrix whose shape does not
      fit ``3 * N`` rows / one column per frequency -> ``partial`` with the
      inconsistent piece set to ``None`` and ``HESSIAN_DIMENSION_MISMATCH``;
    * all-zero ``$normal_modes`` -> modes recovered from ``$hessian``
      (``NORMAL_MODES_RECOVERED``, warning) or ``normal_modes=None`` with
      ``NORMAL_MODES_UNAVAILABLE``.
    """

    document = data_document(source)
    diagnostics = data_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    content = document.final_text
    frequency_lines = _section_lines(content, "vibrational_frequencies")
    mode_lines = _section_lines(content, "normal_modes")
    atoms_lines = _section_lines(content, "atoms")
    hessian_lines = _section_lines(content, "hessian")
    if not frequency_lines and not mode_lines and not hessian_lines:
        diagnostics.append(
            Diagnostic(
                MISSING_HESSIAN_SECTION,
                message=(
                    "none of $vibrational_frequencies, $normal_modes or $hessian was found; "
                    "this is not a Hessian file in the expected format"
                ),
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)

    n_atoms: int | None = None
    atoms: NDArray[np.float64] | None = None
    masses: list[float] | None = None
    if atoms_lines:
        try:
            n_atoms, masses = _read_atoms(atoms_lines)
            numbers = [float(line.split()[0]) for line in atoms_lines[1 : 1 + n_atoms]]
            atoms = np.asarray(list(zip(numbers, masses)), dtype=float)
        except (ValueError, IndexError):
            diagnostics.append(
                Diagnostic(MISSING_HESSIAN_SECTION, message="the $atoms section is malformed")
            )
            n_atoms, masses, atoms = None, None, None
    if n_atoms is not None and expected_atoms is not None and n_atoms != expected_atoms:
        diagnostics.append(
            Diagnostic(
                ATOM_COUNT_MISMATCH,
                message=f"the Hessian file describes {n_atoms} atom(s), {expected_atoms} expected",
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)

    by_index, bad_frequencies = _read_frequencies(frequency_lines)
    if bad_frequencies:
        diagnostics.append(
            Diagnostic(
                MALFORMED_NUMERIC_VALUE,
                message=f"{bad_frequencies} vibrational frequency value(s) are not numbers and were skipped",
            )
        )
    frequencies = tuple(by_index[index] for index in sorted(by_index))
    if frequency_lines and not frequencies:
        diagnostics.append(
            Diagnostic(
                MISSING_HESSIAN_SECTION,
                message="the $vibrational_frequencies section holds no parsable frequency",
            )
        )
    elif not frequency_lines:
        diagnostics.append(
            Diagnostic(MISSING_HESSIAN_SECTION, message="no $vibrational_frequencies section")
        )

    hessian: NDArray[np.float64] | None = None
    if hessian_lines and n_atoms is not None:
        try:
            size, columns, raw = _read_dense_matrix(hessian_lines, square=True)
        except (ValueError, IndexError):
            size, columns, raw = -1, -1, None
            diagnostics.append(
                Diagnostic(MISSING_HESSIAN_SECTION, message="the $hessian section is malformed")
            )
        if raw is not None and (size != 3 * n_atoms or columns != size):
            diagnostics.append(
                Diagnostic(
                    HESSIAN_DIMENSION_MISMATCH,
                    message=(
                        f"the Hessian declares {size} x {columns} but 3 * {n_atoms} atom(s) = "
                        f"{3 * n_atoms} square rows are required"
                    ),
                )
            )
        elif raw is not None:
            hessian = (raw + raw.T) / 2.0

    normal_modes: NDArray[np.float64] | None = None
    mode_source = "unavailable"
    if not mode_lines:
        diagnostics.append(Diagnostic(MISSING_NORMAL_MODES_SECTION, message="no $normal_modes section"))
    else:
        try:
            rows, columns, matrix = _read_dense_matrix(mode_lines, square=False)
        except (TypeError, ValueError, IndexError):
            rows, columns, matrix = -1, -1, None
            diagnostics.append(
                Diagnostic(MISSING_NORMAL_MODES_SECTION, message="the $normal_modes header is malformed")
            )
        if matrix is not None and np.any(matrix):
            normal_modes, mode_source = matrix, "normal_modes_section"
        elif matrix is not None:
            recovered = None
            if masses is not None and hessian is not None:
                try:
                    recovered = _mass_weighted_eigenvectors(masses, hessian)
                except ValueError as exc:
                    diagnostics.append(Diagnostic(NORMAL_MODES_UNAVAILABLE, message=str(exc)))
            if recovered is None:
                diagnostics.append(
                    Diagnostic(
                        NORMAL_MODES_UNAVAILABLE,
                        message=(
                            "the $normal_modes block is all zeros and no mode could be recovered "
                            "from $atoms + $hessian"
                        ),
                    )
                )
            else:
                normal_modes, mode_source = recovered, "recovered_from_hessian"
                diagnostics.append(
                    Diagnostic(
                        NORMAL_MODES_RECOVERED,
                        severity="warning",
                        message=(
                            "the $normal_modes block is all zeros; mass-weighted normal modes were "
                            "recovered by diagonalising $hessian"
                        ),
                    )
                )
    if normal_modes is not None and n_atoms is not None:
        expected_rows = 3 * n_atoms
        expected_columns = len(frequencies) if frequencies else normal_modes.shape[1]
        if normal_modes.shape[0] != expected_rows or normal_modes.shape[1] != expected_columns:
            diagnostics.append(
                Diagnostic(
                    HESSIAN_DIMENSION_MISMATCH,
                    message=(
                        f"the normal-mode matrix is {normal_modes.shape[0]} x "
                        f"{normal_modes.shape[1]} but 3 * {n_atoms} rows and {expected_columns} "
                        "frequency column(s) are required"
                    ),
                )
            )
            normal_modes, mode_source = None, "unavailable"

    if not frequencies and normal_modes is None and hessian is None:
        value = None
    else:
        value = HessianData(
            frequencies_cm1=frequencies,
            normal_modes=normal_modes,
            mode_source=mode_source,
            atoms=atoms,
            hessian=hessian,
        )
    return build_result(value, diagnostics, source=document.source, termination=document.termination)
