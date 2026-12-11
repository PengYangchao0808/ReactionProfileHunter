# Changelog

## [Unreleased]

### Changed

- **L4 frame optimization can run through CREST `-mdopt`.**  With
  `v5.levels.L4.jobs.conformer_search.parameters.relaxation.engine: crest`,
  `refine.py` sends the accepted ensemble to one CREST `-mdopt -gfn2 -opt tight
  -T <cores>` process and maps `crest_ensemble.xyz` back to `conf_%04d`; the
  existing stereo/dedup/6 kcal/ranking stages are unchanged.  A 50-frame
  benchmark (108 atoms, 4 cores) was 11.7% faster than four 1-thread xtb
  processes (398 s vs 451 s); at 10 cores the gain was ~5%.  Default stays
  `engine: xtb`; the current test-set campaign opts into crest.
- **ORCA XTB2 OptTS is no longer silently serial.**  Root cause: `XTB2` was
  not a `MethodRegistry` key, so the interface fell back to `hybrid_gga`; its
  runtime env then capped every rank's OpenMP threads at 1
  (`OMP_THREAD_LIMIT=1`), and the embedded xtb ran with `omp threads: 1` even
  though `%pal nprocs 10` was present (cpu-time == wall-time).  `XTB1`/`XTB2`
  are now explicit `semiempirical_xtb` profiles, and XTB jobs allow
  `OMP_THREAD_LIMIT = nprocs` while DFT jobs keep one math thread per MPI rank
  to avoid rank x thread oversubscription.  PEB scan now also passes the V5
  `cores_per_worker` into `SurfaceScanSpec`, so its `%pal` matches the 10-core
  allocation instead of inheriting V4's 20-rank default.  Existing serial L3
  assets remain valid; subsequent L3 jobs use the full allocation.
- **L3 no longer has to recompute the L4 reactant/product single points.**
  `v5.levels.L3.minimum_jobs: []` drops the two minimum single-point obligations;
  they were exact duplicates of the L4 r2SCAN-3c jobs (same geometry hash and
  protocol).  The TS barrier gate falls back to the prior-level single-point
  energy (`RealExecutor` now loads prior `qc_asset.v1.json` SP energies) and the
  package/report layer falls back to L4 for the reaction/barrier reference.
  Only the TS single point remains at L3.  The shipped default keeps the three
  L3 SPs for standalone runs, so this is an explicit per-run opt-in (the current
  test-set campaign uses it).
- **pyGSM node calculations now use the cores the job actually requests.**
  `v5.pathway.gsm.threads: 0` resolves to `resources.cores_per_worker` (10 for
  the LSF `-n 10` batch) and is written to both `OMP_NUM_THREADS` and pyGSM's
  `-nproc`; the value is capped at the allocation.  pyGSM grows/optimises
  nodes serially, so the xTB single points dominate and this is where the
  wall time goes; `-mp_cores` is a separate coordinate-basis pool knob
  (`v5.pathway.gsm.mp_cores`, default 1).  Before this the wrapper hardcoded
  `threads: 1`, so a 10-core path_scan left 9 cores idle (and the 1800 s GSM
  budget was spent on a single-threaded search).
- **Disposable QC scratch is pruned by the workflow, and the ETKDG generator
  keeps only the condensed record.**  The new
  `rph_core/v5/planning/scratch_cleanup.py` runs from the V5 runner after a
  job's `qc_asset`/`assets` are flushed: it removes the per-seed
  `gfnff/conf_NNNN/` GFN-FF tree, the GFN2 `opt/conf_*` per-conformer
  directories and ORCA `*.gbw`/`*.densities` scratch.  Only scratch is touched
  (result `.xyz`/`.out`/manifests stay) and failed jobs keep their scratch for
  diagnosis.  The ETKDG L4 generator already deletes its `gfnff/` tree itself
  after `raw.xyz` (relaxed geometry + `E_GFNFF` per frame) is verified against
  the manifest.  `rph-c cleanup --run <dir>` applies the same policy to runs
  produced before the hook existed.  Local calculation trees are now kept in
  one place (`calculations/<train|test>/<campaign>/`), documented in
  `AGENTS.md` and `docs/V5_L4_ETKDG_WORKFLOW.md`.
