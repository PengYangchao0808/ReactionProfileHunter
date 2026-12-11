"""Termination evidence, job boundaries and the program banner."""

from __future__ import annotations

import pytest

import acp_qc_io as k
from acp_qc_io.termination import _split_jobs

from qc_io_helpers import fixture_bytes, fixture_text

BANNER = (
    "                                 *****************\n"
    "                                 * O   R   C   A *\n"
    "                                 *****************\n"
    "\n"
    "                        Program Version 6.1.0  \n"
)
NORMAL = "****ORCA TERMINATED NORMALLY****\n"
FOOTER = "TOTAL RUN TIME: 0 days 0 hours 0 minutes 1 seconds 0 msec.\n"
ENERGY = "FINAL SINGLE POINT ENERGY    -76.32325481\n"


def test_normal_termination_carries_the_matching_line(fixture_bytes):
    result = k.termination_evidence(fixture_bytes("orca_sp_water.out"))
    assert result.value.state == "normal"
    assert result.value.line == "****ORCA TERMINATED NORMALLY****"
    assert result.value.kind == "orca_terminated_normally"
    lines = fixture_text("orca_sp_water.out").splitlines()
    assert lines[result.value.line_number - 1] == result.value.line
    assert result.parse_state == "complete" and result.diagnostics == ()


def test_abnormal_termination_banner(fixture_bytes, codes):
    result = k.termination_evidence(fixture_bytes("orca_abnormal.out"))
    assert result.value.state == "abnormal"
    assert result.value.line == "****ORCA TERMINATED ABNORMALLY****"
    assert result.value.kind == "orca_terminated_abnormally"
    assert result.parse_state == "partial" and codes(result) == {"ABNORMAL_TERMINATION"}


def test_error_termination_and_finished_with_error_are_abnormal(fixture_bytes, codes):
    result = k.termination_evidence(fixture_bytes("orca_error_termination.out"))
    assert result.value.state == "abnormal"
    assert result.value.kind == "orca_error_termination"
    assert result.value.line == "ORCA finished by error termination in SCF"
    assert codes(result) == {"ABNORMAL_TERMINATION"}
    finished = "ORCA finished with error exit code 1\n"
    assert k.termination_evidence(finished).value.kind == "orca_finished_with_error"


def test_no_termination_record_is_unknown_never_normal(fixture_bytes, codes):
    for name in ("orca_unsatisfied_gradient.out", "orca_truncated_after_energy.out"):
        result = k.termination_evidence(fixture_bytes(name))
        assert result.value.state == "unknown", name
        assert result.value.line is None
        assert result.parse_state == "partial" and "MISSING_TERMINATION_RECORD" in codes(result)


def test_an_unrecognised_failure_line_is_not_mistaken_for_success(fixture_bytes):
    """``UNSATISFIED SECOND ORDER GRADIENT`` style lines carry no record at all."""

    result = k.final_single_point_energy(fixture_bytes("orca_unsatisfied_gradient.out"))
    assert result.parse_state == "failed" and result.value is None
    assert result.terminated_normally is False


def test_generic_engine_banner(fixture_bytes):
    result = k.termination_evidence(fixture_bytes("orca_generic_normal_termination.out"))
    assert result.value.state == "normal"
    assert result.value.kind == "generic_normal_termination"
    assert result.parse_state == "complete"


EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_empty_input(codes):
    for data in (b"", ""):
        result = k.termination_evidence(data)
        assert result.parse_state == "failed" and result.value is None
        assert codes(result) == {"EMPTY_INPUT"}
        assert result.termination.state == "unknown"
        assert result.source_sha256 == EMPTY_SHA256
    for data in (b"   \n\n", "\t"):
        result = k.termination_evidence(data)
        assert result.parse_state == "failed" and codes(result) == {"EMPTY_INPUT"}
        assert result.source_sha256 == k.source_sha256(data)


def test_truncated_output_without_final_line_break(codes, fixture_bytes):
    result = k.jobs(fixture_bytes("orca_truncated_opt.out"))
    assert "MISSING_TERMINATION_RECORD" in codes(result)
    assert "TRUNCATED_OUTPUT" in codes(result)
    assert result.parse_state == "partial"


def test_cut_at_a_line_boundary_has_no_positive_truncation_evidence(fixture_bytes, codes):
    result = k.jobs(fixture_bytes("orca_truncated_after_energy.out"))
    assert "MISSING_TERMINATION_RECORD" in codes(result)
    assert "TRUNCATED_OUTPUT" not in codes(result)


def test_single_job_spans_the_whole_output():
    jobs = k.jobs(BANNER + ENERGY + NORMAL + FOOTER).value
    assert len(jobs) == 1
    assert jobs[0].has_start_banner and jobs[0].termination.state == "normal"
    assert jobs[0].first_line == 1 and jobs[0].last_line == BANNER.count("\n") + ENERGY.count("\n") + NORMAL.count("\n") + FOOTER.count("\n")


def test_output_without_start_banner_is_one_job():
    jobs = k.jobs(ENERGY + NORMAL).value
    assert len(jobs) == 1 and jobs[0].has_start_banner is False
    assert jobs[0].termination.state == "normal"


