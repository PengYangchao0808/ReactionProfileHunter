"""Characterisation: the existing RPH function and the kernel on the same input.

Every test here runs the legacy function (imported from ``rph_core``) and the
kernel function on identical input and compares the results.  Floats and
arrays are compared bitwise (``float.hex`` / ``np.array_equal``); where the
legacy code returns nothing the kernel must return nothing.

Inputs where the kernel deliberately does *not* reproduce a legacy failure
path live in ``test_legacy_divergences.py``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import acp_qc_io as k
import acp_qc_io.energy as kernel_energy
import qc_io_legacy as L
from acp_qc_io.geometry import _angstrom_lines_to_array as lines_to_array

from qc_io_helpers import FIXTURE_DIR, fixture_bytes, fixture_text

pytestmark = pytest.mark.skipif(
    L.LEGACY_IMPORT_ERROR is not None,
    reason=f"rph_core is not importable in this checkout ({L.LEGACY_IMPORT_ERROR}); "
    "the legacy characterisation needs the RPH checkout",
)


def tmp(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return path


def same_float(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return float(a).hex() == float(b).hex()


OUT_FIXTURES = sorted(path.name for path in FIXTURE_DIR.glob("*.out"))
#: outputs holding one calculation: the only ones on which "first match" (some
#: legacy readers) and "final job" (the kernel) can agree.  Multi-job outputs
#: and the banner-first legacy layout are characterised in the divergences file.
SINGLE_JOB = [
    name
    for name in OUT_FIXTURES
    if "multi_job" not in name
    and "concatenated" not in name
    and name != "orca_freq_legacy_block.out"
]
ENERGY_CORPUS = [
    ("convergence_not_converged", L.CONVERGENCE_NOT_CONVERGED),
    ("convergence_maxiter", L.CONVERGENCE_MAXITER),
    ("convergence_converged", L.CONVERGENCE_CONVERGED),
    ("benign_gradient_warning", L.CONVERGENCE_BENIGN_GRADIENT_WARNING),
    ("soscf_recovery", L.CONVERGENCE_SOSCF_RECOVERY),
    ("gradient_degradation", L.CONVERGENCE_GRADIENT_DEGRADATION),
    ("executor_energy", L.EXECUTOR_ENERGY),
    ("executor_banner_only", L.EXECUTOR_BANNER_ONLY),
    ("recheck_running", L.RECHECK_RUNNING),
    ("irc_out", L.IRC_OUT),
    ("flow_out", L.FLOW_OUT),
    *[(name, fixture_text(name)) for name in SINGLE_JOB],
]


# -- energy -------------------------------------------------------------------


@pytest.mark.parametrize(("label", "text"), ENERGY_CORPUS, ids=[item[0] for item in ENERGY_CORPUS])
def test_last_scf_energy(tmp_path, label, text):
    path = tmp(tmp_path, f"{label}.out", text)
    legacy = L.legacy_executor.last_scf_energy(path)
    result = k.final_single_point_energy(text)
    assert same_float(legacy, result.value), label
    assert result.source_sha256 == k.source_sha256(path.read_bytes())


def test_last_scf_energy_none_path():
    assert L.legacy_executor.last_scf_energy(None) is None
    assert L.legacy_executor.last_scf_energy(Path("does-not-exist.out")) is None


@pytest.mark.parametrize(
    ("label", "text"),
    [item for item in ENERGY_CORPUS if "converged!" not in item[1]],
    ids=[item[0] for item in ENERGY_CORPUS if "converged!" not in item[1]],
)
def test_engine_read_orca_final_energy(tmp_path, label, text):
    """The second legacy energy reader (line based); equal except for the flagged case."""

    path = tmp(tmp_path, f"{label}.out", text)
    legacy = L.legacy_engine.RefinementEngine._read_orca_final_energy(path)
    assert same_float(legacy, k.final_single_point_energy(text).value), label


def test_legacy_final_energy_re_is_the_kernel_pattern():
    """The kernel keeps the regular expression of the symbol named by the runbook."""

    assert L.legacy_executor._FINAL_ENERGY_RE.pattern == kernel_energy._FINAL_ENERGY_RE.pattern


# -- termination --------------------------------------------------------------


@pytest.mark.parametrize("name", SINGLE_JOB)
def test_normal_termination(tmp_path, name):
    text = fixture_text(name)
    path = tmp(tmp_path, name, text)
    legacy_flag = L.legacy_classifier.has_normal_termination(text)
    legacy_execution = L.legacy_executor.terminated_normally(SimpleNamespace(status="failed"), path)
    result = k.termination_evidence(text).value
    assert legacy_flag == (result.kind == "orca_terminated_normally"), name
    assert legacy_execution == (result.state == "normal"), name


def test_legacy_terminated_normally_without_a_file_is_not_text_evidence():
    """The legacy execution helper also trusts ``status``; the kernel has no such input."""

    assert L.legacy_executor.terminated_normally(SimpleNamespace(status="complete"), None) is True
    assert L.legacy_executor.terminated_normally(SimpleNamespace(status="failed"), None) is False
    assert L.legacy_executor.terminated_normally(SimpleNamespace(status="complete", timed_out=True), None) is False


# -- program version ----------------------------------------------------------


@pytest.mark.parametrize("name", SINGLE_JOB)
def test_program_version(tmp_path, name):
    path = tmp(tmp_path, name, fixture_text(name))
    assert L.legacy_orca.extract_orca_version_from_output(path) == k.program_version(path.read_bytes()).value, name


# -- coordinates --------------------------------------------------------------


@pytest.mark.parametrize("name", ["orca_sp_water.out", "orca_optts_freq_water.out", "orca_opt_maxiter.out", "orca_multi_job.out", "orca_truncated_opt.out", "orca_truncated_after_energy.out", "orca_abnormal.out"])
def test_last_coordinate_block(tmp_path, name):
    path = tmp(tmp_path, name, fixture_text(name))
    interface = L.legacy_interface()
    legacy = interface._extract_orca_coordinates_from_out(path, None)
    result = k.final_coordinates(path.read_bytes())
    if legacy is None:
        assert result.value is None, name
    else:
        assert np.array_equal(legacy, result.value), name
        assert legacy.dtype == result.value.dtype == np.float64


def test_coordinate_line_reader():
    lines = ["  O      0.000000    0.000000    0.117300", "  H      0.000000    0.757200   -0.469200", "garbage", "1 C 0.1 0.2 0.3"]
    assert np.array_equal(L.legacy_orca._parse_orca_angstrom_lines(lines), lines_to_array(lines))
    assert L.legacy_orca._parse_orca_angstrom_lines(["x"]) is None and lines_to_array(["x"]) is None


def test_geometry_xyz_text_matches_the_legacy_renderer(tmp_path):
    path = tmp(tmp_path, "sp.out", fixture_text("orca_sp_water.out"))
    legacy_text = L.legacy_orca.extract_last_orca_geometry_xyz_text(path, None)
    coords = k.final_coordinates(path.read_bytes()).value
    assert legacy_text == L.legacy_orca._orca_xyz_text_from_coords(coords, None)


# -- frequencies --------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "text"),
    [
        ("legacy_block", L.FREQUENCY_BLOCK),
        ("ts_fixture", fixture_text("orca_optts_freq_water.out")),
        ("sp_fixture", fixture_text("orca_sp_water.out")),
        ("truncated", fixture_text("orca_truncated_opt.out")),
        ("empty_section", "VIBRATIONAL FREQUENCIES\n****ORCA TERMINATED NORMALLY****\n"),
    ],
)
def test_vibrational_frequencies(tmp_path, label, text):
    path = tmp(tmp_path, f"{label}.out", text)
    legacy = L.legacy_interface()._extract_frequencies_from_output(path)
    result = k.vibrational_frequencies(text)
    if legacy is None:
        assert result.value is None, label
    else:
        assert np.array_equal(legacy, result.value) and legacy.dtype == result.value.dtype, label


# -- normal modes -------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "text"),
    [
        ("rescue_layout", L.displacement_block([-150.0, 120.0, 250.0])),
        ("all_real", L.displacement_block([50.0, 120.0])),
        ("ts_fixture", fixture_text("orca_optts_freq_water.out")),
        ("no_section", fixture_text("orca_sp_water.out")),
    ],
)
def test_displacement_vectors(label, text):
    legacy = L.legacy_orca._parse_orca_displacement_vectors(text)
    result = k.parse_displacement_vectors(text)
    if not legacy:
        assert result.value in (None, {}), label
    else:
        assert sorted(legacy) == sorted(result.value), label
        for key in legacy:
            assert np.array_equal(legacy[key], result.value[key]), (label, key)


@pytest.mark.parametrize(
    ("label", "text", "symbols", "mass"),
    [
        ("h2_seven", L.ORCA6_HEADER + L.orca6_body(list(range(7)), 6), ["H", "H"], None),
        ("ch_one", L.ORCA6_HEADER + L.orca6_body([0], 6), ["C", "H"], None),
        ("unknown_symbol", L.ORCA6_HEADER + L.orca6_body([0], 6), ["Xx"], k.LEGACY_UNKNOWN_ELEMENT_MASS),
    ],
)
def test_orca6_normal_mode_vectors(label, text, symbols, mass):
    legacy = L.legacy_orca.parse_orca6_normal_mode_vectors(text, symbols)
    result = k.parse_orca6_normal_mode_vectors(text, symbols, unknown_element_mass=mass)
    if not legacy:
        assert result.value in (None, {}), label
        return
    assert sorted(legacy) == sorted(result.value), label
    for key in legacy:
        assert np.array_equal(legacy[key], result.value[key]), (label, key)


@pytest.mark.parametrize(
    ("name", "n_atoms"),
    [
        ("orca6_normal_modes_h2.out", 2),
        ("orca6_normal_modes_h2_six.out", 2),
        ("orca_optts_freq_water.out", 3),
        ("orca_sp_water.out", 3),
    ],
)
def test_executor_parse_normal_modes(tmp_path, name, n_atoms):
    path = tmp(tmp_path, name, fixture_text(name))
    legacy = L.legacy_executor._parse_normal_modes(path, n_atoms)
    result = k.parse_mass_weighted_normal_modes(path.read_bytes(), n_atoms)
    if not legacy:
        assert result.value is None, name
    else:
        assert legacy == {key: list(value) for key, value in result.value.items()}, name


@pytest.mark.parametrize(
    ("array", "symbols", "mass"),
    [
        (np.asarray([[1.0, 0.0, 0.0], [0.0, 0.0, 0.0]]), ["C", "H"], None),
        (np.asarray([[1.0, 0.0, 0.0]]), ["Xx"], k.LEGACY_UNKNOWN_ELEMENT_MASS),
        (np.asarray([[1.0, 0.0, 0.0], [0.0, 0.0, 0.0]]), ["C"], None),
        (np.zeros((2, 3)), ["C", "H"], None),
    ],
)
def test_demass_weight_mode_vectors(array, symbols, mass):
    legacy = L.legacy_engine.RefinementEngine._demass_weight_mode_vectors(array, symbols)
    result = k.demass_weight_mode_vectors(array, symbols, unknown_element_mass=mass)
    if legacy is None:
        assert result is None
    else:
        assert np.array_equal(legacy, result)
    assert L.legacy_orca._ELEMENT_MASS == k.ELEMENT_MASS


# -- Hessian ------------------------------------------------------------------

HESS_CORPUS = ["water.hess", "water_zero_modes.hess", "water_bad_hessian_dim.hess", "legacy_vibr_only.hess", "mock_hess.txt"]


@pytest.mark.parametrize("name", HESS_CORPUS)
def test_hessian_vibrations(tmp_path, name):
    path = tmp(tmp_path, name, fixture_bytes(name))
    legacy_frequencies, legacy_matrix = L.legacy_engine.RefinementEngine._parse_orca_hessian_vibrations(path)
    result = k.parse_hessian(path.read_bytes())
    if result.value is None:
        assert legacy_frequencies == [] and legacy_matrix is None, name
        return
    assert tuple(legacy_frequencies) == result.value.frequencies_cm1, name
    if legacy_matrix is None:
        assert result.value.normal_modes is None, name
    else:
        assert np.array_equal(legacy_matrix, result.value.normal_modes), name


@pytest.mark.parametrize("name", HESS_CORPUS)
def test_recover_normal_modes(name):
    content = fixture_text(name)
    legacy = L.legacy_engine.RefinementEngine._recover_normal_modes_from_hessian_section(content)
    result = k.recover_normal_modes(content)
    if legacy is None:
        assert result.value is None, name
    else:
        assert np.array_equal(legacy, result.value), name


# -- XYZ frames and IRC -------------------------------------------------------

XYZ_CORPUS = [
    "ts_irc_deadbeef_IRC_F.xyz",
    "ts_irc_deadbeef_IRC_B.xyz",
    "ts_irc_deadbeef_IRC_F_trj.xyz",
    "ts_irc_deadbeef_IRC_B_trj.xyz",
    "ts_irc_deadbeef_IRC_Full_trj.xyz",
    "ts_water.xyz",
]


@pytest.mark.parametrize("name", XYZ_CORPUS)
def test_last_xyz_frame_text(tmp_path, name):
    path = tmp(tmp_path, name, fixture_bytes(name))
    assert L.legacy_orca._extract_last_xyz_frame_text(path) == k.last_xyz_frame(path.read_bytes()).value, name


@pytest.mark.parametrize("name", XYZ_CORPUS + ["ts_irc_deadbeef_IRC_F_trj_truncated.xyz"])
def test_count_xyz_frames(tmp_path, name):
    path = tmp(tmp_path, name, fixture_bytes(name))
    assert L.legacy_executor._count_xyz_frames(path) == k.count_xyz_frames(path.read_bytes()).value, name


@pytest.mark.parametrize("name", ["ts_water.xyz", "ts_irc_deadbeef_IRC_F.xyz"])
def test_read_xyz(tmp_path, name):
    path = tmp(tmp_path, name, fixture_bytes(name))
    symbols, coords = L.legacy_executor._read_xyz(path)
    frame = k.parse_xyz_frame(path.read_bytes()).value
    assert symbols == list(frame.symbols)
    assert [tuple(row) for row in frame.coords.tolist()] == [tuple(row) for row in coords]


NAMES = [
    "ts_irc_deadbeef_IRC_F.xyz", "ts_irc_deadbeef_IRC_B.xyz", "ts_irc_deadbeef_IRC_F_trj.xyz",
    "ts_irc_deadbeef_IRC_B_trj.xyz", "ts_irc_deadbeef_IRC_Full_trj.xyz", "irc_forward_path.xyz",
    "irc_backward_path.xyz", "ts_irc_deadbeef.xyz", "job_IRC_Fwd_Traj.xyz", "job_IRC_Bwd_Traj.xyz",
    "other_irc_aaaaaaaa_IRC_F.xyz",
]


@pytest.mark.parametrize("name", NAMES)
def test_irc_direction_and_trajectory_kinds(name):
    path = Path(name)
    assert L.legacy_orca._irc_direction_for_filename(path) == k.irc_direction_for_filename(name)
    assert L.legacy_orca._is_irc_full_trajectory(path) == k.is_irc_full_trajectory_name(name)
    assert L.legacy_orca._is_irc_trajectory(path) == k.is_irc_trajectory_name(name)


@pytest.mark.parametrize("name", ["ts_irc_deadbeef_IRC_F_trj.xyz", "ts_irc_deadbeef_IRC_B_trj.xyz", "ts_irc_deadbeef_IRC_Full_trj.xyz", "ts_irc_deadbeef_IRC_F.xyz", "ts_irc_deadbeef_IRC_F_trj_truncated.xyz"])
def test_irc_trajectory_file(tmp_path, name):
    path = tmp(tmp_path, name, fixture_bytes(name))
    legacy = L.legacy_irc.parse_irc_trajectory_file(path)
    result = k.parse_irc_trajectory(path.read_bytes(), filename=name).value
    assert legacy is not None and result.direction == legacy.direction
    assert len(legacy.frames) == len(result.frames)
    for old, new in zip(legacy.frames, result.frames):
        assert [tuple(row) for row in new.coords.tolist()] == list(old.coords)
        assert same_float(old.energy_hartree, new.energy_hartree)
        assert old.frame_index == new.index


@pytest.mark.parametrize("comment", ["Energy -76.32325481", "E_h=-100.5", "Energy=-12.5 rest", "no energy", "1 2 3"])
def test_energy_from_comment(comment):
    text = f"1\n{comment}\nH 0.00000000 0.00000000 0.00000000\n"
    legacy = L.legacy_irc._energy_from_comment(comment)
    result = k.parse_irc_trajectory(text)
    if result.value is None:
        assert legacy is None
    else:
        assert same_float(legacy, result.value.frames[0].energy_hartree)


# -- relaxed scan -------------------------------------------------------------


@pytest.mark.parametrize("text", [L.SCAN_LEDGER, fixture_text("scan.relaxscanact.dat"), fixture_text("scan_failed_point.relaxscanact.dat"), "The Calculated Surface using the 'Actual' Hessian\n\n1.50 1.55 -100.00000000\n1.80 1.85 **********\n"])
def test_relaxed_scan_energy_ledger(tmp_path, text):
    path = tmp(tmp_path, "scan.relaxscanact.dat", text)
    legacy = L.legacy_orca.ORCAInterface._parse_relaxed_scan_energy_ledger(path, coordinate_count=2)
    result = k.parse_relaxed_scan_energy_ledger(text, coordinate_count=2)
    if not legacy:
        assert result.value is None
    else:
        assert legacy == list(result.value)


# -- optimization cycles ------------------------------------------------------


@pytest.mark.parametrize("text", [L.monitor_cycles(16), L.MONITOR_ELLIPSIS_LAYOUT, fixture_text("orca_optts_freq_water.out"), fixture_text("orca_opt_maxiter.out"), fixture_text("orca_sp_water.out")])
def test_parse_optimization_cycles(text):
    legacy = L.legacy_monitor.parse_orca_optimization_cycles(text)
    result = k.parse_optimization_cycles(text)
    if not legacy:
        assert result.value is None
    else:
        assert legacy == [record.as_dict() for record in result.value]


# -- thermochemistry ----------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [L.FREQUENCY_BLOCK, fixture_text("orca_optts_freq_water.out"), fixture_text("orca_thermo_247.out"), fixture_text("orca_sp_water.out"), fixture_text("orca_thermo_kcal.out")],
)
def test_orca_thermochemistry(tmp_path, text):
    path = tmp(tmp_path, "freq.out", text)
    legacy = L.legacy_qc_jobs._orca_thermochemistry(path)
    result = k.parse_thermochemistry(text, k.LEGACY_XTB_ENSO_PROTOCOL)
    if result.value is None:
        assert all(value is None for value in legacy.values()), text[:40]
    else:
        values = result.value
        assert legacy == {
            "zero_point_energy_hartree": values.zero_point_energy_hartree,
            "thermal_energy_hartree": values.thermal_energy_hartree,
            "enthalpy_hartree": values.enthalpy_hartree,
            "gibbs_free_energy_hartree": values.gibbs_free_energy_hartree,
            "gibbs_correction_hartree": values.gibbs_correction_hartree,
        }


def test_orca_thermochemistry_none_path():
    legacy = L.legacy_qc_jobs._orca_thermochemistry(None)
    assert set(legacy) == {
        "zero_point_energy_hartree", "thermal_energy_hartree", "enthalpy_hartree",
        "gibbs_free_energy_hartree", "gibbs_correction_hartree",
    } and all(value is None for value in legacy.values())


ENSEMBLE_CASES = [
    ([-100.0, -100.0], 298.15, None),
    ([-100.0], 298.15, None),
    ([-100.0, -99.999], 298.15, None),
    ([-100.0], 298.15, [2]),
    ([-100.0, -100.5], 247.55, None),
    ([-391.1, -391.08, -391.2, -391.05], 247.55, [1, 3, 1, 2]),
]


@pytest.mark.parametrize(("free_energies", "temperature", "degeneracies"), ENSEMBLE_CASES)
def test_ensemble_thermodynamics(free_energies, temperature, degeneracies):
    legacy = L.legacy_ensemble.calculate_ensemble_thermodynamics(free_energies, temperature, degeneracies)
    protocol = k.ThermoProtocol(
        temperature_k=temperature, standard_state="1 atm", qrrho_frequency_cutoff_cm1=None,
        imaginary_frequency_threshold_cm1=-10.0, label="test",
    )
    result = k.ensemble_thermodynamics([k.hartree(value) for value in free_energies], protocol, degeneracies=degeneracies)
    for name in (
        "temperature_k", "relative_free_energies_kcal", "relative_partition_weights",
        "boltzmann_populations", "partition_function_relative",
        "conformational_free_energy_correction_kcal", "reference_free_energy_hartree",
        "ensemble_free_energy_hartree",
    ):
        old, new = getattr(legacy, name), getattr(result, name)
        if isinstance(old, tuple):
            assert [float(value).hex() for value in old] == [float(value).hex() for value in new], name
        else:
            assert float(old).hex() == float(new).hex(), name


# -- composite thermochemistry (numeric core of the engine method) -----------


def test_composite_thermochemistry_matches_the_engine_method():
    engine = object.__new__(L.legacy_engine.RefinementEngine)
    engine.config = {}
    engine.profile = SimpleNamespace(
        geometry_method="B97-3c", geometry_basis="", geometry_aux_basis="",
        frequency_method="B97-3c", frequency_basis="", sp_method="r2SCAN-3c", sp_basis="", sp_aux_basis="",
        temperature_k=247.55, standard_state="1M", qrrho=True, ensemble_correction_source="s1",
    )
    for ensemble_gibbs, ensemble_enthalpy in ((-0.02, -0.01), (0.0, 0.0), (-0.3, -0.25)):
        request = SimpleNamespace(
            s1_ensemble_thermodynamics={
                "ensemble_thermochemistry_correction_hartree": ensemble_gibbs,
                "ensemble_enthalpy_correction_hartree": ensemble_enthalpy,
                "ensemble_correction_id": "s1-test-correction",
            },
            ensemble_thermochemistry_correction_hartree=ensemble_gibbs,
        )
        outcome = SimpleNamespace(
            sp_status="complete", sp_energy_hartree=-200.0, canonical_frequency_status="complete",
            canonical_frequency_energy_hartree=-100.0, canonical_enthalpy_hartree=-99.6,
            canonical_gibbs_free_energy_hartree=-99.5,
        )
        legacy = engine._compute_composite_thermochemistry(
            request, outcome, freq_geometry_hash=None, sp_geometry_hash=None
        )
        result = k.composite_thermochemistry(
            electronic_energy=k.hartree(-200.0), frequency_energy=k.hartree(-100.0),
            frequency_enthalpy=k.hartree(-99.6), frequency_gibbs=k.hartree(-99.5),
            ensemble_gibbs=k.hartree(ensemble_gibbs), ensemble_enthalpy=k.hartree(ensemble_enthalpy),
            protocol=k.LEGACY_REFINEMENT_PROTOCOL,
        )
        assert legacy["gibbs_free_energy_hartree"].hex() == result.gibbs_free_energy_hartree.hex()
        assert legacy["enthalpy_hartree"].hex() == result.enthalpy_hartree.hex()
        assert legacy["temperature_K"] == k.LEGACY_REFINEMENT_PROTOCOL.temperature_k
        assert legacy["standard_state"] == k.LEGACY_REFINEMENT_PROTOCOL.standard_state
