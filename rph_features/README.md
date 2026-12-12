# rph_features — V5 Agent F (independent intrinsic features)

Read-only feature extraction for the V5 stage-1 nitrone `[3+2]` workstream
(plan §6, implementation contract §3.3). Consumes a compiled
`reaction_graph.v1.json` plus a `qc_asset.v1.json` index and publishes:

```
species_features.parquet   # F1 electronic structure + F2 conformer ensemble
path_features.parquet      # F3 pathway/step descriptors
pair_features.parquet      # F4 competition descriptors
features.v1.json           # schema/version/profile/missing_summary/provenance
feature_provenance.v1.json # per-row source provenance (round 3, D-026)
```

Round-3 additive, deterministic projections (built on demand, never a second
authority — decision D-025):

```
energy_profile.v1.json       # Delta E = sum nu_i E_i, reference/standard state
field_asset_manifest.v1.json # declared large-file index (wavefunction/cube/...)
descriptor_table.v1          # cropped per-entity projection for ACP
```

Public API (`rph_features.api`): `extract_features`, `write_feature_bundle`,
`read_feature_bundle`, `default_feature_specs`, `build_energy_profile`,
`build_field_asset_manifest`, `build_descriptor_table`. CLI (`bin/rph-f`):
`extract`, `profile`, `fields`, `descriptor` subcommands; `extract`/`profile`
accept `--integrity-report` (rule A7 evidence) and repeatable `--assets`.

## Hard guarantees

- **Zero QC calls on re-extraction.** The package never imports
  `rph_core.utils.qc_jobs` and launches no process; `qc_calls == 0`. The only
  launch-permit interaction is the read-only check on the *field generation*
  path (design §8.2), which never mints a permit.
- **Rule-A5 read boundary (round 3).** A feature value may only be backed by an
  asset with `status="done"`, `execution_mode="real"`, a passing integrity
  re-check (declared `files[]` sha256 or an `integrity_report.v1` entry), the
  engine-reported completion flags and — for optimisation jobs — a converged
  optimisation. Dry-run/skeleton assets are `execution_mode_not_real`;
  historical assets are `legacy_unverified`; non-converged assets are
  `not_converged` (A-1/A-8). F only reads declared `files[]`/`evidence`, never a
  job directory.
- **Writes only the caller-provided `--out` dir.** Extraction itself never
  writes anywhere.
- **Structured asset fields are primary.** `energy` (five-tuple
  `value/unit/kind/model_profile_ref/reference/ensemble_scope`), `evidence`,
  `status`, `level`, `role`, `units`, `geometry_sha256` drive the values;
  declared `files` are provenance pointers. Raw fchk/NBO/ORCA outputs are an
  optional enrichment.
- **Missing is explicit.** Every non-computed value is `status="missing"` with a
  machine-readable `reason` from `specs.MISSING_REASONS`; extraction never
  fails because of missing evidence.
- **No experimental data.** No temperature, population, Gibbs correction, yield
  or measurement ever enters the feature tables.
- Tables carry the frozen columns **plus** the round-3 `execution_mode` and
  `derivation` traceability columns (`rph_features.schema`); historical bundles
  are adapted on read (`execution_mode="unknown"`), never silently upgraded.
- F4 follows a fixed A/B order (`ΔX_AB = X_A − X_B`); swapping A/B negates the
  difference (`F4.swap_ab` spec). A mono- vs bimolecular comparison additionally
  requires both pathways to declare a `standard_state` (rule A-5,
  `standard_state_undeclared` otherwise).

## Round-3 energy profile (design §8.5, decisions D-022/D-023)

`build_energy_profile` computes `Delta E = sum_i nu_i E_i` per elementary step
from the step's `stoichiometry` (missing -> `stoichiometry_undeclared`) and the
rule-A4-consistent electronic energies (same method, fidelity level, energy
reference and `energy.kind`; otherwise `energy_reference_mismatch` /
`energy_kind_mismatch`). The payload is deterministic (no timestamps) and carries
`reference`, `points`, per-pathway cumulative energies and mono/bi comparisons.


## Optional structured evidence keys (contract-compatible extensions)

`evidence` is free-form in `qc_asset.v1.json`, so these keys are optional
enhancements; when absent the corresponding feature is `missing` with a reason.

