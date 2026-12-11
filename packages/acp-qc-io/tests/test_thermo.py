"""Thermochemistry: explicit protocol, ORCA summary, unit rejection, arithmetic."""

from __future__ import annotations

import math

import pytest

import acp_qc_io as k
from acp_qc_io.thermo import LEGACY_REFINEMENT_PROTOCOL, LEGACY_XTB_ENSO_PROTOCOL

from qc_io_helpers import fixture_bytes

NORMAL = "****ORCA TERMINATED NORMALLY****\n"
SUMMARY = (
    "Zero point energy ... 0.12340000 Eh\n"
    "Total thermal energy -1.01230000 Eh\n"
    "Total Enthalpy ... -1.01130000 Eh\n"
    "Final Gibbs free energy ... -1.04560000 Eh\n"
    "G-E(el) ... -0.04560000 Eh\n"
)


# -- ThermoProtocol ------------------------------------------------------------


def test_protocol_has_no_defaults():
    with pytest.raises(TypeError):
        k.ThermoProtocol(temperature_k=298.15)
    with pytest.raises(TypeError):
        k.ThermoProtocol(temperature_k=298.15, standard_state="1M", qrrho_frequency_cutoff_cm1=None)
    with pytest.raises(TypeError):
        k.ThermoProtocol(temperature_k=298.15, standard_state="1M", imaginary_frequency_threshold_cm1=-10.0)
    full = k.ThermoProtocol(
        temperature_k=298.15, standard_state="1M", qrrho_frequency_cutoff_cm1=None,
        imaginary_frequency_threshold_cm1=-10.0,
    )
    assert full.temperature_k == 298.15 and full.label == ""
    required = [
        name for name, field in k.ThermoProtocol.__dataclass_fields__.items()
        if field.default is field.default_factory is not None  # no default at all
    ]
    assert required == ["temperature_k", "standard_state", "qrrho_frequency_cutoff_cm1", "imaginary_frequency_threshold_cm1"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"temperature_k": 0.0, "standard_state": "1M", "qrrho_frequency_cutoff_cm1": None, "imaginary_frequency_threshold_cm1": -10.0},
        {"temperature_k": -5.0, "standard_state": "1M", "qrrho_frequency_cutoff_cm1": None, "imaginary_frequency_threshold_cm1": -10.0},
        {"temperature_k": math.nan, "standard_state": "1M", "qrrho_frequency_cutoff_cm1": None, "imaginary_frequency_threshold_cm1": -10.0},
        {"temperature_k": 298.15, "standard_state": "  ", "qrrho_frequency_cutoff_cm1": None, "imaginary_frequency_threshold_cm1": -10.0},
        {"temperature_k": 298.15, "standard_state": "1M", "qrrho_frequency_cutoff_cm1": 0.0, "imaginary_frequency_threshold_cm1": -10.0},
        {"temperature_k": 298.15, "standard_state": "1M", "qrrho_frequency_cutoff_cm1": None, "imaginary_frequency_threshold_cm1": 5.0},
    ],
)
def test_protocol_rejects_invalid_values(kwargs):
    with pytest.raises(ValueError):
        k.ThermoProtocol(**kwargs)


def test_named_legacy_protocols_carry_the_hard_coded_values():
    assert LEGACY_XTB_ENSO_PROTOCOL.temperature_k == 298.15
    assert LEGACY_XTB_ENSO_PROTOCOL.qrrho_frequency_cutoff_cm1 == 50.0
    assert LEGACY_XTB_ENSO_PROTOCOL.imaginary_frequency_threshold_cm1 == -100.0
    assert LEGACY_REFINEMENT_PROTOCOL.temperature_k == 247.55
    assert LEGACY_REFINEMENT_PROTOCOL.standard_state == "1M"
    assert LEGACY_REFINEMENT_PROTOCOL.qrrho_frequency_cutoff_cm1 is None
    assert LEGACY_REFINEMENT_PROTOCOL.imaginary_frequency_threshold_cm1 == -10.0
    assert LEGACY_XTB_ENSO_PROTOCOL != LEGACY_REFINEMENT_PROTOCOL
    assert k.ThermoProtocol is type(LEGACY_XTB_ENSO_PROTOCOL)


