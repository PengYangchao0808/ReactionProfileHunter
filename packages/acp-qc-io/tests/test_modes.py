"""Normal-mode vectors: ORCA 5 displacements, ORCA 6 modes, mass handling."""

from __future__ import annotations

import numpy as np
import pytest

from acp_qc_io.modes import (
    ELEMENT_MASS,
    LEGACY_UNKNOWN_ELEMENT_MASS,
    UnknownElementError,
    demass_weight_mode_vectors,
    element_masses,
    parse_displacement_vectors,
    parse_mass_weighted_normal_modes,
    parse_orca6_normal_mode_vectors,
)

from qc_io_helpers import fixture_bytes, fixture_text

NORMAL = "****ORCA TERMINATED NORMALLY****\n"


def displacement_text(modes) -> str:
    blocks = []
    for number, (freq, rows) in enumerate(modes):
        block = [f"Mode:   {number}", f"Freq:   {freq:.2f} cm**-1 (imaginary mode)", "        dx          dy          dz"]
        block += [f"Atom {index}:  {dx:>9.6f}   {dy:>9.6f}   {dz:>9.6f}" for index, (dx, dy, dz) in enumerate(rows)]
        blocks.append("\n".join(block))
    return "CARTESIAN DISPLACEMENTS\n-----------------------\n" + "\n".join(blocks) + "\n"


TWO_IMAGINARY = displacement_text(
    [
        (-80.00, [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0)]),
        (-30.00, [(0.0, 1.0, 0.0), (0.0, -1.0, 0.0)]),
    ]
)


# -- ORCA 5 CARTESIAN DISPLACEMENTS ------------------------------------------


def test_imaginary_displacement_vectors_are_keyed_by_ordinal():
    result = parse_displacement_vectors(TWO_IMAGINARY + NORMAL)
    assert result.parse_state == "complete"
    assert sorted(result.value) == [0, 1]
    assert result.value[0].shape == (2, 3)
    assert np.array_equal(result.value[0], np.array([[1.0, 0.0, 0.0], [-1.0, 0.0, 0.0]]))
    assert np.array_equal(result.value[1], np.array([[0.0, 1.0, 0.0], [0.0, -1.0, 0.0]]))


def test_only_imaginary_modes_are_collected():
    text = displacement_text([(-80.00, [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0)]), (1200.00, [(0.0, 1.0, 0.0), (0.0, -1.0, 0.0)])])
    result = parse_displacement_vectors(text + NORMAL)
    assert sorted(result.value) == [0]


def test_ts_fixture_displacement(fixture_bytes):
    result = parse_displacement_vectors(fixture_bytes("orca_optts_freq_water.out"))
    assert result.parse_state == "complete" and sorted(result.value) == [0]
    assert np.array_equal(
        result.value[0],
        np.array([[0.0, -0.452861, 0.331142], [0.0, 0.507824, -0.586647], [0.0, -0.401383, -0.550870]]),
    )


def test_all_frequencies_real_is_a_complete_empty_mapping():
    text = displacement_text([(1200.00, [(1.0, 0.0, 0.0), (-1.0, 0.0, 0.0)])]) + NORMAL
    result = parse_displacement_vectors(text)
    assert result.parse_state == "complete" and result.value == {}


def test_missing_displacement_section_is_not_an_empty_mapping(fixture_bytes, codes):
    """``{}`` from the legacy reader meant both "no imaginary mode" and "no section"."""

    result = parse_displacement_vectors(fixture_bytes("orca_sp_water.out"))
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MISSING_DISPLACEMENT_SECTION"}


def test_displacement_section_cut_off(codes):
    """An imaginary-mode block without displacement vectors is not "no imaginary mode"."""

    text = (
        "CARTESIAN DISPLACEMENTS\n-----------------------\n\n"
        "Mode:   0\nFreq:   -80.00 cm**-1 (imaginary mode)\n        dx          dy"
    )
    result = parse_displacement_vectors(text)
    assert result.parse_state == "partial" and result.value == {}
    assert "NORMAL_MODES_INCOMPLETE" in codes(result)


# -- ORCA 6 NORMAL MODES -----------------------------------------------------


def test_orca6_modes_are_deweighted_and_renormalised(fixture_bytes):
    result = parse_orca6_normal_mode_vectors(fixture_bytes("orca6_normal_modes_h2.out"), ["H", "H"])
    assert result.parse_state == "complete"
    assert sorted(result.value) == list(range(7))
    for vector in result.value.values():
        assert vector.shape == (2, 3)
        assert np.linalg.norm(vector) == pytest.approx(1.0)
        assert np.allclose(vector, 1.0 / np.sqrt(6.0))


def test_orca6_deweights_by_sqrt_mass():
    header = fixture_text("orca6_normal_modes_h2.out").split("          0")[0]
    body = "          0\n" + "".join(f"{row:>7}" + f"{0.25:>11.6f}\n" for row in range(6))
    result = parse_orca6_normal_mode_vectors(header + body + NORMAL, ["C", "H"])
    vector = result.value[0]
    ratio = np.linalg.norm(vector[0]) / np.linalg.norm(vector[1])
    assert ratio == pytest.approx(np.sqrt(12.011 / 1.008), rel=1e-3)


