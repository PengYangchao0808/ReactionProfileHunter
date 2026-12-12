"""Geometry-optimization evidence: per-cycle tables and convergence banners."""

from __future__ import annotations

import acp_qc_io as k

from qc_io_helpers import fixture_bytes

NORMAL = "****ORCA TERMINATED NORMALLY****\n"


def cycle_text(cycle: int, energy_change: float, rms_gradient: float, max_step: float) -> str:
    return (
        f"\n * GEOMETRY OPTIMIZATION CYCLE {cycle} *\n"
        f" Actually observed energy change .... {energy_change:.8f}\n"
        "  ----------------------|Geometry convergence|-------------------------\n"
        f"  RMS gradient        {rms_gradient:.8f}            0.00010000      NO\n"
        "  MAX gradient        0.00800000                    0.00030000      NO\n"
        "  RMS step            0.01000000                    0.00200000      NO\n"
        f"  MAX step            {max_step:.8f}                0.00400000      NO\n  "
    )


def test_cycles_of_the_converged_ts(fixture_bytes, codes):
    result = k.parse_optimization_cycles(fixture_bytes("orca_optts_freq_water.out"))
    assert result.parse_state == "complete" and codes(result) == set()
    records = result.value
    assert [record.cycle for record in records] == [1, 2, 3]
    assert records[0].energy_change == -0.00035676
    assert records[0].rms_gradient == 0.00262972
    assert records[0].max_gradient == 0.02853610
    assert records[0].rms_step == 0.01091089
    assert records[0].max_step == 0.04221012
    assert records[0].rms_gradient_tolerance == 0.00010000
    assert records[0].max_gradient_tolerance == 0.00030000
    assert records[0].rms_step_tolerance == 0.00200000
    assert records[0].max_step_tolerance == 0.00400000
    assert records[2].rms_gradient == 0.00001800 and records[2].max_step == 0.00021000


def test_record_exposes_the_legacy_dict_shape(fixture_bytes):
    record = k.parse_optimization_cycles(fixture_bytes("orca_optts_freq_water.out")).value[0]
    legacy_shape = record.as_dict()
    assert legacy_shape == {
        "cycle": 1,
        "energy_change": -0.00035676,
        "rms_gradient": 0.00262972,
        "max_gradient": 0.02853610,
        "rms_step": 0.01091089,
        "max_step": 0.04221012,
        "rms_gradient_tolerance": 0.00010000,
        "max_gradient_tolerance": 0.00030000,
        "rms_step_tolerance": 0.00200000,
        "max_step_tolerance": 0.00400000,
    }


def test_orca_diagnostic_ellipsis_layout_is_ignored():
    """The layout of ``tests/test_orca_optimization_monitor.py``."""

    content = """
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
    result = k.parse_optimization_cycles(content)
    assert result.parse_state == "partial"  # no termination record
    assert len(result.value) == 1
    assert result.value[0].energy_change == -0.0003567585
    assert result.value[0].rms_gradient == 0.0026297157
    assert result.value[0].max_gradient == 0.0285361003
    assert result.value[0].rms_step == 0.0109108945
    assert result.value[0].max_step == 0.0422101151


def test_partially_flushed_last_cycle_is_a_warning(codes):
    text = cycle_text(1, -1e-4, 0.01, 0.03) + "\n * GEOMETRY OPTIMIZATION CYCLE 2 *\n  RMS gradient   0.005" + NORMAL
    result = k.parse_optimization_cycles(text)
    assert result.parse_state == "complete"
    assert codes(result) == {"INCOMPLETE_OPTIMIZATION_CYCLE"}
    assert [record.cycle for record in result.value] == [1]


def test_no_optimization_in_the_output(fixture_bytes, codes):
    for name in ("orca_sp_water.out", "orca_abnormal.out", "orca_truncated_opt.out"):
        result = k.parse_optimization_cycles(fixture_bytes(name))
        assert result.parse_state == "failed" and result.value is None, name
        assert "MISSING_OPTIMIZATION_SECTION" in codes(result), name


def test_headers_without_a_complete_table(codes):
    text = " * GEOMETRY OPTIMIZATION CYCLE 1 *\n  RMS gradient   0.005\n" + NORMAL
    result = k.parse_optimization_cycles(text)
    assert result.parse_state == "failed" and codes(result) == {"INCOMPLETE_OPTIMIZATION_CYCLE"}


# -- convergence banners ------------------------------------------------------


def test_converged_optimization(fixture_bytes, codes):
    result = k.optimization_convergence(fixture_bytes("orca_optts_freq_water.out"))
    assert result.parse_state == "complete" and codes(result) == set()
    evidence = result.value
    assert (evidence.converged_marker, evidence.not_converged_marker, evidence.max_cycles_marker) == (True, False, False)
    assert evidence.cycle_count == 3
    assert result.terminated_normally


def test_maxiter_is_an_explicit_program_statement(fixture_bytes, codes):
    result = k.optimization_convergence(fixture_bytes("orca_opt_maxiter.out"))
    assert result.parse_state == "complete" and codes(result) == set()
    evidence = result.value
    assert (evidence.converged_marker, evidence.not_converged_marker, evidence.max_cycles_marker) == (False, True, True)
    assert result.terminated_normally  # normal termination, optimization not converged


def test_cycles_without_a_statement_are_an_unknown_outcome(codes):
    text = cycle_text(1, -1e-4, 0.01, 0.03) + NORMAL
    result = k.optimization_convergence(text)
    assert result.parse_state == "partial" and codes(result) == {"OPTIMIZATION_OUTCOME_UNKNOWN"}
    assert result.value.cycle_count == 1 and not result.value.converged_marker


def test_both_wordings_are_ambiguous(codes):
    text = cycle_text(1, -1e-4, 0.01, 0.03) + "THE OPTIMIZATION HAS CONVERGED\nTHE OPTIMIZATION DID NOT CONVERGE\n" + NORMAL
    result = k.optimization_convergence(text)
    assert result.parse_state == "partial" and "OPTIMIZATION_OUTCOME_UNKNOWN" in codes(result)


def test_no_cycle_is_not_a_convergence_statement(fixture_bytes, codes):
    result = k.optimization_convergence(fixture_bytes("orca_sp_water.out"))
    assert result.parse_state == "failed" and result.value is None
    assert codes(result) == {"MISSING_OPTIMIZATION_SECTION"}


def test_truncated_optimization(fixture_bytes, codes):
    result = k.optimization_convergence(fixture_bytes("orca_truncated_opt.out"))
    assert result.parse_state == "failed"
    assert {"MISSING_OPTIMIZATION_SECTION", "TRUNCATED_OUTPUT", "MISSING_TERMINATION_RECORD"} <= codes(result)


def test_empty_input(codes):
    for parser in (k.parse_optimization_cycles, k.optimization_convergence):
        assert parser(b"").parse_state == "failed" and codes(parser(b"")) == {"EMPTY_INPUT"}
