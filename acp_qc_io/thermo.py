"""Thermochemistry: an explicit protocol, the ORCA summary section, ensemble
and composite arithmetic.

Every thermochemistry function here **requires** a :class:`ThermoProtocol`
(temperature, standard state, quasi-RRHO frequency cutoff, imaginary-frequency
threshold).  There is no module-level default protocol: the two hard-coded
value sets of the legacy code are exposed as *named* constants
(:data:`LEGACY_XTB_ENSO_PROTOCOL`, :data:`LEGACY_REFINEMENT_PROTOCOL`), and the
legacy numeric result is reproduced bit for bit for the protocol it belongs to.

Moved verbatim:

* ``rph_core.utils.qc_jobs._orca_thermochemistry`` -- the five summary labels
  of an ORCA ``THERMOCHEMISTRY`` block (consumer: ``qc_jobs.run_frequency``);
* ``rph_core.steps.conformer_search.ensemble_thermo.calculate_ensemble_thermodynamics``
  with its constant ``GAS_CONSTANT_KCAL_MOL_K`` and
  ``rph_core.utils.constants.HARTREE_TO_KCAL``;
* the numeric core of ``RefinementEngine._compute_composite_thermochemistry``.

Units.  Thermochemistry input is tagged: :class:`Energy` carries its unit.
The functions accept Hartree only and **reject** anything else with
:class:`ThermoUnitError` -- a wavenumber in cm\\ :sup:`-1` is never converted
implicitly (a conversion would hide a unit mix-up between a frequency and an
energy).  The ORCA parser is equally strict: only values printed with the
``Eh`` unit are read; the same quantity printed in another unit is reported
(``THERMO_UNIT_UNEXPECTED``) instead of silently left at ``None``.

Nothing here computes thermochemistry from frequencies: in the legacy code
ORCA, xTB and Shermo do that.  Of the four protocol fields only
``temperature_k`` takes part in a computation in this wave (the ensemble
partition function and the cross-check of the printed temperature); the other
three are validated and carried into every result for provenance.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence

from acp_qc_io._core import build_result
from acp_qc_io.termination import output_diagnostics, output_document
from acp_qc_io.types import (
    MISSING_THERMOCHEMISTRY_SECTION,
    THERMO_FIELD_MISSING,
    THERMO_TEMPERATURE_MISMATCH,
    THERMO_TEMPERATURE_UNSPECIFIED,
    THERMO_UNIT_UNEXPECTED,
    Diagnostic,
    ParseResult,
)

__all__ = [
    "CompositeThermochemistry",
    "Energy",
    "EnsembleThermodynamics",
    "HARTREE_TO_KCAL",
    "LEGACY_REFINEMENT_PROTOCOL",
    "LEGACY_XTB_ENSO_PROTOCOL",
    "OrcaThermochemistry",
    "GAS_CONSTANT_KCAL_MOL_K",
    "ThermoProtocol",
    "ThermoUnitError",
    "composite_thermochemistry",
    "ensemble_thermodynamics",
    "hartree",
    "parse_thermochemistry",
]

#: (legacy, verbatim) ``rph_core.utils.constants.HARTREE_TO_KCAL``
HARTREE_TO_KCAL = 627.5094740631
#: (legacy, verbatim) ``ensemble_thermo.GAS_CONSTANT_KCAL_MOL_K``
GAS_CONSTANT_KCAL_MOL_K = 1.98720425864083e-3

HARTREE = "hartree"


class ThermoUnitError(ValueError):
    """A thermochemistry input is not tagged as Hartree (or carries no unit)."""


@dataclass(frozen=True)
class Energy:
    """An energy value with an explicit unit (``value``, ``unit``)."""

    value: float
    unit: str

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise TypeError("Energy.value must be a real number")
        if not math.isfinite(float(self.value)):
            raise ValueError("Energy.value must be finite")
        if not isinstance(self.unit, str) or not self.unit.strip():
            raise ValueError("Energy.unit must be a non-empty string")
        object.__setattr__(self, "value", float(self.value))
        object.__setattr__(self, "unit", self.unit.strip().lower())


def hartree(value: float) -> Energy:
    """Tag ``value`` as Hartree (``Eh``)."""

    return Energy(value=value, unit=HARTREE)


def _require_hartree(name: str, energy: Energy) -> float:
    if not isinstance(energy, Energy):
        raise TypeError(f"{name} must be an Energy with an explicit unit, got {type(energy).__name__}")
    if energy.unit != HARTREE:
        raise ThermoUnitError(
            f"{name} is given in {energy.unit!r}; thermochemistry accepts Hartree only "
            "(convert explicitly before calling -- no implicit conversion is performed)"
        )
    return energy.value


@dataclass(frozen=True)
class ThermoProtocol:
    """The thermochemical protocol a value was produced under (explicit, no defaults).

    * ``temperature_k`` -- thermodynamic temperature, finite and ``> 0``;
    * ``standard_state`` -- e.g. ``"1 atm"`` or ``"1M"`` (non-empty label);
    * ``qrrho_frequency_cutoff_cm1`` -- quasi-RRHO low-frequency cutoff; ``None``
      means plain RRHO (no cutoff applied).  An explicit ``None`` is a
      statement, not a default;
    * ``imaginary_frequency_threshold_cm1`` -- frequencies below it are treated
      as imaginary (finite, ``<= 0``);
    * ``label`` -- free text for provenance (e.g. the name of a legacy constant).
    """

    temperature_k: float
    standard_state: str
    qrrho_frequency_cutoff_cm1: float | None
    imaginary_frequency_threshold_cm1: float
    label: str = ""

    def __post_init__(self) -> None:
        temperature = _finite_number("ThermoProtocol.temperature_k", self.temperature_k)
        if temperature <= 0.0:
            raise ValueError("ThermoProtocol.temperature_k must be finite and greater than zero")
        if not isinstance(self.standard_state, str) or not self.standard_state.strip():
            raise ValueError("ThermoProtocol.standard_state must be a non-empty string")
        cutoff = self.qrrho_frequency_cutoff_cm1
        if cutoff is not None:
            if _finite_number("ThermoProtocol.qrrho_frequency_cutoff_cm1", cutoff) <= 0.0:
                raise ValueError(
                    "ThermoProtocol.qrrho_frequency_cutoff_cm1 must be None or finite and positive"
                )
        threshold = _finite_number(
            "ThermoProtocol.imaginary_frequency_threshold_cm1", self.imaginary_frequency_threshold_cm1
        )
        if threshold > 0.0:
            raise ValueError(
                "ThermoProtocol.imaginary_frequency_threshold_cm1 must be finite and not positive"
            )
        object.__setattr__(self, "temperature_k", temperature)
        object.__setattr__(self, "imaginary_frequency_threshold_cm1", threshold)
        if cutoff is not None:
            object.__setattr__(self, "qrrho_frequency_cutoff_cm1", float(cutoff))


def _finite_number(name: str, value: object) -> float:
    """A real, finite, non-boolean number (else ``ValueError``)."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


