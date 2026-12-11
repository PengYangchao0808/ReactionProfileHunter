"""Relaxed-scan energy ledger."""

from __future__ import annotations

import pytest

import acp_qc_io as k

from qc_io_helpers import fixture_bytes


def test_ledger_rows(fixture_bytes, codes):
    result = k.parse_relaxed_scan_energy_ledger(fixture_bytes("scan.relaxscanact.dat"), coordinate_count=2)
    assert result.parse_state == "complete" and codes(result) == set()
    assert list(result.value) == [-100.0, -99.95, -100.02]


def test_energy_column_follows_the_coordinate_count(fixture_bytes):
    result = k.parse_relaxed_scan_energy_ledger(fixture_bytes("scan.relaxscanact.dat"), coordinate_count=1)
    assert list(result.value) == [1.55, 1.85, 2.15]


def test_failed_scan_point_is_reported_not_dropped(fixture_bytes, codes):
    """ORCA prints ``**********`` for a point that did not converge."""

    result = k.parse_relaxed_scan_energy_ledger(
        fixture_bytes("scan_failed_point.relaxscanact.dat"), coordinate_count=2
    )
    assert result.parse_state == "partial"
    assert list(result.value) == [-100.0, -100.02]
    assert "SCAN_POINT_UNPARSEABLE" in codes(result)
    message = result.diagnostics[0].message
    assert "1 scan point" in message and "line 5" in message  # the failed point


def test_comment_lines_are_not_scan_points(fixture_bytes):
    result = k.parse_relaxed_scan_energy_ledger(
        fixture_bytes("scan_failed_point.relaxscanact.dat"), coordinate_count=2
    )
    assert sum(1 for item in result.diagnostics if item.code == "SCAN_POINT_UNPARSEABLE") == 1


def test_empty_ledger(fixture_bytes, codes):
    result = k.parse_relaxed_scan_energy_ledger(fixture_bytes("scan_empty.relaxscanact.dat"), coordinate_count=2)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"EMPTY_INPUT"}


def test_no_row_with_that_column(codes):
    result = k.parse_relaxed_scan_energy_ledger("1.0\n2.0\n", coordinate_count=2)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MISSING_SCAN_POINTS"}


@pytest.mark.parametrize("count", [-1, 1.5, True])
def test_coordinate_count_must_be_a_non_negative_integer(fixture_bytes, count):
    with pytest.raises(ValueError):
        k.parse_relaxed_scan_energy_ledger(fixture_bytes("scan.relaxscanact.dat"), coordinate_count=count)


def test_a_ledger_is_a_data_file(fixture_bytes):
    result = k.parse_relaxed_scan_energy_ledger(fixture_bytes("scan.relaxscanact.dat"), coordinate_count=2)
    assert result.termination.kind == "not_applicable"
    assert not result.terminated_normally and result.is_complete  # the two facts are unrelated
