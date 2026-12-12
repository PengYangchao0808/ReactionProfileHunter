"""Deliberate semantic differences between the legacy code and the kernel.

Each divergence has exactly two tests: one *legacy* test that pins what the
existing RPH function does (characterisation, not endorsement) and one *kernel*
test that asserts the fail-closed behaviour.  Every pair is listed with its
number in the report.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import acp_qc_io as k
import qc_io_legacy as L

from qc_io_helpers import FIXTURE_DIR, fixture_bytes, fixture_text

pytestmark = pytest.mark.skipif(
    L.LEGACY_IMPORT_ERROR is not None,
    reason=f"rph_core is not importable in this checkout ({L.LEGACY_IMPORT_ERROR}); "
    "the legacy characterisation needs the RPH checkout",
)


def tmp(tmp_path: Path, name: str, data) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return path


NORMAL = "****ORCA TERMINATED NORMALLY****\n"


# -- D1: the historical ``energy = 0.0`` failure path --------------------------


def test_d1_legacy_parse_output_fabricates_a_zero_energy(tmp_path):
    interface = L.legacy_interface()
    abnormal = tmp(tmp_path, "abnormal.out", fixture_bytes("orca_abnormal.out"))
    result = interface._parse_output(abnormal)
    assert result.energy == 0.0 and result.converged is False  # a number that is not in the file
    missing = interface._parse_output(tmp_path / "does-not-exist.out")
    assert missing.energy == 0.0 and "Unable to read" in missing.error_message
    ts = interface._parse_ts_output(abnormal)
    assert ts.energy == 0.0 and ts.converged is False


def test_d1_kernel_never_returns_a_substitute_number(tmp_path, codes):
    abnormal = k.final_single_point_energy(fixture_bytes("orca_abnormal.out"))
    assert abnormal.value == -76.32325481  # the number ORCA did print, nothing invented
    assert abnormal.parse_state == "partial" and "ABNORMAL_TERMINATION" in codes(abnormal)
    unreadable = k.parse_file(tmp_path / "does-not-exist.out", k.final_single_point_energy)
    assert unreadable.value is None and codes(unreadable) == {"UNREADABLE_INPUT"}
    no_energy = k.final_single_point_energy("UNCAUGHT EXCEPTION\n****ORCA TERMINATED ABNORMALLY****\n")
    assert no_energy.value is None and no_energy.parse_state == "failed"
    parsers = [
        k.final_single_point_energy, k.vibrational_frequencies, k.program_version,
        k.optimization_convergence, k.parse_optimization_cycles, k.parse_displacement_vectors,
    ]
    for data in (b"", fixture_bytes("orca_abnormal.out"), fixture_bytes("orca_truncated_opt.out")):
        for parser in parsers:
            assert parser(data).value != 0.0, parser.__name__  # never a 0.0 stand-in


# -- D2: an empty mapping that meant both "no imaginary mode" and "no section" --


def test_d2_legacy_returns_an_empty_mapping_for_both_cases():
    section_free = L.legacy_orca._parse_orca_displacement_vectors(fixture_text("orca_sp_water.out"))
    all_real = L.legacy_orca._parse_orca_displacement_vectors(L.displacement_block([50.0, 1200.0]) + NORMAL)
    assert section_free == {} and all_real == {}


def test_d2_kernel_separates_missing_section_from_no_imaginary_mode(codes):
    missing = k.parse_displacement_vectors(fixture_bytes("orca_sp_water.out"))
    assert missing.parse_state == "failed" and missing.value is None
    assert codes(missing) == {"MISSING_DISPLACEMENT_SECTION"}
    real = k.parse_displacement_vectors(L.displacement_block([50.0, 1200.0]) + NORMAL)
    assert real.parse_state == "complete" and real.value == {}


# -- D3: the carbon mass silently given to an unknown element -------------------


def test_d3_legacy_substitutes_the_carbon_mass():
    text = L.ORCA6_HEADER + L.orca6_body([0], 6)
    unknown = L.legacy_orca.parse_orca6_normal_mode_vectors(text, ["Xx", "Xx"])
    carbon = L.legacy_orca.parse_orca6_normal_mode_vectors(text, ["C", "C"])
    assert set(unknown) == set(carbon) == {0}
    assert np.array_equal(unknown[0], carbon[0])
    engine = L.legacy_engine.RefinementEngine
    array = np.asarray([[1.0, 0.0, 0.0]])
    assert np.array_equal(engine._demass_weight_mode_vectors(array, ["Xx"]), engine._demass_weight_mode_vectors(array, ["C"]))
    assert "Mn" not in L.legacy_orca._ELEMENT_MASS  # a real element outside the 25-entry table


def test_d3_kernel_refuses_unless_the_fallback_is_stated():
    text = L.ORCA6_HEADER + L.orca6_body([0], 6, fill=0.25)
    with pytest.raises(k.UnknownElementError, match="Xx"):
        k.parse_orca6_normal_mode_vectors(text, ["Xx", "Xx"])
    with pytest.raises(k.UnknownElementError, match="Mn"):
        k.element_masses(["Mn"])
    legacy = L.legacy_orca.parse_orca6_normal_mode_vectors(text, ["Xx", "Xx"])
    explicit = k.parse_orca6_normal_mode_vectors(
        text, ["Xx", "Xx"], unknown_element_mass=k.LEGACY_UNKNOWN_ELEMENT_MASS
    )
    assert np.array_equal(explicit.value[0], legacy[0])  # bitwise legacy numbers, now opt-in


# -- D4: a stale value of an earlier calculation --------------------------------


def test_d4_legacy_returns_the_energy_and_frequencies_of_an_earlier_job(tmp_path):
    unfinished = tmp(tmp_path, "unfinished.out", fixture_bytes("orca_multi_job_second_unfinished.out"))
    assert L.legacy_executor.last_scf_energy(unfinished) == -76.32325481  # job 1; job 2 never printed one
    stale = tmp(tmp_path, "stale.out", "VIBRATIONAL FREQUENCIES\n   0:   -250.0000 cm**-1\n" + NORMAL + "FINAL SINGLE POINT ENERGY -76.4\n" + NORMAL)
    assert list(L.legacy_interface()._extract_frequencies_from_output(stale)) == [-250.0]


def test_d4_kernel_reports_no_value_for_the_final_job(fixture_bytes, codes):
    energy = k.final_single_point_energy(fixture_bytes("orca_multi_job_second_unfinished.out"))
    assert energy.value is None and energy.parse_state == "failed"
    assert {"MISSING_ENERGY_LINE", "MULTIPLE_JOBS_IN_OUTPUT", "MISSING_TERMINATION_RECORD"} <= codes(energy)
    frequencies = k.vibrational_frequencies("VIBRATIONAL FREQUENCIES\n   0:   -250.0000 cm**-1\n" + NORMAL + "FINAL SINGLE POINT ENERGY -76.4\n" + NORMAL)
    assert frequencies.value is None and frequencies.parse_state == "failed"
    assert {"MISSING_FREQUENCY_SECTION", "MULTIPLE_JOBS_IN_OUTPUT"} <= codes(frequencies)


# -- D5: a cut-off last frame silently replaced by the previous one ------------


def test_d5_legacy_returns_the_previous_frame_without_a_signal(tmp_path):
    cut = tmp(tmp_path, "cut_trj.xyz", fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    frame = L.legacy_orca._extract_last_xyz_frame_text(cut)
    assert frame.startswith("3\nEnergy -76.33000000")  # frame 2 of 3, as if it were the endpoint
    trajectory = L.legacy_irc.parse_irc_trajectory_file(cut)
    assert trajectory.frame_count == 2 and len(trajectory.energies_hartree) == 2


def test_d5_kernel_flags_the_cut_off_frame(fixture_bytes, codes):
    result = k.last_xyz_frame(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    assert result.value.startswith("3\nEnergy -76.33000000")  # the same frame ...
    assert result.parse_state == "partial" and "TRUNCATED_XYZ_FRAME" in codes(result)  # ... not as an endpoint
    trajectory = k.parse_irc_trajectory(fixture_bytes("ts_irc_deadbeef_IRC_F_trj_truncated.xyz"))
    assert trajectory.parse_state == "partial" and "TRUNCATED_XYZ_FRAME" in codes(trajectory)


# -- D6: the legacy frame walkers never terminate on a negative atom count -----

FUEL = 20000


class _FuelExhausted(RuntimeError):
    pass


class _FuelList(list):
    def __init__(self, items, limit):
        super().__init__(items)
        self._limit = limit
        self.accesses = 0

    def __getitem__(self, index):
        self.accesses += 1
        if self.accesses > self._limit:
            raise _FuelExhausted
        return super().__getitem__(index)


class _FuelText(str):
    def __new__(cls, value, limit):
        obj = super().__new__(cls, value)
        obj._limit = limit
        return obj

    def splitlines(self, *args, **kwargs):
        return _FuelList(super().splitlines(*args, **kwargs), self._limit)


@pytest.fixture()
def fuel_lines(monkeypatch):
    original = Path.read_text

    def fake_read_text(self, *args, **kwargs):
        text = original(self, *args, **kwargs)
        return _FuelText(text, FUEL) if self.name == "bad_count.xyz" else text

    monkeypatch.setattr(Path, "read_text", fake_read_text)


def test_d6_legacy_walkers_do_not_terminate(tmp_path, fuel_lines):
    bad = tmp(tmp_path, "bad_count.xyz", fixture_bytes("bad_count.xyz"))
    assert len(bad.read_text().splitlines()) == 7  # a 7-line file ...
    with pytest.raises(_FuelExhausted):
        L.legacy_orca._extract_last_xyz_frame_text(bad)  # ... that is read more than 20000 times
    with pytest.raises(_FuelExhausted):
        L.legacy_irc.parse_irc_trajectory_file(bad)


def test_d6_kernel_stops_at_the_invalid_count(fixture_bytes, codes):
    result = k.xyz_frames(fixture_bytes("bad_count.xyz"))
    assert "INVALID_ATOM_COUNT" in codes(result) and result.parse_state == "partial"
    assert k.last_xyz_frame(fixture_bytes("bad_count.xyz")).parse_state == "partial"
    assert k.parse_irc_trajectory(fixture_bytes("bad_count.xyz")).parse_state == "partial"


# -- D7: frames without an energy ----------------------------------------------

NO_ENERGY_TRAJ = "2\nframe\nH 0.00000000 0.00000000 0.00000000\nH 1.00000000 0.00000000 0.00000000\n2\nEnergy -1.5\nH 0.00000000 0.00000000 0.00000000\nH 1.10000000 0.00000000 0.00000000\n"


def test_d7_legacy_drops_the_frame_from_the_energy_list_silently(tmp_path):
    path = tmp(tmp_path, "trj.xyz", NO_ENERGY_TRAJ)
    trajectory = L.legacy_irc.parse_irc_trajectory_file(path)
    assert trajectory.frame_count == 2
    assert trajectory.frames[0].energy_hartree is None
    assert trajectory.energies_hartree == [-1.5]  # one energy for two frames


def test_d7_kernel_reports_the_missing_energy(codes):
    result = k.parse_irc_trajectory(NO_ENERGY_TRAJ)
    assert result.parse_state == "partial" and "FRAME_ENERGY_MISSING" in codes(result)
    assert [frame.energy_hartree for frame in result.value.frames] == [None, -1.5]


# -- D8: a failed scan point vanishes from the ledger --------------------------


def test_d8_legacy_returns_two_of_three_points(tmp_path):
    path = tmp(tmp_path, "scan.relaxscanact.dat", fixture_bytes("scan_failed_point.relaxscanact.dat"))
    assert L.legacy_orca.ORCAInterface._parse_relaxed_scan_energy_ledger(path, coordinate_count=2) == [-100.0, -100.02]


def test_d8_kernel_keeps_the_points_and_reports_the_gap(fixture_bytes, codes):
    result = k.parse_relaxed_scan_energy_ledger(fixture_bytes("scan_failed_point.relaxscanact.dat"), coordinate_count=2)
    assert list(result.value) == [-100.0, -100.02]
    assert result.parse_state == "partial" and "SCAN_POINT_UNPARSEABLE" in codes(result)


# -- D9: a corrupt byte silently changes the digits of an energy ---------------


def corrupt_energy() -> bytes:
    good = "FINAL SINGLE POINT ENERGY    -76.32325481\n".encode("utf-8")
    position = good.index(b"-76.32325481") + 4  # the '3' of "76.32325481"
    return good[:position] + b"\xff" + good[position + 1:] + NORMAL.encode("utf-8")


def test_d9_legacy_reads_a_different_number_from_the_corrupt_line(tmp_path):
    path = tmp(tmp_path, "corrupt.out", corrupt_energy())
    # errors="ignore" drops the byte: the digit is gone and the energy is wrong by 0.09 Hartree
    assert L.legacy_executor.last_scf_energy(path) == -76.2325481
    assert L.legacy_engine.RefinementEngine._read_orca_final_energy(path) is None  # the other reader refuses it


def test_d9_kernel_rejects_the_corrupt_number(codes):
    result = k.final_single_point_energy(corrupt_energy())
    assert result.value is None and result.parse_state == "failed"
    assert {"INVALID_ENCODING", "MISSING_ENERGY_LINE"} <= codes(result)


# -- D10: ORCA's own "not fully converged" annotation ---------------------------


def test_d10_legacy_energy_readers_disagree(tmp_path):
    path = tmp(tmp_path, "flagged.out", L.CONVERGENCE_SCF_NOT_CONVERGED)
    assert L.legacy_executor.last_scf_energy(path) == -100.0  # the number, no flag
    assert L.legacy_engine.RefinementEngine._read_orca_final_energy(path) is None  # the other reader refuses it


def test_d10_kernel_reports_the_flag_and_keeps_the_number(codes):
    result = k.final_single_point_energy(L.CONVERGENCE_SCF_NOT_CONVERGED)
    assert result.value == -100.0
    assert result.parse_state == "partial" and "ENERGY_FLAGGED_UNCONVERGED" in codes(result)
    assert result.terminated_normally  # the banner really is normal: three different facts


# -- D11: first match versus final job inside the legacy interface --------------


def test_d11_legacy_parse_output_reads_the_first_job(tmp_path):
    interface = L.legacy_interface()
    path = tmp(tmp_path, "multi.out", fixture_bytes("orca_multi_job.out"))
    result = interface._parse_output(path, require_optimization_convergence=False, returncode=0)
    assert result.energy == -76.32325481  # first match = job 1 ...
    assert L.legacy_executor.last_scf_energy(path) == -76.4  # ... while the runbook symbol returns job 2
    blocks = re.findall(
        r"CARTESIAN COORDINATES \(ANGSTROEM\)\s*\n-+\n"
        r"((?:\s*[A-Za-z]{1,3}\s+[\d\.\-]+\s+[\d\.\-]+\s+[\d\.\-]+(?:\n|$))+)",
        path.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    first_block = L.legacy_orca._parse_orca_angstrom_lines(
        [line for line in blocks[0].split("\n") if line.strip()]
    )
    assert np.array_equal(result.coordinates, first_block)
    assert first_block[0, 0] == 0.0  # the geometry of job 1, not of the final job


def test_d11_kernel_makes_the_choice_explicit(fixture_bytes):
    blocks = k.coordinate_blocks(fixture_bytes("orca_multi_job.out")).value
    assert len(blocks) == 1 and blocks[0][0, 0] == 0.01  # job 2 only: the final job
    assert k.final_single_point_energy(fixture_bytes("orca_multi_job.out")).value == -76.4
    assert k.final_coordinates(fixture_bytes("orca_optts_freq_water.out")).value[1, 1] == 0.885410
    assert k.coordinate_blocks(fixture_bytes("orca_optts_freq_water.out")).value[0][1, 1] == 0.870000


# -- D12: a NORMAL MODES block with fewer than six modes is dropped -------------


def test_d12_legacy_drops_the_last_block_silently(tmp_path):
    path = tmp(tmp_path, "h2.out", fixture_bytes("orca6_normal_modes_h2.out"))
    modes = L.legacy_executor._parse_normal_modes(path, 2)
    assert sorted(modes) == list(range(6))  # mode 6 of 7 is gone


def test_d12_kernel_returns_the_same_modes_and_reports_the_loss(fixture_bytes, codes):
    result = k.parse_mass_weighted_normal_modes(fixture_bytes("orca6_normal_modes_h2.out"), 2)
    assert sorted(result.value) == list(range(6))
    assert result.parse_state == "partial" and "NORMAL_MODES_INCOMPLETE" in codes(result)


# -- D13: composite thermochemistry defaults and non-finite input ---------------


def bare_engine():
    engine = object.__new__(L.legacy_engine.RefinementEngine)
    engine.config = {}
    engine.profile = SimpleNamespace(
        geometry_method="B97-3c", geometry_basis="", geometry_aux_basis="",
        frequency_method="B97-3c", frequency_basis="", sp_method="r2SCAN-3c", sp_basis="", sp_aux_basis="",
        temperature_k=247.55, standard_state="1M", qrrho=True, ensemble_correction_source="s1",
    )
    return engine


def outcome(sp_energy=-200.0):
    return SimpleNamespace(
        sp_status="complete", sp_energy_hartree=sp_energy, canonical_frequency_status="complete",
        canonical_frequency_energy_hartree=-100.0, canonical_enthalpy_hartree=-99.6,
        canonical_gibbs_free_energy_hartree=-99.5,
    )


def test_d13_legacy_defaults_and_propagates_non_finite_values():
    engine = bare_engine()
    no_ensemble = SimpleNamespace(s1_ensemble_thermodynamics=None, ensemble_thermochemistry_correction_hartree=None)
    result = engine._compute_composite_thermochemistry(no_ensemble, outcome(), freq_geometry_hash=None, sp_geometry_hash=None)
    assert result["ensemble_gibbs_correction_hartree"] == 0.0  # a default, not a declaration
    gibbs_only = SimpleNamespace(
        s1_ensemble_thermodynamics={"ensemble_thermochemistry_correction_hartree": -0.02},
        ensemble_thermochemistry_correction_hartree=-0.02,
    )
    enthalpy = engine._compute_composite_thermochemistry(gibbs_only, outcome(), freq_geometry_hash=None, sp_geometry_hash=None)
    assert enthalpy["ensemble_enthalpy_correction_hartree"] == -0.02  # the Gibbs value stands in for the enthalpy
    non_finite = engine._compute_composite_thermochemistry(gibbs_only, outcome(sp_energy=float("nan")), freq_geometry_hash=None, sp_geometry_hash=None)
    assert np.isnan(non_finite["gibbs_free_energy_hartree"])  # propagated silently


def test_d13_kernel_has_no_default_and_refuses_non_finite_input():
    inputs = dict(
        electronic_energy=k.hartree(-200.0), frequency_energy=k.hartree(-100.0),
        frequency_enthalpy=k.hartree(-99.6), frequency_gibbs=k.hartree(-99.5), ensemble_enthalpy=k.hartree(-0.01),
    )
    with pytest.raises(TypeError):  # no ensemble_gibbs given: no default exists
        k.composite_thermochemistry(protocol=k.LEGACY_REFINEMENT_PROTOCOL, **inputs)
    with pytest.raises(ValueError):
        k.hartree(float("nan"))
    declared = k.composite_thermochemistry(protocol=k.LEGACY_REFINEMENT_PROTOCOL, ensemble_gibbs=k.hartree(0.0), **inputs)
    assert declared.gibbs_free_energy_hartree.hex() == (-200.0 + 0.5).hex()


# -- D14: non-finite coordinates ------------------------------------------------


def test_d14_legacy_read_xyz_accepts_nan(tmp_path):
    path = tmp(tmp_path, "nan.xyz", "1\na\nH nan 0.00000000 0.00000000\n")
    symbols, coords = L.legacy_executor._read_xyz(path)
    assert symbols == ["H"] and np.isnan(coords[0][0])


def test_d14_kernel_rejects_non_finite_coordinates(codes):
    result = k.parse_xyz_frame("1\na\nH nan 0.00000000 0.00000000\n")
    assert result.parse_state == "failed" and result.value is None
    assert "NON_FINITE_VALUE" in codes(result)


# -- D15: calculation records after the only termination record -----------------


def test_d15_legacy_trusts_the_single_record(tmp_path):
    path = tmp(tmp_path, "banner_first.out", NORMAL + "FINAL SINGLE POINT ENERGY -1.0\n")
    assert L.legacy_executor.terminated_normally(SimpleNamespace(status="failed"), path) is True
    assert L.legacy_executor.last_scf_energy(path) == -1.0
    assert L.legacy_classifier.has_normal_termination(L.FREQUENCY_BLOCK) is True


def test_d15_kernel_reports_the_records_as_an_unfinished_job(codes):
    result = k.final_single_point_energy(NORMAL + "FINAL SINGLE POINT ENERGY -1.0\n")
    assert result.value == -1.0
    assert result.parse_state == "partial" and not result.terminated_normally
    assert {"MISSING_TERMINATION_RECORD", "MULTIPLE_JOBS_IN_OUTPUT"} <= codes(result)
    assert len(k.jobs(NORMAL + "FINAL SINGLE POINT ENERGY -1.0\n").value) == 2


# -- D16: program version of the first job versus the final job ----------------


def test_d16_legacy_reads_the_first_banner(tmp_path):
    path = tmp(tmp_path, "multi.out", fixture_bytes("orca_multi_job.out"))
    assert L.legacy_orca.extract_orca_version_from_output(path) == "6.1.0"


def test_d16_kernel_reads_the_final_job(fixture_bytes):
    assert k.program_version(fixture_bytes("orca_multi_job.out")).value == "6.1.1"


# -- D17: concatenated output -- legacy FIRST versus legacy LAST readers -------

REPLAY = "orca_concatenated_replay.out"  # job 1: E = -101.12, job 2: E = -103.35


def test_d17_legacy_first_reader_and_legacy_last_readers_disagree(tmp_path):
    """The same concatenated file, three legacy readers, two different answers."""

    path = tmp(tmp_path, REPLAY, fixture_bytes(REPLAY))
    first = L.legacy_interface()._parse_output(path, require_optimization_convergence=False, returncode=0)
    assert first.energy == -101.12  # ORCAInterface._parse_output: FIRST energy block (job 1)
    assert L.legacy_executor.last_scf_energy(path) == -103.35  # runbook symbol: LAST (job 2)
    assert L.legacy_engine.RefinementEngine._read_orca_final_energy(path) == -103.35  # V4 engine: LAST
    blocks = re.findall(
        r"CARTESIAN COORDINATES \(ANGSTROEM\)\s*\n-+\n"
        r"((?:\s*[A-Za-z]{1,3}\s+[\d\.\-]+\s+[\d\.\-]+\s+[\d\.\-]+(?:\n|$))+)",
        path.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert np.array_equal(
        first.coordinates,
        L.legacy_orca._parse_orca_angstrom_lines([line for line in blocks[0].split("\n") if line.strip()]),
    )  # FIRST coordinate block ...
    last = L.legacy_interface()._extract_orca_coordinates_from_out(path, None)
    assert last[0, 0] == 0.02  # ... while the geometry helper returns the LAST block


def test_d17_kernel_rule_the_last_job_is_final(fixture_bytes, codes):
    data = fixture_bytes(REPLAY)
    jobs = k.jobs(data).value
    assert [job.final_energy_hartree for job in jobs] == [-101.12, -103.35]  # earlier jobs reported
    assert [job.termination.state for job in jobs] == ["normal", "normal"]
    energy = k.final_single_point_energy(data)
    assert energy.value == -103.35 and energy.parse_state == "complete"
    assert codes(energy) == {"MULTIPLE_JOBS_IN_OUTPUT"}  # a warning, not a failure
    reported = energy.diagnostics[0].message
    assert "E=-101.12 Hartree" in reported and "only the last job" in reported
    assert k.final_coordinates(data).value[0, 0] == 0.02
    assert len(k.coordinate_blocks(data).value) == 1  # job 2's block only


# -- every fixture is reachable by both sides without launching anything -------


@pytest.mark.parametrize("name", sorted(path.name for path in FIXTURE_DIR.iterdir() if path.suffix in {".out", ".hess", ".xyz", ".dat", ".txt"}))
def test_fixtures_are_read_only_inputs(name):
    """Regression guard: the fixtures stay ordinary files of moderate size."""

    path = FIXTURE_DIR / name
    assert path.is_file() and path.stat().st_size < 200_000
    assert path.read_bytes() == fixture_bytes(name)