#: The hard-coded defaults of the xTB SPH+mRRHO path
#: (``xtb_thermo.run_xtb_enso``: ``temperature_k=298.15``, ``sthr=50.0``,
#: ``imagthr=-100.0``; xTB's mRRHO is evaluated for an ideal gas at 1 atm).
LEGACY_XTB_ENSO_PROTOCOL = ThermoProtocol(
    temperature_k=298.15,
    standard_state="1 atm",
    qrrho_frequency_cutoff_cm1=50.0,
    imaginary_frequency_threshold_cm1=-100.0,
    label="legacy_xtb_enso",
)

#: The hard-coded values of the S3/S4 refinement profile
#: (``fidelity_profile._THERMOCHEMISTRY_DEFAULTS``: ``temperature_k=247.55``,
#: ``standard_state="1M"``, ``qrrho=True``) and the engine's significant-imaginary
#: cutoff ``_MINIMUM_IMAGINARY_CUTOFF_CM1=-10.0``.  ``qrrho=True`` is a metadata
#: flag in the legacy code with no implemented cutoff, so the cutoff is ``None``.
LEGACY_REFINEMENT_PROTOCOL = ThermoProtocol(
    temperature_k=247.55,
    standard_state="1M",
    qrrho_frequency_cutoff_cm1=None,
    imaginary_frequency_threshold_cm1=-10.0,
    label="legacy_refinement_profile",
)


