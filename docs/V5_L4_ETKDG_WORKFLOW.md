# V5 L4 ETKDGv3 conformer-generation workflow

Date: 2026-12-10 · Status: new default for `v5.levels.L4`, pending real-acceptance
record in §6.

## 1. Why

The CREST GFN-FF iMTD-GC generation on the 138–139 atom silyl-protected test
substrates produced 45k–52k conformers and ran for **>16 h without finishing**
the first species.  The bottleneck is the search itself, not the downstream
GFN2/DFT work.  ETKDGv3 is a cheap, stereochemistry-aware distance-geometry
embedder; combined with a GFN-FF relaxation it recovers the same low-energy
region in minutes (pilot in §4).

## 2. Workflow

`conformer_generate` (CPU) is the only new job; `conformer_search` and the
r2SCAN-3c ranking single point are unchanged.

```text
ETKDGv3 embed N=2000 seeds
  -> GFN-FF opt (xtb --gff --opt tight, one xTB process per seed)
  -> energy window 6 kcal anchored on the GFN-FF minimum
  -> raw.xyz / accepted.xyz / stereo.jsonl / generation_manifest.json
conformer_search (GFN2-xTB tight, dedup, electronic-energy ranking)
  -> single_point (ORCA r2SCAN-3c)
```

The exchange contract is identical to AvgFlow/CREST:

| file | content |
|---|---|
| `raw.xyz` | every successful ETKDG seed after GFN-FF, with `E_GFNFF`/`rel_kcal` comments |
| `accepted.xyz` | frames inside `preselect_window_kcal` (default 6) |
| `stereo.jsonl` | one audit record per raw frame; gate recorded as disabled |
| `generation_manifest.json` | settings, hashes, counts, energies, no-gate provenance |
| `etkdg.log` | human-readable settings/timing |

The per-seed GFN-FF relaxation tree (`gfnff/conf_NNNN/`, ~8 MB/seed, mostly
`gfnff_topo` and xtb logs) is **not retained**: the generator deletes it right
after `raw.xyz` and `generation_manifest.json` are written.  The compact record
is the single `raw.xyz` (one relaxed frame per successful seed, with
`E_GFNFF=... rel_kcal=...` in the comment line) plus the manifest's
`energies_hartree` / `relative_energies_kcal` arrays.  `raw.xyz` is re-parsed
against the manifest during the deletion step, so the geometry/energy record is
verified before the scratch disappears.

The same storage policy is enforced for the rest of the job types by the V5
runner: once a job's `qc_asset.v1.json` and `assets/` are flushed,
`scratch_cleanup.prune_job_scratch` removes the per-conformer GFN2 `opt/conf_*`
tree and ORCA `*.gbw` / `*.densities` scratch.  Failed jobs keep their scratch
for diagnosis, and `rph-c cleanup --run <dir>` prunes an existing completed run
with the same rules.

## 3. Stereochemistry policy

ETKDGv3 embeds with `enforceChirality=True`; the requested tetrahedral centres
and E/Z bonds are encoded in the distance-geometry constraints.  The pilot
checked 100 reactant and 50 product conformers per row after GFN-FF with the
pipeline's own stereo gate and an independent `AssignStereochemistryFrom3D` /
isomeric-SMILES comparison: **350/350 accepted, zero global-mirror rescues,
zero inversions**.

Consequently this workflow removes the AvgFlow-style raw stereo gate **and**
the post-opt rejection (`stereo_gate: false` in the `conformer_search`
parameters).  Provenance is not hidden: the generation manifest records
`stereo_filtered: false`, `stereo_gate: "disabled"`,
`stereo_gate_reason: "etkdg_enforces_chirality"`, and the refinement evidence
records `checked: false`, `reason: "stereo_gate_disabled"`.

This is a deliberate quality trade-off.  Any new substrate class (different
ring systems, multiple E/Z bonds, stereogenic nitrogen) should be audited with
the same gate before relying on ETKDG's enforcement.

## 4. Configuration (defaults)

