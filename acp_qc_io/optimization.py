"""Geometry-optimization evidence: per-cycle convergence rows and the outcome banners.

Moved verbatim:

* ``rph_core.utils.orca_optimization_monitor.parse_orca_optimization_cycles``
  (its three regular expressions) -- consumer: the live optimization monitor
  and the rescue diagnostics of ``rph_core.steps.refinement.engine``;
* the convergence markers the ORCA interface tests with ``in content``:
  ``"THE OPTIMIZATION HAS CONVERGED"``
  (``ORCAInterface._parse_output`` / ``_parse_ts_output``), plus the two
  terminal MaxIter patterns of ``rph_core.utils.orca_failure_classifier``
  (``_OPT_NOT_CONVERGED_PATTERN`` / ``_OPT_MAX_CYCLES_PATTERN``).

Not moved: ``detect_oscillation`` (a monitor decision with config thresholds)
and ``newest_orca_output`` (a directory listing).

The kernel only reports what the program printed.  "Converged" below means
*the output carries ORCA's convergence banner*; whether the converged
stationary point is the wanted one is not judged here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from acp_qc_io._core import build_result
from acp_qc_io.termination import output_diagnostics, output_document
from acp_qc_io.types import (
    INCOMPLETE_OPTIMIZATION_CYCLE,
    MISSING_OPTIMIZATION_SECTION,
    OPTIMIZATION_OUTCOME_UNKNOWN,
    Diagnostic,
    ParseResult,
)

__all__ = ["OptimizationCycle", "OptimizationEvidence", "optimization_convergence", "parse_optimization_cycles"]

#: (legacy, verbatim) ``orca_optimization_monitor._CYCLE_RE``
_CYCLE_RE = re.compile(
    r"GEOMETRY\s+OPTIMIZATION\s+CYCLE\s+(?P<cycle>\d+)(?P<body>.*?)(?=GEOMETRY\s+OPTIMIZATION\s+CYCLE\s+\d+|\Z)",
    re.IGNORECASE | re.DOTALL,
)
#: (legacy, verbatim) ``orca_optimization_monitor._FLOAT_RE``
_FLOAT_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
#: (legacy, verbatim) ``orca_optimization_monitor._CONVERGENCE_RE``
_CONVERGENCE_RE = re.compile(
    r"^\s*(?P<label>RMS gradient|MAX gradient|RMS step|MAX step)\s+"
    rf"(?P<value>{_FLOAT_RE})\s+(?P<tolerance>{_FLOAT_RE})\s+"
    r"(?P<status>YES|NO)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
#: (legacy, verbatim) ``orca_optimization_monitor._ENERGY_CHANGE_RE``
_ENERGY_CHANGE_RE = re.compile(
    rf"(?:Actually observed|Energy)\s+change\s*(?:\.{{2,}})?\s*(?P<value>{_FLOAT_RE})",
    re.IGNORECASE,
)
#: (legacy, verbatim) ``"THE OPTIMIZATION HAS CONVERGED" in content``
_CONVERGED_MARKER = "THE OPTIMIZATION HAS CONVERGED"
#: (legacy, verbatim) ``orca_failure_classifier._OPT_NOT_CONVERGED_PATTERN``
_NOT_CONVERGED_RE = re.compile(
    r"THE\s+OPTIMIZATION\s+DID\s+NOT\s+CONVERGE"
    r"(?:\s+BUT\s+REACHED\s+THE\s+MAXIMUM\s+NUMBER\s+OF\s+OPTIMIZATION\s+CYCLES)?",
    re.IGNORECASE,
)
#: (legacy, verbatim) ``orca_failure_classifier._OPT_MAX_CYCLES_PATTERN``
_MAX_CYCLES_RE = re.compile(r"maximum\s+number\s+of\s+optimization\s+cycles", re.IGNORECASE)

_REQUIRED_ROWS = frozenset({"rms gradient", "max gradient", "rms step", "max step"})


@dataclass(frozen=True)
class OptimizationCycle:
    """One complete ``Geometry convergence`` table (same fields as the legacy dict)."""

    cycle: int
    energy_change: float | None
    rms_gradient: float
    max_gradient: float
    rms_step: float
    max_step: float
    rms_gradient_tolerance: float
    max_gradient_tolerance: float
    rms_step_tolerance: float
    max_step_tolerance: float

    def as_dict(self) -> dict[str, float | int | None]:
        """The legacy record shape (for ``detect_oscillation``)."""

        return {
            "cycle": self.cycle,
            "energy_change": self.energy_change,
            "rms_gradient": self.rms_gradient,
            "max_gradient": self.max_gradient,
            "rms_step": self.rms_step,
            "max_step": self.max_step,
            "rms_gradient_tolerance": self.rms_gradient_tolerance,
            "max_gradient_tolerance": self.max_gradient_tolerance,
            "rms_step_tolerance": self.rms_step_tolerance,
            "max_step_tolerance": self.max_step_tolerance,
        }


def parse_optimization_cycles(source: str | bytes) -> ParseResult[tuple[OptimizationCycle, ...]]:
    """Complete geometry-cycle convergence records of the final job.

    A partially flushed cycle (not all four rows) is ignored, exactly as in the
    legacy monitor, and reported as a ``warning``.  No cycle header at all is
    ``failed`` / ``None`` / ``MISSING_OPTIMIZATION_SECTION``; headers without a
    single complete table are ``failed`` / ``None`` /
    ``INCOMPLETE_OPTIMIZATION_CYCLE``.
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    final = document.final_text
    records: list[OptimizationCycle] = []
    headers = 0
    for match in _CYCLE_RE.finditer(final):
        headers += 1
        values: dict[str, float] = {}
        tolerances: dict[str, float] = {}
        for row in _CONVERGENCE_RE.finditer(match.group("body")):
            label = " ".join(row.group("label").lower().split())
            values[label] = float(row.group("value"))
            tolerances[label] = float(row.group("tolerance"))
        if not _REQUIRED_ROWS.issubset(values):
            continue
        energy_matches = list(_ENERGY_CHANGE_RE.finditer(match.group("body")))
        records.append(
            OptimizationCycle(
                cycle=int(match.group("cycle")),
                energy_change=float(energy_matches[-1].group("value")) if energy_matches else None,
                rms_gradient=values["rms gradient"],
                max_gradient=values["max gradient"],
                rms_step=values["rms step"],
                max_step=values["max step"],
                rms_gradient_tolerance=tolerances["rms gradient"],
                max_gradient_tolerance=tolerances["max gradient"],
                rms_step_tolerance=tolerances["rms step"],
                max_step_tolerance=tolerances["max step"],
            )
        )
    if not records:
        diagnostics.append(
            Diagnostic(
                MISSING_OPTIMIZATION_SECTION if headers == 0 else INCOMPLETE_OPTIMIZATION_CYCLE,
                message=(
                    "no GEOMETRY OPTIMIZATION CYCLE in the final job"
                    if headers == 0
                    else f"{headers} geometry cycle(s) but not one complete convergence table"
                ),
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    if len(records) < headers:
        diagnostics.append(
            Diagnostic(
                INCOMPLETE_OPTIMIZATION_CYCLE,
                severity="warning",
                message=(
                    f"{headers - len(records)} of {headers} geometry cycle(s) carry no complete "
                    "convergence table (an output being written, or a cut-off last cycle)"
                ),
                line_number=document.final_job.first_line,
            )
        )
    return build_result(tuple(records), diagnostics, source=document.source, termination=document.termination)


@dataclass(frozen=True)
class OptimizationEvidence:
    """What the output states about the geometry optimization (no verdict)."""

    #: ORCA printed ``THE OPTIMIZATION HAS CONVERGED``
    converged_marker: bool
    #: ORCA printed the terminal ``THE OPTIMIZATION DID NOT CONVERGE`` wording
    not_converged_marker: bool
    #: ORCA printed ``maximum number of optimization cycles`` (MaxIter reached)
    max_cycles_marker: bool
    #: number of ``GEOMETRY OPTIMIZATION CYCLE`` headers in the final job
    cycle_count: int


def optimization_convergence(source: str | bytes) -> ParseResult[OptimizationEvidence]:
    """Convergence banners of the final job's geometry optimization.

    ``complete`` when the output carries either the converged banner or the
    terminal not-converged wording (both are explicit program statements);
    ``partial`` with ``OPTIMIZATION_OUTCOME_UNKNOWN`` when cycles were printed
    but neither statement exists (cut off); ``failed`` / ``None`` /
    ``MISSING_OPTIMIZATION_SECTION`` when the final job holds no cycle.
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    final = document.final_text
    cycle_count = sum(1 for _ in _CYCLE_RE.finditer(final))
    evidence = OptimizationEvidence(
        converged_marker=_CONVERGED_MARKER in final,
        not_converged_marker=_NOT_CONVERGED_RE.search(final) is not None,
        max_cycles_marker=_MAX_CYCLES_RE.search(final) is not None,
        cycle_count=cycle_count,
    )
    if cycle_count == 0:
        diagnostics.append(
            Diagnostic(
                MISSING_OPTIMIZATION_SECTION,
                message="no GEOMETRY OPTIMIZATION CYCLE in the final job (not an optimization, or cut off)",
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    if evidence.converged_marker and evidence.not_converged_marker:
        diagnostics.append(
            Diagnostic(
                OPTIMIZATION_OUTCOME_UNKNOWN,
                message=(
                    "the output carries both the converged and the not-converged wording; "
                    "the optimization outcome is ambiguous"
                ),
            )
        )
    elif not evidence.converged_marker and not evidence.not_converged_marker:
        diagnostics.append(
            Diagnostic(
                OPTIMIZATION_OUTCOME_UNKNOWN,
                message=(
                    f"{cycle_count} geometry cycle(s) but neither the converged nor the "
                    "not-converged wording: the optimization outcome is not recorded "
                    "(output cut off, or the job is still running)"
                ),
            )
        )
    return build_result(evidence, diagnostics, source=document.source, termination=document.termination)
