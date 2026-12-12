"""Review layer (W1-A): claims, frozen operations and the command transaction.

``apply_review_command`` is the only way a review decision reaches the journal;
``ClaimStore`` implements the 120 s per-paper lease; ``operations`` holds the
pure ``Operation`` semantics shared by live commands and journal replay.

RPH-E change (decision D-010): every command boundary requires an explicit
injected ``actor``. The ChemEx ``DEFAULT_ACTOR``/``local-dev`` fallback is not
migrated; service-layer credentials arrive with ``rph_service`` (R4-1).
"""

from __future__ import annotations

from rph_e.review.claims import DEFAULT_TTL_SECONDS, Claim, ClaimStore
from rph_e.review.commands import apply_review_command, review_command_required_fields
from rph_e.review.errors import ERROR_STATUS, ReviewError
from rph_e.review.operations import apply_operation, apply_undo, validate_operation

__all__ = [
    "DEFAULT_TTL_SECONDS",
    "ERROR_STATUS",
    "Claim",
    "ClaimStore",
    "ReviewError",
    "apply_operation",
    "apply_review_command",
    "apply_undo",
    "review_command_required_fields",
    "validate_operation",
]