- **The reverse SE-GSM edge seed moved from L2 to L3.** `v5.levels.L3` now
  declares `edge_jobs: [path_scan]` (plus the `path_scan` job spec) so the fast
  screening level seeds its XTB2 OptTS from the pyGSM/GFN2 product-driven
  reverse search, with the L3 `peb_scan` spec still copied into
  `parameters.peb_fallback` as the executor-level fallback. `v5.levels.L2` went
  back to its historical `peb_scan` default: the reverse SE-GSM there is now
  opt-in per run config (`v5.levels.L2.edge_jobs: [path_scan]`). Code defaults
  in `_LEVEL_JOB_PLAN` stay `peb_scan` for both levels, so every pre-V5.1
  per-row `run_config.yaml` (no `edge_jobs` key) re-plans exactly as before.
- **OptTS now requests a calculated starting Hessian by default.**
  `v5.levels.{L3,L2}.jobs.ts_opt.initial_hessian: calculate` is carried into
  `job_options` and `QCJobSpec.initial_hessian`, rendering `%geom Calc_Hess
  true`.  The value was previously hardcoded in `_execute_ts_opt`; it is now
  config-authoritative and part of the job key (OptTS and its dependents
  re-key; the reference jobs do not), while plans without the key keep the
  historical Calc_Hess fallback for TS tasks and `initial_hessian: model` is an
  explicit override.  The 2026-12 re-run showed the batch's failing attempts
  already used Calc_Hess — the failures were seed-limited; with a pyGSM
  (row_035) or prior-level TS (row_052) seed the Hessian is what made the
  difference between a minimum/soft mode and a converged single imaginary mode.
  L1 keeps the model Hessian because a DFT starting Hessian is expensive and L1
  is not in the batch.
- **An invalid reverse-SE-GSM TS seed now retries from the PEB peak with a
  calc_all OptTS.**  `v5.planning.ts_retry` (on by default in the shipped
  config) runs the level's `jobs.peb_scan` spec on demand when the `path_scan`
  seed fails the saddle gates, then retries with `initial_hessian: calculate`,
  `recalc_hessian: 1` and `max_cycles: 100` (`%geom Calc_Hess true`,
  `Recalc_Hess 1`, `MaxIter 100`).  The 2026-12 row_052 re-runs motivated it:
  the GSM grown-string seed had two imaginary eigenvalues and collapsed to a
  minimum (-7.36 cm^-1), while the PEB peak + calc_all reached the accepted
  saddle (-331.78 cm^-1).  The retry is skipped when the path seed was already
  a PEB fallback; configs without the block keep the old frame-sweep/prior-TS
  chain.  The retry also carries damping (`step: prfo`, fixed `trust: -0.1`,
  `max_step: 0.1`, `hess_min_ev: 0.01`): ORCA 6.1.1 has no GDIIS keyword, and
  `HESS_MinEV` is the knob that damps the soft mode keeping row_052's step
  above tolerance.  With it the row_052 PEB retry converged in 23 cycles
  (one imaginary mode -332.31 cm^-1, energy -81.2702607 Ha).
- **L4's default generation engine is now ETKDGv3 + GFN-FF.** The
  `conformer_generate` job embeds **2000** seeds with `AllChem.ETKDGv3`
  (`useRandomCoords=True`, no RDKit RMSD pruning, `enforceChirality=True`),
  relaxes every seed with `xtb --gff --opt tight` in parallel, and writes the
  usual four-file contract with a 6 kcal GFN-FF preselection.  ETKDG enforces
  the requested tetrahedral/E/Z stereochemistry at embed time, so the profile
  intentionally drops the AvgFlow raw gate **and** the post-opt rejection
  (`v5.levels.L4.jobs.conformer_search.parameters.stereo_gate: false`);
  `generation_manifest` records `stereo_filtered: false`,
  `stereo_gate: "disabled"` and `stereo_gate_reason:
  "etkdg_enforces_chirality"`, and the refine evidence records
  `checked: false`.  CREST (`engine: crest`) and AvgFlow (`engine: avgflow`)
  remain selectable behind explicit job-spec switches and keep the same
  contract.  Real acceptance on row_067 (138 atoms, 10 cores): 2000/2000 seeds
  embedded and GFN-FF-relaxed for both species; reactant 265 accepted frames
  in 766.6 s, product 443 frames in 786.8 s (the same CREST attempt was still
  running after >17 h).  The real GFN2 `conformer_search` on the 265 reactant
  frames then finished in 2233.7 s (37 min 14 s) with `stereo.checked: false`
  and `pass: true`; `qc_asset` ended with 3 done assets and 0 failures.  A
  short 6 kcal window caused by a GFN-FF collapse does not fail the job: the
  generator logs `low_yield`, fills to the lowest `fallback_frames: 200`
  GFN-FF frames, records `preselect_fallback: "lowest_n"`, and lets the CPU
  GFN2 stage apply the real energy window; `conformer_search.stereo.min_accepted`
  is 200 for that fallback.  Design and acceptance:
  `docs/V5_L4_ETKDG_WORKFLOW.md`, `.v5_local/etkdg_acceptance_20261210/`.

