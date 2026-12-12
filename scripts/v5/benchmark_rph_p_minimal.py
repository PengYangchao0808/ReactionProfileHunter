#!/usr/bin/env python
"""Benchmark harness for RPH-P Minimal V1.0 (independent acceptance, Agent E).

Two engines are supported and no network / real QC is ever touched:

``--engine minimal``
    Calls :func:`rph_core.v5.mechanism.minimal.api.run_record` once per record.
    When a workstream module has not been merged yet the run degrades to
    ``engine_unavailable`` (exit code 3) instead of crashing.

``--engine baseline``
    Uses the legacy V5 :func:`rph_core.v5.mechanism.api.compile_graph` when a
    ``structure_candidates`` and an ``approved_edits`` file are supplied.  The
    legacy graph is the old Cleaner/compat surface, not the Minimal completed
    graph; the four Minimal acceptance ratios are therefore reported as
    ``not_comparable`` while the legacy path count is recorded.  Without those
    inputs the baseline is explicitly marked non-comparable, referencing the
    frozen workbook audit ``.v5_local/audit/audit_report.v1.json`` (its
    metadata and SHA-256 are carried in the report; the private artifact itself
    is never committed).

Outputs (under ``--out``, default ``.v5_local/rph-p-benchmark``):

``benchmark_report.json``
    Per-record log, family groups with denominators, the four acceptance
    ratios and explicit ``unverified``/``not_comparable`` markers.
``audit_log.jsonl``
    One deterministic JSON line per case (same order as the report).

Acceptance ratios (from docs/RPH_P_Minimal_V1_Parallel_Development_and_Acceptance.md,
section 4 / Wave 4):

1. ``ready_over_inputs``                      READY / inputs
2. ``correct_ready_over_human_reviewed_ready`` correct READY / human-reviewed READY
3. ``correct_ready_over_verified_in_rule_total`` correct READY / verified-in-rule total
4. ``enumerated_goldens_over_registered_goldens`` enumerated golden paths / registered golden paths

The runner is injectable (``run_benchmark(..., runner=callable)``) so the tests
drive the aggregation and ratio logic with a synthetic runner.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rph_core.v5 import contracts  # noqa: E402
from rph_core.v5.mechanism.minimal import models  # noqa: E402

SCHEMA_BENCHMARK = "rph_p_benchmark_report.v1"
SCHEMA_AUDIT_LOG = "rph_p_benchmark_audit_log.v1"

FIXTURE_DIR = REPO_ROOT / "tests" / "rph_p_fixtures"
GOLDENS_FILE = FIXTURE_DIR / "audit" / "goldens.json"
DEFAULT_OUT_DIR = REPO_ROOT / ".v5_local" / "rph-p-benchmark"
DEFAULT_BASELINE_AUDIT = REPO_ROOT / ".v5_local" / "audit" / "audit_report.v1.json"

#: Frozen legacy-Cleaner baseline reference (Wave 0 of the acceptance plan).  The
#: private workbook audit lives under ``.v5_local/`` in the main checkout and is
#: never committed; these constants let a clean worktree still state exactly
#: which baseline it is not comparable to.
BASELINE_REFERENCE: dict[str, Any] = {
    "source": ".v5_local/audit/audit_report.v1.json",
    "schema_version": "workbook_audit.v1",
    "workbook_file_name": "[3+2]dataset-20261130.xlsx",
    "workbook_sha256": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf",
    "data_rows": 50,
    "structure_pairs": 19,
    "generated_utc": "2026-11-30T16:15:11Z",
}

#: Tool modules/attributes the minimal pipeline needs (``minimal.api._TOOLS``).
MINIMAL_TOOL_IMPORTS = (
    ("rph_core.v5.mechanism.minimal.inspect", "inspect_reaction", "inspect", "recovery"),
    ("rph_core.v5.mechanism.minimal.transform", "transform_species", "transform", "recovery"),
    ("rph_core.v5.mechanism.minimal.center", "identify_center", "identify", "reaction-centre"),
    ("rph_core.v5.mechanism.minimal.dissipation", "enumerate_dissipation", "dissipation", "dissipation"),
    ("rph_core.v5.mechanism.minimal.compile", "compile_completed_graph", "compile", "dissipation"),
    ("rph_core.v5.mechanism.minimal.validate", "validate_reaction", "validate", "audit"),
)

ERROR_ENGINE_UNAVAILABLE = "engine_unavailable"
ERROR_NOT_COMPARABLE = "baseline_not_comparable"
ERROR_RUNNER_EXCEPTION = "runner_exception"


# ---------------------------------------------------------------------------
# Input loading / case normalization
# ---------------------------------------------------------------------------


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_goldens(path: Path | str = GOLDENS_FILE) -> dict[str, dict[str, Any]]:
    """Load the audit goldens mapping ``fixture file name -> golden dict``."""

    try:
        document = read_json(path)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    goldens = document.get("goldens") if isinstance(document, dict) else None
    if not isinstance(goldens, dict):
        return {}
    return {str(key): dict(value) for key, value in goldens.items() if isinstance(value, dict)}


def load_fault_classes(path: Path | str = GOLDENS_FILE) -> dict[str, dict[str, Any]]:
    """Load the fault-injection metadata (expected check ids) for the tests."""

    try:
        document = read_json(path)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    classes = document.get("fault_classes") if isinstance(document, dict) else None
    if not isinstance(classes, dict):
        return {}
    return {str(key): dict(value) for key, value in classes.items() if isinstance(value, dict)}


def load_record_expectations(path: Path | str = GOLDENS_FILE) -> dict[str, dict[str, Any]]:
    """Load per-record golden expectations (registered path/product counts)."""

    try:
        document = read_json(path)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    expectations = document.get("record_expectations") if isinstance(document, dict) else None
    if not isinstance(expectations, dict):
        return {}
    return {str(key): dict(value) for key, value in expectations.items() if isinstance(value, dict)}


def _normalize_case(
    raw: Mapping[str, Any],
    *,
    index: int,
    base_dir: Path,
    goldens: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Normalize one dataset entry into the benchmark case shape."""

    metadata = dict(raw.get("metadata") or {}) if isinstance(raw.get("metadata"), Mapping) else {}
    record = raw.get("record")
    if not isinstance(record, Mapping):
        if str(raw.get("schema_version") or "") == models.SCHEMA_RECORD:
            record = raw
        else:
            raise contracts.ContractError(
                f"dataset entry {index} is not a record and has no 'record' mapping"
            )
    case_id = str(
        raw.get("case_id")
        or metadata.get("case_id")
        or record.get("record_id")
        or f"case_{index:03d}"
    )
    family = str(
        raw.get("family")
        or metadata.get("family")
        or record.get("reaction_type")
        or "unknown"
    )
    mode = str(raw.get("mode") or metadata.get("mode") or record.get("mode") or "predict")
    applicability = str(
        raw.get("applicability")
        or metadata.get("applicability")
        or raw.get("pre_labelled_applicability")
        or "unknown"
    )
    expected = dict(raw.get("expected") or metadata.get("expected") or {})
    case_golden = dict(raw.get("goldens") or metadata.get("goldens") or {})
    if not case_golden:
        for name, golden in goldens.items():
            if name in str(case_id) or case_id in name:
                case_golden = dict(golden)
                break
    human_reviewed = bool(raw.get("human_reviewed") or metadata.get("human_reviewed") or False)
    return {
        "case_id": case_id,
        "family": family,
        "mode": mode,
        "pre_labelled_applicability": applicability,
        "human_reviewed": human_reviewed,
        "record": dict(record),
        "expected": expected,
        "goldens": case_golden,
    }


