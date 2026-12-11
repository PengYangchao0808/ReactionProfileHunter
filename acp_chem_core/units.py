"""Physical constants and unit conversions (CODATA 2018).

Source of the authoritative values
----------------------------------
``CODATA_YEAR = 2018``: the **CODATA 2018 recommended values** as published by
NIST (https://physics.nist.gov/cuu/Constants/).  Every authoritative constant
below is the literal already used by ``rph_core/utils/constants.py`` ("CODATA
2018 recommended values"); this module fixes the version in one named place.

======================================  ===============================  ==========================================
quantity                                value                            CODATA 2018 derivation
======================================  ===============================  ==========================================
``HARTREE_TO_EV``                       27.211386245988                  E_h / e
``HARTREE_TO_KCAL``                     627.5094740631 kcal/mol          E_h * N_A / (4184 J/kcal), thermochemical kcal
``BOHR_TO_ANGSTROM``                    0.529177210903 A                 a_0
``R_J_MOL_K``                           8.314462618 J/(mol K)            R
``R_KCAL_MOL_K``                        1.987204258e-3 kcal/(mol K)      R / 4184 (truncated; see below)
``DEFAULT_TEMPERATURE_K``               298.15 K                         RPH default thermochemistry temperature
======================================  ===============================  ==========================================

Known discrepancies between constants that already exist in RPH
--------------------------------------------------------------
They are **all kept under their own names**; nothing was picked silently.
Conversions always use the CODATA 2018 values above.

* ``HARTREE_TO_KCAL_LEGACY_S2 = 627.509`` -- ``rph_core/steps/step2_retro/
  path_profile.py:16``, ``scan_trajectory.py:16``, ``rph_core/utils/
  s2_profile_figures.py:10``, ``scan_profile_plotter.py:14``,
  ``irc_trajectory.py:9`` (``_KCAL_PER_HARTREE``), ``rph_core/utils/identity.py:201``
  and several S2/V5 tests.  Relative difference from CODATA 2018: -7.6e-7.
* ``HARTREE_TO_KCAL_LEGACY_BENCHMARK = 627.509474`` -- ``rph_benchmark/confsearch/
  evaluate.py:13`` (CODATA 2018 rounded to 9 significant digits).  Relative
  difference: -1.0e-10.
* ``HARTREE_TO_KCAL_LEGACY_SCRIPT = 627.509608`` -- ``scripts/
  backfill_s1_ensemble_energies.py:24``.  Relative difference: +2.1e-7.
* ``HARTREE_TO_EV_LEGACY_GAUSSIAN_LOG = 27.2114`` -- ``rph_core/utils/
  gaussian_log_parser.py:68`` (``h_to_ev``).  Relative difference: +5.1e-7.
* ``R_KCAL_MOL_K`` (1.987204258e-3, ``rph_core/utils/constants.py``) and
  ``R_KCAL_MOL_K_FULL_PRECISION`` (1.98720425864083e-3,
  ``rph_core/steps/conformer_search/ensemble_thermo.py:12``) are the *same*
  CODATA 2018 quantity; the first is truncated at 10 significant digits
  (relative difference -3.2e-10).  Both are kept because Boltzmann weights in
  ``ensemble_thermo`` are computed with the full-precision value.
* ``R_KCAL_MOL_K_LEGACY_SCRIPT = 1.987203e-3`` -- ``scripts/
  backfill_s1_ensemble_energies.py:25`` (7 significant digits).  Relative
  difference from CODATA 2018: -6.3e-7.

Conventions
-----------
* Conversions are plain multiplications/divisions by the constants above, i.e.
  exactly the expressions at the existing call sites (listed per function), so
  results are bit-identical with the code being migrated.  Inverse conversions
  divide (never multiply by a pre-computed reciprocal).
* ``None`` means unknown: these functions accept numbers only and raise
  ``TypeError`` for ``None`` -- they never turn a missing value into a number.
"""

from __future__ import annotations

