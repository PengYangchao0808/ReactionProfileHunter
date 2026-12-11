"""Hessian file sections: frequencies, modes, atoms, force constants."""

from __future__ import annotations

import numpy as np
import pytest

import acp_qc_io as k
from acp_qc_io.hessian import parse_hessian, recover_normal_modes

from qc_io_helpers import fixture_bytes, fixture_text

WATER_FREQUENCIES = (0.21, 0.30, 0.37, 0.41, 0.45, 0.52, 3656.79, 3755.72, 1594.80)


def test_water_hessian_is_read_completely(fixture_bytes, codes):
    result = parse_hessian(fixture_bytes("water.hess"))
    assert result.parse_state == "complete" and codes(result) == set()
    data = result.value
    assert data.frequencies_cm1 == WATER_FREQUENCIES
    assert data.mode_source == "normal_modes_section"
    assert np.array_equal(data.normal_modes, np.eye(9))
    assert np.array_equal(data.atoms, np.array([[8.0, 15.999], [1.0, 1.008], [1.0, 1.008]]))
    assert data.hessian.shape == (9, 9)
    assert np.array_equal(data.hessian, data.hessian.T)
    assert data.hessian[0, 0] == 0.576018
    assert data.hessian[0, 3] == data.hessian[3, 0] == -0.288009
    assert data.hessian[8, 8] == 0.044575


def test_zero_mode_block_is_recovered_from_the_hessian(fixture_bytes, codes):
    result = parse_hessian(fixture_bytes("water_zero_modes.hess"))
    assert result.parse_state == "complete"
    assert result.value.mode_source == "recovered_from_hessian"
    assert codes(result) == {"NORMAL_MODES_RECOVERED"}
    assert [item.severity for item in result.diagnostics] == ["warning"]
    assert result.value.frequencies_cm1 == WATER_FREQUENCIES
    # the same numbers as the direct recovery function
    direct = recover_normal_modes(fixture_bytes("water_zero_modes.hess")).value
    assert np.array_equal(result.value.normal_modes, direct)


def test_recovered_modes_are_orthonormal_eigenvectors(fixture_bytes):
    """Column i belongs to eigenvalue i (ascending) of the mass-weighted Hessian."""

    data = parse_hessian(fixture_bytes("water_zero_modes.hess")).value
    modes = data.normal_modes
    assert modes.shape == (9, 9)
    assert np.allclose(modes.T @ modes, np.eye(9), atol=1e-10)
    masses = np.repeat(data.atoms[:, 1], 3)
    inv_sqrt = 1.0 / np.sqrt(masses)
    mass_weighted = data.hessian * inv_sqrt[:, None] * inv_sqrt[None, :]
    eigenvalues = np.array([modes[:, i] @ mass_weighted @ modes[:, i] for i in range(9)])
    assert np.all(np.diff(eigenvalues) >= -1e-12)  # ascending
    residual = mass_weighted @ modes - modes * eigenvalues[None, :]
    assert np.abs(residual).max() < 1e-9


def test_legacy_consumer_path_imaginary_mode_of_the_ts(fixture_bytes):
    """``mode_matrix[:, mode_index].reshape(-1, 3)`` then deweight, as the engine does."""

    data = parse_hessian(fixture_bytes("water.hess")).value
    mode_index = [index for index, value in enumerate(data.frequencies_cm1) if value < 0.0]
    assert mode_index == []  # water.hess is a minimum: no column is selected
    displacement = data.normal_modes[:, 6].reshape((-1, 3))
    deweighted = k.demass_weight_mode_vectors(displacement, ["O", "H", "H"])
    assert deweighted is not None and np.linalg.norm(deweighted) == pytest.approx(1.0)


def test_not_a_hessian_file(fixture_bytes, codes):
    for name in ("mock_hess.txt", "legacy_vibr_only.hess"):
        result = parse_hessian(fixture_bytes(name))
        assert result.parse_state == "failed" and result.value is None, name
        assert "MISSING_HESSIAN_SECTION" in codes(result), name


def test_hessian_dimension_mismatch_against_the_atom_count(fixture_bytes, codes):
    """``$atoms`` says 3 atoms but ``$hessian`` declares 6 rows."""

    result = parse_hessian(fixture_bytes("water_bad_hessian_dim.hess"))
    assert result.parse_state == "partial"
    assert "HESSIAN_DIMENSION_MISMATCH" in codes(result)
    assert result.value is not None
    assert result.value.hessian is None  # the inconsistent piece is not handed out
    assert result.value.frequencies_cm1 == WATER_FREQUENCIES
    recovery = recover_normal_modes(fixture_bytes("water_bad_hessian_dim.hess"))
    assert recovery.parse_state == "failed" and recovery.value is None
    assert codes(recovery) == {"HESSIAN_DIMENSION_MISMATCH"}


def test_mode_matrix_shape_is_checked(fixture_bytes, codes):
    """Nine frequencies but a 9 x 5 mode matrix: no mode is handed out."""

    text = fixture_text("water.hess").replace("$normal_modes\n9 9", "$normal_modes\n9 5")
    result = parse_hessian(text.encode("utf-8"))
    assert result.parse_state == "partial" and "HESSIAN_DIMENSION_MISMATCH" in codes(result)
    assert result.value.normal_modes is None and result.value.mode_source == "unavailable"
    assert result.value.frequencies_cm1 == WATER_FREQUENCIES


def test_file_for_another_molecule(fixture_bytes, codes):
    result = parse_hessian(fixture_bytes("water.hess"), expected_atoms=2)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"ATOM_COUNT_MISMATCH"}
    assert parse_hessian(fixture_bytes("water.hess"), expected_atoms=3).parse_state == "complete"


def test_missing_mode_section(fixture_bytes, codes):
    text = fixture_text("water.hess").split("$normal_modes")[0]
    result = parse_hessian(text.encode("utf-8"))
    assert result.parse_state == "partial" and "MISSING_NORMAL_MODES_SECTION" in codes(result)
    assert result.value.normal_modes is None and result.value.hessian is not None


def test_empty_input(codes):
    for parser in (parse_hessian, recover_normal_modes):
        result = parser(b"")
        assert result.parse_state == "failed" and codes(result) == {"EMPTY_INPUT"}


def test_data_files_do_not_ask_for_a_termination_record(fixture_bytes):
    """A ``.hess`` file is not an output stream: termination does not apply."""

    result = parse_hessian(fixture_bytes("water.hess"))
    assert result.termination.kind == "not_applicable"
    assert result.diagnostics == ()
