"""The result vocabulary and its invariants (the fail-closed contract)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import acp_qc_io as k
import acp_qc_io.types as types_module
from acp_qc_io.types import (
    DIAGNOSTIC_CODES,
    PARSER_VERSION,
    Diagnostic,
    ParseResult,
    TerminationEvidence,
    UNKNOWN_TERMINATION,
    resolve_parse_state,
)

SHA = "0" * 64
NORMAL = TerminationEvidence(
    state="normal", line="****ORCA TERMINATED NORMALLY****", line_number=7, kind="orca_terminated_normally"
)


def result(value, state, diagnostics=(), termination=NORMAL):
    return ParseResult(
        value=value,
        parse_state=state,
        source_sha256=SHA,
        parser_version=PARSER_VERSION,
        diagnostics=tuple(diagnostics),
        termination=termination,
    )


def test_complete_requires_a_value_and_no_error_diagnostic():
    with pytest.raises(ValueError, match="complete"):
        result(None, "complete")
    with pytest.raises(ValueError, match="complete"):
        result(-1.0, "complete", [Diagnostic("MISSING_ENERGY_LINE")])


def test_failed_forbids_a_value():
    with pytest.raises(ValueError, match="failed"):
        result(0.0, "failed")
    assert result(None, "failed", [Diagnostic("EMPTY_INPUT")]).value is None


def test_partial_requires_the_value_it_could_read():
    with pytest.raises(ValueError, match="partial"):
        result(None, "partial", [Diagnostic("ABNORMAL_TERMINATION")])
    assert result(-1.0, "partial", [Diagnostic("ABNORMAL_TERMINATION")]).value == -1.0


def test_unknown_diagnostic_code_and_severity_are_rejected():
    with pytest.raises(ValueError, match="unknown diagnostic code"):
        Diagnostic("NOT_A_CODE")
    with pytest.raises(ValueError, match="severity"):
        Diagnostic("EMPTY_INPUT", severity="fatal")


def test_termination_evidence_is_consistent():
    with pytest.raises(ValueError):
        TerminationEvidence(state="maybe")
    with pytest.raises(ValueError):
        TerminationEvidence(state="normal")  # no evidence line
    with pytest.raises(ValueError):
        TerminationEvidence(state="unknown", line="something")
    assert UNKNOWN_TERMINATION.state == "unknown"
    assert k.NOT_APPLICABLE_TERMINATION.kind == "not_applicable"


def test_digest_must_be_a_sha256_hex_string():
    with pytest.raises(ValueError):
        ParseResult(
            value=1, parse_state="complete", source_sha256="not-hex", parser_version=PARSER_VERSION,
            diagnostics=(), termination=NORMAL,
        )
    with pytest.raises(ValueError):
        ParseResult(
            value=1, parse_state="complete", source_sha256="0" * 63, parser_version=PARSER_VERSION,
            diagnostics=(), termination=NORMAL,
        )
    with pytest.raises(ValueError):
        ParseResult(
            value=1, parse_state="complete", source_sha256="-" + "a" * 63, parser_version=PARSER_VERSION,
            diagnostics=(), termination=NORMAL,
        )


def test_resolve_parse_state_derives_from_value_and_errors():
    error = Diagnostic("MISSING_ENERGY_LINE")
    warning = Diagnostic("MULTIPLE_JOBS_IN_OUTPUT", severity="warning")
    assert resolve_parse_state(True, []) == "complete"
    assert resolve_parse_state(True, [warning]) == "complete"
    assert resolve_parse_state(True, [error]) == "partial"
    assert resolve_parse_state(False, [error]) == "failed"
    assert resolve_parse_state(False, [warning]) == "failed"


def test_result_keeps_the_two_facts_apart():
    complete_abnormal = result(
        -1.0, "partial", [Diagnostic("ABNORMAL_TERMINATION")],
        termination=TerminationEvidence(state="abnormal", line="x", kind="orca_terminated_abnormally"),
    )
    assert complete_abnormal.has_value and not complete_abnormal.is_complete
    assert not complete_abnormal.terminated_normally
    unfinished = result(
        -1.0, "partial", [Diagnostic("MISSING_TERMINATION_RECORD")], termination=UNKNOWN_TERMINATION
    )
    assert unfinished.has_value and unfinished.terminated_normally is False
    assert unfinished.codes == {"MISSING_TERMINATION_RECORD"}
    assert unfinished.error_diagnostics()[0].severity == "error"


def test_parser_version_is_reported_by_every_result():
    assert k.final_single_point_energy("x").parser_version == PARSER_VERSION == k.PARSER_VERSION


def test_diagnostic_codes_are_stable_upper_snake_names():
    assert len(DIAGNOSTIC_CODES) >= 30
    for code in DIAGNOSTIC_CODES:
        assert re.fullmatch(r"[A-Z][A-Z0-9_]+", code), code
    assert k.ParseResult is ParseResult


def test_every_code_used_in_the_package_is_declared():
    package = Path(k.__file__).resolve().parent
    used: set[str] = set()
    for path in package.glob("*.py"):
        if path.name == "types.py":
            continue
        used.update(re.findall(r"Diagnostic\(\s*([A-Z][A-Z0-9_]+)", path.read_text(encoding="utf-8")))
    assert used, "no Diagnostic construction found"
    assert used <= DIAGNOSTIC_CODES, used - DIAGNOSTIC_CODES


def test_no_function_issues_a_scientific_verdict():
    """The parser reports parsability and termination only -- never "valid"."""

    public = [name for name in dir(k) if not name.startswith("_")]
    assert not [name for name in public if name.lower().startswith("validate")], "no validate* API"
    assert not [name for name in public if "passed" in name.lower() or "usable" in name.lower()]
    contract = k.__doc__ + types_module.__doc__
    assert "never" in contract.lower() and "valid" in contract.lower()
    assert "terminated normally" in contract
