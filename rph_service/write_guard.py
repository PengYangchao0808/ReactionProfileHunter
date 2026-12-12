"""Compatibility forwarder for the C-3 write guard.

The implementation moved to rph_core.utils.write_guard because the four domain
CLIs (rph-p / rph-c / rph-f / rph-t) and bin/rph-flow must not import the service
package (dependency direction: service -> domain, never the reverse).  The
runtime layer is the only place that owns the check; rph_service keeps this
module so historical imports (tests, scripts, deployed callers that were told to
use rph_service.write_guard) keep working during the migration window.

This module owns **no implementation** and must stay a pure re-export: do not
add a second guard here.
"""

from __future__ import annotations

from rph_core.utils.write_guard import (
    FORBIDDEN_WRITER,
    OUTPUT_ARGUMENTS,
    WriteForbidden,
    find_service_owner,
    guard_cli_writes,
    guard_write_path,
    iter_output_paths,
)

__all__ = [
    "FORBIDDEN_WRITER",
    "OUTPUT_ARGUMENTS",
    "WriteForbidden",
    "find_service_owner",
    "guard_cli_writes",
    "guard_write_path",
    "iter_output_paths",
]
