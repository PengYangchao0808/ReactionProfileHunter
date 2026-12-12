"""The acceptance negatives of runbook T04-C (step 3), named one by one.

A negative never produces a successful-looking result: the state is not
``complete`` (or, for a multi-job output, the earlier jobs are reported), the
value is ``None`` where nothing whole was read, and a diagnostic explains why.
"""

from __future__ import annotations

import re

import pytest

import acp_qc_io as k

from qc_io_helpers import fixture_bytes, fixture_text, mirror_xyz

OUTPUT_PARSERS = [
    k.final_single_point_energy,
    k.vibrational_frequencies,
    k.final_coordinates,
    k.parse_displacement_vectors,
    k.parse_optimization_cycles,
    k.optimization_convergence,
    k.program_version,
]
THERMO = k.LEGACY_XTB_ENSO_PROTOCOL


def test_negative_1_truncated_output(fixture_bytes, codes):
    cut = fixture_bytes("orca_truncated_opt.out")
    for parser in OUTPUT_PARSERS:
        result = parser(cut)
        assert not result.is_complete and not result.terminated_normally, parser.__name__
        assert {"TRUNCATED_OUTPUT", "MISSING_TERMINATION_RECORD"} <= codes(result), parser.__name__
        if parser not in (k.final_coordinates, k.program_version):
            assert result.parse_state == "failed" and result.value is None, parser.__name__
    # what the cut-off file does hold (its input geometry, its banner) is read, but is not final
    assert k.final_coordinates(cut).parse_state == "partial"
    assert k.program_version(cut).parse_state == "partial"
    after_energy = k.final_single_point_energy(fixture_bytes("orca_truncated_after_energy.out"))
    assert after_energy.parse_state == "partial" and not after_energy.is_complete
    cut_frame = k.last_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    assert cut_frame.parse_state == "partial" and "TRUNCATED_XYZ_FRAME" in codes(cut_frame)


def test_negative_2_output_without_a_frequency_section(fixture_bytes, codes):
    result = k.vibrational_frequencies(fixture_bytes("orca_sp_water.out"))
    assert result.parse_state == "failed" and result.value is None
    assert "MISSING_FREQUENCY_SECTION" in codes(result)
    assert result.terminated_normally and not result.is_complete  # fact 2 does not rescue fact 1


