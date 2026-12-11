"""Vibrational frequencies of the final job."""

from __future__ import annotations

import numpy as np
import pytest

import acp_qc_io as k

from qc_io_helpers import fixture_bytes

NORMAL = "****ORCA TERMINATED NORMALLY****\n"
TABLE = "VIBRATIONAL FREQUENCIES\n   0:   -250.0000 cm**-1\n   1:    125.0000 cm**-1\n"


def test_frequencies_are_read_bitwise_as_float64(fixture_bytes, codes):
    result = k.vibrational_frequencies(fixture_bytes("orca_freq_legacy_block.out"))
    assert result.value.dtype == np.float64
    assert [float(value) for value in result.value] == [-250.0, 125.0]
    assert result.value[0].hex() == float(-250.0).hex()
    assert result.parse_state == "partial"  # this legacy layout puts the banner first
    assert codes(result) == {"MISSING_TERMINATION_RECORD", "MULTIPLE_JOBS_IN_OUTPUT"}


def test_frequency_table_of_a_converged_ts(fixture_bytes, codes):
    result = k.vibrational_frequencies(fixture_bytes("orca_optts_freq_water.out"))
    assert result.parse_state == "complete" and result.terminated_normally
    values = [float(value) for value in result.value]
    # nine table rows ... plus the three "Freq:" lines of the displacement
    # section: the legacy reader scans to the end of the output
    assert values == [
        -1234.56, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 3656.79, 3755.72,
        -1234.56, 3656.79, 3755.72,
    ]
    assert "FREQUENCY_VALUES_OUTSIDE_TABLE" in codes(result)  # reported, value unchanged
    assert [item.severity for item in result.diagnostics] == ["warning"]


def test_last_frequency_banner_wins():
    text = TABLE + "VIBRATIONAL FREQUENCIES\n   0:     10.0000 cm**-1\n" + NORMAL
    assert [float(value) for value in k.vibrational_frequencies(text).value] == [10.0]


def test_output_without_a_frequency_section(fixture_bytes, codes):
    """A single-point output: no frequency section -> never a successful None."""

    result = k.vibrational_frequencies(fixture_bytes("orca_sp_water.out"))
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MISSING_FREQUENCY_SECTION"}
    assert result.terminated_normally  # fact 2 is independent of fact 1


def test_banner_without_values(codes):
    result = k.vibrational_frequencies("VIBRATIONAL FREQUENCIES\n" + NORMAL)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"EMPTY_FREQUENCY_SECTION"}


def test_truncated_output(fixture_bytes, codes):
    result = k.vibrational_frequencies(fixture_bytes("orca_truncated_opt.out"))
    assert result.parse_state == "failed" and result.value is None
    assert {"TRUNCATED_OUTPUT", "MISSING_FREQUENCY_SECTION"} <= codes(result)


def test_frequencies_of_an_earlier_job_are_not_reported_as_final(codes):
    text = TABLE + NORMAL + "FINAL SINGLE POINT ENERGY -76.4\n" + NORMAL
    result = k.vibrational_frequencies(text)
    assert result.parse_state == "failed" and result.value is None
    assert {"MISSING_FREQUENCY_SECTION", "MULTIPLE_JOBS_IN_OUTPUT"} <= codes(result)


def test_empty_input(codes):
    for data in (b"", "  "):
        result = k.vibrational_frequencies(data)
        assert result.parse_state == "failed" and codes(result) == {"EMPTY_INPUT"}


def test_imaginary_and_zero_frequencies_are_reported_not_judged():
    """Imaginary modes are negative numbers; nothing here calls them good or bad."""

    text = "VIBRATIONAL FREQUENCIES\n   0:   -1234.56 cm**-1\n   1:        0.00 cm**-1\n" + NORMAL
    result = k.vibrational_frequencies(text)
    assert result.parse_state == "complete"
    assert [float(value) for value in result.value] == [-1234.56, 0.0]


def test_bytes_and_str_agree(fixture_bytes):
    from_bytes = k.vibrational_frequencies(fixture_bytes("orca_freq_legacy_block.out"))
    from_str = k.vibrational_frequencies(fixture_bytes("orca_freq_legacy_block.out").decode("utf-8"))
    assert np.array_equal(from_bytes.value, from_str.value)
    assert from_bytes.source_sha256 == from_str.source_sha256


@pytest.mark.parametrize("data", [None, 3])
def test_input_must_be_str_or_bytes(data):
    with pytest.raises(TypeError):
        k.vibrational_frequencies(data)
