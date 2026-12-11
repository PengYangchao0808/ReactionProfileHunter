"""IRC endpoint and trajectory text.

Moved verbatim:

* ``rph_core.utils.orca_interface._irc_direction_for_filename`` (and its two
  helpers ``_is_irc_full_trajectory`` / ``_is_irc_trajectory``), which take a
  file *name* -- the only part of the IRC endpoint discovery that is text;
  the directory scan that feeds them (``_collect_irc_candidate_files`` /
  ``_resolve_irc_endpoint_sources``) stays in the execution layer;
* ``rph_core.utils.irc_trajectory.parse_irc_trajectory_file`` with its
  comment-line energy reader ``_energy_from_comment``.

Not moved (they are scientific heuristics or file writers, not parsers):
``detect_intermediate_shoulder`` (default 2 kcal/mol window),
``classify_irc_endpoints`` (forming-bond stretch heuristic), ``frame_to_xyz``.

The endpoint pair check repeats the one structural test the legacy
``ORCAInterface.run_irc`` makes: two directions whose final frames are
byte-identical do not define a two-ended path.  A mirrored endpoint (all
coordinates negated, same energy) is a *different* Cartesian geometry and is
never reported as identical -- energies or internal distances are not used
for the comparison.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from acp_qc_io._core import SourceText, build_result, combined_sha256
from acp_qc_io.geometry import XyzFrame, xyz_frames
from acp_qc_io.termination import data_document
from acp_qc_io.types import (
    ATOM_COUNT_MISMATCH,
    FRAME_ENERGY_MISSING,
    IDENTICAL_IRC_ENDPOINTS,
    MISSING_IRC_ENDPOINT,
    NON_FINITE_VALUE,
    Diagnostic,
    NOT_APPLICABLE_TERMINATION,
    ParseResult,
)

__all__ = [
    "IrcEndpoint",
    "IrcEndpoints",
    "IrcFrame",
    "IrcTrajectory",
    "irc_direction_for_filename",
    "irc_endpoints",
    "is_irc_full_trajectory_name",
    "is_irc_trajectory_name",
    "parse_irc_trajectory",
]

#: (legacy, verbatim)
_ORCA_IRC_DIRECTION_RE = re.compile(
    r"(?:^|[_\-.])irc[_\-.](?P<token>f|b|fwd|bwd|forward|backward|reverse)(?=[_\-.]|$)"
)
#: (legacy, verbatim)
_IRC_FULL_TRAJECTORY_TOKENS = ("full_trj", "fulltraj", "full_trajectory")
#: (legacy, verbatim)
_FULL_TRAJECTORY_RE = re.compile(r"(?:^|[_\-.])full(?:_?trj|_?traj|_?trajectory)(?=[_\-.]|$)")


def is_irc_full_trajectory_name(name: str) -> bool:
    """(legacy) ``<base>_IRC_Full_trj.xyz`` -- a stitched path, never an endpoint."""

    lowered = name.lower()
    if any(token in lowered for token in _IRC_FULL_TRAJECTORY_TOKENS):
        return True
    return bool(_FULL_TRAJECTORY_RE.search(lowered))


def is_irc_trajectory_name(name: str) -> bool:
    """(legacy) ``_trj`` / ``_traj`` / ``trajectory`` in the name."""

    lowered = name.lower()
    return any(token in lowered for token in ("_trj", "_traj", "trajectory"))


def irc_direction_for_filename(name: str) -> str | None:
    """(legacy, verbatim) classify an IRC artefact name as forward / backward / None.

    Recognises ORCA's ``_IRC_F`` / ``_IRC_B`` and ``_IRC_F_trj`` / ``_IRC_B_trj``
    as well as the historical ``forward`` / ``fwd`` / ``backward`` / ``reverse`` /
    ``bwd`` tokens.  The combined ``_IRC_Full_trj`` trajectory is deliberately
    *not* classified.
    """

    lowered = name.lower()
    if is_irc_full_trajectory_name(lowered):
        return None
    orca_match = _ORCA_IRC_DIRECTION_RE.search(lowered)
    if orca_match:
        token = orca_match.group("token")
        return "forward" if token in {"f", "fwd", "forward"} else "backward"
    if "forward" in lowered or re.search(r"(^|[_\-.])fwd([_\-.]|$)", lowered):
        return "forward"
    if (
        "backward" in lowered
        or "reverse" in lowered
        or re.search(r"(^|[_\-.])bwd([_\-.]|$)", lowered)
    ):
        return "backward"
    return None


@dataclass(frozen=True)
class IrcFrame:
    """One trajectory frame; ``energy_hartree`` is ``None`` when not printed."""

    index: int
    start_line: int
    symbols: tuple[str, ...]
    coords: NDArray[np.float64]
    energy_hartree: float | None
    comment: str


@dataclass(frozen=True)
class IrcTrajectory:
    """Frames of one IRC direction; ``direction`` is the legacy file-name label."""

    direction: str
    frames: tuple[IrcFrame, ...]


def _energy_from_comment(comment: str) -> float | None:
    """(legacy loop, verbatim) energy of an ORCA trajectory comment line."""

    tokens = comment.split()
    for token in tokens:
        if "energy" in token.lower() or "E_h" in token:
            cleaned = token.strip("=#(),")
            if cleaned.lower().startswith("energy"):
                cleaned = cleaned.split("=", 1)[-1].strip()
            try:
                return float(cleaned)
            except ValueError:
                continue
    for token in tokens:
        cleaned = token.strip("=#(),")
        try:
            return float(cleaned)
        except ValueError:
            continue
    return None


def _legacy_direction(filename: str | None) -> str:
    """(legacy, verbatim) direction guessed by ``parse_irc_trajectory_file``."""

    if filename is None:
        return "unknown"
    lowered = filename.lower()
    if "forward" in lowered or "fwd" in lowered:
        return "forward"
    if "backward" in lowered or "bwd" in lowered:
        return "backward"
    return "unknown"


def parse_irc_trajectory(
    source: str | bytes, *, filename: str | None = None
) -> ParseResult[IrcTrajectory]:
    """Frames and comment-line energies of an ORCA ``*_trj.xyz`` file.

    ``filename`` only supplies the direction label exactly as the legacy
    function derived it from the path.  Frames without a finite energy are
    kept with ``energy_hartree=None`` and reported (``FRAME_ENERGY_MISSING`` /
    ``NON_FINITE_VALUE``) -- the legacy code dropped them silently from
    ``energies_hartree``.  A cut-off or malformed last frame is reported and
    not used.
    """

    walked = xyz_frames(source)
    document = data_document(source)
    diagnostics: list[Diagnostic] = list(walked.diagnostics)
    if walked.value is None:
        return build_result(None, diagnostics, source=document.source, termination=NOT_APPLICABLE_TERMINATION)
    frames: list[IrcFrame] = []
    for frame in walked.value:
        energy = _energy_from_comment(frame.comment)
        if energy is None:
            diagnostics.append(
                Diagnostic(
                    FRAME_ENERGY_MISSING,
                    message=f"frame {frame.index} (line {frame.start_line}) prints no energy in its comment",
                    line_number=frame.start_line,
                    evidence=frame.comment[:200] or None,
                )
            )
        elif not math.isfinite(energy):
            diagnostics.append(
                Diagnostic(
                    NON_FINITE_VALUE,
                    message=f"frame {frame.index} (line {frame.start_line}) prints a non-finite energy",
                    line_number=frame.start_line,
                    evidence=frame.comment[:200],
                )
            )
            energy = None
        frames.append(
            IrcFrame(
                index=frame.index,
                start_line=frame.start_line,
                symbols=frame.symbols,
                coords=frame.coords,
                energy_hartree=energy,
                comment=frame.comment,
            )
        )
    return build_result(
        IrcTrajectory(direction=_legacy_direction(filename), frames=tuple(frames)),
        diagnostics,
        source=document.source,
        termination=NOT_APPLICABLE_TERMINATION,
    )


@dataclass(frozen=True)
class IrcEndpoint:
    """Last complete frame of one IRC direction, with its direction label."""

    direction: str
    frame: XyzFrame


@dataclass(frozen=True)
class IrcEndpoints:
    """The two final frames of a two-ended IRC path (forward and backward)."""

    forward: IrcEndpoint
    backward: IrcEndpoint


def _endpoint(
    source: str | bytes, direction: str, diagnostics: list[Diagnostic]
) -> XyzFrame | None:
    """Last complete frame of one endpoint file, or ``None`` with a diagnostic."""

    walked = xyz_frames(source)
    frame = walked.value[-1] if walked.value else None
    if frame is None:
        cause = "; ".join(item.message for item in walked.diagnostics) or "no complete XYZ frame"
        diagnostics.append(
            Diagnostic(
                MISSING_IRC_ENDPOINT,
                message=f"the {direction} endpoint is unusable: {cause}",
            )
        )
        return None
    for item in walked.diagnostics:
        diagnostics.append(
            Diagnostic(
                item.code,
                severity=item.severity,
                message=f"{direction} endpoint: {item.message}",
                line_number=item.line_number,
                evidence=item.evidence,
            )
        )
    return frame


def irc_endpoints(
    forward: str | bytes, backward: str | bytes, *, expected_atoms: int | None = None
) -> ParseResult[IrcEndpoints]:
    """Final frames of the two IRC directions as an endpoint pair.

    The pair is returned only when both endpoints are whole, have the same atom
    count (and ``expected_atoms``, the TS atom count, when given) and are not
    byte-identical; otherwise the state is ``failed``, the value ``None`` and a
    diagnostic names the condition (``MISSING_IRC_ENDPOINT``,
    ``ATOM_COUNT_MISMATCH``, ``IDENTICAL_IRC_ENDPOINTS``, ``TRUNCATED_XYZ_FRAME``).
    This is a structural statement about the text, not a chemistry verdict.
    ``source_sha256`` is the digest of the two input digests (see
    :func:`acp_qc_io._core.combined_sha256`).
    """

    diagnostics: list[Diagnostic] = []
    forward_frame = _endpoint(forward, "forward", diagnostics)
    backward_frame = _endpoint(backward, "backward", diagnostics)
    value = None
    if forward_frame is not None and backward_frame is not None:
        if forward_frame.declared_atoms != backward_frame.declared_atoms:
            diagnostics.append(
                Diagnostic(
                    ATOM_COUNT_MISMATCH,
                    message=(
                        f"the forward endpoint has {forward_frame.declared_atoms} atom(s), the "
                        f"backward endpoint {backward_frame.declared_atoms}"
                    ),
                )
            )
        elif expected_atoms is not None and forward_frame.declared_atoms != expected_atoms:
            diagnostics.append(
                Diagnostic(
                    ATOM_COUNT_MISMATCH,
                    message=(
                        f"both endpoints have {forward_frame.declared_atoms} atom(s), "
                        f"{expected_atoms} expected"
                    ),
                )
            )
        elif forward_frame.text == backward_frame.text:
            diagnostics.append(
                Diagnostic(
                    IDENTICAL_IRC_ENDPOINTS,
                    message=(
                        "the forward and backward endpoints are byte-identical; two directions "
                        "that converge to the same geometry do not define a two-ended IRC path"
                    ),
                    evidence=forward_frame.text[:200],
                )
            )
        else:
            value = IrcEndpoints(
                forward=IrcEndpoint("forward", forward_frame),
                backward=IrcEndpoint("backward", backward_frame),
            )
    return build_result(
        value,
        diagnostics,
        source=SourceText(text="", sha256=combined_sha256(forward, backward)),
        termination=NOT_APPLICABLE_TERMINATION,
    )