def test_negative_3_irc_with_wrong_or_missing_endpoints(fixture_bytes, fixture_text, codes):
    forward = fixture_bytes("ts_irc_deadbeef_IRC_F.xyz")
    backward = fixture_bytes("ts_irc_deadbeef_IRC_B.xyz")
    assert k.irc_endpoints(forward, backward).parse_state == "complete"  # the positive control
    missing_backward = k.irc_endpoints(forward, b"")
    assert missing_backward.parse_state == "failed" and missing_backward.value is None
    assert "MISSING_IRC_ENDPOINT" in codes(missing_backward)
    wrong_molecule = k.irc_endpoints(forward, fixture_text("ts_water.xyz"), expected_atoms=4)
    assert wrong_molecule.parse_state == "failed" and "ATOM_COUNT_MISMATCH" in codes(wrong_molecule)
    same_geometry = k.irc_endpoints(forward, forward)
    assert same_geometry.parse_state == "failed" and "IDENTICAL_IRC_ENDPOINTS" in codes(same_geometry)
    cut_off = k.irc_endpoints(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"), backward)
    assert cut_off.parse_state == "partial" and "TRUNCATED_XYZ_FRAME" in codes(cut_off)


def test_negative_4_unit_mismatch_in_thermochemistry_input_is_rejected():
    """Hartree vs cm-1: rejected, never converted implicitly."""

    units = {"electronic_energy": k.Energy(-2.2e7, "cm-1")}
    base = dict(
        electronic_energy=k.hartree(-200.0), frequency_energy=k.hartree(-100.0),
        frequency_enthalpy=k.hartree(-99.6), frequency_gibbs=k.hartree(-99.5),
        ensemble_gibbs=k.hartree(0.0), ensemble_enthalpy=k.hartree(0.0),
    )
    base.update(units)
    with pytest.raises(k.ThermoUnitError, match="cm-1"):
        k.composite_thermochemistry(protocol=THERMO, **base)
    with pytest.raises(k.ThermoUnitError):
        k.ensemble_thermodynamics([k.Energy(1600.0, "cm-1")], THERMO)
    with pytest.raises(TypeError):
        k.composite_thermochemistry(protocol=THERMO, **{**base, "electronic_energy": -200.0})
    # the reader side: a summary printed in another unit is reported, not read
    result = k.parse_thermochemistry(fixture_bytes("orca_thermo_kcal.out"), THERMO)
    assert result.parse_state == "failed" and result.value is None
    assert "THERMO_UNIT_UNEXPECTED" in result.codes


def test_negative_5_concatenated_multi_job_output(fixture_bytes, codes):
    data = fixture_bytes("orca_multi_job.out")
    jobs = k.jobs(data).value
    assert len(jobs) == 2 and [job.termination.state for job in jobs] == ["normal", "normal"]
    energy = k.final_single_point_energy(data)
    assert energy.value == -76.4  # only the last job is final
    assert "MULTIPLE_JOBS_IN_OUTPUT" in energy.codes
    reported = [item for item in energy.diagnostics if item.code == "MULTIPLE_JOBS_IN_OUTPUT"][0]
    assert "2 calculations" in reported.message and "lines 1-" in reported.message  # earlier jobs reported
    assert "#1" in reported.message
    unfinished = k.final_single_point_energy(fixture_bytes("orca_multi_job_second_unfinished.out"))
    assert unfinished.value is None and unfinished.parse_state == "failed"
    assert {"MULTIPLE_JOBS_IN_OUTPUT", "MISSING_ENERGY_LINE"} <= codes(unfinished)


def test_negative_5b_concatenated_output_rule_last_job_is_final(fixture_bytes, codes):
    """Documented kernel rule for concatenated output: only the last job is final.

    The legacy readers disagree on this file (first energy block -101.12 vs
    last -103.35, see ``test_d17_*``); the kernel follows the symbol named by
    the runbook (``last_scf_energy``: the last one) and reports the earlier job.
    """

    data = fixture_bytes("orca_concatenated_replay.out")
    energy = k.final_single_point_energy(data)
    assert energy.value == -103.35 and energy.parse_state == "complete"
    assert "MULTIPLE_JOBS_IN_OUTPUT" in codes(energy)
    jobs = k.jobs(data).value
    assert len(jobs) == 2
    assert jobs[0].final_energy_hartree == -101.12 and jobs[1].final_energy_hartree == -103.35
    assert "E=-101.12 Hartree" in energy.diagnostics[0].message  # the earlier job is reported
    assert energy.diagnostics[0].severity == "warning"


def test_negative_6_abnormal_termination(fixture_bytes, codes):
    banner = k.final_single_point_energy(fixture_bytes("orca_abnormal.out"))
    assert banner.termination.state == "abnormal" and "ABNORMAL_TERMINATION" in codes(banner)
    assert banner.parse_state == "partial" and not banner.is_complete
    error = k.final_single_point_energy(fixture_bytes("orca_error_termination.out"))
    assert error.parse_state == "failed" and error.value is None and "ABNORMAL_TERMINATION" in codes(error)
    # an "UNSATISFIED SECOND ORDER GRADIENT" style line carries no record at all
    style = k.final_single_point_energy(fixture_bytes("orca_unsatisfied_gradient.out"))
    assert style.value is None and style.parse_state == "failed"
    assert style.termination.state == "unknown" and not style.terminated_normally
    finished = "SCF ITERATIONS\nORCA finished with error exit code 1\n"
    assert k.termination_evidence(finished).value.kind == "orca_finished_with_error"
    for parser in OUTPUT_PARSERS:
        assert parser(fixture_bytes("orca_abnormal.out")).is_complete is False, parser.__name__


def test_negative_7_empty_file(codes):
    parsers = [
        *OUTPUT_PARSERS, k.parse_thermochemistry, k.parse_hessian, k.recover_normal_modes,
        k.xyz_frames, k.last_xyz_frame, k.count_xyz_frames, k.parse_xyz_frame, k.parse_relaxed_scan_energy_ledger,
    ]
    for parser in parsers:
        for data in (b"", "", b"\n \n"):
            if parser is k.parse_thermochemistry:
                result = parser(data, THERMO)
            elif parser is k.parse_relaxed_scan_energy_ledger:
                result = parser(data, coordinate_count=1)
            else:
                result = parser(data)
            assert result.parse_state == "failed" and result.value is None, parser.__name__
            assert "EMPTY_INPUT" in result.codes, parser.__name__
            assert result.terminated_normally is False
    endpoint = k.irc_endpoints(fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), "")
    assert endpoint.parse_state == "failed" and "MISSING_IRC_ENDPOINT" in codes(endpoint)