# -- Energy (unit-tagged thermochemistry input) --------------------------------


def test_energy_carries_an_explicit_unit():
    assert k.hartree(-100.5).unit == "hartree"
    assert k.Energy(value=1, unit=" Hartree ").value == 1.0 and k.Energy(1, "Eh").unit == "eh"
    with pytest.raises(ValueError):
        k.Energy(math.inf, "hartree")
    with pytest.raises(ValueError):
        k.Energy(1.0, "")
    with pytest.raises(TypeError):
        k.Energy(True, "hartree")


# -- ORCA thermochemistry summary ---------------------------------------------


def test_summary_values_are_read_in_hartree(fixture_bytes, codes):
    result = k.parse_thermochemistry(fixture_bytes("orca_freq_legacy_block.out"), LEGACY_XTB_ENSO_PROTOCOL)
    values = result.value
    assert values.zero_point_energy_hartree == 0.1234
    assert values.thermal_energy_hartree == -1.0123
    assert values.enthalpy_hartree == -1.0113
    assert values.gibbs_free_energy_hartree == -1.0456
    assert values.gibbs_correction_hartree == -0.0456
    assert values.temperature_k is None
    assert values.protocol is LEGACY_XTB_ENSO_PROTOCOL
    assert result.parse_state == "partial"  # banner-first legacy layout: no record in the final job
    assert {"THERMO_TEMPERATURE_UNSPECIFIED", "MISSING_TERMINATION_RECORD", "MULTIPLE_JOBS_IN_OUTPUT"} == codes(result)


def test_printed_temperature_matches_the_protocol(fixture_bytes, codes):
    result = k.parse_thermochemistry(fixture_bytes("orca_optts_freq_water.out"), LEGACY_XTB_ENSO_PROTOCOL)
    assert result.parse_state == "complete" and codes(result) == set()
    assert result.value.temperature_k == 298.15
    assert result.value.gibbs_correction_hartree == 0.03409126


def test_printed_temperature_differs_from_the_protocol(fixture_bytes, codes):
    """Numbers computed under another protocol than the declared one are not complete."""

    result = k.parse_thermochemistry(fixture_bytes("orca_optts_freq_water.out"), LEGACY_REFINEMENT_PROTOCOL)
    assert result.parse_state == "partial" and codes(result) == {"THERMO_TEMPERATURE_MISMATCH"}
    assert result.value.gibbs_free_energy_hartree == -76.28916355  # still reported, not hidden
    other = k.parse_thermochemistry(fixture_bytes("orca_thermo_247.out"), LEGACY_REFINEMENT_PROTOCOL)
    assert other.parse_state == "complete" and other.value.temperature_k == 247.55
    assert k.parse_thermochemistry(fixture_bytes("orca_thermo_247.out"), LEGACY_XTB_ENSO_PROTOCOL).parse_state == "partial"


def test_other_units_are_rejected_not_converted(fixture_bytes, codes):
    result = k.parse_thermochemistry(fixture_bytes("orca_thermo_kcal.out"), LEGACY_XTB_ENSO_PROTOCOL)
    assert result.parse_state == "failed" and result.value is None
    assert "MISSING_THERMOCHEMISTRY_SECTION" in codes(result)
    unit_messages = [item for item in result.diagnostics if item.code == "THERMO_UNIT_UNEXPECTED"]
    assert len(unit_messages) == 5
    assert all("kcal/mol" in item.message for item in unit_messages)
    assert "only Hartree (Eh) values are read" in unit_messages[0].message


def test_some_quantities_missing(codes):
    text = "Zero point energy ... 0.10000000 Eh\nFinal Gibbs free energy ... -1.20000000 Eh\n" + NORMAL
    result = k.parse_thermochemistry(text, LEGACY_XTB_ENSO_PROTOCOL)
    assert result.parse_state == "partial"
    assert result.value.zero_point_energy_hartree == 0.1 and result.value.enthalpy_hartree is None
    assert {"THERMO_FIELD_MISSING", "THERMO_TEMPERATURE_UNSPECIFIED"} == codes(result)
    message = [item for item in result.diagnostics if item.code == "THERMO_FIELD_MISSING"][0].message
    assert "Total thermal energy" in message and "G-E(el)" in message


