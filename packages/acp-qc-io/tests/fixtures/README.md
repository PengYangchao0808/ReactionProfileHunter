# Fixtures of the acp-qc-io kernel (SYNTHETIC)

Every file here is **synthetic, hand-written, ORCA-shaped text**.  No real ORCA
output exists in the repository, so none of these files was produced by ORCA
and none was verified against one.  They follow the shapes the legacy RPH
parsers and their tests consume; blocks printed in several places are copied
from the legacy test modules named below.

| File | Shape | Legacy source |
|---|---|---|
| `orca_sp_water.out` | water single point: start banner, coordinates, SCF, final energy, final coordinates, normal termination, footer | — |
| `orca_optts_freq_water.out` | OptTS + Freq: three cycles, converged banner, frequencies, ORCA 5 displacements, ORCA 6 `NORMAL MODES`, thermochemistry summary | `test_orca_optimization_monitor.py`, `test_orca6_normal_modes.py`, `test_v4_frequency_job.py` |
| `orca6_normal_modes_h2.out` | ORCA 6 `NORMAL MODES`, two atoms, seven modes | `test_orca6_normal_modes.py` |
| `orca6_normal_modes_h2_six.out` | the same with a single six-mode block (last block dropped by the legacy executor rule) | `test_v5_executor.py` |
| `orca_freq_legacy_block.out` | frequency + thermochemistry lines | `test_v4_frequency_job.py` |
| `orca_truncated_opt.out` | cut inside the SCF iterations, no final line break | `test_v5_recheck.py` |
| `orca_truncated_after_energy.out` | energy printed, then cut (no termination record) | — |
| `orca_abnormal.out` | `****ORCA TERMINATED ABNORMALLY****` after an energy | — |
| `orca_error_termination.out` | `ORCA finished by error termination in SCF` | `test_v4_orca_convergence.py` |
| `orca_unsatisfied_gradient.out` | an unrecognised failure line and no termination record | — |
| `orca_scf_not_converged.out` | energy flagged `(Wavefunction not fully converged!)` | `test_v4_orca_convergence.py` |
| `orca_opt_maxiter.out` | cycles + terminal MaxIter wording, normal termination | `test_v4_orca_convergence.py` |
| `orca_multi_job.out` | two complete single points concatenated (E = -76.32325481, then -76.4) | — |
| `orca_concatenated_replay.out` | two complete single points concatenated with the replay energies of the ledger review (E = -101.12, then -103.35): pins legacy FIRST (``_parse_output``) against legacy LAST (``last_scf_energy``, engine) readers | read-only ledger review |
| `orca_multi_job_second_unfinished.out` | complete job, then a job cut off before its energy | — |
| `orca_generic_normal_termination.out` | Gaussian wording of a normal termination | `executor.terminated_normally` |
| `orca_thermo_kcal.out` | thermochemistry printed in kcal/mol only | — |
| `orca_thermo_247.out` | thermochemistry block at 247.55 K | — |
| `water.hess` | `$atoms` / `$hessian` / `$vibrational_frequencies` / `$normal_modes` | `engine._parse_orca_hessian_vibrations` |
| `water_zero_modes.hess` | all-zero `$normal_modes` (recovery path) | `engine._recover_normal_modes_from_hessian_section` |
| `water_bad_hessian_dim.hess` | `$hessian` declares 6 rows for 3 atoms | — |
| `legacy_vibr_only.hess` | the one-line Hessian the legacy rescue tests write | `test_rescue_irc_midpoint.py` |
| `mock_hess.txt` | not a Hessian file | `test_refinement_pass*.py` |
| `ts_irc_deadbeef_IRC_F.xyz`, `..._IRC_B.xyz` | final endpoint geometries | `test_orca_irc.py` |
| `ts_irc_deadbeef_IRC_F_trj.xyz`, `..._IRC_B_trj.xyz` | four-frame IRC trajectories with energies in the comment | `irc_trajectory.py` |
| `ts_irc_deadbeef_IRC_Full_trj.xyz` | stitched trajectory, never an endpoint | `test_orca_irc.py` |
| `ts_irc_deadbeef_IRC_F_trj_truncated.xyz` | last frame cut off | — |
| `bad_count.xyz` | second frame declares `-2` atoms (legacy walkers hang on it) | — |
| `scan.relaxscanact.dat` | three relaxed-scan points | `test_s2_peb_contract_v4.py` |
| `scan_failed_point.relaxscanact.dat` | one point printed as `**********` | — |
| `scan_empty.relaxscanact.dat` | whitespace only | — |

Line endings are LF.  A CRLF variant, a Latin-1 variant and mirrored
geometries are derived from these files inside the tests.
