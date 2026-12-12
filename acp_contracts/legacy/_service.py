"""VERBATIM COPY -- legacy RPH Service sorted JSON + SHA-256.  Do not edit.

Legacy algorithm, frozen.  This module reproduces an EXISTING implementation so
that digests computed before this package existed can still be verified by
name.  It is not the contracts-protocol algorithm (that is
``acp.canonical-json.v1`` in ``acp_contracts.canonical``); the two are not
interchangeable and no existing id or digest is re-hashed.

Source    : RPH/rph_service/util.py lines 47-48, 51-61, 64-67
Source sha: 73c495568a71a7db81d5218e8cd565fa2c0bfac399673a3c77f4d693be279053  (whole source file, LF-normalised)
Copy sha  : 8f10ee8100d16abe71bf8ea13680a7dc3f0cc614a470174d1e03a7e1ba87e280  (the copied text, LF-normalised)
Copied by : packages/acp-contracts/tools/sync_legacy_copies.py

Only the code between the marker comments is copied; everything above the first
marker (this docstring and the imports) is packaging.  Line endings are
normalised to LF; the original file is never modified.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

__all__ = ["canonical_json", "payload_digest", "sha256_hex"]

# ---- verbatim: RPH/rph_service/util.py lines 47-48 ----
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

# ---- verbatim: RPH/rph_service/util.py lines 51-61 ----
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

# ---- verbatim: RPH/rph_service/util.py lines 64-67 ----
def payload_digest(payload: Any) -> str:
    """Content address of a command payload (rule C2: idempotency binds content)."""

    return sha256_hex(canonical_json(payload))