def test_no_summary(fixture_bytes, codes):
    result = k.parse_thermochemistry(fixture_bytes("orca_sp_water.out"), LEGACY_XTB_ENSO_PROTOCOL)
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MISSING_THERMOCHEMISTRY_SECTION"}


def test_protocol_is_required():
    with pytest.raises(TypeError, match="no default protocol"):
        k.parse_thermochemistry(SUMMARY + NORMAL, 298.15)
    with pytest.raises(TypeError, match="no default protocol"):
        k.parse_thermochemistry(SUMMARY + NORMAL, None)
    with pytest.raises(TypeError, match="no default protocol"):
        k.ensemble_thermodynamics(energies(-1.0), None)
    inputs = dict(
        electronic_energy=k.hartree(-200.0), frequency_energy=k.hartree(-100.0),
        frequency_enthalpy=k.hartree(-99.6), frequency_gibbs=k.hartree(-99.5),
        ensemble_gibbs=k.hartree(0.0), ensemble_enthalpy=k.hartree(0.0),
    )
    with pytest.raises(TypeError, match="no default protocol"):
        k.composite_thermochemistry(protocol=298.15, **inputs)
    with pytest.raises(TypeError, match="explicit unit"):
        k.ensemble_thermodynamics([-1.0], LEGACY_XTB_ENSO_PROTOCOL)  # bare floats carry no unit


def test_empty_input(codes):
    assert k.parse_thermochemistry(b"", LEGACY_XTB_ENSO_PROTOCOL).parse_state == "failed"
    assert codes(k.parse_thermochemistry("", LEGACY_XTB_ENSO_PROTOCOL)) == {"EMPTY_INPUT"}


# -- composite arithmetic ------------------------------------------------------


def composite(protocol=LEGACY_REFINEMENT_PROTOCOL, **overrides):
    inputs = dict(
        electronic_energy=k.hartree(-200.0),
        frequency_energy=k.hartree(-100.0),
        frequency_enthalpy=k.hartree(-99.6),
        frequency_gibbs=k.hartree(-99.5),
        ensemble_gibbs=k.hartree(-0.02),
        ensemble_enthalpy=k.hartree(-0.01),
    )
    inputs.update(overrides)
    return k.composite_thermochemistry(protocol=protocol, **inputs)


def test_composite_reproduces_the_legacy_operation_order():
    result = composite()
    legacy_g = -200.0 + ((-99.5) - (-100.0)) + (-0.02)
    legacy_h = -200.0 + ((-99.6) - (-100.0)) + (-0.01)
    assert result.gibbs_free_energy_hartree.hex() == legacy_g.hex()  # bitwise
    assert result.enthalpy_hartree.hex() == legacy_h.hex()
    assert result.gibbs_correction_hartree.hex() == ((-99.5) - (-100.0)).hex()
    assert result.enthalpy_correction_hartree.hex() == ((-99.6) - (-100.0)).hex()
    assert result.protocol is LEGACY_REFINEMENT_PROTOCOL


def test_unit_mismatch_is_rejected_not_converted():
    """Hartree vs cm-1: the function rejects -- no implicit conversion."""

    with pytest.raises(k.ThermoUnitError, match="cm-1"):
        composite(electronic_energy=k.Energy(-2.2e7, "cm-1"))
    with pytest.raises(k.ThermoUnitError, match="kcal/mol"):
        composite(frequency_gibbs=k.Energy(-62400.0, "kcal/mol"))
    with pytest.raises(TypeError, match="explicit unit"):
        composite(ensemble_gibbs=0.0)  # a bare float has no unit and no default
    with pytest.raises(TypeError):
        composite(protocol=None)
    assert issubclass(k.ThermoUnitError, ValueError)


