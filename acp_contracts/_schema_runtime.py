"""Strict JSON typing helpers used by the GENERATED models (``acp_contracts.models``).

JSON Schema describes JSON values, not Python values: ``type: string`` does not
accept ``5``, ``type: integer`` does not accept ``true`` or ``"4"``, and an array
is a list, not a tuple.  Pydantic's lax mode would coerce all of those, so the
generated models build every scalar from the strict annotated types defined
here.  Nothing in this module is science or policy: it only makes the generated
models behave like the JSON Schema they were generated from.

Supported keyword helpers:

* :data:`JsonString` / :data:`JsonBoolean` -- strict, no coercion;
* :data:`JsonInteger` -- an ``int`` (bool excluded) or a float with a zero
  fractional part (JSON Schema ``integer`` is a mathematical property);
* :data:`JsonNumber` -- an ``int`` or a finite ``float`` (bool and strings
  excluded); an ``int`` stays an ``int`` so integers and floats remain
  distinguishable for ``acp.canonical-json.v1``;
* :data:`NOT_BOOL` -- guards ``Literal`` enums of integers against ``true``;
* :func:`iso8601` -- asserts ``format: date-time``;
* :func:`reject_patterns` -- asserts ``allOf: [{not: {pattern: ...}}]``;
* :func:`unique_items` -- asserts ``uniqueItems: true``;
* :data:`STRICT_LIST` -- a list, not a tuple or a set;
* rule helpers (:func:`require`, :func:`unique_by`, :func:`sequence_index`,
  :func:`equal_fields`) used by the generated cross-field rules.

The module is pure: it imports only the standard library and pydantic.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Callable, Final, Union

from pydantic import AfterValidator, BeforeValidator, Field, Strict

__all__ = [
    "MISSING",
    "NOT_BOOL",
    "STRICT_LIST",
    "JsonBoolean",
    "JsonInteger",
    "JsonNumber",
    "JsonString",
    "equal_fields",
    "eq",
    "exactly_one",
    "in_",
    "is_array",
    "is_bool",
    "is_int",
    "is_num",
    "is_obj",
    "is_str",
    "iso8601",
    "matches",
    "one_of",
    "reject_patterns",
    "require",
    "sequence_index",
    "unique_by",
    "unique_items",
]

#: Sentinel for "key not present" inside the generated rule functions.
MISSING: Final[object] = object()


def _json_integer(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("a JSON boolean is not an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError(f"expected a JSON integer, got {type(value).__name__}")


def _json_number(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected a JSON number, got {type(value).__name__}")
    return value


def _not_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("a JSON boolean is not a member of this enum")
    return value


JsonString = Annotated[str, Strict()]
JsonBoolean = Annotated[bool, Strict()]
JsonInteger = Annotated[int, BeforeValidator(_json_integer)]
JsonNumber = Annotated[
    Union[JsonInteger, Annotated[float, Field(allow_inf_nan=False)]],
    BeforeValidator(_json_number),
]
NOT_BOOL = BeforeValidator(_not_bool)


def _json_array(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("expected a JSON array")
    return value


STRICT_LIST = BeforeValidator(_json_array)

_DATE_TIME_SHAPE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}"
)


def _iso8601(value: str) -> str:
    if not _DATE_TIME_SHAPE.match(value):
        raise ValueError("expected an ISO-8601 date-time")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"expected an ISO-8601 date-time: {error}") from None
    return value


iso8601 = AfterValidator(_iso8601)


def _rejects(patterns: tuple[str, ...]) -> Callable[[str], str]:
    compiled = tuple(re.compile(pattern) for pattern in patterns)

    def _check(value: str) -> str:
        for pattern in compiled:
            if pattern.search(value):
                raise ValueError(f"value matches the forbidden pattern {pattern.pattern!r}")
        return value

    return _check


def reject_patterns(*patterns: str) -> AfterValidator:
    """Build an ``AfterValidator`` that rejects a string matching any pattern."""

    return AfterValidator(_rejects(patterns))


def _unique_items(value: list[Any]) -> list[Any]:
    seen: list[Any] = []
    for item in value:
        if item in seen:
            raise ValueError("array items are not unique")
        seen.append(item)
    return value


unique_items = AfterValidator(_unique_items)


# -- predicates used by the generated rule expressions -----------------------


def is_obj(value: Any) -> bool:
    return isinstance(value, dict)


def is_array(value: Any) -> bool:
    return isinstance(value, list)


def is_str(value: Any) -> bool:
    return isinstance(value, str)


def is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def matches(value: Any, pattern: str) -> bool:
    """JSON Schema ``pattern`` (a search, not a match) for a string; a non-string satisfies it vacuously."""

    return not isinstance(value, str) or re.search(pattern, value) is not None


def eq(left: Any, right: Any) -> bool:
    """JSON equality without Python's ``True == 1``."""

    return type(left) is type(right) and left == right


def one_of(value: Any, choices: tuple[Any, ...]) -> bool:
    return any(eq(value, choice) for choice in choices)


def exactly_one(conditions: tuple[bool, ...]) -> bool:
    return sum(1 for condition in conditions if condition) == 1


# -- rule helpers used by the generated cross-field rules -------------------


def require(condition: bool, rule_id: str, schema_id: str, detail: str = "") -> None:
    """Raise ``ValueError`` naming the rule when ``condition`` is false."""

    if not condition:
        text = f"{schema_id}: rule '{rule_id}' violated"
        if detail:
            text = f"{text}: {detail}"
        raise ValueError(text)


def unique_by(items: Any, keys: tuple[str, ...], rule_id: str, schema_id: str) -> None:
    """Assert that array entries carrying ``keys`` do not repeat their values.

    Entries that lack any of the keys (absent or null) are not compared: the
    uniqueness rule applies only to entries that carry the identifying fields.
    """

    if not is_array(items):
        return
    seen: list[tuple[Any, ...]] = []
    for index, item in enumerate(items):
        if not is_obj(item) or any(item.get(key) is None for key in keys):
            continue
        identity = tuple(item.get(key) for key in keys)
        if identity in seen:
            require(
                False,
                rule_id,
                schema_id,
                f"duplicate {list(keys)} {identity!r} at index {index}",
            )
        seen.append(identity)


def sequence_index(items: Any, field: str, rule_id: str, schema_id: str) -> None:
    """Assert that ``items[i][field] == i`` for every entry (zero-based order)."""

    if not is_array(items):
        return
    for index, item in enumerate(items):
        if not is_obj(item) or not eq(item.get(field), index):
            require(
                False,
                rule_id,
                schema_id,
                f"entry {index} must carry {field} == {index}",
            )


def _get_path(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if not is_obj(current) or part not in current:
            return MISSING
        current = current[part]
    return current


def equal_fields(data: Any, path_a: str, path_b: str, rule_id: str, schema_id: str) -> None:
    """Assert that two dotted paths of ``data`` are equal when both carry a value."""

    left = _get_path(data, path_a)
    right = _get_path(data, path_b)
    if left is MISSING or right is MISSING or left is None or right is None:
        return
    if not eq(left, right):
        require(
            False,
            rule_id,
            schema_id,
            f"{path_a} ({left!r}) must equal {path_b} ({right!r})",
        )
