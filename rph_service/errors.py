"""Wire errors for the RPH local service.

The stable error codes named by the design (section 10.2) are
``revision_conflict``, ``idempotency_conflict``, ``forbidden_actor``,
``disabled_feature`` and ``immutable_field``.  ``unauthenticated`` documents the
missing/invalid-credential case (401, recon section 3) and ``internal_error`` the
unexpected-handler-failure case.  RPH-E ``ReviewError`` codes are passed through
unchanged so the browser sees the same envelope it already knows.

Envelope (recon section 4)::

    {"ok": false, "error": {"code": ..., "message": ..., ...details}}
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "CommandError",
    "ERROR_STATUS",
    "ServiceError",
    "cancelled",
    "disabled_feature",
    "forbidden_actor",
    "invalid_payload",
    "resource_limit",
    "unauthenticated",
]

#: HTTP status per service error code.  The five design codes follow recon
#: section 4 (409/409/403/403/422); the rest are ordinary REST semantics.
#: R4-1b adds ``resource_limit`` (429: admission refused by the three simple
#: upper bounds of plan section 10.2), ``cancelled`` (409: cooperative
#: cancellation reached the job) and ``interrupted`` (409: a service restart
#: interrupted the command and it was *not* re-executed, rule C-5).
ERROR_STATUS: dict[str, int] = {
    "revision_conflict": 409,
    "idempotency_conflict": 409,
    "forbidden_actor": 403,
    "disabled_feature": 403,
    "immutable_field": 422,
    "invalid_payload": 400,
    "unauthenticated": 401,
    "not_found": 404,
    "resource_limit": 429,
    "cancelled": 409,
    "interrupted": 409,
    "internal_error": 500,
    # -- R4-1c: ingest saga + C-3 domain-CLI write guard -------------------
    # ``part_digest_mismatch``/``digest_mismatch``: a staged part or the
    # assembled upload does not match the declared manifest/digest (I-3).
    # ``invalid_transition``: a saga step was submitted out of order.
    # ``forbidden_writer``: a domain CLI tried to write a data root owned by
    # the running service (rule C-3 / negative case C-3).
    "part_digest_mismatch": 409,
    "digest_mismatch": 409,
    "invalid_transition": 409,
    "forbidden_writer": 403,
    # -- RPH-E review codes (rph_e.review.errors) -------------------------
    "version_conflict": 409,
    "claim_held": 423,
    "claim_expired": 409,
    "claim_required": 409,
    "import_conflict": 409,
    "patch_conflict": 409,
    "unsupported": 501,
    "provider_unavailable": 503,
}


class ServiceError(Exception):
    """Base class for service-layer failures with a stable wire code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status if status is not None else ERROR_STATUS.get(code, 500)
        self.details = dict(details or {})

    def to_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        body.update(self.details)
        return body

    def to_envelope(self) -> dict[str, Any]:
        return {"ok": False, "error": self.to_body()}


class CommandError(ServiceError):
    """A command/query failure that maps 1:1 to an HTTP error envelope."""


def invalid_payload(message: str, **details: Any) -> CommandError:
    """Shortcut for the most common validation failure."""

    return CommandError("invalid_payload", message, details=details)


def disabled_feature(message: str, **details: Any) -> CommandError:
    """A command that is registered but deliberately not wired yet (no fake success)."""

    return CommandError("disabled_feature", message, details=details)


def resource_limit(message: str, **details: Any) -> CommandError:
    """Admission refused by the configured job-count / cores / runtime bound."""

    return CommandError("resource_limit", message, details=details)


def cancelled(message: str = "the job was cancelled", **details: Any) -> CommandError:
    """Cooperative cancellation reached the running job."""

    return CommandError("cancelled", message, details=details)


def forbidden_actor(message: str, **details: Any) -> CommandError:
    """The authenticated credential may not run this command (rule C3, C-6)."""

    return CommandError("forbidden_actor", message, details=details)


def unauthenticated(message: str = "a valid human session or agent bearer token is required") -> CommandError:
    """No usable credential was presented."""

    return CommandError("unauthenticated", message)