def test_footer_after_the_record_belongs_to_the_job_that_terminated():
    jobs = k.jobs(ENERGY + NORMAL + FOOTER).value
    assert len(jobs) == 1
    assert jobs[0].end_offset == len(ENERGY + NORMAL + FOOTER)


def test_scheduler_preamble_travels_with_the_first_job():
    text = "srun: job 12345 submitted\n" + BANNER + ENERGY + NORMAL
    jobs = k.jobs(text).value
    assert len(jobs) == 1 and jobs[0].first_line == 1


def test_only_the_last_job_is_final(fixture_bytes, codes):
    result = k.jobs(fixture_bytes("orca_multi_job.out"))
    jobs_ = result.value
    assert [job.termination.state for job in jobs_] == ["normal", "normal"]
    assert "MULTIPLE_JOBS_IN_OUTPUT" in codes(result)
    assert result.parse_state == "complete"  # a warning does not lower the state
    energy = k.final_single_point_energy(fixture_bytes("orca_multi_job.out"))
    assert energy.value == -76.4 and "MULTIPLE_JOBS_IN_OUTPUT" in codes(energy)
    assert k.program_version(fixture_bytes("orca_multi_job.out")).value == "6.1.1"
    message = [item for item in energy.diagnostics if item.code == "MULTIPLE_JOBS_IN_OUTPUT"][0]
    assert "2 calculations" in message.message and "Earlier" in message.message


def test_job_records_report_the_energy_of_every_calculation(fixture_bytes):
    jobs_ = k.jobs(fixture_bytes("orca_concatenated_replay.out")).value
    assert [(job.index, job.final_energy_hartree) for job in jobs_] == [(0, -101.12), (1, -103.35)]
    message = k.final_single_point_energy(fixture_bytes("orca_concatenated_replay.out")).diagnostics[0]
    assert "E=-101.12 Hartree" in message.message and "only the last job" in message.message
    unfinished = k.jobs(fixture_bytes("orca_multi_job_second_unfinished.out")).value
    assert [job.final_energy_hartree for job in unfinished] == [-76.32325481, None]


def test_second_unfinished_job_is_the_final_one(fixture_bytes, codes):
    jobs_ = k.jobs(fixture_bytes("orca_multi_job_second_unfinished.out")).value
    assert len(jobs_) == 2
    assert jobs_[-1].termination.state == "unknown"
    assert k.program_version(fixture_bytes("orca_multi_job_second_unfinished.out")).value == "6.1.1"


def test_text_after_the_only_record_that_holds_records_is_an_unfinished_job():
    """Legacy test layouts print the banner first; what follows is not a footer."""

    jobs_ = k.jobs(NORMAL + "VIBRATIONAL FREQUENCIES\n   0:   -250.0000 cm**-1\n").value
    assert len(jobs_) == 2
    assert [job.termination.state for job in jobs_] == ["normal", "unknown"]


def test_two_started_jobs_with_footers():
    text = BANNER + ENERGY + NORMAL + FOOTER + BANNER + ENERGY + NORMAL + FOOTER
    jobs_ = _split_jobs(text)
    assert len(jobs_) == 2 and [job.termination.state for job in jobs_] == ["normal", "normal"]


def test_bytes_and_str_agree_and_digest_is_of_the_bytes(fixture_bytes):
    from_str = k.termination_evidence(fixture_text("orca_sp_water.out"))
    from_bytes = k.termination_evidence(fixture_bytes("orca_sp_water.out"))
    assert from_str.value == from_bytes.value
    assert from_str.source_sha256 == from_bytes.source_sha256


def test_crlf_output_has_another_digest_but_the_same_facts(fixture_text):
    text = fixture_text("orca_sp_water.out")
    crlf = text.replace("\n", "\r\n").encode("utf-8")
    result = k.termination_evidence(crlf)
    assert result.value.state == "normal" and result.parse_state == "complete"
    assert result.source_sha256 == k.source_sha256(crlf)
    assert result.source_sha256 != k.source_sha256(text.encode("utf-8"))


def test_latin1_byte_is_reported_not_dropped(codes):
    data = b"Program Version 6.1.0 \xe9\n" + ENERGY.encode() + NORMAL.encode()
    result = k.final_single_point_energy(data)
    assert result.value == -76.32325481
    assert "INVALID_ENCODING" in codes(result)
    assert result.parse_state == "complete"  # a warning only


def test_program_version(fixture_bytes, codes):
    result = k.program_version(fixture_bytes("orca_sp_water.out"))
    assert result.value == "6.1.0" and result.parse_state == "complete"
    missing = k.program_version(ENERGY + NORMAL)
    assert missing.parse_state == "failed" and codes(missing) == {"MISSING_PROGRAM_VERSION"}


@pytest.mark.parametrize("data", [None, 1.5, b"", bytearray(b"x")])
def test_input_must_be_str_or_bytes(data):
    if isinstance(data, (bytes, bytearray)):
        assert k.termination_evidence(bytes(data)).parse_state in {"complete", "failed", "partial"}
    else:
        with pytest.raises(TypeError):
            k.termination_evidence(data)
