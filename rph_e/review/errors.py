"""Wire errors for the review layer.

TASKBOOK 3.3: every JSON error is ``{ok:false,error:{code,message,
current_version,claim_expires_at,conflict_event_ids}}`` with the irrelevant
fields set to ``null`` and ``conflict_event_ids`` defaulting to ``[]``. The code
is the contract (``contracts/v2/api.ts`` ``ErrorCode``); the message may change.
"""

from __future__ import annotations

from typing import Any

__all__ = ["ERROR_STATUS", "ReviewError"]

#: HTTP status per stable error code. Only ``423`` and ``409`` are pinned by the
#: task book; the rest follow ordinary REST semantics.
ERROR_STATUS: dict[str, int] = {
    "version_conflict": 409,
    "claim_held": 423,
    "claim_expired": 409,
    "claim_required": 409,
    "not_found": 404,
    "invalid_payload": 400,
    "import_conflict": 409,
    "patch_conflict": 409,
    "unsupported": 501,
    "provider_unavailable": 503,
}


class ReviewError(Exception):
    """A review-layer failure carrying the full wire error body."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        current_version: int | None = None,
        claim_expires_at: str | None = None,
        conflict_event_ids: list[str] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        if code not in ERROR_STATUS:
            raise ValueError(f"unknown error code {code!r}")
        self.code = code
        self.message = message
        self.status = status if status is not None else ERROR_STATUS[code]
        self.current_version = current_version
        self.claim_expires_at = claim_expires_at
        self.conflict_event_ids = list(conflict_event_ids or [])

    def to_body(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "current_version": self.current_version,
            "claim_expires_at": self.claim_expires_at,
            "conflict_event_ids": self.conflict_event_ids,
        }

    def to_envelope(self) -> dict[str, Any]:
        return {"ok": False, "error": self.to_body()}