| Family | Key | Meaning |
|---|---|---|
| F1 | `homo_hartree`, `lumo_hartree` (or `homo_ev`/`lumo_ev`) | orbital energies |
| F1 | `charges` + `charge_model`, or `nbo_charges`/`cm5_charges`/`mulliken_charges`/`hirshfeld_charges`/`mayer_charges` | per-atom charges (0-based atom order) |
| F1 | `bond_orders` (e.g. `{"0-4": 0.83}` or `[[0, 4, 0.83]]`) | reaction-center bond orders |
| F1 | `reaction_center_atoms`, `reaction_center_bonds`, `multiplicity` | fixed atom identity / spin channel |
| F2 | `forming_distances_angstrom`, `center_angle_degree` | conformer reaction-center geometry |
| F3 | `frequencies_cm1`, `imaginary_frequencies_cm1`, `ts_mode_valid`, `irc_endpoints`, `endpoint_ok`, `forming_distances_angstrom` | TS mode/endpoint geometry evidence |
| F3 | `refinement_manifest` (or `manifest_path`, or a `files` kind `manifest`) | refinement manifest pointer |

Graph species may also declare `provenance.reaction_center_atoms` /
`provenance.reaction_center_bonds`; F1 uses them first.

## F3 TS resolution fallback (V5 graphs have no TS species)

S0 only knows the endpoints; S2 generates the TS. F3 therefore resolves the TS
in two modes, in priority order:

1. **graph TS species** — explicit `step.transition_state_id` (or a product
   species with role `ts`);
2. **step-level TS asset fallback** — assets with `species_id=null`, `step_id`
   set and `role="ts"` (Agent C's L2 `ts_opt` / `frequency` / `irc` / bridge
   `single_point`). ΔE‡ = E_TS − ΣE_reactants, requiring TS and reactants to
   agree on energy method, fidelity level and reference (and, when recorded,
   `profile_id`); the TS energy type is matched to the reactant reference
   (`single_point` for SP reactants, otherwise `ts_opt`). A disagreement is
   `missing` with `energy_reference_mismatch`.

F3 provenance (`features.v1.json.provenance.f3_evidence[step_id]`) records
`ts_source` (`graph_ts_species` / `step_ts_asset` / `none`), the used
`ts_asset_ids`, `evidence_ok` and the refinement-manifest status. Without a
declared manifest the step degrades to structured evidence: exactly one
negative `evidence.frequencies_cm1` (or `ts_mode_valid`) gives
`evidence_ok=true`; no manifest alone never forces `missing`. Pathway-level
barriers aggregate by sum (`aggregation=sum_of_step_barriers`).

## F4 pairing rule (M0 decision)

A/B pairs are formed from **reactant chemical identity**, not raw `species_id`
(Agent P does not de-duplicate species): `identity_hash` first, then InChIKey,
then canonical SMILES. Main and competitor must share the same *net* reactant
identity set (intermediates produced earlier in the pathway are not net inputs)
and have **different explicit products**; an optional `experiment_id` /
`substrate_id` declaration must not contradict. Pathway-level values aggregate
step values by **sum** (`aggregation=sum_of_step_barriers` /
`sum_of_step_reaction_energies`, also recorded in
`features.v1.json.provenance.f4_aggregation`). If no competitor matches, the
pair row is emitted as `missing` / `no_competition_path`.

## Refinement-manifest validation (F3)

When an asset declares a manifest, it is read with
`rph_core.steps.refinement.manifest_io.read_refinement_manifest` and validated
for schema, geometry hash (`manifest geometry_hash` must equal the asset
`geometry_sha256`), theory level/profile, forming bonds and two-endpoint
identity/mode evidence. A declared but invalid manifest turns the step's F3
values into `missing` with the validation reason. Known limitation: legacy V4
manifests without `geometry_hash` are treated as `missing` /
`geometry_hash_missing` (strict by design); only relevant if V4 manifests are
wired into V5 assets.

## Tests

`pytest -q tests/test_v5_features.py tests/test_v5_conformers.py
tests/test_rph_features_registry.py tests/test_rph_features_admission.py
tests/test_rph_features_profile.py tests/test_rph_features_fields.py
tests/test_rph_features_read_boundary.py` — all fixtures are synthetic
(`tests/v5_fixtures/features/`); no real workbook/QC data is used.
