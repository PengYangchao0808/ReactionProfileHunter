"""Final single-point energy of the final job.

Moved from ``rph_core.v5.planning.executor.last_scf_energy`` (the symbol named
by the runbook) with its regular expression ``_FINAL_ENERGY_RE`` unchanged.
The legacy function returns the last match of the whole file or ``None``; the
kernel reads the **final job** only and never reports a stale energy that an
earlier calculation in the same file printed.
"""

from __future__ import annotations

import math
import re

from acp_qc_io._core import build_result
from acp_qc_io.termination import FINAL_ENERGY_RE, output_diagnostics, output_document
from acp_qc_io.types import (
    ENERGY_FLAGGED_UNCONVERGED,
    ENERGY_VALUE_UNPARSEABLE,
    MISSING_ENERGY_LINE,
    NON_FINITE_VALUE,
    Diagnostic,
    ParseResult,
)

__all__ = ["final_single_point_energy"]

#: (legacy, verbatim) ``executor._FINAL_ENERGY_RE``; the one definition of the
#: pattern is shared with the job records in :mod:`acp_qc_io.termination`.
_FINAL_ENERGY_RE = FINAL_ENERGY_RE
#: any line carrying the keyword, used only to explain an unparsable value
_FINAL_ENERGY_LINE_RE = re.compile(
    r"^[^\n]*FINAL[ \t]+SINGLE[ \t]+POINT[ \t]+ENERGY[^\n]*$", re.MULTILINE
)
#: ORCA's own annotation of an energy from a not fully converged wavefunction
_FLAGGED_RE = re.compile(r"Wavefunction\s+not\s+fully\s+converged", re.IGNORECASE)


def final_single_point_energy(source: str | bytes) -> ParseResult[float]:
    """Last ``FINAL SINGLE POINT ENERGY`` (Hartree) of the final job.

    * no such line -> ``failed`` / ``None`` / ``MISSING_ENERGY_LINE``;
    * a line whose value is not a decimal number -> ``failed`` / ``None`` /
      ``ENERGY_VALUE_UNPARSEABLE``;
    * ORCA's ``(Wavefunction not fully converged!)`` annotation next to the
      energy -> ``partial`` (the number is kept, the flag is reported);
    * abnormal termination / no termination record / several jobs are reported
      by the shared output diagnostics and keep the state below ``complete``.
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    final = document.final_text
    matches = list(_FINAL_ENERGY_RE.finditer(final))
    if not matches:
        line = _FINAL_ENERGY_LINE_RE.search(final)
        if line is not None:
            diagnostics.append(
                Diagnostic(
                    ENERGY_VALUE_UNPARSEABLE,
                    message=(
                        "a FINAL SINGLE POINT ENERGY line is present but its value is not a "
                        "decimal number in Hartree"
                    ),
                    line_number=document.final_job.first_line + final.count("\n", 0, line.start()),
                    evidence=line.group(0).strip()[:200],
                )
            )
        diagnostics.append(
            Diagnostic(
                MISSING_ENERGY_LINE,
                message="no FINAL SINGLE POINT ENERGY line in the final job",
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    last = matches[-1]
    value = float(last.group(1))
    line_number = document.final_job.first_line + final.count("\n", 0, last.start())
    if not math.isfinite(value):
        diagnostics.append(
            Diagnostic(
                NON_FINITE_VALUE,
                message=f"the final single-point energy {last.group(1)} is not a finite number",
                line_number=line_number,
                evidence=last.group(0)[:200],
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    window = final[max(0, last.start() - 200): last.end() + 200]
    flagged = _FLAGGED_RE.search(window)
    if flagged is not None:
        diagnostics.append(
            Diagnostic(
                ENERGY_FLAGGED_UNCONVERGED,
                message=(
                    "ORCA flags the wavefunction as not fully converged next to the final "
                    "single-point energy"
                ),
                line_number=line_number,
                evidence=flagged.group(0),
            )
        )
    return build_result(value, diagnostics, source=document.source, termination=document.termination)
