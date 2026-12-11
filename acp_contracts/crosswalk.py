"""Data-driven ID/status crosswalk (``contracts/crosswalk/legacy-status-crosswalk.v1.json``).

The crosswalk is DATA.  This module only evaluates it; changing a mapping means
editing the table, not this code.  The table is embedded in the generated
module :mod:`acp_contracts.models` (``CROSSWALK``) so the installed package
needs no data files.

What the evaluator guarantees, whatever the table says (the generated
``StatusCrosswalkResult`` model is run on every result and a result that breaks
one of these rules raises :class:`CrosswalkError`):

* a review verdict other than ``unreviewed`` only with complete reviewer +
  time + content hash + event evidence; otherwise the record is
  ``draft`` / ``unreviewed`` and the legacy status survives only in
  ``legacy_provenance``;
* an execution mode of ``real`` only when the legacy record literally says so;
* ``execution completed`` never produces ``validation passed``.

Fail-closed behaviour for input the table does not know:

* an unknown ``source_system`` raises :class:`CrosswalkError` (an adapter bug);
* a legacy status no rule covers maps to ``unreviewed`` (review) or
  ``unknown`` / ``not_run`` (computation) with the note
  ``unmapped_legacy_status``;
* a malformed evidence slot counts as missing and is not copied into the
  result.

This module is pure: standard library only (``models`` needs pydantic).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Final, Mapping

from acp_contracts import models

__all__ = [
    "CROSSWALK_SCHEMA_VERSION",
    "CrosswalkError",
    "crosswalk_rule",
    "crosswalk_source_systems",
    "crosswalk_table",
    "map_legacy_computation",
    "map_legacy_record",
    "map_legacy_review",
    "missing_review_evidence",
]

#: ``schema_version`` of every crosswalk result.
CROSSWALK_SCHEMA_VERSION: Final[str] = "status_crosswalk.v1"

_DIGEST_RE: Final[re.Pattern[str]] = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
_DATE_TIME_RE: Final[re.Pattern[str]] = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")
_UNREVIEWED: Final[dict[str, str]] = {"lifecycle_stage": "draft", "review_verdict": "unreviewed"}
_EVIDENCE_SLOTS: Final[tuple[str, ...]] = ("reviewer", "reviewed_at", "content_sha256", "event_id")


class CrosswalkError(ValueError):
    """The crosswalk cannot be applied: unknown source system, malformed input, or a table fault.

    ``code`` is one of ``unknown_source_system`` (no such source in the table),
    ``record_not_an_object`` / ``legacy_status_not_a_string`` (malformed adapter
    input) and ``invalid_result`` (the table produced a result that violates a
    structural rule of ``status_crosswalk.v1``; the table must be fixed).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def crosswalk_table() -> Mapping[str, Any]:
    """Return the embedded crosswalk table (the parsed ``legacy-status-crosswalk.v1`` document)."""

    return models.CROSSWALK


def crosswalk_source_systems() -> tuple[str, ...]:
    """Return every source system id of the table, in table order."""

    return tuple(str(source["source_system"]) for source in crosswalk_table()["sources"])


def crosswalk_rule(rule_id: str) -> Mapping[str, Any] | None:
    """Return the rule with this id (any rule table), or None."""

    table = crosswalk_table()
    for name in (
        "review_rules",
        "execution_state_rules",
        "validation_state_rules",
        "execution_mode_rules",
        "execution_mode_contradictions",
    ):
        for rule in table[name]:
            if rule.get("id") == rule_id:
                return rule
    return None


# -- small helpers ------------------------------------------------------------


def _json_equal(left: Any, right: Any) -> bool:
    return type(left) is type(right) and left == right