def test_negative_8_hessian_dimension_mismatch_against_the_atom_count(fixture_bytes, codes):
    result = k.parse_hessian(fixture_bytes("water_bad_hessian_dim.hess"))
    assert result.parse_state == "partial" and "HESSIAN_DIMENSION_MISMATCH" in codes(result)
    assert result.value.hessian is None  # the inconsistent matrix is not handed out
    assert result.value.frequencies_cm1[6] == 3656.79  # the consistent pieces are still reported
    recovery = k.recover_normal_modes(fixture_bytes("water_bad_hessian_dim.hess"))
    assert recovery.parse_state == "failed" and recovery.value is None
    assert codes(recovery) == {"HESSIAN_DIMENSION_MISMATCH"}


def test_negative_9_mirrored_geometry(fixture_text, fixture_bytes):
    """A mirrored geometry is another geometry: never merged, never canonicalised."""

    text = fixture_text("ts_irc_deadbeef_IRC_F.xyz")
    original = k.parse_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"))
    mirrored = k.parse_xyz_frame(mirror_xyz(text))
    assert original.parse_state == mirrored.parse_state == "complete"
    assert not (mirrored.value.coords == original.value.coords).all()
    assert (mirrored.value.coords == -original.value.coords).all()
    pair = k.irc_endpoints(fixture_bytes("ts_irc_deadbeef_IRC_F.xyz"), mirror_xyz(text))
    assert pair.parse_state == "complete"  # not the "identical endpoints" failure
    trajectory = fixture_text("ts_irc_deadbeef_IRC_F_trj.xyz")
    for before, after in zip(
        k.xyz_frames(trajectory.encode("utf-8")).value,
        k.xyz_frames(mirror_xyz(trajectory).encode("utf-8")).value,
    ):
        assert (after.coords == -before.coords).all() and after.symbols == before.symbols


def test_invariants_hold_for_every_fixture_and_parser(fixture_dir):
    """Sweep: complete => value + normal termination for output parsers; failed => None."""

    files = sorted(path for path in fixture_dir.iterdir() if path.suffix in {".out", ".hess", ".xyz", ".dat", ".txt"})
    assert len(files) >= 25
    checked = 0
    for path in files:
        data = path.read_bytes()
        parsers = [
            *OUTPUT_PARSERS, k.parse_thermochemistry, k.parse_hessian, k.recover_normal_modes,
            k.xyz_frames, k.last_xyz_frame, k.count_xyz_frames, k.parse_xyz_frame, k.parse_relaxed_scan_energy_ledger,
            k.termination_evidence, k.jobs,
        ]
        for parser in parsers:
            if parser is k.parse_thermochemistry:
                result = parser(data, THERMO)
            elif parser is k.parse_relaxed_scan_energy_ledger:
                result = parser(data, coordinate_count=1)
            else:
                result = parser(data)
            checked += 1
            assert re.fullmatch(r"[0-9a-f]{64}", result.source_sha256), (path.name, parser.__name__)
            assert result.parser_version == k.PARSER_VERSION
            if result.parse_state == "complete":
                assert result.value is not None
                assert result.error_diagnostics() == ()
                if parser in OUTPUT_PARSERS or parser in (k.termination_evidence, k.jobs):
                    assert result.terminated_normally, (path.name, parser.__name__)
            if result.parse_state == "failed":
                assert result.value is None
            if result.parse_state == "partial":
                assert result.value is not None and result.error_diagnostics()
            assert not (
                isinstance(result.value, float) and result.value == 0.0
                and parser is k.final_single_point_energy
            ), (path.name, parser.__name__)
    assert checked > 400