__all__ = [
    "BOHR_TO_ANGSTROM",
    "CELSIUS_OFFSET_K",
    "CODATA_SOURCE",
    "CODATA_YEAR",
    "DEFAULT_TEMPERATURE_K",
    "HARTREE_TO_EV",
    "HARTREE_TO_EV_LEGACY_GAUSSIAN_LOG",
    "HARTREE_TO_KCAL",
    "HARTREE_TO_KCAL_LEGACY_BENCHMARK",
    "HARTREE_TO_KCAL_LEGACY_S2",
    "HARTREE_TO_KCAL_LEGACY_SCRIPT",
    "R_J_MOL_K",
    "R_KCAL_MOL_K",
    "R_KCAL_MOL_K_FULL_PRECISION",
    "R_KCAL_MOL_K_LEGACY_SCRIPT",
    "angstrom_to_bohr",
    "bohr_to_angstrom",
    "celsius_to_kelvin",
    "ev_to_hartree",
    "hartree_to_ev",
    "hartree_to_kcal",
    "kcal_to_hartree",
    "kelvin_to_celsius",
]

#: Fixed, named CODATA version of every authoritative constant in this module.
CODATA_YEAR = 2018
CODATA_SOURCE = "CODATA 2018 recommended values (NIST, https://physics.nist.gov/cuu/Constants/)"

# --- CODATA 2018 (rph_core/utils/constants.py, verbatim values) ---------------
HARTREE_TO_EV = 27.211386245988
HARTREE_TO_KCAL = 627.5094740631
BOHR_TO_ANGSTROM = 0.529177210903
R_J_MOL_K = 8.314462618  # J/(mol*K)
R_KCAL_MOL_K = 1.987204258e-3  # kcal/(mol*K)

DEFAULT_TEMPERATURE_K = 298.15

# --- Legacy values that disagree with the constants above (kept, never used) --
HARTREE_TO_KCAL_LEGACY_S2 = 627.509
HARTREE_TO_KCAL_LEGACY_BENCHMARK = 627.509474
HARTREE_TO_KCAL_LEGACY_SCRIPT = 627.509608
HARTREE_TO_EV_LEGACY_GAUSSIAN_LOG = 27.2114
R_KCAL_MOL_K_FULL_PRECISION = 1.98720425864083e-3
R_KCAL_MOL_K_LEGACY_SCRIPT = 1.987203e-3

#: Exact offset between the Celsius and Kelvin scales (definition of 0 degC).
CELSIUS_OFFSET_K = 273.15


def hartree_to_kcal(value: float) -> float:
    """Hartree -> kcal/mol (``rph_features/sources.py::hartree_to_kcal``)."""

    return float(value) * HARTREE_TO_KCAL


def kcal_to_hartree(value: float) -> float:
    """kcal/mol -> Hartree (``censo_lite.py:1497``, ``ensemble_thermo.py:84``)."""

    return float(value) / HARTREE_TO_KCAL


def hartree_to_ev(value: float) -> float:
    """Hartree -> eV (``rph_core/utils/fchk_reader.py:352``)."""

    return float(value) * HARTREE_TO_EV


def ev_to_hartree(value: float) -> float:
    """eV -> Hartree (``rph_features/charge.py:126``)."""

    return float(value) / HARTREE_TO_EV


def bohr_to_angstrom(value: float) -> float:
    """Bohr -> Angstrom (``rph_core/utils/geometry_tools.py:486-488``)."""

    return float(value) * BOHR_TO_ANGSTROM


def angstrom_to_bohr(value: float) -> float:
    """Angstrom -> Bohr (``rph_core/steps/conformer_search/xtb_thermo.py:150-152``)."""

    return float(value) / BOHR_TO_ANGSTROM


def kelvin_to_celsius(value: float) -> float:
    """Kelvin -> degrees Celsius (no previous implementation in RPH).

    RPH carries ``temperature_k`` (thermochemistry) and ``temperature_c``
    (observation units, ``contracts.UNITS``) as separate declared fields and
    never converted between them; this is the definitional offset only.
    """

    return float(value) - CELSIUS_OFFSET_K


def celsius_to_kelvin(value: float) -> float:
    """Degrees Celsius -> Kelvin (no previous implementation in RPH)."""

    return float(value) + CELSIUS_OFFSET_K
