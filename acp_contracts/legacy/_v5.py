"""VERBATIM COPY -- legacy RPH V5 canonical JSON (floats rounded to 8 decimals) + SHA-256.  Do not edit.

Legacy algorithm, frozen.  This module reproduces an EXISTING implementation so
that digests computed before this package existed can still be verified by
name.  It is not the contracts-protocol algorithm (that is
``acp.canonical-json.v1`` in ``acp_contracts.canonical``); the two are not
interchangeable and no existing id or digest is re-hashed.

Source    : RPH/rph_core/v5/contracts.py lines 75-76, 101-102, 459-460, 463-464, 478-527
Source sha: f2a48879e7fb71d6c25c38f7b28ffe3597b19e9a892fdb0a84ab483b4f6a890b  (whole source file, LF-normalised)
Copy sha  : bc771b592559e71efe684bb73375c216ca12de9ab6df2eb45e925ba711971874  (the copied text, LF-normalised)
Copied by : packages/acp-contracts/tools/sync_legacy_copies.py

Only the code between the marker comments is copied; everything above the first
marker (this docstring and the imports) is packaging.  Line endings are
normalised to LF; the original file is never modified.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping

__all__ = ["HASH_FLOAT_DECIMALS", "ContractError", "canonical_json", "hash_json", "normalize_payload", "sha256_bytes", "sha256_text"]

# ---- verbatim: RPH/rph_core/v5/contracts.py lines 75-76 ----
#: Number of decimals kept when hashing floats.
HASH_FLOAT_DECIMALS = 8

# ---- verbatim: RPH/rph_core/v5/contracts.py lines 101-102 ----
class ContractError(ValueError):
    """Raised when an exchange artifact violates its versioned contract."""

# ---- verbatim: RPH/rph_core/v5/contracts.py lines 459-460 ----
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

# ---- verbatim: RPH/rph_core/v5/contracts.py lines 463-464 ----
def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))

# ---- verbatim: RPH/rph_core/v5/contracts.py lines 478-527 ----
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


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _drop_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_drop_none(item) for item in value]
    return value


def hash_json(payload: Any, *, length: int | None = None, drop_none: bool = False) -> str:
    """Return the SHA-256 hex digest of the canonical form of ``payload``."""

    digest = sha256_text(canonical_json(payload, drop_none=drop_none))
    return digest[:length] if length else digest

