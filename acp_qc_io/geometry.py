"""Geometry text: ORCA coordinate blocks and XYZ frames.

Moved verbatim:

* the ``CARTESIAN COORDINATES (ANGSTROEM)`` block regular expression and the
  line reader ``_parse_orca_angstrom_lines`` of
  ``rph_core.utils.orca_interface`` (three identical copies in the old file:
  ``extract_last_orca_geometry_xyz_text``, ``ORCAInterface._parse_output`` and
  ``ORCAInterface._extract_orca_coordinates_from_out``);
* the multi-frame walker of ``orca_interface._extract_last_xyz_frame_text`` and
  ``irc_trajectory.parse_irc_trajectory_file``;
* ``executor._count_xyz_frames`` and ``executor._read_xyz``.

Legacy differences, each with a two-test record in the report:

* an atom-count line of zero or negative makes the legacy walkers loop forever
  (``-2``) or return junk (``0`` / ``-1``); the kernel stops with
  ``INVALID_ATOM_COUNT``;
* a cut-off last frame is silently replaced by the previous frame by the
  legacy code; the kernel returns that frame with ``partial`` state and
  ``TRUNCATED_XYZ_FRAME``;
* a frame whose atom lines do not parse is returned as text by the legacy
  last-frame helper; the kernel reports ``MALFORMED_XYZ_FRAME``;
* non-finite coordinates are accepted by ``executor._read_xyz``; the kernel
  rejects them (``NON_FINITE_VALUE``).

A mirrored geometry (all coordinates negated) is parsed as exactly that: no
function here re-orients, centres, symmetrises or canonicalises coordinates.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence

import numpy as np
from numpy.typing import NDArray

from acp_qc_io._core import build_result, with_value
from acp_qc_io.termination import (
    data_diagnostics,
    data_document,
    output_diagnostics,
    output_document,
)
from acp_qc_io.types import (
    ATOM_COUNT_MISMATCH,
    INVALID_ATOM_COUNT,
    MALFORMED_XYZ_FRAME,
    MISSING_COORDINATE_SECTION,
    MISSING_XYZ_FRAME,
    MULTIPLE_XYZ_FRAMES,
    NON_FINITE_VALUE,
    TRUNCATED_XYZ_FRAME,
    Diagnostic,
    ParseResult,
)

__all__ = [
    "XyzFrame",
    "angstrom_lines_to_array",
    "coordinate_blocks",
    "count_xyz_frames",
    "final_coordinates",
    "last_xyz_frame",
    "parse_xyz_frame",
    "xyz_frames",
]

#: (legacy, verbatim) the ORCA angstrom coordinate block.
_COORDINATE_BLOCK_RE = re.compile(
    r"CARTESIAN COORDINATES \(ANGSTROEM\)\s*\n-+\n"
    r"((?:\s*[A-Za-z]{1,3}\s+[\d\.\-]+\s+[\d\.\-]+\s+[\d\.\-]+(?:\n|$))+)",
    re.DOTALL,
)


def _angstrom_lines_to_array(lines: Sequence[str]) -> NDArray[np.float64] | None:
    """(legacy, verbatim) ``_parse_orca_angstrom_lines``."""

    coords: list[list[float]] = []
    for line in lines:
        parts = line.strip().split()
        if len(parts) >= 4:
            try:
                coords.append([float(parts[-3]), float(parts[-2]), float(parts[-1])])
            except (ValueError, IndexError):
                continue
    if coords:
        return np.array(coords)
    return None


def angstrom_lines_to_array(lines: Sequence[str]) -> NDArray[np.float64] | None:
    """Parse ORCA ``CARTESIAN COORDINATES (ANGSTROEM)`` block lines into an ``(N, 3)`` array.

    ``(legacy, verbatim)`` -- the single implementation of the former
    ``rph_core.utils.orca_interface._parse_orca_angstrom_lines``.  A line counts when it
    has at least four whitespace-separated fields ending in three numbers; ``None`` is
    returned when no line does.
    """

    return _angstrom_lines_to_array(lines)


def _missing_section(diagnostics: list[Diagnostic], message: str) -> None:
    diagnostics.append(Diagnostic(MISSING_COORDINATE_SECTION, message=message))


def coordinate_blocks(source: str | bytes) -> ParseResult[tuple[NDArray[np.float64], ...]]:
    """Every ``CARTESIAN COORDINATES (ANGSTROEM)`` block of the final job.

    Blocks are returned in file order.  The legacy ``ORCAInterface._parse_output``
    reads the *first* block while the two geometry helpers read the *last* one;
    callers must choose explicitly (see :func:`final_coordinates`).
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    blocks: list[NDArray[np.float64]] = []
    for block in _COORDINATE_BLOCK_RE.findall(document.final_text):
        array = _angstrom_lines_to_array([line for line in block.split("\n") if line.strip()])
        if array is not None:
            blocks.append(array)
    if not blocks:
        _missing_section(diagnostics, "no CARTESIAN COORDINATES (ANGSTROEM) block in the final job")
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    return build_result(tuple(blocks), diagnostics, source=document.source, termination=document.termination)


