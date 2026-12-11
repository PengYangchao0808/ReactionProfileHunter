"""Small deterministic helpers shared by the service modules.

Everything here is pure and stdlib-only so that ``rph_service.config`` /
``rph_service.store`` stay importable without an HTTP framework.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

__all__ = [
    "canonical_json",
    "new_command_id",
    "new_event_id",
    "new_token",
    "payload_digest",
    "sha256_hex",
    "token_digest",
    "utc_now",
    "utc_now_iso",
]


def utc_now() -> datetime:
    """Time-zone aware UTC clock (second resolution, matching the E journal)."""

    return datetime.now(timezone.utc).replace(microsecond=0)


def utc_now_iso() -> str:
    return utc_now().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def to_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> bytes:
    """Canonical JSON bytes: sorted keys, no whitespace, UTF-8, no NaN."""

    text = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return text.encode("utf-8")


def payload_digest(payload: Any) -> str:
    """Content address of a command payload (rule C2: idempotency binds content)."""

    return sha256_hex(canonical_json(payload))


def new_token() -> str:
    """A fresh URL-safe secret for an agent credential / session / link nonce."""

    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    """Only this digest is ever stored (rule C3: the server stores hashes)."""

    return sha256_hex(token.encode("utf-8"))


def new_command_id() -> str:
    return f"cmd_{uuid.uuid4().hex[:20]}"


def new_event_id() -> str:
    return f"evt_{uuid.uuid4().hex[:20]}"