def discover_fixture_cases(
    fixture_dir: Path | str = FIXTURE_DIR,
    *,
    goldens: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build benchmark cases from the frozen fixture manifest (records only)."""

    fixture_dir = Path(fixture_dir)
    manifest = read_json(fixture_dir / "fixtures.json")
    entries = manifest.get("fixtures") or {}
    registry = fixture_dir / "audit" / "goldens.json"
    registered = dict(goldens or load_goldens(registry))
    record_expectations = load_record_expectations(registry)
    cases: list[dict[str, Any]] = []
    for name in sorted(entries):
        entry = entries[name]
        if not isinstance(entry, Mapping) or entry.get("kind") != "record":
            continue
        payload = read_json(fixture_dir / name)
        expectation = record_expectations.get(name, {})
        golden_source = expectation.get("golden_source")
        case_golden = dict(registered.get(golden_source, {})) if golden_source else {}
        expected_status = expectation.get(
            "expected_status", entry.get("expected_status")
        )
        expected = {
            "expected_status": expected_status,
            "expected_paths": expectation.get("expected_paths"),
            "expected_products": expectation.get("expected_products"),
        }
        cases.append(
            _normalize_case(
                {
                    "case_id": Path(name).stem,
                    "record": payload,
                    "metadata": {
                        "family": payload.get("reaction_type"),
                        "mode": entry.get("mode"),
                        "applicability": "supported"
                        if expected_status == "READY"
                        else "out_of_rule",
                    },
                    "expected": expected,
                    "goldens": case_golden,
                },
                index=len(cases),
                base_dir=fixture_dir,
                goldens=registered,
            )
        )
    return cases


def load_dataset(
    path: Path | str,
    *,
    goldens: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Load a ``{records: [...]}`` dataset, a bare list, or a single record."""

    source = Path(path)
    document = read_json(source)
    base_dir = source.parent
    registered = dict(goldens or {})
    if isinstance(document, Mapping) and "records" in document:
        items = list(document.get("records") or [])
    elif isinstance(document, list):
        items = document
    elif isinstance(document, Mapping):
        items = [document]
    else:
        raise contracts.ContractError(f"dataset {source} must be a JSON object or array")
    cases: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if isinstance(item, str):
            candidate = Path(item)
            if not candidate.is_absolute():
                # a fixture list may use repo-relative paths
                if not candidate.is_file():
                    candidate = base_dir / item
            item = read_json(candidate)
        if not isinstance(item, Mapping):
            raise contracts.ContractError(f"dataset {source} entry {index} is not a JSON object")
        cases.append(
            _normalize_case(item, index=index, base_dir=base_dir, goldens=registered)
        )
    return cases


# ---------------------------------------------------------------------------
# Engines
# ---------------------------------------------------------------------------


def minimal_engine_availability() -> dict[str, Any]:
    """Report which Minimal tool modules are importable in this checkout."""

    missing: list[dict[str, str]] = []
    for module_name, attribute, tool, workstream in MINIMAL_TOOL_IMPORTS:
        try:
            spec = importlib.util.find_spec(module_name)
        except (ImportError, ValueError):
            spec = None
        if spec is None:
            missing.append({"tool": tool, "module": module_name, "workstream": workstream})
            continue
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001 - availability probe must be robust
            missing.append(
                {"tool": tool, "module": module_name, "workstream": workstream, "error": str(exc)}
            )
            continue
        if not hasattr(module, attribute):
            missing.append(
                {
                    "tool": tool,
                    "module": module_name,
                    "workstream": workstream,
                    "error": f"missing attribute {attribute}",
                }
            )
    return {
        "available": not missing,
        "missing": missing,
        "reason": None
        if not missing
        else "workstream module(s) not merged into this checkout: "
        + ", ".join(f"{item['tool']}({item['workstream']})" for item in missing),
    }


def minimal_runner(case: Mapping[str, Any]) -> dict[str, Any]:
    """Default ``--engine minimal`` runner: one ``run_record`` call per case."""

    from rph_core.v5.mechanism.minimal import api as minimal_api

    try:
        result = minimal_api.run_record(case["record"], mode=case.get("mode") or "predict")
    except NotImplementedError as exc:
        return {
            "status": ERROR_ENGINE_UNAVAILABLE,
            "error_codes": [ERROR_ENGINE_UNAVAILABLE],
            "detail": str(exc),
        }
    except contracts.ContractError as exc:
        return {
            "status": "INVALID",
            "error_codes": ["contract_error"],
            "detail": str(exc),
        }
    return {
        "status": result.get("status"),
        "artifacts": result.get("artifacts") or {},
        "validation": result.get("validation") or {},
        "unresolved": result.get("unresolved") or [],
    }


def _display_path(path: Path) -> str:
    """Repo-relative path when possible (portable, deterministic reports)."""

    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except (ValueError, OSError):
        return str(path)


def baseline_audit_info(path: Path | str = DEFAULT_BASELINE_AUDIT) -> dict[str, Any]:
    """Describe the frozen legacy-Cleaner audit artifact without requiring it."""

    target = Path(path)
    info: dict[str, Any] = {
        "reference": dict(BASELINE_REFERENCE),
        "path": _display_path(target),
        "available": target.is_file(),
        "sha256": None,
        "artifact_metadata": None,
    }
    if not target.is_file():
        return info
    info["sha256"] = f"sha256:{contracts.sha256_file(target)}"
    try:
        document = read_json(target)
    except (json.JSONDecodeError, OSError):
        return info
    if isinstance(document, dict):
        info["artifact_metadata"] = {
            "schema_version": document.get("schema_version"),
            "generated_utc": document.get("generated_utc"),
            "workbook_sha256": (document.get("workbook") or {}).get("sha256"),
            "data_rows": (document.get("dimensions") or {}).get("data_rows"),
            "structure_pairs": (document.get("structures") or {}).get("structure_pairs"),
        }
    return info


def baseline_engine_info(
    *,
    candidates: str | Path | None,
    edits: str | Path | None,
    audit_path: Path | str = DEFAULT_BASELINE_AUDIT,
) -> dict[str, Any]:
    """Run the legacy compiler if inputs exist, otherwise mark non-comparable."""

    audit = baseline_audit_info(audit_path)
    info: dict[str, Any] = {
        "engine": "baseline",
        "audit": audit,
        "engine_status": ERROR_NOT_COMPARABLE,
        "comparable": False,
        "path_count": None,
        "reaction_type": None,
        "graph_id": None,
        "reason": None,
    }
    if not candidates or not edits:
        info["reason"] = (
            "baseline engine needs --candidates/--edits (structure_candidates.v1 + "
            "approved_edits.v1); without them only the frozen workbook audit metadata "
            f"({BASELINE_REFERENCE['source']}, workbook sha256 "
            f"{BASELINE_REFERENCE['workbook_sha256']}) is available"
        )
        return info
    from rph_core.v5.mechanism import api as legacy_api

    try:
        graph = legacy_api.compile_graph(candidates, edits)
    except Exception as exc:  # noqa: BLE001 - baseline failure must degrade gracefully
        info["engine_status"] = "engine_error"
        info["reason"] = f"legacy compile_graph failed: {exc}"
        return info
    info["engine_status"] = "ok"
    info["graph_id"] = str(graph.get("graph_id"))
    info["reaction_type"] = str(graph.get("reaction_type"))
    info["path_count"] = len(graph.get("pathways") or [])
    info["reason"] = (
        "legacy reaction_graph.v1 surface: the old Cleaner does not emit a completed "
        "Minimal graph, so the four Minimal acceptance ratios are not comparable; "
        "only the legacy path count is recorded"
    )
    return info


# ---------------------------------------------------------------------------
# Benchmark aggregation
# ---------------------------------------------------------------------------


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _validation_failure_ids(validation: Mapping[str, Any]) -> list[str]:
    ids = {
        str(check.get("check_id"))
        for check in _sequence(validation.get("checks"))
        if isinstance(check, Mapping) and str(check.get("status")) == "fail"
    }
    return sorted(ids)


def _extract_graph(result: Mapping[str, Any]) -> Mapping[str, Any] | None:
    graph = result.get("graph")
    if isinstance(graph, Mapping):
        return graph
    artifacts = _mapping(result.get("artifacts"))
    for key in ("completed_graph", "core_graph"):
        candidate = artifacts.get(key)
        if isinstance(candidate, Mapping):
            return candidate
    return None


def _core_graph(graph: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(graph, Mapping):
        return {}
    if str(graph.get("schema_version")) == models.SCHEMA_COMPLETED_GRAPH:
        return _mapping(graph.get("core_graph"))
    return graph


def _path_ids(graph: Mapping[str, Any] | None) -> list[str]:
    core = _core_graph(graph)
    return sorted(
        str(path.get("path_id"))
        for path in _sequence(core.get("pathways"))
        if isinstance(path, Mapping)
    )


def _count_products(graph: Mapping[str, Any] | None) -> int:
    core = _core_graph(graph)
    return len(
        {
            str(path.get("product_species_id"))
            for path in _sequence(core.get("pathways"))
            if isinstance(path, Mapping)
        }
    )


def _golden_path_registration(case: Mapping[str, Any]) -> tuple[int, list[str] | None]:
    """Return (registered golden path count, registered path ids or None)."""

    goldens = _mapping(case.get("goldens"))
    expected = _mapping(case.get("expected"))
    ids = goldens.get("expected_path_ids")
    if ids:
        identifiers = [str(item) for item in _sequence(ids)]
        return len(identifiers), identifiers
    for source in (goldens, expected):
        for key in ("expected_paths", "expected_golden_paths"):
            value = source.get(key)
            if value is None:
                continue
            try:
                return int(value), None
            except (TypeError, ValueError):
                continue
    return 0, None


def _golden_product_ids(case: Mapping[str, Any]) -> set[str]:
    """Chemistry-keyed golden endpoints (stable across rule/content revisions)."""

    for source in (_mapping(case.get("goldens")), _mapping(case.get("expected"))):
        ids = source.get("expected_product_species_ids")
        if ids:
            return {str(item) for item in _sequence(ids)}
    return set()


def _actual_product_ids(graph: Mapping[str, Any] | None) -> set[str]:
    core = _core_graph(graph)
    return {
        str(path.get("product_species_id"))
        for path in _sequence(core.get("pathways"))
        if isinstance(path, Mapping)
    }


def _match_strength(case: Mapping[str, Any], record: Mapping[str, Any]) -> str:
    if record.get("actual_status") == ERROR_ENGINE_UNAVAILABLE:
        return "engine_unavailable"
    if record.get("actual_status") in (None, "", "INVALID") or record.get("validation_valid") is False:
        return "invalid"
    expected_paths = record.get("expected_paths")
    actual_paths = record.get("actual_paths")
    if expected_paths is None or actual_paths is None:
        return "unknown"
    if actual_paths == expected_paths:
        return "exact"
    if actual_paths < expected_paths:
        return "shortfall"
    return "over_enumeration"


def _ratio(
    name: str,
    numerator: int,
    denominator: int,
    *,
    denominator_kind: str,
    verified: bool,
    note: str,
) -> dict[str, Any]:
    value = (float(numerator) / float(denominator)) if denominator else None
    return {
        "name": name,
        "numerator": int(numerator),
        "denominator": int(denominator),
        "value": value,
        "denominator_kind": denominator_kind,
        "denominator_verified": bool(verified),
        "comparable": True,
        "note": note,
    }


def _not_comparable_ratios(reason: str) -> dict[str, dict[str, Any]]:
    names = (
        "ready_over_inputs",
        "correct_ready_over_human_reviewed_ready",
        "correct_ready_over_verified_in_rule_total",
        "enumerated_goldens_over_registered_goldens",
    )
    return {
        name: {
            "name": name,
            "numerator": None,
            "denominator": None,
            "value": None,
            "denominator_kind": "not_comparable",
            "denominator_verified": False,
            "comparable": False,
            "note": reason,
        }
        for name in names
    }


def _aggregate(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total = len(records)
    ready = [item for item in records if item.get("actual_status") == "READY"]
    correct_ready = [item for item in ready if item.get("correct_ready")]
    human_reviewed_ready = [item for item in ready if item.get("human_reviewed")]
    correct_human_reviewed_ready = [item for item in human_reviewed_ready if item.get("correct_ready")]
    verified_in_rule = [
        item for item in records if item.get("pre_labelled_applicability") == "supported"
    ]
    correct_verified = [item for item in verified_in_rule if item.get("correct_ready")]
    enumerated = 0
    registered = 0
    for item in records:
        case_registered = int(item.get("registered_golden_paths") or 0)
        if not case_registered:
            continue
        registered += case_registered
        enumerated += int(item.get("matched_golden_paths") or 0)
    ratios = {
        "ready_over_inputs": _ratio(
            "ready_over_inputs",
            len(ready),
            total,
            denominator_kind="inputs",
            verified=True,
            note="READY tool statuses over all benchmark inputs",
        ),
        "correct_ready_over_human_reviewed_ready": _ratio(
            "correct_ready_over_human_reviewed_ready",
            len(correct_human_reviewed_ready),
            len(human_reviewed_ready),
            denominator_kind="human_reviewed_ready",
            verified=False,
            note="no human review registry is wired yet; denominator is synthetic/empty",
        ),
        "correct_ready_over_verified_in_rule_total": _ratio(
            "correct_ready_over_verified_in_rule_total",
            len(correct_verified),
            len(verified_in_rule),
            denominator_kind="verified_in_rule_total",
            verified=False,
            note="rule-domain verification comes from the chemistry reviewer's registry, not this harness",
        ),
        "enumerated_goldens_over_registered_goldens": _ratio(
            "enumerated_goldens_over_registered_goldens",
            enumerated,
            registered,
            denominator_kind="registered_goldens",
            verified=False,
            note="golden path registry is synthetic (tests/rph_p_fixtures/audit/goldens.json)",
        ),
    }
    unverified = [
        name for name, payload in ratios.items() if not payload["denominator_verified"]
    ]
    return {
        "records": total,
        "ready": len(ready),
        "correct_ready": len(correct_ready),
        "human_reviewed_ready": len(human_reviewed_ready),
        "verified_in_rule": len(verified_in_rule),
        "ratios": ratios,
        "unverified_denominators": unverified,
    }


def run_benchmark(
    cases: Sequence[Mapping[str, Any]],
    *,
    runner: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    engine: str = "minimal",
    clock: Callable[[], float] | None = None,
    baseline: Mapping[str, Any] | None = None,
    input_version: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run ``runner`` over ``cases`` and produce the benchmark report payload.

    ``runner`` receives one normalized case and returns a mapping with any of:
    ``status``, ``graph``/``artifacts``, ``validation``, ``error_codes``,
    ``detail``.  It may raise; the harness records the failure instead of
    aborting.  ``clock`` is injectable so the report is deterministic in tests.
    """

    timer = clock or time.perf_counter
    ordered = sorted(cases, key=lambda item: str(item.get("case_id") or ""))
    records: list[dict[str, Any]] = []
    for case in ordered:
        started = timer()
        error_codes: list[str] = []
        detail = ""
        try:
            result = dict(runner(case) or {})
        except Exception as exc:  # noqa: BLE001 - one bad record must not abort the run
            result = {
                "status": "INVALID",
                "error_codes": [ERROR_RUNNER_EXCEPTION],
                "detail": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(limit=3),
            }
        duration = max(0.0, float(timer() - started))
        graph = _extract_graph(result)
        validation = _mapping(result.get("validation"))
        failure_ids = _validation_failure_ids(validation)
        error_codes.extend(str(item) for item in _sequence(result.get("error_codes")))
        error_codes.extend(failure_ids)
        actual_status = str(result.get("status") or "")
        if not actual_status:
            actual_status = "READY" if validation.get("valid") else "INVALID"
        actual_paths = len(_path_ids(graph)) if graph else None
        expected = _mapping(case.get("expected"))
        expected_paths = expected.get("expected_paths")
        if expected_paths is not None:
            try:
                expected_paths = int(expected_paths)
            except (TypeError, ValueError):
                expected_paths = None
        validation_valid = validation.get("valid")
        if validation_valid is None:
            validation_valid = None if actual_status == ERROR_ENGINE_UNAVAILABLE else actual_status == "READY"
        correct_ready = bool(
            actual_status == "READY"
            and validation_valid is True
            and (expected_paths is None or actual_paths == expected_paths)
        )
        registered_paths, registered_ids = _golden_path_registration(case)
        matched_paths = 0
        if registered_paths:
            actual_ids = _path_ids(graph) if graph else []
            if registered_ids is not None and actual_ids:
                matched_paths = len(set(registered_ids) & set(actual_ids))
                if matched_paths == 0:
                    # Path ids are derived from rule content hashes and can be
                    # re-baselined by a rule revision; the golden endpoint
                    # species (content identity) is the stable chemistry key.
                    golden_products = _golden_product_ids(case)
                    if golden_products and _actual_product_ids(graph) == golden_products:
                        matched_paths = min(len(actual_ids), registered_paths)
            elif actual_paths is not None:
                matched_paths = min(actual_paths, registered_paths)
        record = {
            "case_id": str(case.get("case_id") or ""),
            "source_id": str(_mapping(case.get("record")).get("record_id") or ""),
            "family": str(case.get("family") or "unknown"),
            "mode": str(case.get("mode") or "predict"),
            "engine": engine,
            "pre_labelled_applicability": str(case.get("pre_labelled_applicability") or "unknown"),
            "human_reviewed": bool(case.get("human_reviewed")),
            "expected_status": expected.get("expected_status"),
            "actual_status": actual_status,
            "expected_paths": expected_paths,
            "actual_paths": actual_paths,
            "expected_products": expected.get("expected_products"),
            "actual_products": _count_products(graph) if graph else None,
            "match_strength": "",
            "validation_valid": validation_valid,
            "validation_check_failures": failure_ids,
            "registered_golden_paths": registered_paths,
            "matched_golden_paths": matched_paths,
            "error_codes": sorted(set(error_codes)),
            "detail": str(result.get("detail") or ""),
            "duration_s": round(duration, 6),
            "rule_version": str(result.get("rule_version") or models.RULE_SET_VERSION),
            "graph_hash": (
                str(_mapping(graph).get("completed_graph_hash") or _mapping(graph).get("core_graph_hash"))
                if graph
                else None
            ),
            "correct_ready": correct_ready,
        }
        record["match_strength"] = _match_strength(case, record)
        records.append(record)

    totals = {
        "records": len(records),
        "ready": sum(1 for item in records if item["actual_status"] == "READY"),
        "invalid": sum(1 for item in records if item["actual_status"] == "INVALID"),
        "engine_unavailable": sum(
            1 for item in records if item["actual_status"] == ERROR_ENGINE_UNAVAILABLE
        ),
        "failed": sum(1 for item in records if item["error_codes"]),
        "correct_ready": sum(1 for item in records if item["correct_ready"]),
        "exact_match_strength": sum(1 for item in records if item["match_strength"] == "exact"),
        "shortfall": sum(1 for item in records if item["match_strength"] == "shortfall"),
    }
    groups: dict[str, dict[str, Any]] = {}
    for family in sorted({item["family"] for item in records}):
        family_records = [item for item in records if item["family"] == family]
        groups[family] = {
            "records": len(family_records),
            **_aggregate(family_records),
        }
    report = {
        "schema_version": SCHEMA_BENCHMARK,
        "engine": engine,
        "engine_status": (
            ERROR_ENGINE_UNAVAILABLE
            if totals["engine_unavailable"] == totals["records"] and totals["records"]
            else "ok"
        ),
        "input_version": dict(input_version or {}),
        "rule_version": models.RULE_SET_VERSION,
        "totals": totals,
        "ratios": _aggregate(records)["ratios"],
        "unverified_denominators": _aggregate(records)["unverified_denominators"],
        "groups": groups,
        "cases": records,
        "baseline": dict(baseline)
        if baseline is not None
        else {
            "engine": "baseline",
            "engine_status": ERROR_NOT_COMPARABLE,
            "comparable": False,
            "reason": "baseline metadata was not supplied to run_benchmark",
            "audit": {"reference": dict(BASELINE_REFERENCE)},
        },
        "notes": [
            "No network and no real QC is touched; this harness only drives the "
            "deterministic Minimal pipeline or the legacy compiler.",
            "Durations are wall-clock measurements and are excluded from chemistry identity.",
        ],
    }
    if not report["baseline"].get("comparable", False):
        report["ratios"] = _not_comparable_ratios(
            str(report["baseline"].get("reason") or "baseline not comparable")
        ) if engine == "baseline" else report["ratios"]
    if report["engine_status"] == ERROR_ENGINE_UNAVAILABLE:
        # No pipeline output exists to score: keep the raw counts for visibility
        # but explicitly label the metrics non-comparable instead of pretending
        # they are chemistry measurements.
        for payload in report["ratios"].values():
            payload["comparable"] = False
            payload["note"] = (
                "engine unavailable: counts over the input set, not a chemistry measurement. "
                + str(payload.get("note") or "")
            )
    report["metrics_comparable"] = all(
        bool(payload.get("comparable", True)) for payload in report["ratios"].values()
    )
    return report


# ---------------------------------------------------------------------------
# Output writing
# ---------------------------------------------------------------------------


def audit_log_lines(report: Mapping[str, Any]) -> list[str]:
    """Deterministic JSONL lines, one per case, in report order."""

    return [
        json.dumps(dict(case), sort_keys=True, ensure_ascii=False)
        for case in _sequence(report.get("cases"))
    ]


def write_outputs(report: Mapping[str, Any], out_dir: Path | str) -> tuple[Path, Path]:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    report_path = target / "benchmark_report.json"
    audit_path = target / "audit_log.jsonl"
    report_path.write_text(
        json.dumps(dict(report), sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    audit_path.write_text(
        "".join(line + "\n" for line in audit_log_lines(report)),
        encoding="utf-8",
    )
    return report_path, audit_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="benchmark_rph_p_minimal",
        description="Independent RPH-P Minimal V1.0 benchmark harness (no network, no QC)",
    )
    parser.add_argument("--engine", choices=("minimal", "baseline"), default="minimal")
    parser.add_argument(
        "--dataset",
        default=None,
        help="{records: [...]} JSON, a bare records list, or one rph_p_record.v1 file; "
        "default: the frozen fixture manifest records",
    )
    parser.add_argument("--fixtures-dir", default=str(FIXTURE_DIR))
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--candidates", default=None, help="legacy structure_candidates.v1.json")
    parser.add_argument("--edits", default=None, help="legacy approved_edits.v1.json")
    parser.add_argument("--baseline-audit", default=str(DEFAULT_BASELINE_AUDIT))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    out_dir = Path(args.out)
    fixtures_dir = Path(args.fixtures_dir)
    goldens = load_goldens(fixtures_dir / "audit" / "goldens.json")
    if args.dataset:
        cases = load_dataset(args.dataset, goldens=goldens)
        dataset_path = Path(args.dataset)
        try:
            input_version = {
                "dataset": _display_path(dataset_path),
                "dataset_sha256": f"sha256:{contracts.sha256_file(dataset_path)}",
                "cases": len(cases),
            }
        except OSError:
            input_version = {"dataset": _display_path(dataset_path), "cases": len(cases)}
    else:
        cases = discover_fixture_cases(fixtures_dir, goldens=goldens)
        manifest_path = fixtures_dir / "fixtures.json"
        input_version = {
            "fixture_manifest": _display_path(manifest_path),
            "fixture_manifest_sha256": f"sha256:{contracts.sha256_file(manifest_path)}"
            if manifest_path.is_file()
            else None,
            "fixtures_dir": _display_path(fixtures_dir),
            "cases": len(cases),
        }

    baseline = baseline_engine_info(
        candidates=args.candidates,
        edits=args.edits,
        audit_path=args.baseline_audit,
    )
    if args.engine == "minimal":
        availability = minimal_engine_availability()
        input_version = {**input_version, "engine_availability": availability}
        report = run_benchmark(
            cases,
            runner=minimal_runner,
            engine="minimal",
            baseline=baseline,
            input_version=input_version,
        )
        if not availability["available"]:
            report["engine_status"] = ERROR_ENGINE_UNAVAILABLE
            report["engine_unavailable_reason"] = availability["reason"]
    else:
        report = run_benchmark(
            cases,
            runner=lambda case: {
                "status": ERROR_NOT_COMPARABLE,
                "error_codes": [ERROR_NOT_COMPARABLE],
                "detail": baseline.get("reason") or "",
            },
            engine="baseline",
            baseline=baseline,
            input_version=input_version,
        )
        report["baseline"] = baseline
        report["ratios"] = _not_comparable_ratios(str(baseline.get("reason") or ""))
        report["engine_status"] = "not_comparable"
        report["engine_unavailable_reason"] = baseline.get("reason")

    report_path, audit_path = write_outputs(report, out_dir)
    _print_summary(report)
    print(f"report: {report_path}")
    print(f"audit log: {audit_path}")
    status = report.get("engine_status")
    if status in (ERROR_ENGINE_UNAVAILABLE, "not_comparable"):
        return 3
    failed = report["totals"]["failed"]
    return 0 if failed == 0 else 3


def _print_summary(report: Mapping[str, Any]) -> None:
    totals = _mapping(report.get("totals"))
    print(
        "RPH-P minimal benchmark: "
        f"engine={report.get('engine')} status={report.get('engine_status')} "
        f"records={totals.get('records')} ready={totals.get('ready')} "
        f"invalid={totals.get('invalid')} unavailable={totals.get('engine_unavailable')}"
    )
    for name, payload in sorted(_mapping(report.get("ratios")).items()):
        value = payload.get("value")
        rendered = "not_comparable" if not payload.get("comparable", True) else (
            "n/a" if value is None else f"{value:.3f}"
        )
        print(
            f"  {name}: {rendered} "
            f"({payload.get('numerator')}/{payload.get('denominator')}, "
            f"denominator={payload.get('denominator_kind')})"
        )
    for family, group in sorted(_mapping(report.get("groups")).items()):
        print(
            f"  family {family}: records={group.get('records')} ready={group.get('ready')} "
            f"correct_ready={group.get('correct_ready')}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