- **L2's TS seed is now a product-driven reverse SE-GSM (PEB stays as the
  fallback).** `v5.levels.L2.edge_jobs: [path_scan]` makes the planner emit a
  `path_scan` edge job instead of `peb_scan`; the real executor routes it to
  `qc_jobs.run_gsm_search` → `rph_core/utils/gsm_interface.py`, which runs
  pyGSM/GFN2-xTB in reverse from the product (`BREAK` for a forward `form`
  edit, `ADD` for a forward `break`), validates atom order and per-coordinate
  progress, and publishes the climbing-image `TSnode_0.xyz` as a **candidate**
  (`validated_ts: false`) that OptTS then refines. The search budget lives in
  the new `v5.pathway` block and is copied into the job spec, so changing it
  re-keys the job; the PEB job spec is copied into `parameters.peb_fallback`,
  so the fallback protocol is part of the job identity too. The whole step
  must be closed-shell (reactants *and* products), not just the product; an
  open-shell step, radical, multi-fragment product or missing geometric drive
  is recorded as `gsm_unsupported_spin` / its explicit reason and routed to
  PEB, and never reported as "GSM failed". A missing pyGSM executable is a
  typed `gsm_unavailable` and also falls back. The fallback asset keeps the
  planned `engine: pygsm` but now records `engine_actual: peb` (and
  `path_search_actual: peb`), the run summary reports
  `path_search.fallbacks`, and `rph-c plan` warns when a `path_scan` plan is
  created without a resolvable pyGSM. The PEB fallback runs at the step's
  product-side charge/multiplicity instead of the historical edge 0/1 default.
  `rph-c plan --recompute search` re-keys the path edge (and, through the
  dependency chain, its OptTS/FREQ/IRC dependents) so a later pyGSM install
  can redo fallback edges without recomputing the minimum/reference jobs.
  Path frames are written as `path.NNN.xyz`, so the resumed OptTS frame sweep
  still discovers them, and the OptTS seed/role/path kinds now match the
  dry-run contract (`opt_xyz`/`ts_seed`, `path_xyz`, `path_manifest`).

  **In-flight runs are unaffected:** the switch is opt-in per level through
  `edge_jobs`. Every per-row `run_config.yaml` written before this change
  (including the frozen batch campaign, which also runs from its own
  `runtime_6f433b1` snapshot) has no `edge_jobs` key, so re-planning it still
  plans the same `peb_scan` job types (the frozen runtime's job-key revision
  predates main; that drift is unrelated to this change -- never re-plan a
  running row); `edge_jobs: [peb_scan]` is the explicit old protocol and
  `edge_jobs: []` plans no edge seed (L2 then inherits the prior level's TS,
  the V5.1 §7.2 option). pyGSM is now installed in a dedicated host-local
  environment (`docs/V5_GSM_INSTALL.md`; `.v5_local/tools/pygsm-venv`, numpy<2
  and setuptools<81) and wired through `executables.gsm.path`; a missing
  executable still degrades to the documented PEB fallback. The real
  acceptance run passed: reverse SE-GSM on cyclopropane in 23.7 s (7 path
  nodes) and the L2 `path_scan` executor on the 15-atom fixture in 32.8 s
  (6 frames, both BREAK drives progressed). pyGSM defaults its path writer to
  Molden even for `*.xyz`, so the adapter now passes
  `-xyz_output_format multixyz`.

- **L4's default caliber is CREST GFN-FF + a GFN2 electronic-energy ensemble.**
  `v5.levels.L4` now runs `conformer_generate` with `engine: crest` (CPU,
  `crest -gff --ewin 10`, stereo gate, 6 kcal GFN-FF preselection) and
  `conformer_search` with `retention_rule: electronic_energy_only`, GFN2-xTB
  `tight` and no HF-3c/mRRHO; the lowest GFN2 conformer gets the ORCA
  r2SCAN-3c ranking single point. The AvgFlow 64M GPU engine stays available
  behind `engine: avgflow`. On the 68-atom row_035 substrate the whole L4
  drops from 13.22 h to 1.28 h (10.36x) with the GFN2 minimum shifted by
  +0.0037 kcal/mol and a 0.0195 A best-geometry RMSD. The archived AvgFlow
  assets and the new caliber are documented in
  `docs/V5_L4_AVGFLOW_ASSET_ARCHIVE.md` and
  `docs/V5_L4_ELECTRONIC_ENERGY_CALIBER.md`; the V5.1 adaptive GFN2
  refinement budget remains P1.

