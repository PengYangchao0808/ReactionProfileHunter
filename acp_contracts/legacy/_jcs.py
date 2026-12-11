"""VERBATIM COPY -- legacy RFC 8785 (JCS) canonical JSON + SHA-256 (ChemEx V2, vendored in rph_e).  Do not edit.

Legacy algorithm, frozen.  This module reproduces an EXISTING implementation so
that digests computed before this package existed can still be verified by
name.  It is not the contracts-protocol algorithm (that is
``acp.canonical-json.v1`` in ``acp_contracts.canonical``); the two are not
interchangeable and no existing id or digest is re-hashed.

Source    : RPH/rph_e/contracts/v2/jcs.py lines 30-176
Source sha: a980ff7e0fb49efade3a77b9f50de48aa4a2b79336c1fa7ea6e9cdbbdfeee196  (whole source file, LF-normalised)
Copy sha  : 09984737d5abecdcd64fd1bad2c5d6ad5875d80f78931ac14f28449f856a99bc  (the copied text, LF-normalised)
Copied by : packages/acp-contracts/tools/sync_legacy_copies.py

Only the code between the marker comments is copied; everything above the first
marker (this docstring and the imports) is packaging.  Line endings are
normalised to LF; the original file is never modified.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

__all__ = ["MAX_SAFE_INTEGER", "ContractError", "canonical_json", "sha256_hex"]

# ---- verbatim: RPH/rph_e/contracts/v2/jcs.py lines 30-176 ----
class ContractError(ValueError):
    """Mirror of the JS ``ContractError``: a stable ``code`` plus a JSON ``path``."""

    def __init__(self, code: str, message: str, path: str = "$") -> None:
        super().__init__(f"{code}: {message} (at {path})")
        self.code = code
        self.message = message
        self.path = path


#: Largest integer the ECMAScript number type represents exactly.
MAX_SAFE_INTEGER = 9007199254740991

_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _check_text(text: str, path: str) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # lone surrogate: not a valid Unicode string
        raise ContractError("invalid_json_value", "string is not well-formed Unicode", path) from None


def _quote(text: str, path: str = "$") -> str:
    _check_text(text, path)
    out = ['"']
    for char in text:
        escaped = _ESCAPES.get(char)
        if escaped is not None:
            out.append(escaped)
        elif char < "\u0020":
            out.append("\\u%04x" % ord(char))
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def _shortest_digits(value: float) -> tuple[str, int]:
    """Shortest round-trip digits of a positive finite float.

    Returns ``(digits, exponent10)`` with ``value == int(digits) * 10 ** exponent10``
    and ``digits`` free of leading/trailing zeros (``"0"`` for zero).
    """
    mantissa, _, exponent = repr(value).partition("e")
    exp10 = int(exponent) if exponent else 0
    integer_part, _, fraction = mantissa.partition(".")
    digits = (integer_part + fraction).lstrip("0")
    exp10 -= len(fraction)
    if not digits:
        return "0", 0
    stripped = digits.rstrip("0")
    exp10 += len(digits) - len(stripped)
    return stripped, exp10


def _es_number_string(value: float) -> str:
    """ECMAScript ``Number::toString`` for a float (RFC 8785 §3.2.2.3)."""
    if not math.isfinite(value):
        raise ContractError("invalid_json_value", "NaN and Infinity are not JSON numbers")
    if value == 0:
        return "0"  # also covers -0.0, like String(-0) === "0" in JS
    if value < 0:
        return "-" + _es_number_string(-value)

    digits, exp10 = _shortest_digits(value)
    k = len(digits)
    n = k + exp10

    if k <= n <= 21:
        return digits + "0" * (n - k)
    if 0 < n <= 21:
        return digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return "0." + "0" * (-n) + digits

    exponent = n - 1
    sign = "+" if exponent >= 0 else "-"
    if k == 1:
        return f"{digits}e{sign}{abs(exponent)}"
    return f"{digits[0]}.{digits[1:]}e{sign}{abs(exponent)}"


def _number_string(value: int | float) -> str:
    if isinstance(value, int):
        if abs(value) <= MAX_SAFE_INTEGER:
            return str(value)
        # JavaScript has no integer type above 2**53: `JSON.parse` already rounds
        # such a literal to the nearest double, so mirror that instead of keeping
        # the exact Python integer (otherwise the same JSON text would canonicalise
        # differently in the two runtimes).
        return _es_number_string(float(value))
    return _es_number_string(value)


def _write(value: Any, path: str) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return _quote(value, path)
    if isinstance(value, (int, float)):
        return _number_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_write(item, f"{path}[{index}]") for index, item in enumerate(value)) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise ContractError("invalid_json_value", "object keys must be strings", path)
            _check_text(key, path)
        keys = sorted(value, key=lambda key: key.encode("utf-16-be"))
        members = []
        for key in keys:
            members.append(f"{_quote(key, path)}:{_write(value[key], f'{path}.{key}')}")
        return "{" + ",".join(members) + "}"
    raise ContractError(
        "invalid_json_value",
        f"{type(value).__name__} is not a JSON value",
        path,
    )


def canonical_json(value: Any) -> str:
    """RFC 8785 (JCS) canonical JSON for any JSON-compatible Python value."""
    return _write(value, "$")


def sha256_hex(data: str | bytes | bytearray | memoryview) -> str:
    """SHA-256 of UTF-8 text or raw bytes, lowercase hex."""
    if isinstance(data, str):
        payload = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray, memoryview)):
        payload = bytes(data)
    else:
        raise ContractError("invalid_type", "sha256_hex expects str or bytes")
    return hashlib.sha256(payload).hexdigest()

