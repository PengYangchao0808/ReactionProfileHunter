"""Read-only quantum-chemistry text parsing kernel -- first wave: ORCA output.

Every public parser accepts ``str`` or ``bytes`` and returns a
:class:`ParseResult`: what was read (:attr:`ParseResult.value`), how whole it
is (:attr:`ParseResult.parse_state`), the SHA-256 of the exact bytes parsed,
stable diagnostics, and the program's own termination record.

The kernel reports two facts and only two: *the file is parsable* and *the
program terminated normally*.  Whether a task execution completed and whether a
scientific result is valid are decided elsewhere.

.. code-block:: python

    from acp_qc_io import final_single_point_energy

    result = final_single_point_energy(b"...ORCA output bytes...")
    if result.is_complete and result.terminated_normally:
        use(result.value)          # Hartree
    else:
        explain(result.diagnostics)
"""

from acp_qc_io._core import combined_sha256, decode_source, source_sha256
from acp_qc_io.energy import final_single_point_energy
from acp_qc_io.files import parse_file
from acp_qc_io.frequencies import vibrational_frequencies
from acp_qc_io.geometry import (
    XyzFrame,
    coordinate_blocks,
    count_xyz_frames,
    final_coordinates,
    last_xyz_frame,
    parse_xyz_frame,
    xyz_frames,
)
from acp_qc_io.hessian import HessianData, parse_hessian, recover_normal_modes
from acp_qc_io.irc import (
    IrcEndpoint,
    IrcEndpoints,
    IrcFrame,
    IrcTrajectory,
    irc_direction_for_filename,
    irc_endpoints,
    is_irc_full_trajectory_name,
    is_irc_trajectory_name,
    parse_irc_trajectory,
)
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
from acp_qc_io.optimization import (
    OptimizationCycle,
    OptimizationEvidence,
    optimization_convergence,
    parse_optimization_cycles,
)
from acp_qc_io.scan import parse_relaxed_scan_energy_ledger
from acp_qc_io.termination import (
    Document,
    JobRecord,
    jobs,
    program_version,
    termination_evidence,
)
from acp_qc_io.thermo import (
    GAS_CONSTANT_KCAL_MOL_K,
    HARTREE_TO_KCAL,
    LEGACY_REFINEMENT_PROTOCOL,
    LEGACY_XTB_ENSO_PROTOCOL,
    CompositeThermochemistry,
    Energy,
    EnsembleThermodynamics,
    OrcaThermochemistry,
    ThermoProtocol,
    ThermoUnitError,
    composite_thermochemistry,
    ensemble_thermodynamics,
    hartree,
    parse_thermochemistry,
)
from acp_qc_io.types import (
    DIAGNOSTIC_CODES,
    NOT_APPLICABLE_TERMINATION,
    PARSER_VERSION,
    Diagnostic,
    ParseResult,
    TerminationEvidence,
    UNKNOWN_TERMINATION,
)

__version__ = "0.1.0"

__all__ = [
    "DIAGNOSTIC_CODES",
    "Document",
    "ELEMENT_MASS",
    "Energy",
    "CompositeThermochemistry",
    "EnsembleThermodynamics",
    "GAS_CONSTANT_KCAL_MOL_K",
    "HARTREE_TO_KCAL",
    "HessianData",
    "IrcEndpoint",
    "IrcEndpoints",
    "IrcFrame",
    "IrcTrajectory",
    "JobRecord",
    "LEGACY_REFINEMENT_PROTOCOL",
    "LEGACY_UNKNOWN_ELEMENT_MASS",
    "LEGACY_XTB_ENSO_PROTOCOL",
    "NOT_APPLICABLE_TERMINATION",
    "OptimizationCycle",
    "OptimizationEvidence",
    "OrcaThermochemistry",
    "PARSER_VERSION",
    "ParseResult",
    "Diagnostic",
    "TerminationEvidence",
    "ThermoProtocol",
    "ThermoUnitError",
    "UNKNOWN_TERMINATION",
    "UnknownElementError",
    "XyzFrame",
    "__version__",
    "combined_sha256",
    "composite_thermochemistry",
    "coordinate_blocks",
    "count_xyz_frames",
    "decode_source",
    "demass_weight_mode_vectors",
    "element_masses",
    "ensemble_thermodynamics",
    "final_coordinates",
    "final_single_point_energy",
    "hartree",
    "irc_direction_for_filename",
    "irc_endpoints",
    "is_irc_full_trajectory_name",
    "is_irc_trajectory_name",
    "jobs",
    "last_xyz_frame",
    "optimization_convergence",
    "parse_displacement_vectors",
    "parse_file",
    "parse_hessian",
    "parse_irc_trajectory",
    "parse_mass_weighted_normal_modes",
    "parse_orca6_normal_mode_vectors",
    "parse_optimization_cycles",
    "parse_relaxed_scan_energy_ledger",
    "parse_thermochemistry",
    "parse_xyz_frame",
    "program_version",
    "recover_normal_modes",
    "source_sha256",
    "termination_evidence",
    "vibrational_frequencies",
    "xyz_frames",
]