# ---------------------------------------------------------------------------
# ORCA thermochemistry summary
# ---------------------------------------------------------------------------

#: (legacy, verbatim) ``qc_jobs._orca_thermochemistry`` labels, with the text
#: used to name each quantity in diagnostics.
_THERMO_FIELDS = (
    ("zero_point_energy_hartree", r"Zero point energy", "Zero point energy"),
    ("thermal_energy_hartree", r"Total thermal energy", "Total thermal energy"),
    ("enthalpy_hartree", r"Total Enthalpy", "Total Enthalpy"),
    ("gibbs_free_energy_hartree", r"Final Gibbs free energy", "Final Gibbs free energy"),
    ("gibbs_correction_hartree", r"G-E\(el\)", "G-E(el)"),
)
#: (legacy, verbatim) number pattern of the summary reader
_NUMBER = r"[-+]?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?"
#: the same label and number followed by a unit that is *not* ``Eh``
_OTHER_UNIT_RE = r"{label}\s*(?:\.\.\.)?\s*{number}\s*([A-Za-z][^\s]*)"
_THERMO_HEADER_RE = re.compile(r"THERMOCHEMISTRY\s+AT\s+(\d+(?:\.\d+)?)\s*K", re.IGNORECASE)
_TEMPERATURE_LINE_RE = re.compile(
    r"^[ \t]*Temperature[ \t]+(?:\.{2,}[ \t]*)?(\d+(?:\.\d+)?)[ \t]+K\b", re.IGNORECASE | re.MULTILINE
)
#: two printed temperatures closer than this are the same setting (printing rounding)
_TEMPERATURE_TOLERANCE_K = 1.0e-6


@dataclass(frozen=True)
class OrcaThermochemistry:
    """The five summary quantities of an ORCA ``THERMOCHEMISTRY`` block (Hartree)."""

    zero_point_energy_hartree: float | None
    thermal_energy_hartree: float | None
    enthalpy_hartree: float | None
    gibbs_free_energy_hartree: float | None
    gibbs_correction_hartree: float | None
    #: temperature the block was computed at, as printed (``None`` if absent)
    temperature_k: float | None
    protocol: ThermoProtocol


def parse_thermochemistry(source: str | bytes, protocol: ThermoProtocol) -> ParseResult[OrcaThermochemistry]:
    """Final ORCA thermochemistry summary of the final job, checked against ``protocol``.

    Only ``Eh`` values are read (legacy regular expressions, last match per
    label).  Differences from the legacy dict of ``None``\\ s:

    * no summary at all -> ``failed`` / ``None`` / ``MISSING_THERMOCHEMISTRY_SECTION``;
      some labels missing -> ``partial`` / ``THERMO_FIELD_MISSING``;
    * a requested quantity printed in another unit -> ``THERMO_UNIT_UNEXPECTED``
      (it is not read);
    * the printed temperature differs from ``protocol.temperature_k`` ->
      ``THERMO_TEMPERATURE_MISMATCH`` (``partial``): the numbers were computed
      under another protocol than the one declared.
    """

    if not isinstance(protocol, ThermoProtocol):
        raise TypeError("protocol must be a ThermoProtocol (there is no default protocol)")
    document = output_document(source)
    diagnostics = output_diagnostics(document)
    if document.final_job is None:
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    final = document.final_text
    values: dict[str, float | None] = {}
    missing: list[str] = []
    for key, label, name in _THERMO_FIELDS:
        matches = re.findall(
            rf"{label}\s*(?:\.\.\.)?\s*({_NUMBER})\s+Eh", final, flags=re.IGNORECASE
        )
        if matches:
            values[key] = float(matches[-1])
            continue
        values[key] = None
        other = re.search(_OTHER_UNIT_RE.format(label=label, number=_NUMBER), final, flags=re.IGNORECASE)
        if other is not None:
            diagnostics.append(
                Diagnostic(
                    THERMO_UNIT_UNEXPECTED,
                    message=(
                        f"{name} is printed in {other.group(1)!r}; only Hartree (Eh) values are read"
                    ),
                    evidence=other.group(0).strip()[:200],
                )
            )
        missing.append(name)
    if len(missing) == len(_THERMO_FIELDS):
        diagnostics.append(
            Diagnostic(
                MISSING_THERMOCHEMISTRY_SECTION,
                message="no ORCA thermochemistry summary quantity was found in the final job",
            )
        )
        return build_result(None, diagnostics, source=document.source, termination=document.termination)
    if missing:
        diagnostics.append(
            Diagnostic(
                THERMO_FIELD_MISSING,
                message="thermochemistry quantities not found: " + ", ".join(missing),
            )
        )
    printed_temperature = _printed_temperature(final)
    if printed_temperature is None:
        diagnostics.append(
            Diagnostic(
                THERMO_TEMPERATURE_UNSPECIFIED,
                severity="warning",
                message=(
                    "the output does not print the temperature of its thermochemistry block; "
                    f"it cannot be checked against protocol temperature {protocol.temperature_k} K"
                ),
            )
        )
    elif abs(printed_temperature - protocol.temperature_k) > _TEMPERATURE_TOLERANCE_K:
        diagnostics.append(
            Diagnostic(
                THERMO_TEMPERATURE_MISMATCH,
                message=(
                    f"the thermochemistry block was computed at {printed_temperature} K but the "
                    f"protocol declares {protocol.temperature_k} K"
                ),
            )
        )
    value = OrcaThermochemistry(
        zero_point_energy_hartree=values["zero_point_energy_hartree"],
        thermal_energy_hartree=values["thermal_energy_hartree"],
        enthalpy_hartree=values["enthalpy_hartree"],
        gibbs_free_energy_hartree=values["gibbs_free_energy_hartree"],
        gibbs_correction_hartree=values["gibbs_correction_hartree"],
        temperature_k=printed_temperature,
        protocol=protocol,
    )
    return build_result(value, diagnostics, source=document.source, termination=document.termination)


