"""Cross-runtime hashing and id codecs used by the local service.

Decision D5 freezes the algorithms; ``contracts/v2/jcs.py`` is the Python
implementation of RFC 8785 that W0-A validated against ``runtime.mjs``. RPH
vendors that file byte-for-byte into ``rph_e/contracts/v2`` (decision D-002) and
this module re-exports the three functions the service uses through
``rph_e.contracts``'s explicit locator — there is no repository-parent walk and
no environment-variable override in the E layer.

The id codecs are a Python mirror of ``encodeReactionId``/``decodeReactionId``
from ``contracts/v2/runtime.mjs``. The mirror is a deliberate duplicate:
``runtime.mjs`` is ESM and cannot be imported from Python, and the encoding is a
frozen wire rule, so it is re-implemented here and asserted against the golden
fixtures in ``tests/test_rph_e_workspace.py``.
"""

from __future__ import annotations

from rph_e.contracts import ContractError, canonical_json, journal_line_hash, sha256_hex

__all__ = [
    "ContractError",
    "canonical_json",
    "decode_reaction_id",
    "encode_reaction_id",
    "journal_line_hash",
    "sha256_hex",
    "utc_now",
]

#: Prefix frozen by ``contracts/v2/runtime.mjs`` (``RX_PREFIX``).
RX_PREFIX = "rx"

#: Characters kept verbatim by ``encodeComponent``; everything else is
#: percent-encoded byte-by-byte as uppercase UTF-8 hex.
_ID_SAFE_CHAR = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")


def encode_component(value: str) -> str:
    """Mirror of ``encodeComponent`` in ``contracts/v2/runtime.mjs``."""
    if not isinstance(value, str) or not value:
        raise ContractError("invalid_id", "reaction id component must be a non-empty string")
    out: list[str] = []
    for character in value:
        if character in _ID_SAFE_CHAR:
            out.append(character)
            continue
        out.extend(f"%{byte:02X}" for byte in character.encode("utf-8"))
    return "".join(out)


def decode_component(value: str) -> str:
    """Mirror of ``decodeComponent``: only canonical ``%XX`` escapes accepted."""
    data = bytearray()
    index = 0
    while index < len(value):
        character = value[index]
        if character == "%":
            hex_pair = value[index + 1 : index + 3]
            if len(hex_pair) != 2 or any(digit not in "0123456789ABCDEF" for digit in hex_pair):
                raise ContractError("invalid_reaction_id", "malformed percent escape")
            data.append(int(hex_pair, 16))
            index += 3
            continue
        if character in _ID_SAFE_CHAR:
            data.append(ord(character))
            index += 1
            continue
        raise ContractError("invalid_reaction_id", f"unexpected character {character!r} in reaction id")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ContractError("invalid_reaction_id", "reaction id component is not valid UTF-8") from None


def encode_reaction_id(parts: dict[str, str]) -> str:
    """``encodeReactionId`` — ``rx.<project>.<paper>.<run>.<experiment>``."""
    keys = ("project_id", "paper_id", "run_id", "experiment_id")
    unknown = set(parts) - set(keys)
    if unknown:
        raise ContractError("unknown_field", f"unexpected reaction id keys: {sorted(unknown)}")
    missing = [key for key in keys if key not in parts]
    if missing:
        raise ContractError("missing_field", f"reaction id is missing {missing}")
    return ".".join([RX_PREFIX] + [encode_component(parts[key]) for key in keys])


def decode_reaction_id(reaction_id: str) -> dict[str, str]:
    """``decodeReactionId`` — rejects every non-canonical spelling."""
    if not isinstance(reaction_id, str) or not reaction_id:
        raise ContractError("invalid_reaction_id", "reaction id must be a non-empty string")
    segments = reaction_id.split(".")
    if len(segments) != 5 or segments[0] != RX_PREFIX:
        raise ContractError(
            "invalid_reaction_id", "reaction id must look like rx.<project>.<paper>.<run>.<experiment>"
        )
    values = [decode_component(segment) for segment in segments[1:]]
    parts = dict(zip(("project_id", "paper_id", "run_id", "experiment_id"), values))
    if encode_reaction_id(parts) != reaction_id:
        raise ContractError("invalid_reaction_id", "reaction id is not in canonical form")
    return parts


def utc_now() -> str:
    """RFC 3339 UTC timestamp with second precision (decision D8)."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
