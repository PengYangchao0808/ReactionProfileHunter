"""The single E-layer ``Qty`` -> percentage-point label conversion (D-007).

Plan §9.2 (line 617): the E layer keeps the reported value with its unit,
operator and bounds; the ML-side normalized label is a percentage point, and
**the only place that conversion may happen is here**. ``rph_ml/labels.py`` keeps
its historical x100/midpoint heuristics as legacy until R3-5 (negative cases
J-3/J-4), and must not grow a second conversion.

Rules implemented (plan §9.2, §14.13):

* a reported yield with unit ``%`` is already expressed in percentage points:
  the value is passed through unchanged (no x100);
* a fraction unit (``fraction``/``mol/mol``/``ratio``) is multiplied by 100;
* a missing unit on a numeric value is **rejected** — guessing is not allowed;
* a range keeps its lower/upper bounds, both converted with the same factor; the
  midpoint is never computed;
* an unreported value (``n.r.``/``not_reported``) stays ``None`` and is never
  turned into 0;
* every conversion returns a ``qty_conversion.v1`` record so the ML label can be
  traced back to the reported text.

This module is pure standard library and imports no other RPH subsystem.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

__all__ = [
    "CONVERSION_SCHEMA_VERSION",
    "FRACTION_UNITS",
    "PERCENT_UNITS",
    "PERCENT_POINT_UNIT",
    "PercentageLabel",
    "QtyConversionError",
    "qty_to_percentage_points",
    "yield_to_percentage_points",
]

#: ML-side label unit (plan §9.2/§14.13: yields are kept as percentage points).
PERCENT_POINT_UNIT = "percent_point"

#: Reported units that already mean "percent": no scaling.
PERCENT_UNITS = frozenset(["%", "percent", "percent_point", "mol%", "mol %"])

#: Reported units that mean "fraction of 1": the only case that scales by 100.
FRACTION_UNITS = frozenset(["fraction", "mol/mol", "ratio", "dimensionless"])

CONVERSION_SCHEMA_VERSION = "qty_conversion.v1"

_SHA_FIELDS = ("raw", "operator", "value", "range", "unit")


class QtyConversionError(ValueError):
    """A reported ``Qty`` cannot be converted without guessing."""

    def __init__(self, message: str, *, code: str = "invalid_qty", path: str = "$") -> None:
        super().__init__(f"{code}: {message} (at {path})")
        self.code = code
        self.message = message
        self.path = path


@dataclass(frozen=True)
class PercentageLabel:
    """One ML percentage-point label plus the record of how it was derived."""

    value: float | None
    lower: float | None
    upper: float | None
    value_kind: str
    unit: str = PERCENT_POINT_UNIT
    conversion: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "lower": self.lower,
            "upper": self.upper,
            "value_kind": self.value_kind,
            "unit": self.unit,
            "conversion": dict(self.conversion),
        }


def _mapping(value: object, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise QtyConversionError("must be an object", path=path)
    return value


def _number(value: object, path: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QtyConversionError("must be a number or null", path=path)
    return float(value)


def _source_qty(qty: Mapping[str, Any]) -> dict[str, Any]:
    return {key: qty.get(key) for key in _SHA_FIELDS}


def _value_kind(operator: object, range_present: bool) -> str:
    if range_present:
        return "range"
    if operator == "not_reported" or operator is None:
        return "not_reported" if operator == "not_reported" else "point"
    if operator in ("<", "<="):
        return "upper_bound"
    if operator in (">", ">="):
        return "lower_bound"
    return "point"


def _conversion_record(
    qty: Mapping[str, Any],
    *,
    factor: float | None,
    rule: str,
    value_kind: str,
    label: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    record = {
        "schema_version": CONVERSION_SCHEMA_VERSION,
        "source": _source_qty(qty),
        "target": {"unit": PERCENT_POINT_UNIT},
        "factor": factor,
        "rule": rule,
        "value_kind": value_kind,
    }
    if label:
        record["label"] = dict(label)
    return record


def _scaled(value: float | None, factor: float) -> float | None:
    return None if value is None else value * factor


def _not_reported(qty: Mapping[str, Any], *, rule: str, value_kind: str = "not_reported") -> PercentageLabel:
    return PercentageLabel(
        value=None,
        lower=None,
        upper=None,
        value_kind=value_kind,
        conversion=_conversion_record(qty, factor=None, rule=rule, value_kind=value_kind),
    )


def qty_to_percentage_points(qty: object) -> PercentageLabel:
    """Convert one reported ``Qty`` into an ML percentage-point label (D-007)."""
    value = _mapping(qty, "qty")
    raw = value.get("raw")
    if not isinstance(raw, str):
        raise QtyConversionError("qty.raw must be the reported string", path="qty.raw")
    operator = value.get("operator")
    numeric = _number(value.get("value"), "qty.value")
    bounds = value.get("range")
    unit = value.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise QtyConversionError("qty.unit must be a string or null", path="qty.unit")
    canonical_unit = unit.strip().lower() if isinstance(unit, str) else None

    if operator == "not_reported" and numeric is None and bounds is None:
        return _not_reported(value, rule="not_reported_kept_null")

    if bounds is not None:
        if not isinstance(bounds, Mapping) or "min" not in bounds or "max" not in bounds:
            raise QtyConversionError("qty.range must be {min, max}", path="qty.range")
        lower = _number(bounds["min"], "qty.range.min")
        upper = _number(bounds["max"], "qty.range.max")
        if canonical_unit is None:
            raise QtyConversionError(
                "a numeric yield requires an explicit unit (plan §9.2); refusing to guess",
                code="missing_unit",
                path="qty.unit",
            )
        factor = _factor_for_unit(canonical_unit, path="qty.unit")
        value_kind = "range"
        return PercentageLabel(
            value=None,
            lower=_scaled(lower, factor),
            upper=_scaled(upper, factor),
            value_kind=value_kind,
            conversion=_conversion_record(
                value, factor=factor, rule=_rule_for_unit(canonical_unit), value_kind=value_kind
            ),
        )

    if numeric is None:
        return _not_reported(value, rule="not_reported_kept_null")

    if canonical_unit is None:
        raise QtyConversionError(
            "a numeric yield requires an explicit unit (plan §9.2); refusing to guess",
            code="missing_unit",
            path="qty.unit",
        )
    factor = _factor_for_unit(canonical_unit, path="qty.unit")
    value_kind = _value_kind(operator, False)
    return PercentageLabel(
        value=_scaled(numeric, factor),
        lower=None,
        upper=None,
        value_kind=value_kind,
        conversion=_conversion_record(
            value, factor=factor, rule=_rule_for_unit(canonical_unit), value_kind=value_kind
        ),
    )


def _factor_for_unit(unit: str, *, path: str) -> float:
    if unit in PERCENT_UNITS:
        return 1.0
    if unit in FRACTION_UNITS:
        return 100.0
    raise QtyConversionError(
        f"unit {unit!r} is not a supported yield unit; report an explicit % or fraction",
        code="unsupported_unit",
        path=path,
    )


def _rule_for_unit(unit: str) -> str:
    return "percent_passthrough" if unit in PERCENT_UNITS else "fraction_times_100"


def yield_to_percentage_points(yield_field: object) -> PercentageLabel:
    """Convert a V2 ``Field<{measure, basis, scope}>`` yield into a label.

    Unreported fields yield ``None`` (never 0); a reported field is converted by
    :func:`qty_to_percentage_points`, and ``basis``/``scope`` are carried in the
    conversion record so the ML row can keep its provenance.
    """
    value = _mapping(yield_field, "yield")
    state = value.get("state")
    if state != "reported":
        label = _not_reported(value.get("measure") or {}, rule="field_state_not_reported", value_kind=str(state))
        record = dict(label.conversion)
        record["label"] = {"basis": value.get("basis"), "scope": value.get("scope")}
        return PercentageLabel(
            value=None, lower=None, upper=None, value_kind=str(state), conversion=record
        )
    payload = _mapping(value.get("value"), "yield.value")
    if "measure" not in payload:
        raise QtyConversionError("a reported yield requires value.measure", path="yield.value.measure")
    label = qty_to_percentage_points(payload["measure"])
    record = dict(label.conversion)
    record["label"] = {"basis": payload.get("basis"), "scope": payload.get("scope")}
    return PercentageLabel(
        value=label.value,
        lower=label.lower,
        upper=label.upper,
        value_kind=label.value_kind,
        conversion=record,
    )