def _printed_temperature(final: str) -> float | None:
    header = _THERMO_HEADER_RE.search(final)
    if header is not None:
        return float(header.group(1))
    line = _TEMPERATURE_LINE_RE.search(final)
    return float(line.group(1)) if line is not None else None


# ---------------------------------------------------------------------------
# Ensemble thermodynamics (legacy ``calculate_ensemble_thermodynamics``)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EnsembleThermodynamics:
    """Partition-function result for one internally consistent ensemble."""

    temperature_k: float
    relative_free_energies_kcal: tuple[float, ...]
    relative_partition_weights: tuple[float, ...]
    boltzmann_populations: tuple[float, ...]
    partition_function_relative: float
    conformational_free_energy_correction_kcal: float
    reference_free_energy_hartree: float
    ensemble_free_energy_hartree: float
    protocol: ThermoProtocol


def ensemble_thermodynamics(
    free_energies: Sequence[Energy],
    protocol: ThermoProtocol,
    *,
    degeneracies: Sequence[int] | None = None,
) -> EnsembleThermodynamics:
    """``Z_rel``, Boltzmann populations and ``G_conf_rel`` at ``protocol.temperature_k``.

    (legacy arithmetic, verbatim operation order).  ``free_energies`` must be
    comparable conformer free energies of one method stack, tagged as Hartree
    (any other unit raises :class:`ThermoUnitError`).  Degeneracy defaults to
    one for every unique conformer: a sampled duplicate frequency is not a
    physical degeneracy.  Invalid input raises ``ValueError`` as in the legacy
    code.
    """

    if not isinstance(protocol, ThermoProtocol):
        raise TypeError("protocol must be a ThermoProtocol (there is no default protocol)")
    energies = tuple(
        _require_hartree(f"free_energies[{index}]", value) for index, value in enumerate(free_energies)
    )
    if not energies:
        raise ValueError("Cannot calculate ensemble thermodynamics for an empty ensemble")
    temperature = protocol.temperature_k
    if not all(math.isfinite(value) for value in energies):
        raise ValueError("Conformer free energies must all be finite")

    if degeneracies is None:
        normalized_degeneracies = (1,) * len(energies)
    else:
        raw_degeneracies = tuple(degeneracies)
        if any(
            isinstance(value, bool)
            or not math.isfinite(float(value))
            or float(value) != int(value)
            for value in raw_degeneracies
        ):
            raise ValueError("Every conformer degeneracy must be a finite integer")
        normalized_degeneracies = tuple(int(value) for value in raw_degeneracies)
        if len(normalized_degeneracies) != len(energies):
            raise ValueError("degeneracies and free_energies_hartree must have equal length")
        if any(value < 1 for value in normalized_degeneracies):
            raise ValueError("Every conformer degeneracy must be at least one")

    reference = min(energies)
    relative = tuple((value - reference) * HARTREE_TO_KCAL for value in energies)
    rt = GAS_CONSTANT_KCAL_MOL_K * temperature
    log_weights = tuple(
        math.log(degeneracy) - delta_g / rt
        for degeneracy, delta_g in zip(normalized_degeneracies, relative)
    )
    max_log_weight = max(log_weights)
    scaled_weights = tuple(math.exp(value - max_log_weight) for value in log_weights)
    scaled_sum = math.fsum(scaled_weights)
    log_partition = max_log_weight + math.log(scaled_sum)
    partition = math.exp(log_partition)
    weights = tuple(math.exp(value) for value in log_weights)
    populations = tuple(value / scaled_sum for value in scaled_weights)
    g_conf_kcal = -rt * log_partition
    ensemble_free_energy = reference + g_conf_kcal / HARTREE_TO_KCAL

    return EnsembleThermodynamics(
        temperature_k=temperature,
        relative_free_energies_kcal=relative,
        relative_partition_weights=weights,
        boltzmann_populations=populations,
        partition_function_relative=partition,
        conformational_free_energy_correction_kcal=g_conf_kcal,
        reference_free_energy_hartree=reference,
        ensemble_free_energy_hartree=ensemble_free_energy,
        protocol=protocol,
    )