def test_orca6_mismatched_row_count_is_failed(fixture_bytes, codes):
    result = parse_orca6_normal_mode_vectors(fixture_bytes("orca6_normal_modes_h2_six.out"), ["H", "H", "H"])
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"NORMAL_MODES_INCOMPLETE"}


def test_orca6_missing_title(fixture_bytes, codes):
    result = parse_orca6_normal_mode_vectors(fixture_bytes("orca_sp_water.out"), ["O", "H", "H"])
    assert result.parse_state == "failed" and codes(result) == {"MISSING_NORMAL_MODES_SECTION"}


def test_unknown_element_mass_is_an_error_unless_stated():
    with pytest.raises(UnknownElementError, match="Xx"):
        element_masses(["Xx"])
    with pytest.raises(UnknownElementError, match="Mn"):
        element_masses(["Mn"])  # a real element the legacy table does not hold
    assert element_masses(["Xx"], unknown_element_mass=LEGACY_UNKNOWN_ELEMENT_MASS) == [12.011]
    assert element_masses([" h ", "CL"]) == [1.008, 35.453]
    assert len(ELEMENT_MASS) == 25


# -- ORCA 6 NORMAL MODES kept mass-weighted (legacy executor parser) ---------


def test_mass_weighted_modes_six_mode_block(fixture_bytes):
    result = parse_mass_weighted_normal_modes(fixture_bytes("orca6_normal_modes_h2_six.out"), 2)
    assert result.parse_state == "complete"
    assert sorted(result.value) == list(range(6))
    assert result.value[3] == [0.25] * 6


def test_mass_weighted_modes_block_with_fewer_than_six_modes_is_reported(fixture_bytes, codes):
    """The legacy loop silently drops the last block when 3N is not a multiple of 6."""

    result = parse_mass_weighted_normal_modes(fixture_bytes("orca6_normal_modes_h2.out"), 2)
    assert result.parse_state == "partial"
    assert sorted(result.value) == list(range(6))  # mode 6 is missing
    assert codes(result) == {"NORMAL_MODES_INCOMPLETE"}


def test_mass_weighted_modes_water_ts(fixture_bytes, codes):
    result = parse_mass_weighted_normal_modes(fixture_bytes("orca_optts_freq_water.out"), 3)
    assert result.parse_state == "partial" and sorted(result.value) == list(range(6))
    assert result.value[0] == [0.0, -0.452861, 0.331142, 0.0, 0.507824, -0.586647, 0.0, -0.401383, -0.550870]
    assert "NORMAL_MODES_INCOMPLETE" in codes(result)


def test_mass_weighted_modes_wrong_atom_count(fixture_bytes, codes):
    result = parse_mass_weighted_normal_modes(fixture_bytes("orca6_normal_modes_h2_six.out"), 3)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"NORMAL_MODES_INCOMPLETE"}


def test_mass_weighted_modes_missing_title(codes):
    result = parse_mass_weighted_normal_modes("SCF ITERATIONS\n" + NORMAL, 2)
    assert result.parse_state == "failed" and codes(result) == {"MISSING_NORMAL_MODES_SECTION"}


@pytest.mark.parametrize("n_atoms", [0, -1, 2.0, True])
def test_mass_weighted_modes_need_a_positive_atom_count(fixture_bytes, n_atoms):
    with pytest.raises(ValueError):
        parse_mass_weighted_normal_modes(fixture_bytes("orca6_normal_modes_h2.out"), n_atoms)


# -- mass deweighting (legacy engine helper) ---------------------------------


def test_demass_weight_normalises():
    deweighted = demass_weight_mode_vectors(np.asarray([[1.0, 0.0, 0.0], [0.0, 0.0, 0.0]]), ["C", "H"])
    assert deweighted is not None
    assert np.linalg.norm(deweighted) == pytest.approx(1.0) and deweighted.shape == (2, 3)


def test_demass_weight_shape_mismatch_is_none():
    assert demass_weight_mode_vectors(np.asarray([[1.0, 0.0, 0.0], [0.0, 0.0, 0.0]]), ["C"]) is None
    assert demass_weight_mode_vectors(np.zeros((2, 3)), ["C", "H"]) is None


def test_demass_weight_unknown_symbol():
    displacements = np.asarray([[1.0, 0.0, 0.0]])
    with pytest.raises(UnknownElementError):
        demass_weight_mode_vectors(displacements, ["Xx"])
    legacy = demass_weight_mode_vectors(
        displacements, ["Xx"], unknown_element_mass=LEGACY_UNKNOWN_ELEMENT_MASS
    )
    assert legacy is not None and legacy.shape == (1, 3)


def test_empty_input():
    for parser in (parse_displacement_vectors,):
        assert parser(b"").parse_state == "failed"
    assert parse_orca6_normal_mode_vectors(b"", ["H"]).parse_state == "failed"
    assert parse_mass_weighted_normal_modes("", 1).parse_state == "failed"