def test_composite_has_no_default_for_an_ensemble_correction():
    inputs = dict(
        electronic_energy=k.hartree(-200.0), frequency_energy=k.hartree(-100.0),
        frequency_enthalpy=k.hartree(-99.6), frequency_gibbs=k.hartree(-99.5),
        ensemble_enthalpy=k.hartree(0.0),
    )
    with pytest.raises(TypeError):
        k.composite_thermochemistry(protocol=LEGACY_REFINEMENT_PROTOCOL, **inputs)  # ensemble_gibbs missing
    explicit_zero = k.composite_thermochemistry(protocol=LEGACY_REFINEMENT_PROTOCOL, ensemble_gibbs=k.hartree(0.0), **inputs)
    assert explicit_zero.gibbs_free_energy_hartree == -199.5


# -- ensemble thermodynamics ---------------------------------------------------


def energies(*values):
    return [k.hartree(value) for value in values]


def test_ensemble_uses_the_protocol_temperature():
    # 0.0005 Hartree = 0.31 kcal/mol, below RT at both temperatures
    low = k.ensemble_thermodynamics(energies(-100.0005, -100.0), LEGACY_REFINEMENT_PROTOCOL)
    assert low.temperature_k == 247.55 and low.protocol is LEGACY_REFINEMENT_PROTOCOL
    high = k.ensemble_thermodynamics(energies(-100.0005, -100.0), LEGACY_XTB_ENSO_PROTOCOL)
    assert high.temperature_k == 298.15
    assert low.conformational_free_energy_correction_kcal != high.conformational_free_energy_correction_kcal
    assert low.boltzmann_populations[0] > high.boltzmann_populations[0] > 0.0  # colder: more weight on the lowest
    assert sum(low.boltzmann_populations) == pytest.approx(1.0)
    assert low.reference_free_energy_hartree == -100.0005


def test_ensemble_is_shift_invariant_and_degeneracy_aware():
    base = k.ensemble_thermodynamics(energies(-100.0, -99.999), LEGACY_XTB_ENSO_PROTOCOL)
    shifted = k.ensemble_thermodynamics(energies(-50.0, -49.999), LEGACY_XTB_ENSO_PROTOCOL)
    assert shifted.relative_free_energies_kcal[1] == pytest.approx(base.relative_free_energies_kcal[1], rel=1e-9)
    assert shifted.partition_function_relative == pytest.approx(base.partition_function_relative, rel=1e-9)
    degenerate = k.ensemble_thermodynamics(energies(-100.0), LEGACY_XTB_ENSO_PROTOCOL, degeneracies=[2])
    single = k.ensemble_thermodynamics(energies(-100.0), LEGACY_XTB_ENSO_PROTOCOL)
    assert degenerate.partition_function_relative == pytest.approx(2.0)
    assert single.partition_function_relative == pytest.approx(1.0)


def test_ensemble_rejects_invalid_input():
    with pytest.raises(ValueError, match="empty ensemble"):
        k.ensemble_thermodynamics([], LEGACY_XTB_ENSO_PROTOCOL)
    with pytest.raises(ValueError, match="finite integer"):
        k.ensemble_thermodynamics(energies(-100.0), LEGACY_XTB_ENSO_PROTOCOL, degeneracies=[1.5])
    with pytest.raises(ValueError, match="at least one"):
        k.ensemble_thermodynamics(energies(-100.0), LEGACY_XTB_ENSO_PROTOCOL, degeneracies=[0])
    with pytest.raises(ValueError, match="equal length"):
        k.ensemble_thermodynamics(energies(-100.0, -100.1), LEGACY_XTB_ENSO_PROTOCOL, degeneracies=[1])
    with pytest.raises(k.ThermoUnitError):
        k.ensemble_thermodynamics([k.Energy(-62750.9, "kcal/mol"), k.hartree(-100.0)], LEGACY_XTB_ENSO_PROTOCOL)
    with pytest.raises(TypeError):
        k.ensemble_thermodynamics([-100.0, -100.1], LEGACY_XTB_ENSO_PROTOCOL)