def final_coordinates(
    source: str | bytes, *, expected_atoms: int | None = None
) -> ParseResult[NDArray[np.float64]]:
    """Last ``CARTESIAN COORDINATES (ANGSTROEM)`` block as an ``(N, 3)`` array.

    ``expected_atoms`` (the atom count of the input geometry) turns a count
    mismatch into ``failed`` / ``None`` / ``ATOM_COUNT_MISMATCH``; the legacy
    helpers return a bare ``None`` for it.
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    coord_blocks = _COORDINATE_BLOCK_RE.findall(document.final_text)
    if not coord_blocks:
        _missing_section(diagnostics, "no CARTESIAN COORDINATES (ANGSTROEM) block in the final job")
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    coord_lines = [line for line in coord_blocks[-1].split("\n") if line.strip()]
    coordinates = _angstrom_lines_to_array(coord_lines)
    if coordinates is None:
        _missing_section(diagnostics, "the last coordinate block holds no parsable line")
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    if expected_atoms is not None and coordinates.shape[0] != expected_atoms:
        diagnostics.append(
            Diagnostic(
                ATOM_COUNT_MISMATCH,
                message=(
                    f"the final geometry has {coordinates.shape[0]} atom(s), "
                    f"{expected_atoms} expected"
                ),
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    return build_result(coordinates, diagnostics, source=document.source, termination=document.termination)


# ---------------------------------------------------------------------------
# XYZ multi-frame walker
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class XyzFrame:
    """One complete XYZ frame."""

    index: int
    start_line: int
    end_line: int
    declared_atoms: int
    symbols: tuple[str, ...]
    coords: NDArray[np.float64]
    comment: str
    text: str


@dataclass(frozen=True)
class _Walk:
    frames: tuple[XyzFrame, ...]
    issues: tuple[Diagnostic, ...]


def _walk_xyz(text: str) -> _Walk:
    lines = text.splitlines()
    frames: list[XyzFrame] = []
    issues: list[Diagnostic] = []
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped or stripped.startswith("---"):
            index += 1
            continue
        try:
            n_atoms = int(stripped)
        except ValueError:
            index += 1
            continue
        if n_atoms <= 0:
            issues.append(
                Diagnostic(
                    INVALID_ATOM_COUNT,
                    message=(
                        f"line {index + 1} declares {n_atoms} atom(s); the frame walk stops here"
                    ),
                    line_number=index + 1,
                    evidence=stripped[:200],
                )
            )
            break
        frame_end = index + n_atoms + 2
        if frame_end > len(lines):
            issues.append(
                Diagnostic(
                    TRUNCATED_XYZ_FRAME,
                    message=(
                        f"the last frame (line {index + 1}) declares {n_atoms} atom(s) but the "
                        f"file ends after {max(0, len(lines) - index - 2)} line(s) of it; it is not used"
                    ),
                    line_number=index + 1,
                    evidence=stripped[:200],
                )
            )
            break
        comment = lines[index + 1].strip()
        coords: list[tuple[float, float, float]] = []
        symbols: list[str] = []
        for row in lines[index + 2:frame_end]:
            tokens = row.split()
            if len(tokens) >= 4:
                try:
                    coords.append((float(tokens[1]), float(tokens[2]), float(tokens[3])))
                except ValueError:
                    continue
                symbols.append(tokens[0])
        if len(coords) == n_atoms:
            frames.append(
                XyzFrame(
                    index=len(frames),
                    start_line=index + 1,
                    end_line=frame_end,
                    declared_atoms=n_atoms,
                    symbols=tuple(symbols),
                    coords=np.array(coords, dtype=np.float64),
                    comment=comment,
                    text="\n".join(lines[index:frame_end]).rstrip() + "\n",
                )
            )
            index = frame_end
            continue
        issues.append(
            Diagnostic(
                MALFORMED_XYZ_FRAME,
                message=(
                    f"frame starting at line {index + 1} declares {n_atoms} atom(s) but only "
                    f"{len(coords)} atom line(s) carry coordinates; it is not used"
                ),
                line_number=index + 1,
                evidence=stripped[:200],
            )
        )
        index = frame_end
    return _Walk(tuple(frames), tuple(issues))


def xyz_frames(source: str | bytes) -> ParseResult[tuple[XyzFrame, ...]]:
    """Every complete XYZ frame of a (possibly multi-frame) file, in order."""

    document = data_document(source)
    diagnostics = data_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    walk = _walk_xyz(document.final_text)
    diagnostics.extend(walk.issues)
    if not walk.frames:
        if not walk.issues:
            diagnostics.append(Diagnostic(MISSING_XYZ_FRAME, message="no complete XYZ frame"))
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    return build_result(walk.frames, diagnostics, source=document.source, termination=document.termination)


def last_xyz_frame(source: str | bytes) -> ParseResult[str]:
    """Text of the last complete XYZ frame (IRC endpoint materialisation).

    The value is the verbatim frame text.  When the last frame is cut off or
    malformed, the previous complete frame is returned with ``partial`` state
    and a diagnostic -- never as if it were the endpoint.
    """

    result = xyz_frames(source)
    return with_value(result, result.value[-1].text if result.value else None)


def count_xyz_frames(source: str | bytes) -> ParseResult[int]:
    """Number of complete XYZ frames (legacy ``executor._count_xyz_frames``)."""

    result = xyz_frames(source)
    return with_value(result, len(result.value) if result.value else None)


def parse_xyz_frame(
    source: str | bytes, *, expected_atoms: int | None = None
) -> ParseResult[XyzFrame]:
    """One strict XYZ frame (legacy ``executor._read_xyz``): symbols and coordinates.

    A file with several frames yields the first one plus a ``warning``
    (``MULTIPLE_XYZ_FRAMES``), which is what the legacy reader does silently.
    """

    document = data_document(source)
    diagnostics = data_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)

    def failed() -> ParseResult[XyzFrame]:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)

    lines = document.final_text.splitlines()
    try:
        count = int(lines[0])
    except (ValueError, IndexError):
        diagnostics.append(
            Diagnostic(
                INVALID_ATOM_COUNT,
                message="the first line of an XYZ file must be the number of atoms",
                line_number=1,
                evidence=(lines[0] if lines else "")[:200],
            )
        )
        return failed()
    if count <= 0:
        diagnostics.append(
            Diagnostic(
                INVALID_ATOM_COUNT,
                message=f"the XYZ frame declares {count} atom(s)",
                line_number=1,
                evidence=lines[0][:200],
            )
        )
        return failed()
    atom_lines = lines[2 : 2 + count]
    if len(atom_lines) < count:
        diagnostics.append(
            Diagnostic(
                TRUNCATED_XYZ_FRAME,
                message=f"the XYZ frame declares {count} atom(s) but holds {len(atom_lines)} line(s)",
                line_number=1,
            )
        )
        return failed()
    symbols: list[str] = []
    coords: list[tuple[float, float, float]] = []
    malformed = 0
    for line in atom_lines:
        parts = line.split()
        if len(parts) < 4:
            malformed += 1
            continue
        try:
            values = (float(parts[1]), float(parts[2]), float(parts[3]))
        except ValueError:
            malformed += 1
            continue
        if not all(math.isfinite(value) for value in values):
            diagnostics.append(
                Diagnostic(
                    NON_FINITE_VALUE,
                    message="the XYZ frame holds a non-finite coordinate",
                    evidence=line.strip()[:200],
                )
            )
            return failed()
        symbols.append(parts[0])
        coords.append(values)
    if malformed:
        diagnostics.append(
            Diagnostic(
                MALFORMED_XYZ_FRAME,
                message=f"{malformed} atom line(s) of the XYZ frame carry no parsable coordinates",
                line_number=3,
            )
        )
        return failed()
    if expected_atoms is not None and count != expected_atoms:
        diagnostics.append(
            Diagnostic(
                ATOM_COUNT_MISMATCH,
                message=f"the XYZ frame has {count} atom(s), {expected_atoms} expected",
                line_number=1,
            )
        )
        return failed()
    frame_count = len(_walk_xyz(document.final_text).frames)
    if frame_count > 1:
        diagnostics.append(
            Diagnostic(
                MULTIPLE_XYZ_FRAMES,
                severity="warning",
                message=(
                    f"the file holds {frame_count} XYZ frames; the first one is returned "
                    "(legacy _read_xyz behaviour)"
                ),
                line_number=count + 3,
            )
        )
    frame = XyzFrame(
        index=0,
        start_line=1,
        end_line=count + 2,
        declared_atoms=count,
        symbols=tuple(symbols),
        coords=np.array(coords, dtype=np.float64),
        comment=lines[1].strip() if len(lines) > 1 else "",
        text="\n".join(lines[: count + 2]).rstrip() + "\n",
    )
    return build_result(frame, diagnostics, source=document.source, termination=document.termination)
