"""Label, dr and condition normalization for the V5 full-table ledger.

The source workbook mixes several measurement grammars in one column
(``产率``): plain Excel percentages, reported upper bounds, ``n.r.``,
``n.d.``, two-step totals and empty cells.  This module turns one raw cell
into the contract vocabulary of :data:`rph_core.v5.contracts.VALUE_KINDS`
without ever collapsing the original text.

Rules implemented here (plan section 7):

* a plain numeric cell ``0.41`` is converted **once** to 41 percent points;
  numeric cells already on a 0-100 scale are passed through unchanged;
* ``<10%`` becomes ``upper_bound`` with ``upper=10`` and ``value=None``;
* ``>20:1`` style dr becomes a one-sided ``lower_bound`` (linear A/B ratio);
* ``n.r.`` -> ``non_reported`` / ``n.d.`` -> ``not_determined`` /
  empty -> ``missing``, always with the raw text preserved;
* ``54%（2 steps）`` becomes ``two_step_total`` with its own ``yield_scope``.

Derived selectivity values (``ln(A/B)``) are **not** computed here; see
:mod:`rph_ml.selectivity`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from rph_core.v5.contracts import ContractError, VALUE_KINDS

# Vocabulary fragments seen in the source table (plus obvious variants).
_NON_REPORTED_TOKENS = ("n.r.", "n.r", "nr", "no reaction", "not reported", "未反应", "未报道")
_NOT_DETERMINED_TOKENS = ("n.d.", "n.d", "nd", "not determined", "未测定", "未测")
_TWO_STEP_RE = re.compile(r"(?:\b2\s*steps?\b|two[\s-]*steps?|两步|\b2\s*步)", re.IGNORECASE)
_MIXTURE_RE = re.compile(r"(?:mixture|total|sum|合计|混合物|总和)", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_PLAIN_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)")
_NUMBER_RE = re.compile(r"(\d+(?:\.\d+)?)")
_CONC_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:m|mol/l|molar)(?![a-z])", re.IGNORECASE)
_TIME_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\b", re.IGNORECASE)
_MULTI_VALUE_RE = re.compile(r"[、,;，]")
_DR_RE = re.compile(r"^\s*([<>])?\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)\s*$")


def normalize_label_text(raw: Any) -> str:
    """Return ``raw`` as a compact, ASCII-punctuation label string."""

    text = str(raw).strip()
    for old, new in (
        ("％", "%"),
        ("（", "("),
        ("）", ")"),
        ("＜", "<"),
        ("＞", ">"),
        ("－", "-"),
        ("：", ":"),
        ("／", "/"),
        ("\u00a0", " "),
    ):
        text = text.replace(old, new)
    return re.sub(r"\s+", " ", text).strip()


def _raw_text(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, float):
        text = repr(float(raw))
        if text.endswith(".0"):
            text = text[:-2]
        return text
    if isinstance(raw, int) and not isinstance(raw, bool):
        return str(raw)
    return str(raw).strip()


def _out_of_range(value: float, *, label: str) -> None:
    if not math.isfinite(value):
        raise ContractError(f"{label} value is not finite: {value!r}")
    if value < 0.0 or value > 100.0:
        raise ContractError(f"{label} value {value!r} is outside 0-100 percent points")


@dataclass(frozen=True)
class YieldLabel:
    """One normalized yield measurement (``value`` is in percent points)."""

    value_kind: str
    value: float | None
    lower: float | None
    upper: float | None
    units: str | None
    yield_scope: str
    raw_text: str | None
    measurement_method: str | None
    inclusion_reason: str
    category: str

    def as_row(self) -> dict[str, Any]:
        return {
            "value_kind": self.value_kind,
            "value": self.value,
            "lower": self.lower,
            "upper": self.upper,
            "units": self.units,
            "yield_scope": self.yield_scope,
            "raw_text": self.raw_text,
            "measurement_method": self.measurement_method,
            "inclusion_reason": self.inclusion_reason,
            "category": self.category,
        }


def _label(
    value_kind: str,
    *,
    value: float | None = None,
    lower: float | None = None,
    upper: float | None = None,
    units: str | None = "percent",
    yield_scope: str = "single_product",
    raw_text: str | None = None,
    measurement_method: str | None = None,
    inclusion_reason: str = "",
    category: str = "",
) -> YieldLabel:
    if value_kind not in VALUE_KINDS:
        raise ContractError(f"unknown value_kind {value_kind!r}")
    return YieldLabel(
        value_kind=value_kind,
        value=value,
        lower=lower,
        upper=upper,
        units=units,
        yield_scope=yield_scope,
        raw_text=raw_text,
        measurement_method=measurement_method,
        inclusion_reason=inclusion_reason,
        category=category or value_kind,
    )


def _classify_text(text: str, raw_text: str, *, default_scope: str) -> YieldLabel:
    lowered = text.lower()
    compact = lowered.replace(" ", "")

    if compact in {token.replace(" ", "") for token in _NON_REPORTED_TOKENS}:
        return _label(
            "non_reported",
            units=None,
            yield_scope=default_scope,
            raw_text=raw_text,
            measurement_method="reported_text",
            inclusion_reason="reported_no_reaction_excluded_from_point_mae",
            category="non_reported",
        )
    if compact in {token.replace(" ", "") for token in _NOT_DETERMINED_TOKENS}:
        return _label(
            "not_determined",
            units=None,
            yield_scope=default_scope,
            raw_text=raw_text,
            measurement_method="reported_text",
            inclusion_reason="reported_not_determined_excluded_from_point_mae",
            category="not_determined",
        )

    percent_numbers = [float(match) for match in _PERCENT_RE.findall(text)]
    plain_numbers = [float(match) for match in _NUMBER_RE.findall(text)]

    two_step = bool(_TWO_STEP_RE.search(text))
    mixture = bool(_MIXTURE_RE.search(text))

    if len(percent_numbers) > 1 and _MULTI_VALUE_RE.search(text):
        return _label(
            "mixture_total",
            units="percent",
            yield_scope="mixture_total",
            raw_text=raw_text,
            measurement_method="reported_text",
            inclusion_reason="multiple_reported_values_require_product_wise_split",
            category="mixture_total",
        )

    if percent_numbers:
        value = percent_numbers[0]
        _out_of_range(value, label="yield")
        if two_step:
            return _label(
                "two_step_total",
                value=value,
                yield_scope="two_step_total",
                raw_text=raw_text,
                measurement_method="reported_text",
                inclusion_reason="two_step_total_reported_separately",
                category="two_step_total",
            )
        if mixture:
            return _label(
                "mixture_total",
                value=value,
                yield_scope="mixture_total",
                raw_text=raw_text,
                measurement_method="reported_text",
                inclusion_reason="mixture_total_reported_separately",
                category="mixture_total",
            )
        if text.lstrip().startswith("<"):
            return _label(
                "upper_bound",
                upper=value,
                raw_text=raw_text,
                measurement_method="reported_text",
                inclusion_reason="reported_upper_bound_excluded_from_point_mae",
                category="upper_bound",
            )
        if text.lstrip().startswith(">"):
            return _label(
                "lower_bound",
                lower=value,
                raw_text=raw_text,
                measurement_method="reported_text",
                inclusion_reason="reported_lower_bound_excluded_from_point_mae",
                category="lower_bound",
            )
        return _label(
            "point",
            value=value,
            raw_text=raw_text,
            measurement_method="reported_text",
            inclusion_reason="primary_point_label",
            category="point",
        )

    range_match = _RANGE_RE.search(text)
    if range_match:
        low, high = float(range_match.group(1)), float(range_match.group(2))
        value = (low + high) / 2.0
        _out_of_range(value, label="yield")
        return _label(
            "point",
            value=value,
            raw_text=raw_text,
            measurement_method="reported_range_midpoint",
            inclusion_reason="reported_range_midpoint_label",
            category="point",
        )

    if _PLAIN_NUMBER_RE.match(text):
        value = float(text)
        value = value * 100.0 if 0.0 <= value <= 1.0 else value
        _out_of_range(value, label="yield")
        return _label(
            "point",
            value=value,
            raw_text=raw_text,
            measurement_method="text_numeric_cell",
            inclusion_reason="primary_point_label",
            category="point",
        )

    _ = plain_numbers  # parsed only for provenance; unresolved text stays missing
    return _label(
        "missing",
        units=None,
        yield_scope=default_scope,
        raw_text=raw_text,
        measurement_method="unparsed_text",
        inclusion_reason="unparsed_yield_text_excluded_from_point_mae",
        category="missing",
    )


def classify_yield(
    raw: Any,
    number_format: str | None = None,
    *,
    default_scope: str = "single_product",
) -> YieldLabel:
    """Normalize one ``产率`` cell to a :class:`YieldLabel`.

    ``number_format`` is the Excel number format of the source cell; it is kept
    as provenance (``0%`` cells store fractions) but the conversion itself is
    driven by the value range so it happens exactly once.
    """

    raw_text = _raw_text(raw)
    if raw is None:
        return _label(
            "missing",
            units=None,
            yield_scope=default_scope,
            raw_text=None,
            measurement_method=None,
            inclusion_reason="no_yield_value",
            category="missing",
        )
    if isinstance(raw, bool):
        return _label(
            "missing",
            units=None,
            yield_scope=default_scope,
            raw_text=raw_text,
            measurement_method="boolean_cell",
            inclusion_reason="boolean_yield_cell_excluded",
            category="missing",
        )
    if isinstance(raw, (int, float)):
        value = float(raw)
        value = value * 100.0 if 0.0 <= value <= 1.0 else value
        _out_of_range(value, label="yield")
        method = "excel_percent_format" if number_format and "%" in str(number_format) else "numeric_percent_cell"
        return _label(
            "point",
            value=value,
            raw_text=raw_text,
            measurement_method=method,
            inclusion_reason="primary_point_label",
            category="point",
        )

    text = normalize_label_text(raw)
    if not text:
        return _label(
            "missing",
            units=None,
            yield_scope=default_scope,
            raw_text=raw_text,
            measurement_method="blank_text_cell",
            inclusion_reason="blank_text_yield_cell",
            category="missing",
        )
    return _classify_text(text, raw_text or text, default_scope=default_scope)


# ---------------------------------------------------------------------------
# dr labels
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DrLabel:
    """One normalized diastereomeric/regio ratio label (linear ``A/B`` ratio)."""

    dr_raw: str | None
    dr_kind: str | None
    ratio: float | None
    units: str | None
    raw_text: str | None


def classify_dr(raw: Any) -> DrLabel:
    """Normalize a ``dr`` cell.

    ``dr_kind`` is ``point``, ``lower_bound`` or ``upper_bound`` and ``ratio``
    is the linear ``A/B`` value as written; ``ln(A/B)`` is derived later by
    :mod:`rph_ml.selectivity`.  ``1:1`` -> ratio 1.0, ``12:88`` -> 0.1363...
    and ``>20:1`` -> lower bound ratio 20.0.
    """

    if raw is None:
        return DrLabel(None, None, None, None, None)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if not math.isfinite(value) or value <= 0.0:
            raise ContractError(f"dr numeric value must be positive, got {raw!r}")
        return DrLabel(_raw_text(raw), "point", value, "dimensionless", _raw_text(raw))

    text = normalize_label_text(raw)
    raw_text = _raw_text(raw) or text
    if not text:
        return DrLabel(None, None, None, None, None)
    match = _DR_RE.match(text)
    if not match:
        return DrLabel(text, None, None, None, raw_text)
    direction, left_raw, right_raw = match.group(1), match.group(2), match.group(3)
    left, right = float(left_raw), float(right_raw)
    if right <= 0.0 or left < 0.0:
        raise ContractError(f"dr ratio {text!r} is not a positive A:B ratio")
    ratio = left / right
    if direction == ">":
        kind = "lower_bound"
    elif direction == "<":
        kind = "upper_bound"
    else:
        kind = "point"
    return DrLabel(text, kind, ratio, "dimensionless", raw_text)


# ---------------------------------------------------------------------------
# Condition normalization
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TemperatureReading:
    value_c: float | None
    min_c: float | None
    max_c: float | None
    is_reflux: bool
    is_microwave: bool
    kind: str
    raw_text: str | None


def parse_temperature(raw: Any) -> TemperatureReading:
    """Parse a temperature cell to degrees Celsius plus activation flags.

    Ranges (``0-25``) keep min/max and use the midpoint as ``value_c``;
    ``reflux`` / ``rt`` have no numeric value but keep their activation flag;
    ``100 (microwave)`` keeps 100 degC and marks the microwave activation.
    """

    raw_text = _raw_text(raw)
    if raw is None:
        return TemperatureReading(None, None, None, False, False, "missing", None)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if not math.isfinite(value):
            return TemperatureReading(None, None, None, False, False, "missing", raw_text)
        return TemperatureReading(value, None, None, False, False, "numeric", raw_text)

    text = normalize_label_text(raw)
    lowered = text.lower()
    is_microwave = "microwave" in lowered or "微波" in text
    is_reflux = "reflux" in lowered or "回流" in text
    if is_reflux:
        return TemperatureReading(None, None, None, True, is_microwave, "reflux", raw_text)
    if lowered in {"rt", "r.t.", "room temp", "room temperature", "ambient"} or "室温" in text:
        return TemperatureReading(None, None, None, False, is_microwave, "ambient", raw_text)
    range_match = _RANGE_RE.search(text)
    if range_match:
        low, high = float(range_match.group(1)), float(range_match.group(2))
        return TemperatureReading((low + high) / 2.0, low, high, False, is_microwave, "range", raw_text)
    number_match = _NUMBER_RE.search(text)
    if number_match:
        value = float(number_match.group(1))
        return TemperatureReading(value, None, None, False, is_microwave, "microwave" if is_microwave else "text_numeric", raw_text)
    return TemperatureReading(None, None, None, is_reflux, is_microwave, "unparsed", raw_text)


@dataclass(frozen=True)
class TimeReading:
    hours: float | None
    is_overnight: bool
    kind: str
    raw_text: str | None


def parse_time_hours(raw: Any) -> TimeReading:
    """Parse a reaction-time cell to hours (``3 d`` -> 72, ``30 min`` -> 0.5)."""

    raw_text = _raw_text(raw)
    if raw is None:
        return TimeReading(None, False, "missing", None)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if not math.isfinite(value) or value < 0.0:
            return TimeReading(None, False, "missing", raw_text)
        return TimeReading(value, False, "numeric_hours", raw_text)
    text = normalize_label_text(raw)
    lowered = text.lower()
    if lowered.replace(" ", "") in {"o.n.", "on", "overnight", "过夜"}:
        return TimeReading(None, True, "overnight", raw_text)
    match = _TIME_RE.search(text)
    if match:
        value = float(match.group(1))
        unit = match.group(2).lower()
        hours = value * 24.0 if unit.startswith("d") else (value / 60.0 if unit.startswith("min") else value)
        return TimeReading(hours, False, "text_hours", raw_text)
    return TimeReading(None, False, "unparsed", raw_text)


@dataclass(frozen=True)
class ConcentrationReading:
    molar: float | None
    raw_text: str | None


def parse_concentration_molar(raw: Any) -> ConcentrationReading:
    """Parse a concentration cell to mol/L (``0.0025M`` -> 0.0025)."""

    raw_text = _raw_text(raw)
    if raw is None:
        return ConcentrationReading(None, None)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if not math.isfinite(value) or value <= 0.0:
            return ConcentrationReading(None, raw_text)
        return ConcentrationReading(value, raw_text)
    text = normalize_label_text(raw)
    match = _CONC_RE.search(text)
    if match:
        value = float(match.group(1))
        if value > 0.0:
            return ConcentrationReading(value, raw_text)
    return ConcentrationReading(None, raw_text)


__all__ = [
    "ConcentrationReading",
    "DrLabel",
    "TemperatureReading",
    "TimeReading",
    "YieldLabel",
    "classify_dr",
    "classify_yield",
    "normalize_label_text",
    "parse_concentration_molar",
    "parse_temperature",
    "parse_time_hours",
]