def _get(record: Any, path: str | None) -> Any:
    current = record
    for part in (path or "").split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _source(source_system: str, kind: str) -> Mapping[str, Any]:
    for source in crosswalk_table()["sources"]:
        if source["source_system"] == source_system:
            if source["kind"] != kind:
                raise CrosswalkError(
                    "unknown_source_system",
                    f"{source_system!r} is a {source['kind']!r} source, not a {kind!r} source",
                )
            return source
    raise CrosswalkError("unknown_source_system", f"no source system {source_system!r} in the crosswalk")


def _legacy_status(record: Mapping[str, Any], source: Mapping[str, Any]) -> Any:
    status_field = source.get("status_field")
    status = _get(record, status_field) if status_field else None
    if status is None:
        status = record.get("legacy_status")
    if status is not None and not isinstance(status, str):
        raise CrosswalkError(
            "legacy_status_not_a_string",
            f"legacy status of {source['source_system']!r} must be a string or null, got {type(status).__name__}",
        )
    return status


def _find_rule(rules: list[Any], source_system: str, status: Any, record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for rule in rules:
        if rule["source_system"] != source_system:
            continue
        if status != rule["legacy_status"] and rule["legacy_status"] != "*":
            continue
        when = rule.get("when")
        if when is not None and not _json_equal(_get(record, when["field"]), when["equals"]):
            continue
        return rule
    return None


def _slot_problem(slot: str, value: Any) -> bool:
    """Return True when a present evidence value is well-formed for its slot."""

    if slot in ("reviewer", "event_id"):
        return isinstance(value, str) and bool(value.strip())
    if slot == "reviewed_at":
        return isinstance(value, str) and bool(_DATE_TIME_RE.match(value)) and _parses(value)
    if slot == "content_sha256":
        return isinstance(value, str) and bool(_DIGEST_RE.match(value))
    return False


def _parses(stamp: str) -> bool:
    try:
        datetime.fromisoformat(stamp.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return False
    return True


def _evidence(record: Mapping[str, Any], source: Mapping[str, Any], notes: list[str]) -> tuple[dict[str, Any], list[str]]:
    fields: Mapping[str, Any] = source.get("evidence_fields") or {}
    guard: Mapping[str, Any] | None = source.get("human_guard")
    guard_failed = guard is not None and not _json_equal(_get(record, guard["field"]), guard["equals"])
    evidence: dict[str, Any] = {}
    missing: list[str] = []
    for slot in _EVIDENCE_SLOTS:
        path = fields.get(slot)
        value = _get(record, path) if path else None
        if value is None:
            missing.append(slot)
        elif slot == "reviewer" and guard_failed:
            missing.append(slot)
            notes.append("reviewer_not_human")
            value = None
        elif not _slot_problem(slot, value):
            missing.append(slot)
            notes.append(f"{slot}_malformed")
            value = None
        evidence[slot] = value
    return evidence, missing


def missing_review_evidence(record: Mapping[str, Any], source_system: str) -> list[str]:
    """Return the review evidence slots that are absent or malformed for ``record``."""

    source = _source(source_system, "review")
    return _evidence(_record(record), source, [])[1]


def _record(record: Any) -> Mapping[str, Any]:
    if not isinstance(record, Mapping):
        raise CrosswalkError("record_not_an_object", "a legacy record must be a mapping")
    return record


# -- the two mappings ---------------------------------------------------------


def map_legacy_review(source_system: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """Map one legacy review record to the canonical review axes."""

    table = crosswalk_table()
    data = _record(record)
    source = _source(source_system, "review")
    status = _legacy_status(data, source)
    notes: list[str] = []
    rule_ids: list[str] = []
    evidence, missing = _evidence(data, source, notes)
    rule = _find_rule(table["review_rules"], source_system, status, data)
    if rule is None:
        notes.append("unmapped_legacy_status")
        outcome = _UNREVIEWED
    else:
        rule_ids.append(str(rule["id"]))
        complete = rule.get("with_complete_evidence")
        outcome = complete if (complete is not None and not missing) else rule["without_complete_evidence"]
    return _finalize(
        review={
            "lifecycle_stage": outcome["lifecycle_stage"],
            "review_verdict": outcome["review_verdict"],
            "evidence": evidence,
        },
        computation=None,
        source_system=source_system,
        legacy_status=status,
        rule_ids=rule_ids,
        missing_evidence=missing,
        notes=notes,
    )


def map_legacy_computation(source_system: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """Map one legacy computation record to the canonical evidence axes."""

    table = crosswalk_table()
    data = _record(record)
    source = _source(source_system, "computation")
    notes: list[str] = []
    rule_ids: list[str] = []
    status = _legacy_status(data, source)
    if source.get("status_field") and status is None:
        notes.append("missing_legacy_status")

    axes: dict[str, str] = {}
    for axis, name in (("execution_state", "execution_state_rules"), ("validation_state", "validation_state_rules")):
        rule = _find_rule(table[name], source_system, status, data)
        if rule is None:
            axes[axis] = "unknown" if axis == "execution_state" else "not_run"
            if f"unmapped_legacy_status" not in notes:
                notes.append("unmapped_legacy_status")
        else:
            axes[axis] = str(rule[axis])
            if str(rule["id"]) not in rule_ids:
                rule_ids.append(str(rule["id"]))

    mode_rule = next((item for item in table["execution_mode_rules"] if item["source_system"] == source_system), None)
    legacy_mode = _get(data, mode_rule["field"]) if mode_rule is not None else None
    if mode_rule is None:
        axes["execution_mode"] = "unknown"
    else:
        if str(mode_rule["id"]) not in rule_ids:
            rule_ids.append(str(mode_rule["id"]))
        values: Mapping[str, Any] = mode_rule["legacy_values"]
        axes["execution_mode"] = (
            str(values[legacy_mode]) if isinstance(legacy_mode, str) and legacy_mode in values else str(mode_rule["otherwise"])
        )
        if legacy_mode is None:
            notes.append("missing_legacy_execution_mode")
    for contradiction in table["execution_mode_contradictions"]:
        if (
            contradiction["source_system"] == source_system
            and contradiction["legacy_mode"] == legacy_mode
            and _json_equal(_get(data, contradiction["field"]), contradiction["equals"])
        ):
            axes["execution_mode"] = str(contradiction["execution_mode"])
            rule_ids.append(str(contradiction["id"]))
            notes.append("contradictory_provenance")

    return _finalize(
        review=None,
        computation=axes,
        source_system=source_system,
        legacy_status=status,
        rule_ids=rule_ids,
        missing_evidence=[],
        notes=notes,
    )


def map_legacy_record(source_system: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """Map one legacy record: review axes for a review source, evidence axes for a computation source."""

    for source in crosswalk_table()["sources"]:
        if source["source_system"] == source_system:
            if source["kind"] == "review":
                return map_legacy_review(source_system, record)
            return map_legacy_computation(source_system, record)
    raise CrosswalkError("unknown_source_system", f"no source system {source_system!r} in the crosswalk")


def _finalize(
    *,
    review: Mapping[str, Any] | None,
    computation: Mapping[str, Any] | None,
    source_system: str,
    legacy_status: str | None,
    rule_ids: list[str],
    missing_evidence: list[str],
    notes: list[str],
) -> dict[str, Any]:
    result = {
        "schema_version": CROSSWALK_SCHEMA_VERSION,
        "review": review,
        "computation": computation,
        "legacy_provenance": {
            "source_system": source_system,
            "legacy_status": legacy_status,
            "rule_ids": rule_ids,
            "missing_evidence": missing_evidence,
            "notes": notes,
        },
    }
    try:
        return models.StatusCrosswalkResult.model_validate(result).model_dump()
    except ValueError as error:
        raise CrosswalkError(
            "invalid_result",
            f"the crosswalk table produced a result that violates {CROSSWALK_SCHEMA_VERSION}: {error}",
        ) from error
