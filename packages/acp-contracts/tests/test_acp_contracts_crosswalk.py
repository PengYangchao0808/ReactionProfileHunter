"""The data-driven ID/status crosswalk: golden vectors, table integrity and the fail-closed guarantees."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from acp_contracts import canonical, crosswalk, models

from conftest import canonical_by_id, canonical_entries, crosswalk_entries

PARAM = pytest.mark.parametrize
RPH_ROOT = Path(crosswalk.__file__).resolve().parents[1]
TABLE_FILE = RPH_ROOT / "contracts" / "crosswalk" / "legacy-status-crosswalk.v1.json"
DRAFT_UNREVIEWED = ("draft", "unreviewed")
RULE_TABLES = ("review_rules", "execution_state_rules", "validation_state_rules", "execution_mode_rules", "execution_mode_contradictions")
REVIEW_SOURCES = ("chemex_v2", "chemex_v1", "litscout", "acp_studio", "rph_mechanism")


def expected_record(row: dict[str, Any]) -> dict[str, Any]:
    """Expand a compact hand-written expectation into the full crosswalk result record.

    ``row`` is one vector of ``crosswalk.v1.json``; its ``expect`` object is the compact
    expectation.  This is the independent statement of what the evaluator must answer; it
    shares no code with :mod:`acp_contracts.crosswalk`.
    """

    expect = row["expect"]
    # the legacy status is the vector id without its source-system prefix unless given explicitly
    legacy_status = expect.get("legacy_status", row["id"][len(row["source_system"]) + 1 :])
    review = None
    if expect.get("review"):
        stage, verdict = expect["review"].split("/")
        slots = {"reviewer": None, "reviewed_at": None, "content_sha256": None, "event_id": None}
        slots.update(expect.get("evidence") or {})
        review = {"lifecycle_stage": stage, "review_verdict": verdict, "evidence": slots}
    computation = None
    if expect.get("computation"):
        computation = dict(zip(("execution_state", "validation_state", "execution_mode"), expect["computation"]))
    return {
        "schema_version": "status_crosswalk.v1",
        "review": review,
        "computation": computation,
        "legacy_provenance": {
            "source_system": row["source_system"],
            "legacy_status": legacy_status,
            "rule_ids": expect.get("rule_ids", []),
            "missing_evidence": expect.get("missing", []),
            "notes": expect.get("notes", []),
        },
    }


def verdict(result: dict[str, Any]) -> tuple[str, str]:
    return result["review"]["lifecycle_stage"], result["review"]["review_verdict"]


# -- golden vectors ------------------------------------------------------------


@PARAM("row", crosswalk_entries(), ids=lambda row: row["id"])
def test_crosswalk_vector_matches_the_written_expectation(row, canonical_by_id):
    result = crosswalk.map_legacy_record(row["source_system"], row["record"])
    assert result == expected_record(row), row["id"]
    assert crosswalk.map_legacy_record(row["source_system"], row["record"]) == result  # deterministic
    pinned = canonical_by_id.get("crosswalk_result." + row["id"].split(".", 1)[1])
    if pinned is not None:
        # the canonical form of this complete result is itself a cross-language vector
        assert canonical.canonical_text(result) == pinned["canonical_utf8"], row["id"]
        assert canonical.digest(result)["sha256"] == pinned["sha256"]


def test_three_crosswalk_results_are_pinned_as_canonical_vectors(canonical_by_id, crosswalk_vectors):
    pinned = {entry["crosswalk_vector"] for entry in canonical_entries() if "crosswalk_vector" in entry}
    assert pinned == {"rph_core_v5.asset.done_dry_run", "chemex_v2.verified.complete_evidence", "litscout.ACCEPTED"}
    assert pinned <= {row["id"] for row in crosswalk_vectors["vectors"]}


def test_vectors_cover_every_legacy_status_at_least_once(crosswalk_vectors):
    rows = [(row["source_system"], row["id"]) for row in crosswalk_vectors["vectors"]]
    for source in crosswalk.crosswalk_table()["sources"]:
        for status in source["known_statuses"]:
            prefix = f"{source['source_system']}.{status}"
            # the exact id, or a case of that status (chemex_v2.verified.incomplete_evidence,
            # rph_core_v5.asset.done_dry_run, ...)
            assert any(owner == source["source_system"] and (ident == prefix or ident.startswith(prefix + ".") or ident.startswith(prefix + "_")) for owner, ident in rows), (
                source["source_system"],
                status,
            )
    ids = {row["id"] for row in crosswalk_vectors["vectors"]}
    for required in (
        "chemex_v2.verified.incomplete_evidence",
        "rph_core_v5.asset.done_dry_run",
        "rph_core_v5.asset.done_historical",
        "litscout.ACCEPTED",
        "chemex_v1.human_confirmed.complete_evidence",
    ):
        assert required in ids, required


# -- the table itself ----------------------------------------------------------


def test_the_real_table_is_well_formed_and_embedded_verbatim():
    document = json.loads(TABLE_FILE.read_text(encoding="utf-8"))
    parsed = models.LegacyStatusCrosswalk.model_validate(document).model_dump(exclude_unset=True)
    assert canonical.canonical_text(parsed) == canonical.canonical_text(document)  # same content, key order aside
    assert models.CROSSWALK == document  # the embedded table IS the file
    assert models.CROSSWALK_JSON == canonical.canonical_text(document)
    assert canonical.verify_digest(document, canonical.digest(json.loads(models.CROSSWALK_JSON)))


def test_a_broken_table_is_rejected():
    document = json.loads(json.dumps(models.CROSSWALK))
    document["review_rules"][0]["with_complete_evidence"] = {"lifecycle_stage": "decided", "review_verdict": "verifed"}  # typo
    with pytest.raises(ValueError):
        models.LegacyStatusCrosswalk.model_validate(document)
    document = json.loads(json.dumps(models.CROSSWALK))
    del document["sources"][0]["source_refs"]  # a required key of every source
    with pytest.raises(ValueError):
        models.LegacyStatusCrosswalk.model_validate(document)
    document = json.loads(json.dumps(models.CROSSWALK))
    document["execution_state_rules"][0]["execution_state"] = "done"  # not a canonical axis value
    with pytest.raises(ValueError):
        models.LegacyStatusCrosswalk.model_validate(document)


def test_axes_match_states_v1(contracts_dir):
    states = json.loads((contracts_dir / "schemas" / "states.v1.schema.json").read_text(encoding="utf-8"))
    enums = {name: definition["enum"] for name, definition in states["$defs"].items() if "enum" in definition}
    axes = crosswalk.crosswalk_table()["canonical_axes"]
    for axis, name in (
        ("execution_state", "ExecutionState"),
        ("validation_state", "ValidationState"),
        ("execution_mode", "ExecutionMode"),
        ("lifecycle_stage", "LifecycleStage"),
        ("review_verdict", "ReviewVerdict"),
    ):
        assert axes[axis] == enums[name], axis
    assert crosswalk.crosswalk_table()["evidence_slots"] == ["reviewer", "reviewed_at", "content_sha256", "event_id"]


def test_table_integrity():
    table = crosswalk.crosswalk_table()
    sources = {source["source_system"]: source for source in table["sources"]}
    assert len(sources) == len(table["sources"])
    ids: list[str] = []
    for name in RULE_TABLES:
        for rule in table[name]:
            assert rule["source_system"] in sources, rule["id"]
            assert rule["id"].startswith(rule["source_system"] + "."), rule["id"]
            expected_kind = "review" if name == "review_rules" else "computation"
            assert sources[rule["source_system"]]["kind"] == expected_kind, rule["id"]
            ids.append(rule["id"])
    assert len(ids) == len(set(ids)), "rule ids must be unique"
    for source in sources.values():
        assert source["source_verified"] in {"read", "cited_only"}
    # every (source, status) pair is mapped on every applicable axis; a wildcard rule counts
    for name in ("review_rules", "execution_state_rules", "validation_state_rules"):
        for source in table["sources"]:
            if (source["kind"] == "review") != (name == "review_rules"):
                continue
            rules = [rule for rule in table[name] if rule["source_system"] == source["source_system"]]
            for status in source["known_statuses"]:
                assert any(rule["legacy_status"] in (status, "*") and "when" not in rule for rule in rules), (
                    name,
                    source["source_system"],
                    status,
                )
    for lookalike in table["excluded_lookalikes"]:
        assert lookalike["not_a"] in {"review_verdict", "validation_state"}


def test_sources_with_unread_sources_are_declared():
    verified = {source["source_system"]: source["source_verified"] for source in crosswalk.crosswalk_table()["sources"]}
    assert verified["acp_studio"] == "cited_only"  # the Studio source tree is not in this checkout
    assert all(value == "read" for name, value in verified.items() if name != "acp_studio")


# -- the guarantees of the runbook ---------------------------------------------


def test_never_upgrade_to_real(crosswalk_vectors):
    table = crosswalk.crosswalk_table()
    for rule in table["execution_mode_rules"]:
        assert rule["otherwise"] != "real"
        for legacy, mode in rule["legacy_values"].items():
            assert (mode == "real") == (legacy == "real"), rule["id"]
    for entry in crosswalk_vectors["vectors"]:
        if entry["source_system"] != "rph_core_v5.asset":
            continue
        record = entry["record"]
        result = crosswalk.map_legacy_record("rph_core_v5.asset", record)
        contradicted = record.get("synthetic") is True and record.get("execution_mode") == "real"
        if record.get("execution_mode") == "real" and not contradicted:
            assert result["computation"]["execution_mode"] == "real"
        else:
            assert result["computation"]["execution_mode"] != "real", entry["id"]
        # a lifecycle status alone is never a validation verdict
        assert result["computation"]["validation_state"] == "not_run"
        if result["computation"]["execution_state"] == "completed":
            assert result["computation"]["validation_state"] != "passed"


def test_integrity_alone_is_never_a_passed_validation():
    table = crosswalk.crosswalk_table()
    outcomes = {rule["legacy_status"]: rule["validation_state"] for rule in table["validation_state_rules"] if rule["source_system"] == "rph_core_v5.integrity"}
    assert outcomes == {"verified": "incomplete", "failed": "failed", "legacy_unverified": "not_run", "not_real": "not_run"}


def test_legacy_review_names_are_not_interchangeable():
    table = crosswalk.crosswalk_table()
    assert set(table["non_interchangeable"]) == {"chemex_v2.verified", "chemex_v1.human_confirmed", "acp_studio.accepted", "litscout.ACCEPTED"}
    rules = {rule["id"]: rule for rule in table["review_rules"]}
    for rule_id in table["non_interchangeable"]:
        rule = rules[rule_id]
        without = rule["without_complete_evidence"]
        assert (without["lifecycle_stage"], without["review_verdict"]) == DRAFT_UNREVIEWED
        # a rule of one source system never points at another system's literal
        assert rule["legacy_status"] == rule_id.split(".", 1)[1]
    assert rules["litscout.ACCEPTED"]["with_complete_evidence"] is None  # a paper screening state is never a review verdict
    assert all(source.get("evidence_fields") in (None, {"reviewer": None, "reviewed_at": None, "content_sha256": None, "event_id": None}) for source in table["sources"] if source["source_system"] == "litscout")
    literals = {item["literal"] for item in table["excluded_lookalikes"]}
    assert {"accepted", "verified", "completed", "approved"} <= literals


def test_incomplete_evidence_is_unreviewed_and_keeps_only_provenance():
    complete = {
        "status": "verified",
        "last_decision": {"event_id": "e1", "actor_id": "r", "at": "2026-12-09T00:00:00Z"},
        "content_sha256": "a" * 64,
    }
    assert verdict(crosswalk.map_legacy_record("chemex_v2", complete)) == ("decided", "verified")
    for missing in ("content_sha256", "event_id"):
        record = json.loads(json.dumps(complete))
        if missing == "content_sha256":
            del record[missing]
        else:
            record["last_decision"].pop(missing)
        partial = crosswalk.map_legacy_record("chemex_v2", record)
        assert verdict(partial) == DRAFT_UNREVIEWED
        assert partial["legacy_provenance"]["legacy_status"] == "verified"  # the old status lives only here
        assert partial["legacy_provenance"]["missing_evidence"] == [missing]
        assert canonical.verify_digest(partial, canonical.digest(partial))  # results are hashable


def test_malformed_evidence_counts_as_missing_and_is_not_copied():
    record = {"status": "verified", "last_decision": {"event_id": "", "actor_id": "r", "at": "2026-12-09"}, "content_sha256": "ZZ"}
    result = crosswalk.map_legacy_record("chemex_v2", record)
    assert verdict(result) == DRAFT_UNREVIEWED
    assert result["review"]["evidence"] == {"reviewer": "r", "reviewed_at": None, "content_sha256": None, "event_id": None}
    assert sorted(result["legacy_provenance"]["missing_evidence"]) == ["content_sha256", "event_id", "reviewed_at"]
    assert sorted(result["legacy_provenance"]["notes"]) == ["content_sha256_malformed", "event_id_malformed", "reviewed_at_malformed"]
    # a bare status carries none of the four pieces of evidence
    assert crosswalk.missing_review_evidence({"status": "pending"}, "chemex_v2") == ["reviewer", "reviewed_at", "content_sha256", "event_id"]


@PARAM("source_system", REVIEW_SOURCES)
def test_every_review_source_fails_closed_for_an_unmapped_status(source_system):
    record = {"legacy_status": "totally-new-status", "status": "totally-new-status", "mechanism_review_status": "totally-new-status", "reviewer": "r", "reviewed_at": "2026-12-09T00:00:00Z", "content_sha256": "a" * 64, "event_id": "e"}
    result = crosswalk.map_legacy_record(source_system, record)
    assert verdict(result) == DRAFT_UNREVIEWED
    assert result["legacy_provenance"]["legacy_status"] == "totally-new-status"
    assert result["legacy_provenance"]["rule_ids"] == []
    assert "unmapped_legacy_status" in result["legacy_provenance"]["notes"]


def test_unmapped_computation_status_is_unknown_and_not_run():
    result = crosswalk.map_legacy_record("rph_core_v5.asset", {"status": "finished", "execution_mode": "real"})
    assert result["computation"] == {"execution_state": "unknown", "validation_state": "not_run", "execution_mode": "real"}
    assert "unmapped_legacy_status" in result["legacy_provenance"]["notes"]


@PARAM(
    ("source_system", "record", "code"),
    [
        ("nope", {}, "unknown_source_system"),
        ("chemex_v2", None, "record_not_an_object"),
        ("chemex_v2", [], "record_not_an_object"),
        ("chemex_v2", "verified", "record_not_an_object"),
        ("chemex_v2", {"status": 5}, "legacy_status_not_a_string"),
        ("rph_core_v5.asset", {"status": ["done"]}, "legacy_status_not_a_string"),
    ],
)
def test_malformed_adapter_input_raises_a_coded_error(source_system, record, code):
    with pytest.raises(crosswalk.CrosswalkError) as info:
        crosswalk.map_legacy_record(source_system, record)
    assert info.value.code == code
    assert isinstance(info.value, ValueError)


def test_a_source_of_the_wrong_kind_is_rejected():
    with pytest.raises(crosswalk.CrosswalkError) as info:
        crosswalk.map_legacy_review("rph_core_v5.asset", {"status": "done"})
    assert info.value.code == "unknown_source_system"
    with pytest.raises(crosswalk.CrosswalkError):
        crosswalk.map_legacy_computation("chemex_v2", {"status": "verified"})


def test_the_evaluator_contains_no_status_literals():
    """Data, not code: no source-system id and no legacy review status literal is hard-coded in the evaluator.

    Canonical axis values (``not_run``, ``unknown``, ...) are the fail-closed defaults and
    legitimately appear; legacy *review* literals of the five review sources do not.
    """

    literals = {node.value for node in ast.walk(ast.parse(Path(crosswalk.__file__).read_text(encoding="utf-8"))) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    table = crosswalk.crosswalk_table()
    for source in table["sources"]:
        assert source["source_system"] not in literals, source["source_system"]
        if source["kind"] != "review":
            continue
        for status in source["known_statuses"]:
            assert status not in literals, status


def test_accessors():
    table = crosswalk.crosswalk_table()
    assert crosswalk.crosswalk_source_systems() == tuple(source["source_system"] for source in table["sources"])
    assert crosswalk.crosswalk_rule("chemex_v2.verified")["legacy_status"] == "verified"
    assert crosswalk.crosswalk_rule("rph_service.command.failed.cancelled")["when"] == {"field": "error.code", "equals": "cancelled"}
    assert crosswalk.crosswalk_rule("does.not.exist") is None
    assert crosswalk.crosswalk_table() is table  # the embedded table is shared, never re-parsed
