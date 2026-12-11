# acp-qc-io

Read-only quantum-chemistry **text** parsing kernel.  First wave: **ORCA output
only**.  Independently buildable distribution (`acp-qc-io`), import name
`acp_qc_io`, the only third-party dependency is `numpy`.

## Layout

| Path | Role |
|---|---|
| `RPH/acp_qc_io/` | the import package (single source), at the repository root beside `rph_core` so a plain checkout works without installation |
| `RPH/packages/acp-qc-io/` | the standalone distribution project: `pyproject.toml`, this README, `tests/`, `tests/fixtures/` |

`pyproject.toml` maps the package explicitly (`packages = ["acp_qc_io"]`,
`package-dir = {"" = "../.."}`).  Artefact status:

* the **standalone kernel wheel** is the verified artefact (built from a
  byte-identical snapshot of the checkout, installed into a throwaway venv
  that holds numpy only);
* a standalone kernel **sdist is NOT verified** (the import package sits
  outside the project directory);
* the repository-root distribution (`reaction-profile-hunter`) bundles the
  same single source once its `packages.find` include list names `acp_qc_io`
  (lead integration, see the report).

```python
from acp_qc_io import final_single_point_energy

result = final_single_point_energy(orca_output_bytes)   # str or bytes
if result.is_complete and result.terminated_normally:
    use(result.value)                                    # Hartree
else:
    for item in result.diagnostics:
        explain(item.code, item.message, item.line_number)
```

## What it reports, and what it does not

| Fact | Reported by the kernel |
|---|---|
| the file is parsable | `ParseResult.parse_state` + `ParseResult.value` |
| the program terminated normally | `ParseResult.termination` (normal / abnormal / unknown + the line) |
| the task execution completed | **no** -- execution layer (exit code, timeouts) |
| the scientific result is valid | **no** -- never judged here |

`parse_state` is `complete` (value read, no error diagnostic), `partial` (a
value was read but the output is not whole: truncated, abnormally terminated,
several jobs, a mismatch) or `failed` (nothing whole was read; `value is None`).
The invariants are enforced when a result is built.  A truncated file or a
missing section therefore never yields a successful-looking `None`, `0.0` or
empty container: a diagnostic with a stable code says why.

## Parsers (first wave: ORCA)

| Function | Moved from (`rph_core`) |
|---|---|
| `final_single_point_energy` | `v5.planning.executor.last_scf_energy` |
| `vibrational_frequencies` | `utils.orca_interface.ORCAInterface._extract_frequencies_from_output` |
| `parse_displacement_vectors` | `utils.orca_interface._parse_orca_displacement_vectors` |
| `parse_orca6_normal_mode_vectors` | `utils.orca_interface.parse_orca6_normal_mode_vectors` |
| `parse_mass_weighted_normal_modes` | `v5.planning.executor._parse_normal_modes` |
| `demass_weight_mode_vectors` | `steps.refinement.engine.RefinementEngine._demass_weight_mode_vectors` |
| `parse_hessian`, `recover_normal_modes` | `RefinementEngine._parse_orca_hessian_vibrations`, `._recover_normal_modes_from_hessian_section` |
| `coordinate_blocks`, `final_coordinates` | the coordinate-block regex of `utils.orca_interface` |
| `xyz_frames`, `last_xyz_frame`, `count_xyz_frames`, `parse_xyz_frame` | `utils.orca_interface._extract_last_xyz_frame_text`, `executor._count_xyz_frames`, `executor._read_xyz` |
| `parse_irc_trajectory`, `irc_direction_for_filename`, `irc_endpoints` | `utils.irc_trajectory.parse_irc_trajectory_file`, `utils.orca_interface._irc_direction_for_filename` |
| `parse_relaxed_scan_energy_ledger` | `ORCAInterface._parse_relaxed_scan_energy_ledger` |
| `parse_optimization_cycles`, `optimization_convergence` | `utils.orca_optimization_monitor.parse_orca_optimization_cycles`, the convergence banners |
| `termination_evidence`, `jobs`, `program_version` | `utils.orca_failure_classifier.has_normal_termination`, `executor.terminated_normally` (text part), `extract_orca_version_from_output` |
| `parse_thermochemistry`, `ensemble_thermodynamics`, `composite_thermochemistry` | `utils.qc_jobs._orca_thermochemistry`, `steps.conformer_search.ensemble_thermo`, `RefinementEngine._compute_composite_thermochemistry` (numeric core) |
| `parse_file` | thin convenience: reads bytes and delegates |

Other formats (xTB, Gaussian, CREST, Shermo, NMR shielding) are **not** part of
this wave; see the report under
`_scratch/refactor_20261210b/reports/qc-io.md`.

### Multi-job and concatenated output

Only the **last job** of a file is final.  The legacy readers disagree on
concatenated output -- `ORCAInterface._parse_output` takes the *first*
`FINAL SINGLE POINT ENERGY` (and the first coordinate block), while
`executor.last_scf_energy` and `RefinementEngine._read_orca_final_energy`
take the *last* -- and `_parse_output` returns `energy = 0.0` when nothing
parses.  The kernel returns the last job's value, reports the earlier jobs
(`MULTIPLE_JOBS_IN_OUTPUT`, `jobs()`), and never returns a substitute number.

## Rules of the kernel

* **Text/bytes in only.**  Every parser accepts `str` or `bytes`.
  `source_sha256` is the SHA-256 of the exact bytes parsed (never of a
  re-encoded string); for `str` input it is the digest of its UTF-8 encoding.
  `parse_file(path, parser)` is the only function that opens a path, read-only.
* **Bytes that are not UTF-8** are replaced by U+FFFD and reported
  (`INVALID_ENCODING`); a corrupt byte inside a number makes that number
  unparseable instead of silently changing its digits.
* **Only the last job of a file is final.**  Earlier calculations are reported
  through `MULTIPLE_JOBS_IN_OUTPUT` and `jobs()`; a value printed only by an
  earlier job is not reported as final.
* **`None` means unknown.**  No default replaces a missing value.  An element
  without a tabulated mass is an error unless the caller states the legacy
  fallback (`unknown_element_mass=LEGACY_UNKNOWN_ELEMENT_MASS`).
* **Thermochemistry requires an explicit `ThermoProtocol`** (temperature,
  standard state, quasi-RRHO cutoff, imaginary-frequency threshold); there is
  no module-level default.  The hard-coded legacy value sets are the named
  constants `LEGACY_XTB_ENSO_PROTOCOL` and `LEGACY_REFINEMENT_PROTOCOL`.
  Energies are unit-tagged (`hartree(x)`); another unit -- cm-1, kcal/mol -- is
  **rejected** with `ThermoUnitError`, never converted implicitly.
* **Purity:** no `subprocess`, `sqlite3`, `argparse`, `click`, `os.environ`,
  `print`, logging, network, relative imports, `rdkit`, `rph_*` or sibling
  kernel.  Enforced by an `ast` test over every module.

## Fixtures

Every file in `tests/fixtures/` is synthetic, hand-written, ORCA-shaped text
(see the README there).  No real ORCA output exists in the repository.

## Tests

From the RPH root, with the RPH virtual environment:

```
python -m pytest -q packages/acp-qc-io/tests
```

`tests/conftest.py` puts the repository root on `sys.path` (the import package
is `RPH/acp_qc_io`; it is never taken from the project directory).  The legacy
characterisation tests import `rph_core` and skip with a visible reason when it
is not importable.

## Build

In-process (`--no-build-isolation`) from a byte-identical snapshot of the
checkout, with a build interpreter that has setuptools: see the report for the
exact commands and verbatim output.
