"""Vibrational frequencies of the final job.

Moved verbatim from ``rph_core.utils.orca_interface.ORCAInterface.
_extract_frequencies_from_output``: take the text after the *last*
``VIBRATIONAL FREQUENCIES`` banner and collect every number followed by
``cm**-1``.  The legacy method returns ``None`` both for "no frequency job"
and for "frequency section cut off"; the kernel keeps ``None`` as the value in
both cases but names the condition.
"""

from __future__ import annotations

import re

import numpy as np
from numpy.typing import NDArray

from acp_qc_io._core import build_result
from acp_qc_io.termination import output_diagnostics, output_document
from acp_qc_io.types import (
    EMPTY_FREQUENCY_SECTION,
    FREQUENCY_VALUES_OUTSIDE_TABLE,
    MISSING_FREQUENCY_SECTION,
    Diagnostic,
    ParseResult,
)

__all__ = ["vibrational_frequencies"]

_FREQUENCY_SECTION = "VIBRATIONAL FREQUENCIES"
#: (legacy, verbatim)
_FREQUENCY_VALUE_RE = r"[-]?\d+\.\d+(?=\s+cm\*\*-1)"
#: a row of the numbered table: ``   0:   -250.0000 cm**-1``
_TABLE_ROW_RE = re.compile(r"\s*\d+:\s*[-]?\d+\.\d+\s+cm\*\*-1\s*")


def vibrational_frequencies(source: str | bytes) -> ParseResult[NDArray[np.float64]]:
    """Harmonic frequencies (cm\\ :sup:`-1`) after the last frequency banner.

    The array contains every number ORCA prints with a ``cm**-1`` unit in that
    section, translations/rotations (``0.00``) and imaginary modes (negative)
    included.  Whether a spectrum is acceptable is not judged here.

    * no ``VIBRATIONAL FREQUENCIES`` banner in the final job -> ``failed`` /
      ``None`` / ``MISSING_FREQUENCY_SECTION``;
    * banner without values -> ``failed`` / ``None`` / ``EMPTY_FREQUENCY_SECTION``.
    """

    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    final = document.final_text
    last_freq_pos = final.rfind(_FREQUENCY_SECTION)
    if last_freq_pos < 0:
        diagnostics.append(
            Diagnostic(
                MISSING_FREQUENCY_SECTION,
                message=(
                    "no VIBRATIONAL FREQUENCIES banner in the final job (not a frequency "
                    "calculation, or the output was cut before it)"
                ),
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    freqs = re.findall(_FREQUENCY_VALUE_RE, final[last_freq_pos:])
    if not freqs:
        diagnostics.append(
            Diagnostic(
                EMPTY_FREQUENCY_SECTION,
                message="the VIBRATIONAL FREQUENCIES banner is present but no frequency value follows",
                line_number=document.final_job.first_line + final.count("\n", 0, last_freq_pos),
                evidence=_FREQUENCY_SECTION,
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    outside = [
        line.strip()
        for line in final[last_freq_pos:].splitlines()
        if re.search(_FREQUENCY_VALUE_RE, line) and not _TABLE_ROW_RE.fullmatch(line)
    ]
    if outside:
        diagnostics.append(
            Diagnostic(
                FREQUENCY_VALUES_OUTSIDE_TABLE,
                severity="warning",
                message=(
                    f"{len(outside)} of {len(freqs)} value(s) come from outside the numbered frequency "
                    "table (the legacy reader scans to the end of the output); e.g. "
                    f"{outside[0][:80]!r}"
                ),
                line_number=document.final_job.first_line + final.count("\n", 0, last_freq_pos),
            )
        )
    value = np.array([float(freq) for freq in freqs], dtype=float)
    return build_result(value, diagnostics, source=document.source, termination=document.termination)
