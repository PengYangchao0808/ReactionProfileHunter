"""Relaxed-scan energy ledger (``<job>.relaxscanact.dat``).

Moved verbatim from ``rph_core.utils.orca_interface.ORCAInterface.
_parse_relaxed_scan_energy_ledger``: one row per scan point, the energy is the
column at index ``coordinate_count``.  The legacy reader silently drops a row
whose energy is not a number -- ORCA prints ``**********`` there when a scan
point did not converge -- so a failed point shortens the ledger without a
trace.  The kernel keeps the parsed points but reports the dropped row
(``SCAN_POINT_UNPARSEABLE``, ``partial``); an empty ledger is ``failed`` /
``None`` / ``MISSING_SCAN_POINTS``.
"""

from __future__ import annotations

from acp_qc_io._core import build_result
from acp_qc_io.termination import data_diagnostics, data_document
from acp_qc_io.types import (
    MISSING_SCAN_POINTS,
    SCAN_POINT_UNPARSEABLE,
    Diagnostic,
    NOT_APPLICABLE_TERMINATION,
    ParseResult,
)

__all__ = ["parse_relaxed_scan_energy_ledger"]


def parse_relaxed_scan_energy_ledger(
    source: str | bytes, *, coordinate_count: int
) -> ParseResult[tuple[float, ...]]:
    """Optimized energies (Hartree) of a relaxed scan, one per scan point.

    ``coordinate_count`` is the number of scanned coordinates; the energy is
    read from column ``coordinate_count`` of every row that has it.
    """

    if not isinstance(coordinate_count, int) or isinstance(coordinate_count, bool) or coordinate_count < 0:
        raise ValueError("coordinate_count must be a non-negative integer")
    document = data_document(source)
    diagnostics = data_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=NOT_APPLICABLE_TERMINATION)
    energies: list[float] = []
    rejected: list[int] = []
    for number, raw_line in enumerate(document.final_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue  # blank line or ORCA comment
        values = raw_line.split()
        if len(values) < coordinate_count + 1:
            continue
        try:
            energies.append(float(values[coordinate_count]))
        except ValueError:
            rejected.append(number)
    if rejected:
        lines = ", ".join(str(item) for item in rejected[:12])
        diagnostics.append(
            Diagnostic(
                SCAN_POINT_UNPARSEABLE,
                message=(
                    f"{len(rejected)} scan point(s) carry no numeric energy and are absent "
                    f"from the ledger (line {lines})"
                ),
                line_number=rejected[0],
            )
        )
    if not energies:
        if not rejected:
            diagnostics.append(
                Diagnostic(
                    MISSING_SCAN_POINTS,
                    message=(
                        "no row carries a numeric energy in column "
                        f"{coordinate_count} (column index = coordinate count)"
                    ),
                )
            )
        return build_result(None, diagnostics, source=document.source, termination=NOT_APPLICABLE_TERMINATION)
    return build_result(tuple(energies), diagnostics, source=document.source, termination=NOT_APPLICABLE_TERMINATION)
