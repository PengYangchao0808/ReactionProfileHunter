"""Final single-point energy of the final job."""

from __future__ import annotations

import math

import pytest

import acp_qc_io as k

from qc_io_helpers import fixture_bytes, fixture_text, sha256

NORMAL = "****ORCA TERMINATED NORMALLY****\n"
LINE = "FINAL SINGLE POINT ENERGY    -76.32325481\n"


def test_complete_energy_with_normal_termination(fixture_bytes, codes):
    data = fixture_bytes("orca_sp_water.out")
    result = k.final_single_point_energy(data)
    assert result.parse_state == "complete"
    assert result.value == -76.32325481
    assert result.diagnostics == () and codes(result) == set()
    assert result.terminated_normally and result.is_complete
    assert result.source_sha256 == sha256(data)  # digest of the exact bytes parsed
    assert math.isfinite(result.value)


def test_last_match_of_the_final_job_wins():
    text = LINE + "FINAL SINGLE POINT ENERGY    -76.40000000\n" + NORMAL
    assert k.final_single_point_energy(text).value == -76.4


def test_exponent_and_sign_forms():
    text = "FINAL SINGLE POINT ENERGY -1.5E+02\n" + NORMAL
    assert k.final_single_point_energy(text).value == -150.0


def test_digest_is_of_the_bytes_and_str_gives_the_same_value(fixture_bytes, fixture_text):
    data = fixture_bytes("orca_sp_water.out")
    text = fixture_text("orca_sp_water.out")
    from_bytes = k.final_single_point_energy(data)
    from_str = k.final_single_point_energy(text)
    assert from_bytes.value == from_str.value == -76.32325481
    assert from_bytes.source_sha256 == sha256(data) == from_str.source_sha256


def test_crlf_bytes_keep_their_own_digest(fixture_text):
    crlf = fixture_text("orca_sp_water.out").replace("\n", "\r\n").encode("utf-8")
    result = k.final_single_point_energy(crlf)
    assert result.value == -76.32325481 and result.parse_state == "complete"
    assert result.source_sha256 == sha256(crlf)
    assert result.source_sha256 != k.final_single_point_energy(fixture_text("orca_sp_water.out")).source_sha256


def test_truncated_output_never_yields_an_energy_or_zero(fixture_bytes, codes):
    result = k.final_single_point_energy(fixture_bytes("orca_truncated_opt.out"))
    assert result.parse_state == "failed"
    assert result.value is None  # not 0.0, not a number
    assert {"MISSING_TERMINATION_RECORD", "TRUNCATED_OUTPUT", "MISSING_ENERGY_LINE"} <= codes(result)


def test_cut_after_the_energy_keeps_the_value_but_is_not_complete(fixture_bytes, codes):
    result = k.final_single_point_energy(fixture_bytes("orca_truncated_after_energy.out"))
    assert result.value == -76.32325481
    assert result.parse_state == "partial" and "MISSING_TERMINATION_RECORD" in codes(result)
    assert not result.is_complete and not result.terminated_normally


def test_abnormal_termination_is_reported_and_not_complete(fixture_bytes, codes):
    result = k.final_single_point_energy(fixture_bytes("orca_abnormal.out"))
    assert result.parse_state == "partial"
    assert result.value == -76.32325481  # the number is in the file; it is not presented as final
    assert "ABNORMAL_TERMINATION" in codes(result)
    assert result.termination.line == "****ORCA TERMINATED ABNORMALLY****"


def test_error_termination_without_energy(fixture_bytes, codes):
    result = k.final_single_point_energy(fixture_bytes("orca_error_termination.out"))
    assert result.parse_state == "failed" and result.value is None
    assert {"ABNORMAL_TERMINATION", "MISSING_ENERGY_LINE"} <= codes(result)


def test_only_the_last_job_is_final(fixture_bytes, codes):
    result = k.final_single_point_energy(fixture_bytes("orca_multi_job.out"))
    assert result.value == -76.4
    assert "MULTIPLE_JOBS_IN_OUTPUT" in codes(result)


