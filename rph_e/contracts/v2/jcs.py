"""ChemEx v0.2.0 — RFC 8785 (JCS) canonical JSON, zero-dependency (Python 3.11+).

Python mirror of ``contracts/v2/runtime.mjs`` (``canonicalJson`` / ``sha256Hex`` /
``journalLineHash``, decision D5). Import it standalone; it must not depend on
``apps/local`` or any third-party package.

Semantics reproduced exactly:

* object keys sorted by **UTF-16 code units** (not by code point);
* numbers serialised with the ECMAScript ``Number::toString`` shortest form, so
  ``42.0`` becomes ``42`` and ``1e-7`` becomes ``1e-7``;
* strings escaped only for ``"``, ``\\`` and U+0000..U+001F; every other code
  point (including astral characters) is emitted verbatim as UTF-8;
* ``NaN``/``Infinity``, non-string keys, lone surrogates and non-JSON types are
  rejected with :class:`ContractError`.

The JS/Python digest equality is asserted by ``tests/v2/contracts`` against the
golden ``fixtures/journal-chain.json`` fixture.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

__all__ = ["ContractError", "canonical_json", "journal_line_hash", "sha256_hex"]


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


def journal_line_hash(line: dict) -> str:
    """``sha256(canonical_json({...body, previous_sha256}))`` — decision D5."""
    if not isinstance(line, dict):
        raise ContractError("invalid_journal_line", "JournalLine must be an object")
    if "body" not in line:
        raise ContractError("invalid_journal_line", 'JournalLine requires the field "body"', "$.body")
    if "previous_sha256" not in line:
        raise ContractError(
            "invalid_journal_line", 'JournalLine requires the field "previous_sha256"', "$.previous_sha256"
        )
    body = line["body"]
    if not isinstance(body, dict):
        raise ContractError("invalid_journal_line", "JournalLine.body must be an object", "$.body")
    payload = dict(body)
    payload["previous_sha256"] = line["previous_sha256"]
    return sha256_hex(canonical_json(payload))
