"""Stable result vocabulary of the parsing kernel.

Four facts are deliberately kept apart and are never merged into one flag:

1. *the file is parsable* -- :attr:`ParseResult.parse_state` plus
   :attr:`ParseResult.value`;
2. *the program terminated normally* -- :attr:`ParseResult.termination`;
3. *the task execution completed* -- an execution-layer fact (exit code,
   timeouts, scheduler state).  The kernel receives text only and reports
   nothing about it;
4. *the scientific result is valid* -- never reported here.  No function in
   this package judges a stationary point, a frequency spectrum or an energy.

Invariants (enforced when a :class:`ParseResult` is built):

* ``parse_state == "complete"`` implies ``value is not None`` and no
  diagnostic of severity ``error``;
* ``parse_state == "failed"`` implies ``value is None``;
* ``parse_state == "partial"`` means a value could be read but the output is
  not whole (truncated, abnormally terminated, several jobs, a mismatch).

A truncated file or a missing section therefore never produces a
successful-looking ``None`` / ``0.0`` / empty container: the state is
``partial`` or ``failed`` and a diagnostic says why.

Diagnostic codes are a *stable vocabulary*: a code keeps its meaning across
releases.  New codes may be added; an existing code is never re-used for a
different condition.  ``Diagnostic.__post_init__`` rejects unknown codes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, Literal, Sequence, TypeVar

__all__ = [
    "ABNORMAL_TERMINATION",
    "ATOM_COUNT_MISMATCH",
    "DIAGNOSTIC_CODES",
    "Diagnostic",
    "EMPTY_FREQUENCY_SECTION",
    "EMPTY_INPUT",
    "ENERGY_FLAGGED_UNCONVERGED",
    "ENERGY_VALUE_UNPARSEABLE",
    "FRAME_ENERGY_MISSING",
    "FREQUENCY_VALUES_OUTSIDE_TABLE",
    "HESSIAN_DIMENSION_MISMATCH",
    "IDENTICAL_IRC_ENDPOINTS",
    "INCOMPLETE_OPTIMIZATION_CYCLE",
    "INVALID_ATOM_COUNT",
    "INVALID_ENCODING",
    "MALFORMED_NUMERIC_VALUE",
    "MALFORMED_XYZ_FRAME",
    "MISSING_DISPLACEMENT_SECTION",
    "MISSING_ENERGY_LINE",
    "MISSING_FREQUENCY_SECTION",
    "MISSING_HESSIAN_SECTION",
    "MISSING_IRC_ENDPOINT",
    "MISSING_NORMAL_MODES_SECTION",
    "MISSING_OPTIMIZATION_SECTION",
    "MISSING_PROGRAM_VERSION",
    "MISSING_SCAN_POINTS",
    "MISSING_TERMINATION_RECORD",
    "MISSING_THERMOCHEMISTRY_SECTION",
    "MISSING_XYZ_FRAME",
    "MULTIPLE_JOBS_IN_OUTPUT",
    "MULTIPLE_XYZ_FRAMES",
    "NORMAL_MODES_INCOMPLETE",
    "NORMAL_MODES_UNAVAILABLE",
    "NON_FINITE_VALUE",
    "NORMAL_MODES_RECOVERED",
    "OPTIMIZATION_OUTCOME_UNKNOWN",
    "PARSER_VERSION",
    "ParseResult",
    "ParseState",
    "SCAN_POINT_UNPARSEABLE",
    "SEVERITIES",
    "Severity",
    "THERMO_FIELD_MISSING",
    "THERMO_TEMPERATURE_MISMATCH",
    "THERMO_TEMPERATURE_UNSPECIFIED",
    "THERMO_UNIT_UNEXPECTED",
    "TRUNCATED_OUTPUT",
    "TRUNCATED_XYZ_FRAME",
    "UNKNOWN_TERMINATION",
    "TerminationEvidence",
    "TerminationState",
    "TerminationKind",
    "NOT_APPLICABLE_TERMINATION",
    "resolve_parse_state",
]

#: Bump whenever parsing semantics or the diagnostic vocabulary change.
PARSER_VERSION = "acp-qc-io/0.1.0"

ParseState = Literal["complete", "partial", "failed"]
TerminationState = Literal["normal", "abnormal", "unknown"]
Severity = Literal["error", "warning", "info"]

# --- stable diagnostic codes -------------------------------------------------
# Input
EMPTY_INPUT = "EMPTY_INPUT"
UNREADABLE_INPUT = "UNREADABLE_INPUT"
INVALID_ENCODING = "INVALID_ENCODING"
# Termination / output integrity
MISSING_TERMINATION_RECORD = "MISSING_TERMINATION_RECORD"
TRUNCATED_OUTPUT = "TRUNCATED_OUTPUT"
ABNORMAL_TERMINATION = "ABNORMAL_TERMINATION"
MULTIPLE_JOBS_IN_OUTPUT = "MULTIPLE_JOBS_IN_OUTPUT"
# Energy
MISSING_ENERGY_LINE = "MISSING_ENERGY_LINE"
ENERGY_VALUE_UNPARSEABLE = "ENERGY_VALUE_UNPARSEABLE"
ENERGY_FLAGGED_UNCONVERGED = "ENERGY_FLAGGED_UNCONVERGED"
# Frequencies / normal modes
MISSING_FREQUENCY_SECTION = "MISSING_FREQUENCY_SECTION"
EMPTY_FREQUENCY_SECTION = "EMPTY_FREQUENCY_SECTION"
FREQUENCY_VALUES_OUTSIDE_TABLE = "FREQUENCY_VALUES_OUTSIDE_TABLE"
MISSING_DISPLACEMENT_SECTION = "MISSING_DISPLACEMENT_SECTION"
MISSING_NORMAL_MODES_SECTION = "MISSING_NORMAL_MODES_SECTION"
NORMAL_MODES_INCOMPLETE = "NORMAL_MODES_INCOMPLETE"
NORMAL_MODES_UNAVAILABLE = "NORMAL_MODES_UNAVAILABLE"
NORMAL_MODES_RECOVERED = "NORMAL_MODES_RECOVERED"
MALFORMED_NUMERIC_VALUE = "MALFORMED_NUMERIC_VALUE"
# Hessian
MISSING_HESSIAN_SECTION = "MISSING_HESSIAN_SECTION"
HESSIAN_DIMENSION_MISMATCH = "HESSIAN_DIMENSION_MISMATCH"
# Geometry / XYZ
MISSING_COORDINATE_SECTION = "MISSING_COORDINATE_SECTION"
MISSING_XYZ_FRAME = "MISSING_XYZ_FRAME"
TRUNCATED_XYZ_FRAME = "TRUNCATED_XYZ_FRAME"
MALFORMED_XYZ_FRAME = "MALFORMED_XYZ_FRAME"
MULTIPLE_XYZ_FRAMES = "MULTIPLE_XYZ_FRAMES"
INVALID_ATOM_COUNT = "INVALID_ATOM_COUNT"
ATOM_COUNT_MISMATCH = "ATOM_COUNT_MISMATCH"
FRAME_ENERGY_MISSING = "FRAME_ENERGY_MISSING"
NON_FINITE_VALUE = "NON_FINITE_VALUE"
# IRC
MISSING_IRC_ENDPOINT = "MISSING_IRC_ENDPOINT"
IDENTICAL_IRC_ENDPOINTS = "IDENTICAL_IRC_ENDPOINTS"
# Thermochemistry
MISSING_THERMOCHEMISTRY_SECTION = "MISSING_THERMOCHEMISTRY_SECTION"
THERMO_FIELD_MISSING = "THERMO_FIELD_MISSING"
THERMO_UNIT_UNEXPECTED = "THERMO_UNIT_UNEXPECTED"
THERMO_TEMPERATURE_MISMATCH = "THERMO_TEMPERATURE_MISMATCH"
THERMO_TEMPERATURE_UNSPECIFIED = "THERMO_TEMPERATURE_UNSPECIFIED"
# Relaxed scan
MISSING_SCAN_POINTS = "MISSING_SCAN_POINTS"
SCAN_POINT_UNPARSEABLE = "SCAN_POINT_UNPARSEABLE"
# Optimization
MISSING_OPTIMIZATION_SECTION = "MISSING_OPTIMIZATION_SECTION"
OPTIMIZATION_OUTCOME_UNKNOWN = "OPTIMIZATION_OUTCOME_UNKNOWN"
INCOMPLETE_OPTIMIZATION_CYCLE = "INCOMPLETE_OPTIMIZATION_CYCLE"
# Program banner
MISSING_PROGRAM_VERSION = "MISSING_PROGRAM_VERSION"

DIAGNOSTIC_CODES = frozenset(
    name
    for name, value in tuple(globals().items())
    if name.isupper() and isinstance(value, str) and name not in {"PARSER_VERSION"}
)
SEVERITIES = frozenset({"error", "warning", "info"})

TerminationKind = Literal[
    "orca_terminated_normally",
    "generic_normal_termination",
    "orca_terminated_abnormally",
    "orca_error_termination",
    "orca_finished_with_error",
    "not_applicable",
    None,
]


@dataclass(frozen=True)
class Diagnostic:
    """One machine-readable observation about a parse.

    ``severity == "error"`` lowers :attr:`ParseResult.parse_state` to
    ``partial`` (a value was read) or ``failed`` (nothing was read);
    ``warning`` / ``info`` are reported without changing the state.
    """

    code: str
    severity: Severity = "error"
    message: str = ""
    line_number: int | None = None
    evidence: str | None = None

    def __post_init__(self) -> None:
        if self.code not in DIAGNOSTIC_CODES:
            raise ValueError(f"unknown diagnostic code {self.code!r}")
        if self.severity not in SEVERITIES:
            raise ValueError(f"unknown diagnostic severity {self.severity!r}")


@dataclass(frozen=True)
class TerminationEvidence:
    """Whether the program reports a normal termination, and the line proving it.

    ``state`` is ``"normal"`` or ``"abnormal"`` only when an explicit ORCA
    termination record was found; it is ``"unknown"`` when no record exists
    (truncated, killed, still running) *and* for data files in which the
    concept does not apply (``kind == "not_applicable"``).
    """

    state: TerminationState
    line: str | None = None
    line_number: int | None = None
    kind: TerminationKind = None

    def __post_init__(self) -> None:
        if self.state not in {"normal", "abnormal", "unknown"}:
            raise ValueError(f"unknown termination state {self.state!r}")
        if self.state == "unknown" and self.line is not None:
            raise ValueError("an unknown termination carries no evidence line")
        if self.state != "unknown" and self.line is None:
            raise ValueError("a known termination carries its evidence line")


#: Termination of a data file (XYZ trajectory, ``.hess``, scan ledger): the
#: concept does not apply, so no diagnostic is raised for it.
NOT_APPLICABLE_TERMINATION = TerminationEvidence(
    state="unknown", kind="not_applicable"
)

#: No termination record was found (truncated, killed or still running).
UNKNOWN_TERMINATION = TerminationEvidence(state="unknown")

T = TypeVar("T")


@dataclass(frozen=True, eq=False)
class ParseResult(Generic[T]):
    """Result of one parse: what was read, how whole it is, and why.

    ``eq=False``: values often contain numpy arrays, so results are compared
    through their fields, never with ``==``.
    """

    value: T | None
    parse_state: ParseState
    source_sha256: str
    parser_version: str
    diagnostics: tuple[Diagnostic, ...]
    termination: TerminationEvidence

    def __post_init__(self) -> None:
        if self.parse_state not in {"complete", "partial", "failed"}:
            raise ValueError(f"unknown parse state {self.parse_state!r}")
        if not isinstance(self.source_sha256, str) or len(self.source_sha256) != 64:
            raise ValueError("source_sha256 must be a 64-hex-character SHA-256 digest")
        if int(self.source_sha256, 16) < 0:  # pragma: no cover - defensive
            raise ValueError("source_sha256 must be hexadecimal")
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))
        for item in self.diagnostics:
            if not isinstance(item, Diagnostic):
                raise TypeError("diagnostics must be Diagnostic instances")
        if not isinstance(self.termination, TerminationEvidence):
            raise TypeError("termination must be a TerminationEvidence")
        _has_error = any(item.severity == "error" for item in self.diagnostics)
        if self.parse_state == "complete" and (self.value is None or _has_error):
            raise ValueError(
                'a "complete" result must carry a value and no error diagnostic'
            )
        if self.parse_state == "failed" and self.value is not None:
            raise ValueError('a "failed" result must not carry a value')
        if self.parse_state == "partial" and self.value is None:
            raise ValueError('a "partial" result must carry the value it could read')

    @property
    def has_value(self) -> bool:
        return self.value is not None

    @property
    def is_complete(self) -> bool:
        """Fact 1 only: the requested value was read from a whole output."""
        return self.parse_state == "complete"

    @property
    def terminated_normally(self) -> bool:
        """Fact 2 only: the program reports a normal termination."""
        return self.termination.state == "normal"

    @property
    def codes(self) -> frozenset[str]:
        return frozenset(item.code for item in self.diagnostics)

    def error_diagnostics(self) -> tuple[Diagnostic, ...]:
        return tuple(item for item in self.diagnostics if item.severity == "error")


def resolve_parse_state(value_present: bool, diagnostics: Sequence[Diagnostic]) -> ParseState:
    """Derive the parse state from what was read and what was diagnosed."""

    if any(item.severity == "error" for item in diagnostics):
        return "partial" if value_present else "failed"
    return "complete" if value_present else "failed"
