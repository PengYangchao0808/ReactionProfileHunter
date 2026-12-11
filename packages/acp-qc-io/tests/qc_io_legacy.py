"""Legacy RPH modules and legacy text blocks for the characterisation tests.

Not collected by pytest.  The text blocks are copied verbatim from existing
RPH test modules (the source is named next to each block) so that old and new
parsers are run on exactly the same input.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

RPH_ROOT = Path(__file__).resolve().parents[3]
if str(RPH_ROOT) not in sys.path:
    sys.path.insert(0, str(RPH_ROOT))

try:  # the legacy packages: imported, never executed
    import rph_core.steps.conformer_search.ensemble_thermo as legacy_ensemble  # noqa: E402
    import rph_core.steps.refinement.engine as legacy_engine  # noqa: E402
    import rph_core.utils.orca_failure_classifier as legacy_classifier  # noqa: E402
    import rph_core.utils.orca_interface as legacy_orca  # noqa: E402
    import rph_core.utils.orca_optimization_monitor as legacy_monitor  # noqa: E402
    import rph_core.utils.qc_jobs as legacy_qc_jobs  # noqa: E402
    import rph_core.utils.irc_trajectory as legacy_irc  # noqa: E402
    import rph_core.v5.planning.executor as legacy_executor  # noqa: E402

    LEGACY_IMPORT_ERROR: str | None = None
except Exception as exc:  # pragma: no cover - depends on the checkout
    LEGACY_IMPORT_ERROR = repr(exc)


def legacy_interface():
    """An ``ORCAInterface`` able to run its parsing methods without a binary."""

    interface = object.__new__(legacy_orca.ORCAInterface)
    interface.logger = logging.getLogger("acp_qc_io.legacy.orca")
    return interface


# -- text blocks copied from RPH tests ----------------------------------------
# tests/test_v4_orca_convergence.py
CONVERGENCE_NOT_CONVERGED = (
    "FINAL SINGLE POINT ENERGY      -100.123456\n"
    "ORCA TERMINATED NORMALLY\n"
)
CONVERGENCE_MAXITER = (
    "The optimization did not converge but reached the maximum number of\n"
    "optimization cycles.\n"
    "FINAL SINGLE POINT ENERGY      -100.123456\n"
    "ORCA TERMINATED NORMALLY\n"
)
CONVERGENCE_SP = (
    "FINAL SINGLE POINT ENERGY      -100.123456\n"
    "ORCA TERMINATED NORMALLY\n"
)
CONVERGENCE_CONVERGED = (
    "THE OPTIMIZATION HAS CONVERGED\n"
    "FINAL SINGLE POINT ENERGY      -100.123456\n"
    "ORCA TERMINATED NORMALLY\n"
)
CONVERGENCE_BENIGN_GRADIENT_WARNING = (
    "SCF CONVERGED AFTER  46 CYCLES\n"
    "WARNING: the maximum gradient error descreased on average only by a "
    "factor   0.9\n"
    "FINAL SINGLE POINT ENERGY      -938.996043165520\n"
    "****ORCA TERMINATED NORMALLY****\n"
)
CONVERGENCE_SOSCF_RECOVERY = (
    "SERIOUS PROBLEM IN SOSCF\n"
    "LARGE STEP WAS ABOUT TO BE TAKEN\n"
    "ABORTING THE RUN\n"
    "Rediagonalizing the Fockian in SOSCF/NRSCF\n"
    "SCF CONVERGED AFTER  62 CYCLES\n"
    "FINAL SINGLE POINT ENERGY      -938.994112345678\n"
    "****ORCA TERMINATED NORMALLY****\n"
)
CONVERGENCE_SCF_NOT_CONVERGED = (
    "SCF NOT CONVERGED AFTER 125 CYCLES\n"
    "FINAL SINGLE POINT ENERGY      -100.0 (Wavefunction not fully "
    "converged!)\n"
    "****ORCA TERMINATED NORMALLY****\n"
)
CONVERGENCE_SCF_SUBPROCESS_ABORT = (
    "SCF ITERATIONS\n"
    "ORCA finished by error termination in SCF\n"
    "[file orca_tools/qcmsg.cpp, line 165]: .... aborting the run\n"
)
CONVERGENCE_GRADIENT_DEGRADATION = (
    "SCF CONVERGED AFTER  30 CYCLES\n"
    "WARNING: degradation of convergence rate detected\n"
    "FINAL SINGLE POINT ENERGY      -100.0\n"
    "****ORCA TERMINATED NORMALLY****\n"
)
# tests/test_v5_executor.py
EXECUTOR_ENERGY = "FINAL SINGLE POINT ENERGY -321.0\n****ORCA TERMINATED NORMALLY****\n"
EXECUTOR_BANNER_ONLY = "****ORCA TERMINATED NORMALLY****\n"
# tests/test_v5_recheck.py
RECHECK_RUNNING = "  ITERATION   4: --\n"
RECHECK_ITERATION = "  ITERATION 1\n"
# tests/test_orca_irc.py
IRC_OUT = "FINAL SINGLE POINT ENERGY -123.456789\nORCA TERMINATED NORMALLY\n"
# tests/test_rph_flow.py and tests/test_v5_integrity.py
FLOW_OUT = "FINAL SINGLE POINT ENERGY -76.4\n****ORCA TERMINATED NORMALLY****\n"
# tests/test_v4_frequency_job.py
FREQUENCY_BLOCK = (
    "ORCA TERMINATED NORMALLY\n"
    "VIBRATIONAL FREQUENCIES\n"
    "  0:   -250.0000 cm**-1\n"
    "  1:    125.0000 cm**-1\n"
    "Zero point energy ... 0.12340000 Eh\n"
    "Total thermal energy -1.01230000 Eh\n"
    "Total Enthalpy ... -1.01130000 Eh\n"
    "Final Gibbs free energy ... -1.04560000 Eh\n"
    "G-E(el) ... -0.04560000 Eh\n"
)
# tests/test_s2_peb_contract_v4.py
SCAN_LEDGER = (
    "1.50 1.55 -100.00000000\n"
    "1.80 1.85 -99.95000000\n"
    "2.10 2.15 -100.02000000\n"
)
# tests/test_rescue_irc_midpoint.py
HESS_ONE_LINE = "$vibrational_frequencies\n0  -54.0\n"


def monitor_cycles(count: int = 16) -> str:
    """``tests/test_orca_optimization_monitor.py::_cycle`` builder."""

    def cycle(index: int) -> str:
        energy_change = 2.0e-4 if index % 2 else -2.0e-4
        return (
            f"\n * GEOMETRY OPTIMIZATION CYCLE {index} *\n"
            f" Actually observed energy change .... {energy_change:.8f}\n"
            "  ----------------------|Geometry convergence|-------------------------\n"
            "  RMS gradient        0.00100000            0.00010000      NO\n"
            "  MAX gradient        0.00800000                    0.00030000      NO\n"
            "  RMS step            0.01000000                    0.00200000      NO\n"
            "  MAX step            0.03000000                0.00400000      NO\n  "
        )

    return "".join(cycle(index) for index in range(1, count + 1))


MONITOR_ELLIPSIS_LAYOUT = """
 * GEOMETRY OPTIMIZATION CYCLE 1 *
 RMS gradient                       ...    0.0064224164
 MAX gradient                       ...    0.0309534407
 RMS step                           ...    0.0109108945
 MAX step                           ...    0.0409846704
 Actually observed energy change         ....    -0.000356758
  ----------------------|Geometry convergence|-------------------------
  Energy change      -0.0003567585            0.0000050000      NO
  RMS gradient        0.0026297157            0.0001000000      NO
  MAX gradient        0.0285361003            0.0003000000      NO
  RMS step            0.0109108945            0.0020000000      NO
  MAX step            0.0422101151            0.0040000000      NO
  """


def displacement_block(frequencies) -> str:
    """``tests/test_refinement_pass2_rescue.py::fake_run_frequency`` builder."""

    mode_blocks = []
    imaginary_mode = 0
    for frequency in frequencies:
        if float(frequency) >= 0.0:
            continue
        mode_blocks.append(
            "\n".join(
                (
                    f"Mode:   {imaginary_mode}",
                    f"Freq:   {float(frequency):.2f} cm**-1 (imaginary mode)",
                    "        dx          dy          dz",
                    "Atom 0:  1.000000   0.000000   0.000000",
                    "Atom 1: -1.000000   0.000000   0.000000",
                )
            )
        )
        imaginary_mode += 1
    return "CARTESIAN DISPLACEMENTS\n-----------------------\n" + "\n".join(mode_blocks) + "\n"


ORCA6_HEADER = """NORMAL MODES
------------

These modes are the Cartesian displacements weighted by the diagonal matrix
M(i,i)=1/sqrt(m[i]) where m[i] is the mass of the displaced atom
Thus, these vectors are normalized but *not* orthogonal

"""


def orca6_body(mode_indices, n_coords: int, fill: float = 0.25) -> str:
    """``tests/test_orca6_normal_modes.py::_orca6_body`` builder."""

    lines = []
    for start in range(0, len(mode_indices), 6):
        chunk = mode_indices[start:start + 6]
        lines.append(" " + " ".join(f"{index:>10}" for index in chunk))
        for row in range(n_coords):
            lines.append(f"{row:>7}" + "".join(f"{fill:>11.6f}" for _ in chunk))
    return "\n".join(lines) + "\n"