- **V5 batches run in gas phase.** `v5.planning.default_solvent` and every V5 job
  spec now declare `solvent: ""`; ORCA routes carry no `CPCM(...)` and CREST/xTB
  get no `--alpb`. `solvent_model` only matters once a solvent is named. An
  explicit empty solvent is preserved into the obligation (so the audit trail
  says "gas", not "unset"), and the QC layer now distinguishes "deliberately no
  solvent" (`""`) from "caller said nothing" (`None`, which still inherits the V4
  low-level solvent for V4 callers). Asset `energy.reference` is derived from the
  route (`gas` / `cpcm(acetone)` / `implicit(<solvent>))` instead of being
  hardcoded to `cpcm(acetone)`.

- **The OptTS seed comes from V4's S2 selector, not from the scan maximum.** A
  relaxed scan overshoots along the forming-bond coordinate, so its
  highest-energy frame sits too far toward the product. `peb_scan` now runs
  V4's `endpoint_knee_shift_midpoint_v1` selector
  (`rph_core/v5/planning/ts_seed.py` reuses
  `rph_core.steps.step2_retro.path_selector`) over the topology-valid frames of
  the scan and takes the knee-anchored, span-proportional right-shifted frame.
  The policy comes from `v5.planning.select` (absent keys fall back to
  `SelectionPolicy` defaults), the choice and its diagnostics are recorded on the
  asset as `evidence.ts_seed`, and an unresolvable scan falls back to the energy
  peak **with a reason**. The scan itself now runs on the step's *complex*
  geometry, so a bimolecular step scans both partners instead of silently
  dropping one.

### Added

- **RPH-C V5.1 development plan.** `docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md` freezes
  the next RPH-C round: CREST/GFN-FF conformer search with deduplicated GFN2
  refinement and an adaptive budget, product-driven reverse single-ended GSM
  (PEB kept as fallback and as benchmark arm P01), graded OptTS budgets with
  cross-level Hessian/frequency reuse, a chemical TS check that projects the
  imaginary mode onto the forming bonds, the L4–L1 fidelity matrix (L2 10 %,
  L1 1 %), the F1–F4 descriptor extensions, the `reaction_path_asset.v1` field
  contract, and the P0/P1/P2 boundary. Section 14 records the state verified
  against `origin/main` and the GSM pilot branch; section 2.6 records the
  CREST/GFN-FF versus AvgFlow decision that still needs a Wave-0 sign-off.

- **V5 real execution.** `rph-c run --real` dispatches every obligation through
  `rph_core.utils.qc_jobs` (ORCA/CREST/xTB) via
  `rph_core/v5/planning/executor.py`, recording real energies, frequencies, IRC
  endpoints and file hashes. Starting geometries come from
  `rph_core/v5/planning/geometry.py` (deterministic RDKit embed that keeps the
  mapped-SMILES heavy-atom order) and prior-level `geometry_index.json` files, so
  an atom-map number resolves to an XYZ index by lookup rather than by guess.
- **`rph-c recheck`.** Re-judges a `failed` IRC asset from the preserved,
  normally terminated ORCA output: dry-run by default, `--apply` rewrites
  `qc_asset.v1.json` only after byte-copying it, appends a `done` asset with the
  audited `.out`/endpoint files and keeps the old entry as `superseded`.
- **P mapping.** `rph-p map` turns unmapped workbook SMILES into mapped species
  plus `approved_edits.v1` (`rph_core/v5/mechanism/mapping.py`).
- **L4 product conformer ensembles.** L4 plans `conformer_search` for the product
  as well as the active species (`profiles.L4_CONFORMER_ROLES`): a product
  equilibrated over its own conformers is a different object from a single
  embedded guess, and product-side F2 features had no data source without it.
- **F2 conformer-ensemble resolution.** `rph-f extract --assets` is repeatable
  (payloads merged, per-asset level/profile preserved) and F2 reads a CREST
  ensemble from per-conformer assets, a declared `evidence.conformer_ensemble`,
  or the conventional `work/jobs/<obligation_id>/crest_conformers.xyz`.
- **F→T identity bridge.** `rph_ml/bridge.py` + `rph-t link` map graph
  species/steps/pathways onto observation ids by recomputing the ledger's own
  identity hashes (ambiguity is reported, never guessed); `rph-t fit/evaluate
  --bridge` joins on them and `--min-trainable N` allows an explicitly
  `degenerate` OOF below the three-row minimum with `y_pred = NaN` rather than
  in-sample numbers dressed up as out-of-fold.
- **ORCA population parsing.** `read_orca_mulliken_charges`,
  `read_orca_loewdin_charges` and `read_orca_mayer_charges` parse the tables
  ORCA prints at the default print level (``   0 O :   -0.610371``); the Mayer
  bond-order parser now also reads ORCA's ``B(  0-O ,  1-H ) :   0.9113`` rows
  (0-based indices) in addition to the generic ``i j order`` form. F1's charge
  priority tries Mulliken, then Loewdin (reported as `Loewdin`), then fchk.

### Changed

- **V5 job keys are chemistry-only (`v5_job_key.v2`).** The cache key embedded
  the graph identity, so approving one pathway (which changes the graph content
  hash) re-keyed and recomputed the whole batch, and the plan's "an isolated new
  side edge still hits the cache" rule did not hold. `_cache_key` now carries the
  reaction type, level, profile, job spec, species identity and step edits only;
  `graph_id`/`graph_content_hash` moved to the obligation as provenance.
  Existing run directories hold v1 keys and are treated as historical.
- **`content_hash` drops metadata at every depth.** The graph stores
  `review_status`/`notes`/`source_rows` on each species, step and pathway; the
  old top-level-only exclusion meant "pending -> approved" changed the chemical
  content hash (and every old job key with it). Stored graphs must be recompiled
  once (`rph-p compile`) after this change.
- **V5 resources come from `v5.resources` alone.** `%pal`/`%maxcore` were derived
  from the V4 `resources` block while CREST used `v5.resources`, so `--resources`
  changed the batch width but not the jobs. `_qc_spec` now writes
  `nproc`/`memory`/`maxcore` from the resolved V5 plan, and `--resources` reaches
  the executor.
- **A level with no approved pathway is `incomplete`, not `complete`.** L3/L2
  plan no TS when every pathway is still unapproved; the run used to report
  success for four reference jobs. The manifest now carries
  `mechanism.incomplete_reason` and the CLI exits 3.

### Added

- **Electronic-structure evidence on single-point assets.**
  `rph_core/utils/orca_population.py` reads ORCA's default-level `ORBITAL
  ENERGIES`, `MULLIKEN/LOEWDIN ATOMIC CHARGES` and Mayer bond-order table; the
  executor copies HOMO/LUMO, charges, bond orders and the reaction-centre atoms
  onto the asset evidence instead of forcing every consumer to re-parse the
  output.

### Fixed

- **`refinement_manifest` classified every real TS as a minimum.** The sidecar
  rides on the IRC asset (the only one that carries `irc_endpoints`), but the
  Hessian lives on the sibling `ts_opt`/`frequency` asset of the same step, so
  deriving the class from "the imaginary-mode count" read zero modes and wrote
  `stationary_point_class: minimum` for six of the eleven 2026-12 reactions
  (rows 006/013/027/034/035/052); F3 then rejected every one of them as
  `ts_evidence_invalid`. `refinement_manifest_payload` now accepts the sibling
  frequency block (`select_ts_frequency_evidence`), the runner passes the run's
  done assets, and a sidecar with no measured Hessian records `unclassifiable`
  instead of claiming a minimum. Existing sidecars can be rebuilt with
  `scripts/v5/repair_refinement_manifests.py` (dry-run by default).
- **F3 pooled frequency evidence across retried TS attempts.**
  `_collect_frequencies` and `_first_ts_evidence` walked the deterministic
  level/job/asset-id order, which does not know about lifecycle, so a failed
  attempt with a lower asset id could supply the imaginary-mode block
  (row_035's failed four-imaginary attempt beat the accepted one-mode TS).
  Both now consult `status="done"` assets first, consistent with
  `_endpoint_flag`.
- **`validate_asset_file` flags stale TS dependents.** A runtime TS re-seed
  reuses the chemistry job key, so an already-done `single_point`/`frequency`
  asset can stay `done` on the discarded geometry and its energy then backs the
  canonical label. The new `stale_ts_dependent_geometry` warning caught rows
  013/052 of the 2026-12 batch (r2SCAN-3c/wB97M-V single points on the
  superseded TS geometry, so their published barriers describe a rejected
  structure).
- **F3 read the optimization seed, not its result.** `asset_geometry` returned
  the first declared geometry file and the V5 executor writes `input_xyz` before
  `opt_xyz`, so the TS forming distances (and their asynchronicity) were measured
  on the scan frame: row_039 reported 2.275/2.275 A with an asynchronicity of
  4e-7 instead of the optimized 2.329/2.005 A and 0.324 A. Optimized geometries
  now win, and a declared-but-missing `opt_xyz` still reports missing rather than
  falling back to the seed.
- **`refinement_manifest` described dry-run assets as real ones.** The sidecar
  wrote `fidelity: v5_stage1_dry_run` and `run_id: null` for every asset, and an
  empty frequency list next to `stationary_point_class: valid_target_ts`. It now
  mirrors the asset: real fidelity, the run id, the IRC status/endpoint-ok from
  evidence, and a saddle class derived from the imaginary-mode count.
- **Real assets lacked `created_utc`/`error`.** The real builder now writes the
  same field set as the dry-run builder.
- **Bimolecular scan geometry.** A disconnected dot-embed left the two partners
  wherever ETKDG landed (row_036: a 0.47 A heavy-atom clash), so a relaxed scan
  had no start to relax. `geometry.embed_multi_species` now embeds each reactant
  separately and places the partner as a ladder: the forming-bond pairs are made
  parallel at the scan start distance, with a deterministic 10-degree azimuth
  search that maximises inter-fragment clearance. Anything that is not a
  two-fragment step with two resolvable cross-fragment bonds keeps the
  historical dot-embed.
- **Embedding a fused polycyclic product.** `_embed_molecule` retries with
  `ignoreSmoothingFailures` and then with tetrahedral nitrogen chirality relaxed
  (carbon stereocentres stay enforced: pyramidal N flips freely). row_006's
  product previously failed to embed, taking its conformer search and single
  point with it.
- **Failed scan-seeded OptTS.** When the peak frame does not converge to the
  formation saddle (row_013 opened the forming bonds to ~6 A over 200 cycles),
  the executor sweeps the next `v5.planning.select.ts_seed_fallback_frames`
  post-peak frames (default 2, `0` disables) and keeps the first converged
  one-imaginary-mode saddle. The primary attempt and every sweep trial stay on
  the asset as `evidence.ts_seed_fallback`; a successful first attempt never
  pays for the sweep, and a resumed level recovers the frame list from its
  reused `peb_scan` asset.
- **Two stale `peb_scan` tests.** They still asserted the pre-`b78a5bf`
  knee-shift-first behaviour, so `tests/test_v5_executor.py` was red for anyone
  who ran it (the V4-only CI target never did). The knee-shift test now asks for
  the policy explicitly and the default test asserts the energy peak.

- **Population-printing route.** `nopop` and `miniprint` are gone from the ORCA
  route: `nopop` suppressed every population table and `miniprint` suppresses
  them as well (an explicit `%output Print[P_Mulliken] 1` does not override it),
  so F1 could not recover charges or Mayer bond orders from a real asset. Output
  files grow (roughly 40% on a small system) and pre-change assets still carry
  no table; re-running a level is what makes the columns available.
- **Merged-asset file resolution.** `find_asset_file`/`asset_geometry` resolved
  declared `files[].path` against `ctx.work_dir` only, so with a merged
  `--assets` payload (`L4` + `L2` + `L1`) every asset's relative pointer was
  looked up under the caller's cwd. F2 hid the bug because it carried its own
  `asset_work_dirs` helper; F3 reported `geometry_unavailable` and dropped the
  three TS forming-distance features. Resolution now goes through
  `sources.resolve_asset_path`, which walks the per-asset `asset_work_dirs`
  recorded by `merge_asset_payloads`; `conformal.py` and `charge.py` delegate to
  it instead of duplicating the lookup. `row_039` moves from 31/41 to 34/41
  features with the TS distances (2.357 / 2.090 Å, 0.268 Å asynchronicity)
  restored.
- **Forming-bond index space.** Atom-map numbers were used as geometry indices
  (and wrapped modulo the atom count) whenever `a_xyz_idx`/`b_xyz_idx` were null,
  so `F3.ts_forming_distance_1/2`, `ts_asynchronicity`, the F2 reaction-centre
  geometry and the dry-run `forming_bonds` evidence could all be wrong. Pairs are
  now resolved deterministically from the species' mapped SMILES; `forming_bonds`
  only ever carries resolved XYZ pairs (`forming_map_pairs` plus an explicit
  `reaction_center_bonds_index_space` otherwise); out-of-range indices are dropped
  and reported instead of wrapped.
- **IRC endpoint discovery.** ORCA writes `_IRC_F`/`_IRC_B` endpoint files that
  the direction classifier did not recognise, so discovery fell back to
  alphabetical `*.xyz` inside a directory reused across retries and picked stale
  TS geometries — a normally terminated IRC was then recorded as failed.
  Discovery is now scoped to the current job, prefers final geometries over
  trajectories, never treats `_IRC_Full_trj` as an endpoint, and refuses
  `InitHess read` without a Hess filename. `_endpoint_flag` also prefers
  `status="done"` assets, so a failed attempt can no longer pin
  `F3.irc_endpoint_ok` to 0.
- **F2 geometry rule (`geomrule.2`).** For forming pairs that share no atom the
  angle is read at the virtual shared centre (`180 - angle(v1, v2)`), which is
  invariant to swapping a pair's two atoms, and a 1.75 Å bond-length floor stops
  "forming" contacts from being satisfied by existing bonds. Feature version
  `f1.1.0 → f1.2.0`.
- **F1 reaction centre.** The centre is derived from the step's bond edits in the
  species' own index space, so a fully specified reaction no longer reports
  `no_reaction_center_definition`; missing charges/bond orders now report the real
  reason (no population output in that asset).
- **TS frequency evidence.** `ts_mode_valid` is derived from the parsed spectrum
  instead of being absent, which is what the asset validator asked for.
- **Hanging test.** `test_cli_run_real_without_executable_is_an_input_error`,
  which launched a real job once `--real` was wired to the QC executor, is
  replaced by an executor-selection test.

### Added (documentation)

- `docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md` — post-stage-1 research roadmap:
  WP0–WP10 work packages, falsifiable hypotheses H1–H6, identifiability
  requirements, M0–M6 stage gates, near-term tasks RPH-NEXT-01..13 and the
  Phorbol prospective-validation protocol. Design document only.
- `docs/RPH_V5_Agentic_Architecture_Spec.md` — five-module (E/P/C/F/M)
  agentic architecture development spec: six architectural iron rules,
  three-level physics equation IR (Graph → Kinetic → Dissipation), deterministic
  Orchestrator with three-layer state machine, SQLite WAL blackboard,
  PREDICTIVE/EXPLANATORY isolation, residual-driven reverse loops and
  AM0–AM4 milestones. Records four open conflicts (D-1..D-4) found in the
  current V5 config/contracts. Design document only; no code changes.
- `docs/RPH_P_V5.2_DEVELOPMENT_PLAN.md` — RPH-P V5.2 development plan:
  minimal four-axis reaction classification, layered Pathway definition
  (ReactantState × Approach → TS → Product), effective terminal-state model
  Levels 0–2b, residual-driven recursive computation R0–R3, `rph-p/5.2`
  contract and the `enumerated_candidate` endpoint basis. Corrections from an
  independent math review: g_j ≡ 1 when TS conformers are explicitly
  enumerated, Σ_j δG_j = 0 gauge, L_gen + L_periph only additive across
  different intermediates, VoI (not ΔI) for recursion, Curtin–Hammett regime
  declared per system, ASSEMBLED join state and re-entrant COMPILED.
  ADR-025..027 added to the architecture spec. Design document only.
- Documentation index entries for all three documents in `README.md` /
  `README.zh-CN.md`.

## [5.0.0-stage1] - 2026-11-30

V5 stage 1: nitrone `[3+2]` full-table mechanism calculation and training
(see `docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`).

### Added

- `rph_core/v5/contracts.py` — versioned exchange contracts (`reaction_graph.v1`,
  `qc_asset.v1`, `features.v1`, `observations.v1`, `coverage.v1`), canonical
  JSON/hash rules, enum vocabularies, parquet column contracts and artifact
  validators shared by all four workstreams.
- Agent P (`rph_core/v5/mechanism/`) — `compile_graph()` from structure
  candidates + approved edits, conservation/atom-mapping checks, pathway kind
  classification (main/competitive/alternative/side-reaction), unresolved and
  divergent-review lists, provenance and label-invariant content hash; CLI
  `rph-p compile`.
- Agent C (`rph_core/v5/planning/`) — V5 L4/L3/L2/L1 theory profiles driven by
  the new additive `v5:` section of `config/defaults.yaml`, obligation planning
  (`plan_jobs`) with step-bound TS/frequency/IRC/bridge jobs, dry-run execution
  (`run_pending`) with `qc_asset.v1.json` evidence, SQLite job ledger
  (idempotency, leases, retries, resume), resource caps and evidence
  validation; CLI `rph-c plan/run/resume`.
- Agent F (`rph_features/`) — standalone F1 electronic-structure, F2 conformer
  ensemble, F3 path and F4 competition feature extraction from QC assets with
  explicit missing-value semantics and provenance; parquet bundle + feature
  index; CLI `rph-f extract`; zero QC calls on re-extraction.
- Agent T (`rph_ml/`) — workbook importer (merged cells, yield/dr label
  classification, source audit, structure candidates), observations/folds/OOF
  parquet artifacts, grouped-fold B0–B3 baselines, selectivity (`ln(A/B)` with
  one-sided bounds), ablation and coverage reporting; CLI
  `rph-t import-workbook/fit/evaluate/coverage`; `scripts/v5/audit_workbook.py`.
- M0 integration: `tests/test_v5_m0_integration.py` and
  `scripts/v5/m0_demo.py` run workbook import → compile → plan → dry-run →
  features → fit/coverage on synthetic fixtures with no QC.
- Docs: V5 implementation contract and implementation report; V5 sections in
  `README.md` / `README.zh-CN.md`.

### Fixed

- Four V4 regression tests (`test_s0_record_restore`,
  `test_v4_variant_orchestration` ×3) that constructed `V4Orchestrator` via
  `object.__new__` without `rerun_failed_s3`/`rescue_only`; the plan's V4
  regression set is now 59 passed.

## [4.0.1] - 2026-08-12

### Added

- Unified S3/S4 `RefinementEngine` (3-pass DAG: preflight → primary → rescue → canonical) under `rph_core/steps/refinement/`.
- `FidelityProfile` dataclass as the single source of S3 vs S4 stage differences (methods, bases, routes, grid/SCF, rescue flags, resources, thermo).
- P0–P2 pipeline hardening modules: `stale_recovery`, `superseded_archive`, `attempt_recorder`, `artifact_reconciler`, `identity`, `run_id`, `provenance`, `soft_mode_review`, `orca_failure_classifier`, `orca_optimization_monitor`, `irc_trajectory`, `ml_quality`.
- S2 PEB refinements: `path_selector` (TS/INT seed selection), `path_profile`, `relaxed_scan_rescue`.
- Hierarchical AGENTS.md refresh (root, `rph_core/`, `rph_core/utils/`, new `tests/AGENTS.md`) with stale V3 references corrected.
- Design docs: V4 atom-mapping contract, V4 ML contract, S3 optimization/rescue normalization plan, S2 ORCA rescue unified selection plan.

### Changed

- Standardized the supported S4 runtime on ORCA: M062X/def2-SVP OPT/OptTS/FREQ followed by wB97M-V/def2-TZVPP SP.
- Upgraded the S4 manifest and checkpoint signature schemas to v3.
- Simplified S2 to one root-level `scan_profile.png` and retired legacy publication/diagnostic plot variants.
- Selected S2 TS guesses from refined B97-3c PATH extrema; xTB PATH estimates are diagnostics only.
- Reframed S2 INT output as an S3 search seed: a pre-TS basin when resolved, otherwise a pre-TS arc-length midpoint.
- CI gate `py_compile` target updated from removed `stage_calculator.py` to `refinement/engine.py`.
- `rph_core/__init__.py` package docstring corrected from stale "v5" to "v4 - S0–S4 DFT Pipeline".

### Fixed

- Propagated ORCA grid and SCF controls into optimization and frequency routes.
- Prevented failed S4 optimizations from being marked usable for ML or checkpointed as complete.

### Removed

- Retired legacy Kneedle, xTB-TS-priority, post-TS plateau, corridor, and multi-panel plotting logic from the active S2 flow.
- Deleted V3 remnants: `stage_calculator.py`, `step3_lowlevel/engine.py`, `step4_highlevel/engine.py` (replaced by `refinement/engine.py` + alias `__init__.py` subclasses).
- Removed stale `pytest.ini` `norecursedirs` entries for nonexistent `tests/deprecated{,_v3}`.
- Excluded `scripts/audit/` ML training scripts from the release scope (out-of-bounds per AGENTS.md; belong in `RPH_Postprocess`).

## [4.0.0] - 2026-07-13

### Added

- S0 mechanism validation and manifest generation.
- S1 CENSO-LITE conformer search with torsion-signature deduplication.
- S2 PEB scanning.
- S3 low-level ORCA B97-3c optimization and r2SCAN-3c single-point calculation.
- S4 high-level Gaussian M062X optimization and ORCA wB97M-V single-point calculation.
- Versioned manifests, checkpoint/resume state, structured UI events, and V4 contract tests.

### Changed

- V4 is the supported runtime: S0 mechanism → S1 CENSO-LITE → S2 PEB → S3 low-level → S4 high-level.
- Feature extraction and ML training remain external responsibilities of `RPH_Postprocess`.

### Removed

- V3 orchestration, `QCTaskRunner`, Berny/QST2/IRC rescue, and S2 pre-optimization.

### Validation

- Automated tests cover V4 protocol contracts, checkpointing, stage calculation, and UI adapters.
- Real WSL/QC validation remains governed by `docs/WSL_TEST_PLAN_V4.md`.