# ---------------------------------------------------------------------------
# Composite thermochemistry (numeric core of the legacy engine method)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompositeThermochemistry:
    """``G = E_sp + (G_freq - E_freq) + G_ens`` and the enthalpy analogue (Hartree)."""

    gibbs_free_energy_hartree: float
    enthalpy_hartree: float
    gibbs_correction_hartree: float
    enthalpy_correction_hartree: float
    protocol: ThermoProtocol


def composite_thermochemistry(
    *,
    electronic_energy: Energy,
    frequency_energy: Energy,
    frequency_enthalpy: Energy,
    frequency_gibbs: Energy,
    ensemble_gibbs: Energy,
    ensemble_enthalpy: Energy,
    protocol: ThermoProtocol,
) -> CompositeThermochemistry:
    """Composite Gibbs free energy and enthalpy (legacy operation order).

    The thermal corrections are taken from the frequency calculation
    (``G_freq - E_freq``, ``H_freq - E_freq``) and added to the single-point
    electronic energy together with the ensemble corrections.  Every input is a
    Hartree-tagged :class:`Energy`; another unit, or a bare ``float`` without a
    unit, is rejected.  There is **no default** for an ensemble correction: the
    caller states ``hartree(0.0)`` when a species has no ensemble, or does not
    call this function when the correction is unknown.
    """

    if not isinstance(protocol, ThermoProtocol):
        raise TypeError("protocol must be a ThermoProtocol (there is no default protocol)")
    sp = _require_hartree("electronic_energy", electronic_energy)
    e_freq = _require_hartree("frequency_energy", frequency_energy)
    h_freq = _require_hartree("frequency_enthalpy", frequency_enthalpy)
    g_freq = _require_hartree("frequency_gibbs", frequency_gibbs)
    g_ensemble = _require_hartree("ensemble_gibbs", ensemble_gibbs)
    h_ensemble = _require_hartree("ensemble_enthalpy", ensemble_enthalpy)

    gibbs_correction = g_freq - e_freq
    enthalpy_correction = h_freq - e_freq
    return CompositeThermochemistry(
        gibbs_free_energy_hartree=sp + gibbs_correction + g_ensemble,
        enthalpy_hartree=sp + enthalpy_correction + h_ensemble,
        gibbs_correction_hartree=gibbs_correction,
        enthalpy_correction_hartree=enthalpy_correction,
        protocol=protocol,
    )
