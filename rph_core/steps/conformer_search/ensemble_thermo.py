"""Canonical-ensemble thermodynamics for the V4 S1 conformer ensemble."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence, Tuple

from acp_qc_io import ThermoProtocol, ensemble_thermodynamics, hartree


#: Legacy value of the gas constant (kcal/mol/K).  The arithmetic now lives in
#: ``acp_qc_io``; the literal is kept because ``packages/acp-chem-core`` reads
#: it from this source as the legacy reference.
GAS_CONSTANT_KCAL_MOL_K = 1.98720425864083e-3


@dataclass(frozen=True)
class EnsembleThermodynamics:
    """Partition-function result for one internally consistent ensemble."""

    temperature_k: float
    relative_free_energies_kcal: Tuple[float, ...]
    relative_partition_weights: Tuple[float, ...]
    boltzmann_populations: Tuple[float, ...]
    partition_function_relative: float
    conformational_free_energy_correction_kcal: float
    reference_free_energy_hartree: float
    ensemble_free_energy_hartree: float


def calculate_ensemble_thermodynamics(
    free_energies_hartree: Sequence[float],
    temperature_k: float,
    degeneracies: Sequence[int] | None = None,
) -> EnsembleThermodynamics:
    """Calculate ``Z_rel``, populations and ``G_conf_rel``.

    ``free_energies_hartree`` must contain comparable conformer free energies
    from one uniform method stack. Degeneracy defaults to one for every unique
    conformer; sampled duplicate frequency is deliberately not interpreted as
    physical degeneracy.
    """

    if not free_energies_hartree:
        raise ValueError("Cannot calculate ensemble thermodynamics for an empty ensemble")
    temperature = float(temperature_k)
    if not math.isfinite(temperature) or temperature <= 0.0:
        raise ValueError("temperature_k must be finite and greater than zero")

    energies = tuple(float(value) for value in free_energies_hartree)
    if not all(math.isfinite(value) for value in energies):
        raise ValueError("Conformer free energies must all be finite")

    # thin adapter over acp_qc_io (single implementation since 2026-12-10).
    # The four checks above keep the legacy exception order and messages; the
    # degeneracy validation and the arithmetic are the kernel's.  The protocol
    # only carries the temperature here: the legacy function has no standard
    # state or frequency cutoff, and none enters the arithmetic.
    protocol = ThermoProtocol(
        temperature_k=temperature,
        standard_state="legacy-s1-unspecified",
        qrrho_frequency_cutoff_cm1=None,
        imaginary_frequency_threshold_cm1=-10.0,
        label="s1_ensemble",
    )
    result = ensemble_thermodynamics(
        [hartree(value) for value in energies], protocol, degeneracies=degeneracies
    )
    return EnsembleThermodynamics(
        temperature_k=result.temperature_k,
        relative_free_energies_kcal=result.relative_free_energies_kcal,
        relative_partition_weights=result.relative_partition_weights,
        boltzmann_populations=result.boltzmann_populations,
        partition_function_relative=result.partition_function_relative,
        conformational_free_energy_correction_kcal=result.conformational_free_energy_correction_kcal,
        reference_free_energy_hartree=result.reference_free_energy_hartree,
        ensemble_free_energy_hartree=result.ensemble_free_energy_hartree,
    )
