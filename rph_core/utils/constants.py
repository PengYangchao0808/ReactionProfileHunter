"""
Physical constants for quantum chemistry calculations.

This module centralizes all physical constants to ensure consistency
across the codebase.

Author: RPH Team
Date: 2026-02-02 (V6.2)
"""

# thin re-export of acp_chem_core.units (single implementation since 2026-12-10)
from acp_chem_core.units import (
    BOHR_TO_ANGSTROM,
    DEFAULT_TEMPERATURE_K,
    HARTREE_TO_EV,
    HARTREE_TO_KCAL,
    R_J_MOL_K,
    R_KCAL_MOL_K,
)
