"""Unit tests: CODATA 2018 constants, legacy values, conversions (known values + round trips)."""

from __future__ import annotations

import math

import pytest

from acp_chem_core import units

# CODATA 2018 primary constants used to derive the known values independently.
AVOGADRO = 6.02214076e23          # exact (SI 2019)
HARTREE_J = 4.3597447222071e-18   # E_h
THERMOCHEMICAL_KCAL_J = 4184.0    # exact (thermochemical calorie)
GAS_CONSTANT_J = 8.31446261815324


def test_constants_carry_a_fixed_named_codata_version():
    assert units.CODATA_YEAR == 2018
    assert "CODATA 2018" in units.CODATA_SOURCE
    assert "physics.nist.gov" in units.CODATA_SOURCE


def test_authoritative_values_equal_the_existing_rph_literals():
    # Verbatim values of rph_core/utils/constants.py ("CODATA 2018 recommended values").
    assert units.HARTREE_TO_EV == 27.211386245988
    assert units.HARTREE_TO_KCAL == 627.5094740631
    assert units.BOHR_TO_ANGSTROM == 0.529177210903
    assert units.R_KCAL_MOL_K == 1.987204258e-3
    assert units.R_J_MOL_K == 8.314462618
    assert units.DEFAULT_TEMPERATURE_K == 298.15


@pytest.mark.parametrize(
    "constant, derived",
    [
        (units.HARTREE_TO_KCAL, HARTREE_J * AVOGADRO / THERMOCHEMICAL_KCAL_J),
        (units.BOHR_TO_ANGSTROM, 1.0 / 1.8897261246257702),  # bohr radius in Angstrom
        (units.R_KCAL_MOL_K_FULL_PRECISION, GAS_CONSTANT_J / THERMOCHEMICAL_KCAL_J),
    ],
)
def test_known_values_derived_from_first_principles(constant, derived):
    assert constant == pytest.approx(derived, rel=1e-10)


def test_known_values_gas_constant_truncation_is_the_only_difference():
    # R_KCAL_MOL_K (constants.py) is the same CODATA quantity truncated at 10 digits.
    assert units.R_KCAL_MOL_K == pytest.approx(GAS_CONSTANT_J / THERMOCHEMICAL_KCAL_J, rel=1e-9)
    assert units.R_KCAL_MOL_K != units.R_KCAL_MOL_K_FULL_PRECISION
    assert units.R_KCAL_MOL_K - units.R_KCAL_MOL_K_FULL_PRECISION == pytest.approx(
        -6.408e-13, abs=1e-15
    )


@pytest.mark.parametrize(
    "legacy, authoritative, relative",
    [
        (units.HARTREE_TO_KCAL_LEGACY_S2, units.HARTREE_TO_KCAL, -7.555e-7),
        (units.HARTREE_TO_KCAL_LEGACY_BENCHMARK, units.HARTREE_TO_KCAL, -1.006e-10),
        (units.HARTREE_TO_KCAL_LEGACY_SCRIPT, units.HARTREE_TO_KCAL, 2.134e-7),
        (units.HARTREE_TO_EV_LEGACY_GAUSSIAN_LOG, units.HARTREE_TO_EV, 5.055e-7),
        (units.R_KCAL_MOL_K_LEGACY_SCRIPT, units.R_KCAL_MOL_K_FULL_PRECISION, -6.334e-7),
    ],
)
def test_legacy_values_are_kept_under_their_own_names(legacy, authoritative, relative):
    """Every disagreeing constant that exists in RPH is kept and never silently replaced."""
    assert legacy != authoritative
    assert legacy / authoritative - 1.0 == pytest.approx(relative, rel=1e-2, abs=1e-12)


def test_known_values_of_the_conversions():
    assert units.hartree_to_kcal(1.0) == units.HARTREE_TO_KCAL
    assert units.hartree_to_ev(1.0) == units.HARTREE_TO_EV
    assert units.bohr_to_angstrom(1.0) == units.BOHR_TO_ANGSTROM
    assert units.bohr_to_angstrom(1.8897261246257702) == pytest.approx(1.0, abs=1e-12)
    assert units.angstrom_to_bohr(units.BOHR_TO_ANGSTROM) == pytest.approx(1.0, abs=1e-12)
    assert units.kelvin_to_celsius(273.15) == pytest.approx(0.0, abs=1e-12)
    assert units.kelvin_to_celsius(298.15) == pytest.approx(25.0, abs=1e-12)
    assert units.celsius_to_kelvin(0.0) == 273.15
    assert units.celsius_to_kelvin(25.0) == pytest.approx(298.15, abs=1e-12)


@pytest.mark.parametrize(
    "forward, inverse",
    [
        (units.hartree_to_kcal, units.kcal_to_hartree),
        (units.hartree_to_ev, units.ev_to_hartree),
        (units.bohr_to_angstrom, units.angstrom_to_bohr),
        (units.kelvin_to_celsius, units.celsius_to_kelvin),
    ],
)
@pytest.mark.parametrize("value", [0.0, 1.0, -1.0, 0.5, 27.211386245988, 627.5094740631, 1e-6, 12345.6789])
def test_round_trips(forward, inverse, value):
    if forward in (units.kelvin_to_celsius, units.celsius_to_kelvin):
        # An offset conversion loses *relative* precision near zero; the absolute
        # error stays at the floating-point level of the offset (273.15).
        assert inverse(forward(value)) == pytest.approx(value, abs=1e-9)
        assert forward(inverse(value)) == pytest.approx(value, abs=1e-9)
    else:
        assert inverse(forward(value)) == pytest.approx(value, rel=1e-14, abs=0.0)
        assert forward(inverse(value)) == pytest.approx(value, rel=1e-14, abs=0.0)


def test_conversions_use_the_expression_of_the_existing_call_sites():
    """Bit-identical with the inline code being migrated (division by the constant, no reciprocal)."""
    value = 0.4
    assert units.hartree_to_kcal(value) == value * units.HARTREE_TO_KCAL
    assert units.kcal_to_hartree(value) == value / units.HARTREE_TO_KCAL
    assert units.hartree_to_ev(value) == value * units.HARTREE_TO_EV
    assert units.ev_to_hartree(value) == value / units.HARTREE_TO_EV
    assert units.bohr_to_angstrom(value) == value * units.BOHR_TO_ANGSTROM
    assert units.angstrom_to_bohr(value) == value / units.BOHR_TO_ANGSTROM


@pytest.mark.parametrize(
    "function",
    [
        units.hartree_to_kcal,
        units.kcal_to_hartree,
        units.hartree_to_ev,
        units.ev_to_hartree,
        units.bohr_to_angstrom,
        units.angstrom_to_bohr,
        units.kelvin_to_celsius,
        units.celsius_to_kelvin,
    ],
)
def test_none_is_unknown_and_never_becomes_a_number(function):
    with pytest.raises(TypeError):
        function(None)


@pytest.mark.parametrize(
    "function",
    [units.hartree_to_kcal, units.kcal_to_hartree, units.kelvin_to_celsius, units.celsius_to_kelvin],
)
def test_non_finite_input_stays_non_finite(function):
    assert math.isnan(function(float("nan")))
    assert function(float("inf")) in (float("inf"), float("-inf"))
