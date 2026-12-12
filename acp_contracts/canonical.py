"""``acp.canonical-json.v1+sha256``: the canonicalization and hashing algorithm of the contracts protocol.

The algorithm is named explicitly and the name is part of every digest record
(:func:`digest`).  It is a NEW algorithm.  The three algorithms that already
exist in RPH (RFC 8785 JCS, the V5 rounded canonical JSON and the service's
sorted JSON) are legacy: they stay untouched, they are reproduced by named
wrappers in :mod:`acp_contracts.legacy`, and no existing id, digest or
canonical form is re-hashed.  The four algorithms are not interchangeable; a
digest is only meaningful together with its algorithm name.

Rule (the normative text is ``contracts/PROTOCOL.md``):

* object keys are sorted by Unicode code point (not by UTF-16 code unit);
* the output is UTF-8 with no insignificant whitespace;
* strings are escaped minimally as JSON requires: ``"``, ``\\`` and U+0000..U+001F
  only; every other code point, including astral characters, is kept literal
  (no ``\\uXXXX`` escape, no Unicode normalisation);
* integers and floats are distinguished: ``1`` stays ``1`` and ``1.0`` stays ``1.0``;
* a float is written with its shortest round-trip digits in the ECMAScript
  ``Number::toString`` layout, and ``.0`` is appended when that layout would
  look like an integer;
* NaN and Infinity are rejected with an error and are never serialised;
* ``null`` is preserved (nothing is dropped).

Differences from the legacy JCS that matter for ids: JCS sorts keys by UTF-16
code unit, writes ``1.0`` as ``1`` and ``-0.0`` as ``0`` and rounds integers
beyond 2**53-1; this algorithm sorts by code point, keeps floats floats, keeps
the sign of zero and rejects such integers instead of rounding them.

This module is pure: standard library only, no I/O, no environment, no logging.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any, Final, Mapping

__all__ = [
    "HASH_ALGORITHM",
    "MAX_SAFE_INTEGER",
    "CanonicalizationError",
    "canonical_bytes",
    "canonical_text",
    "digest",
    "verify_digest",
]

#: Name of the algorithm. It is written into every digest record.
HASH_ALGORITHM: Final[str] = "acp.canonical-json.v1+sha256"

#: Largest integer this algorithm serialises. A larger integer is rejected, not
#: rounded (JCS rounds it to the nearest double; this protocol never approximates).
MAX_SAFE_INTEGER: Final[int] = 9007199254740991

_SHORT_ESCAPES: Final[dict[str, str]] = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


class CanonicalizationError(ValueError):
    """A value cannot be serialised by ``acp.canonical-json.v1``.

    ``code`` is a stable machine code: ``non_finite_number`` (NaN or Infinity,
    never serialised), ``integer_out_of_range`` (an integer outside +/-
    ``MAX_SAFE_INTEGER``, rejected rather than rounded), ``invalid_string`` (a
    string that is not well-formed Unicode because it contains a surrogate code
    point), ``invalid_object_key`` (an object key that is not a string) or
    ``unsupported_type`` (a value that is not a JSON value: set, bytes, a custom
    object, ...).

    ``path`` locates the offending value in the input (``$.a[2].b``).
    """

    def __init__(self, code: str, message: str, path: str = "$") -> None:
        super().__init__(f"{code}: {message} (at {path})")
        self.code = code
        self.message = message
        self.path = path


def _shortest_digits(value: float) -> tuple[str, int]:
    """Shortest round-trip digits of a positive finite float.

    Returns ``(digits, exponent10)`` with ``value == int(digits) * 10 ** exponent10``
    and ``digits`` free of leading and trailing zeros.
    """

    mantissa, _, exponent = repr(value).partition("e")
    exp10 = int(exponent) if exponent else 0
    integer_part, _, fraction = mantissa.partition(".")
    digits = (integer_part + fraction).lstrip("0")
    exp10 -= len(fraction)
    stripped = digits.rstrip("0")
    exp10 += len(digits) - len(stripped)
    return stripped, exp10


def _float_text(value: float, path: str) -> str:
    if not math.isfinite(value):
        raise CanonicalizationError(
            "non_finite_number", f"NaN and Infinity are not JSON numbers: {value!r}", path
        )
    if value == 0.0:
        # The sign of zero is part of the value (JCS drops it).
        return "-0.0" if math.copysign(1.0, value) < 0.0 else "0.0"
    sign = "-" if value < 0.0 else ""
    digits, exp10 = _shortest_digits(abs(value))
    length = len(digits)
    point = length + exp10  # position of the decimal point relative to the digits
    if length <= point <= 21:
        # A float that looks like an integer keeps a float marker.
        text = digits + "0" * (point - length) + ".0"
    elif 0 < point <= 21:
        text = digits[:point] + "." + digits[point:]
    elif -6 < point <= 0:
        text = "0." + "0" * (-point) + digits
    else:
        exponent = point - 1
        mantissa = digits if length == 1 else digits[0] + "." + digits[1:]
        text = f"{mantissa}e{'+' if exponent >= 0 else '-'}{abs(exponent)}"
    return sign + text


def _string_text(text: str, path: str) -> str:
    if any("\ud800" <= char <= "\udfff" for char in text):
        # A surrogate code point is not well-formed Unicode text.
        raise CanonicalizationError(
            "invalid_string", "string is not well-formed Unicode (surrogate code point)", path
        )
    out: list[str] = ['"']
    for char in text:
        escaped = _SHORT_ESCAPES.get(char)
        if escaped is not None:
            out.append(escaped)
        elif char < "\u0020":
            out.append("\\u%04x" % ord(char))
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def _child_path(path: str, key: str) -> str:
    if key and all(char.isascii() and (char.isalnum() or char == "_") for char in key):
        return f"{path}.{key}"
    return f"{path}[{_string_text(key, path)}]"


def _write(value: Any, path: str, out: list[str]) -> None:
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif isinstance(value, str):
        out.append(_string_text(value, path))
    elif isinstance(value, int):
        number = int(value)
        if not -MAX_SAFE_INTEGER <= number <= MAX_SAFE_INTEGER:
            raise CanonicalizationError(
                "integer_out_of_range",
                f"integer {number} is outside +/-{MAX_SAFE_INTEGER}; "
                "this protocol rejects it instead of rounding it (pass it as a string)",
                path,
            )
        out.append(str(number))
    elif isinstance(value, float):
        out.append(_float_text(float(value), path))
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _write(item, f"{path}[{index}]", out)
        out.append("]")
    elif isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalizationError(
                    "invalid_object_key",
                    f"object keys must be strings, got {type(key).__name__}",
                    path,
                )
        out.append("{")
        for index, key in enumerate(sorted(value)):
            if index:
                out.append(",")
            out.append(_string_text(key, path))
            out.append(":")
            _write(value[key], _child_path(path, key), out)
        out.append("}")
    else:
        raise CanonicalizationError(
            "unsupported_type",
            f"{type(value).__name__} is not a JSON value",
            path,
        )


def canonical_text(obj: Any) -> str:
    """Return the canonical JSON text of ``obj`` (rule in the module docstring).

    Accepted values: ``None``, ``bool``, ``int``, ``float`` (finite), ``str``,
    ``list`` / ``tuple`` and ``dict`` with string keys, including subclasses of
    those exact JSON types. Anything else raises
    :class:`CanonicalizationError`; nothing is converted or approximated.
    """

    out: list[str] = []
    _write(obj, "$", out)
    return "".join(out)


def canonical_bytes(obj: Any) -> bytes:
    """Return the canonical JSON text of ``obj`` encoded as UTF-8."""

    return canonical_text(obj).encode("utf-8")


def digest(obj: Any) -> dict[str, str]:
    """Return the digest record of ``obj``: ``{"hash_algorithm", "sha256"}``.

    The algorithm name is part of the record because the legacy algorithms
    produce different digests for the same value.
    """

    return {
        "hash_algorithm": HASH_ALGORITHM,
        "sha256": hashlib.sha256(canonical_bytes(obj)).hexdigest(),
    }


def verify_digest(obj: Any, record: Mapping[str, Any]) -> bool:
    """Return True when ``record`` is the digest record of ``obj`` under this algorithm.

    False means "not verified by this implementation". It is returned (never
    raised) for a malformed record, for a record that names another algorithm
    (this implementation cannot verify that one and does not try to) and for a
    mismatching digest. ``obj`` itself not being serialisable is a data error
    and raises :class:`CanonicalizationError`.
    """

    expected = hashlib.sha256(canonical_bytes(obj)).hexdigest()
    if not isinstance(record, Mapping):
        return False
    if record.get("hash_algorithm") != HASH_ALGORITHM:
        return False
    actual = record.get("sha256")
    return isinstance(actual, str) and actual == expected