```yaml
v5.levels.L4.profile_id: v5_L4_etkdg_gfnff_gfn2_r2scan3c_v1
v5.levels.L4.jobs.conformer_generate:
  engine: etkdg
  method: ETKDGv3
  parameters:
    num_conformers: 2000
    num_threads: 0            # runtime cores_per_worker
    prune_rms_thresh: -1.0    # no RDKit pruning; CPU search dedups
    random_seed: 12648430
    use_random_coords: true
    use_small_ring_torsions: false
    use_macrocycle_torsions: false
    enforce_chirality: true
    max_atoms_exclusive: 500
    preselect_window_kcal: 6.0
    target_accepted: 256
    fallback_frames: 200
    gfnff: {opt_level: tight, workers: 0, max_failure_fraction: 0.05,
            timeout_seconds: 600}
v5.levels.L4.jobs.conformer_search.parameters.stereo_gate: false
v5.levels.L4.jobs.conformer_search.parameters.stereo.min_accepted: 200
```

`v5.engine_versions.etkdg` records the RDKit version.  CREST
(`engine: crest`) and AvgFlow (`engine: avgflow`) remain selectable; switching
back is a job-spec change and therefore changes the job key.

## 4.1 Low-yield fallback

A single GFN-FF collapse can anchor the 6 kcal window on an artefact.  On
row_065 reactant (2000 seeds, 2000 GFN-FF frames) one frame was 5.1 kcal below
the rest and the window retained only 5 frames; GFN2 later put that frame
~162 kcal/mol above a normal frame, confirming a force-field artefact.

The generator therefore no longer fails immediately when the window is short:

1. keep the 6 kcal window frames;
2. if `len(window) < target_accepted`, log a `low_yield` warning and fill with
   the lowest `fallback_frames` (default **200**) GFN-FF frames;
3. record `n_window_accepted`, `preselect_fallback: "lowest_n"` and
   `fallback_frames` in `generation_manifest.json`;
4. the CPU GFN2 `conformer_search` then applies the real energy window and
   ranking.  Its `min_accepted` is **200** so the fallback floor is admissible;
5. only if fewer than `fallback_frames` GFN-FF frames exist does generation
   fail with `low_yield`.

## 5. Cost model (pilot, 139 atoms, 10 cores)

| stage | measured |
|---|---|
| ETKDGv3 100 seeds (fast params) | 35.5 s embed + 22.2 s GFN-FF |
| GFN-FF single seed | ~1.7 s (single thread, 152 cycles) |
| projected 2000 seeds | ~12–25 min embed + ~6 min GFN-FF |
| projected 6 kcal accepted (~18%) | ~360 frames for the CPU GFN2 step |
| CREST reference | >16 h and not finished on the same species |

The projected generation stage is therefore **~1–2 orders of magnitude**
cheaper than CREST; the downstream GFN2 cost on ~360 frames is unchanged in
kind (though much smaller than CREST's 52k ensemble).

## 6. Real acceptance

Real `rph-c run --real` on row_067 with the new default (2000 seeds per
species, 10 cores):

| species | embedded | GFN-FF ok | accepted (6 kcal) | embed | GFN-FF | total |
|---|---:|---:|---:|---:|---:|---:|
| reactant | 2000 | 2000 | 265 | 476.0 s | 289.0 s | **766.6 s** |
| product | 2000 | 2000 | 443 | 493.9 s | 292.9 s | **786.8 s** |

The generation job reported **2 done, 0 failed** in `qc_asset.v1.json`; the
manifests carry `stereo_filtered: false`, `stereo_gate: "disabled"`, and the
real raw/accepted hashes.  A real GFN2 `conformer_search` on the 265 reactant
frames followed from the same output directory: **done in 2233.7 s (37 min
14 s)** on 10 workers, with `stereo.checked: false`,
`reason: "stereo_gate_disabled"`, `n_checked = n_accepted = 265`,
`post_opt_check: false`, `pass: true`; total `qc_asset` = **3 done, 0
failed**.  Reactant path total: 766.6 s generation + 2233.7 s search =
**3000.3 s (~50 min)**.  Exact command, paths and asset hashes:
`.v5_local/etkdg_acceptance_20261210/ACCEPTANCE_ETKDG.md`.