def test_an_energy_of_an_earlier_job_is_not_reported_as_final(fixture_bytes, codes):
    """The legacy ``last_scf_energy`` returns -76.32325481 here (stale value)."""

    result = k.final_single_point_energy(fixture_bytes("orca_multi_job_second_unfinished.out"))
    assert result.parse_state == "failed" and result.value is None
    assert {"MISSING_ENERGY_LINE", "MULTIPLE_JOBS_IN_OUTPUT", "MISSING_TERMINATION_RECORD"} <= codes(result)


def test_energy_flagged_as_not_fully_converged(fixture_bytes, codes):
    result = k.final_single_point_energy(fixture_bytes("orca_scf_not_converged.out"))
    assert result.value == -100.0
    assert result.parse_state == "partial" and "ENERGY_FLAGGED_UNCONVERGED" in codes(result)
    assert result.terminated_normally  # the banner is normal; the flag is still reported


def test_energy_line_with_an_unparsable_value(codes):
    text = "FINAL SINGLE POINT ENERGY      -100\n" + NORMAL
    result = k.final_single_point_energy(text)
    assert result.parse_state == "failed" and result.value is None
    assert {"ENERGY_VALUE_UNPARSEABLE", "MISSING_ENERGY_LINE"} <= codes(result)


def test_non_finite_energy_is_rejected(codes):
    text = "FINAL SINGLE POINT ENERGY 1.0E+999\n" + NORMAL
    result = k.final_single_point_energy(text)
    assert result.parse_state == "failed" and result.value is None
    assert "NON_FINITE_VALUE" in codes(result)


def test_no_energy_line(codes):
    result = k.final_single_point_energy(NORMAL)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MISSING_ENERGY_LINE"}


def test_empty_input(codes):
    for data in (b"", "  \n"):
        result = k.final_single_point_energy(data)
        assert result.parse_state == "failed" and result.value is None
        assert codes(result) == {"EMPTY_INPUT"}


def test_legacy_layout_without_any_banner_is_never_complete(codes):
    result = k.final_single_point_energy(LINE)
    assert result.value == -76.32325481
    assert result.parse_state == "partial" and codes(result) == {"MISSING_TERMINATION_RECORD"}


def test_corrupt_byte_inside_the_energy_never_changes_its_digits(codes):
    """``errors="replace"`` keeps the digit string broken instead of joining it."""

    good = LINE.encode("utf-8")
    position = good.index(b"-76.32325481") + 4  # inside the digits
    corrupt = good[:position] + b"\xff" + good[position + 1:] + NORMAL.encode("utf-8")
    result = k.final_single_point_energy(corrupt)
    assert result.value is None and result.parse_state == "failed"
    assert "INVALID_ENCODING" in codes(result) and "MISSING_ENERGY_LINE" in codes(result)


def test_parse_file_reads_bytes_and_delegates(tmp_path, fixture_bytes):
    path = tmp_path / "sp.out"
    path.write_bytes(fixture_bytes("orca_sp_water.out"))
    result = k.parse_file(path, k.final_single_point_energy)
    assert result.value == -76.32325481 and result.parse_state == "complete"
    assert result.source_sha256 == sha256(fixture_bytes("orca_sp_water.out"))


def test_parse_file_with_an_unreadable_path(codes):
    result = k.parse_file("does-not-exist.out", k.final_single_point_energy)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"UNREADABLE_INPUT"}
    assert result.source_sha256 == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


@pytest.mark.parametrize("data", [None, 1.5, ["x"]])
def test_input_must_be_str_or_bytes(data):
    with pytest.raises(TypeError):
        k.final_single_point_energy(data)


def test_string_with_lone_surrogates_has_no_byte_form():
    with pytest.raises(ValueError, match="surrogates"):
        k.final_single_point_energy("\ud800")
