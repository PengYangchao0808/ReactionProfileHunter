"""Canonical JSON hashing used by the identity builders.

Moved verbatim from ``rph_core.v5.contracts`` (``normalize_payload``,
``canonical_json``, ``hash_json``, ``sha256_bytes``, ``sha256_text``,
``stable_id`` and ``ContractError``).  Byte-for-byte identical canonical forms
are a hard requirement ("no silent re-hashing"): an id produced here must equal
the id the existing RPH code produces for the same payload.

This module is private plumbing.  ``acp_chem_core.identity`` re-exports the two
functions callers need (``hash_json``, ``stable_id``) and the exception.
``sha256_file`` (file IO) is deliberately *not* moved here.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any

#: Number of decimals kept when hashing floats.
HASH_FLOAT_DECIMALS = 8


class ContractError(ValueError):
    """Raised when a payload violates its contract (same base type as RPH's)."""


def normalize_payload(value: Any) -> Any:
    """Recursively normalize ``value`` for canonical hashing/serialization."""

    if isinstance(value, Mapping):
        return {str(key): normalize_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_payload(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(normalize_payload(item) for item in value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ContractError(f"non-finite float cannot be hashed: {value!r}")
        return round(value, HASH_FLOAT_DECIMALS)
    if isinstance(value, (int, str)):
        return value
    if hasattr(value, "item") and callable(value.item):  # numpy scalar
        return normalize_payload(value.item())
    return str(value)


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _drop_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_drop_none(item) for item in value]
    return value


def canonical_json(payload: Any, *, drop_none: bool = False) -> str:
    """Serialize ``payload`` deterministically (sorted keys, compact)."""

    normalized = normalize_payload(payload)
    if drop_none:
        normalized = _drop_none(normalized)
    return json.dumps(
        normalized,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def hash_json(payload: Any, *, length: int | None = None, drop_none: bool = False) -> str:
    """Return the SHA-256 hex digest of the canonical form of ``payload``."""

    digest = sha256_text(canonical_json(payload, drop_none=drop_none))
    return digest[:length] if length else digest


def stable_id(prefix: str, payload: Any, *, length: int = 12) -> str:
    """Return ``prefix_<hash>`` built from the canonical form of ``payload``."""

    digest = hash_json(payload, length=length)
    return f"{prefix}_{digest}"
