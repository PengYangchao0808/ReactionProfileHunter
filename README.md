# ReactionProfileHunter

[English](README.md) | [中文](README.zh-CN.md)

<div align="center">

**Product-driven DFT reaction mechanism pipeline (S0-S4)**

[![Version](https://img.shields.io/badge/version-4.0.1-blue.svg)](https://github.com/PengYangchao0808/ReactionProfileHunter)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Code Style](https://img.shields.io/badge/code%20style-agents%20ready-success.svg)](AGENTS.md)

</div>

> **Project Stats:** about 101k lines of first-party product source in the five RPH packages (`rph_core`, `rph_e`, `rph_features`, `rph_ml`, `rph_service`; 247 Python files), measured 2026-12-10 as non-blank, non-comment lines before the Tier-0 kernels were added, plus the three Tier-0 kernels | **Agent Guide:** See [AGENTS.md](AGENTS.md) for coding standards

## First screen

| Question | Answer |
|---|---|
| **What is it?** | ReactionProfileHunter (RPH) is the product-driven DFT reaction-mechanism pipeline (frozen V4, S0-S4) and the home of the V5 backend packages: mechanism (RPH-P), planning/execution (RPH-C), feature extraction (RPH-F), labels/training (RPH-ML), RPH-E, the local RPH Service and three Tier-0 kernels; it is the only scientific backend, ACP is the frontend. |
| **How do I install it?** | From the checkout: `pip install -e .` (core: `rph-p` + `rph-c`), `pip install -e ".[cli-f]"`, `".[cli-t]"`, `".[service]"` (adds `rph-serve` and `rph-compute`), `".[v4-legacy]"`, `".[full]"`, `".[test]"`. The three Tier-0 kernels are bundled automatically. A plain clone also works without installation once the dependencies are present (`python -m ...` and the `bin/` wrappers put the repository root on `sys.path`). |
| **One supported command** (no QC binary, no data root, no input file) | `python -m rph_service.compute_cli --json capabilities` -- prints exactly one JSON line on stdout. Domain-CLI example (the synthetic graph ships with the repository): `bin/rph-c plan --graph tests/v5_fixtures/planning/synthetic_graph.json --level L2 --out <dir>`. |
| **Who owns the source?** | QCcalc Team (`pyproject.toml` `[project] authors`); repository <https://github.com/PengYangchao0808/ReactionProfileHunter>. |

---

## Overview

ReactionProfileHunter (RPH) is a product-driven automated DFT reaction mechanism pipeline (S0-S4) for transition state search and geometry optimization. Since round 3/4 it also carries the V5-layer backend packages of this repository -- RPH-E, RPH-P, RPH-C, feature extraction (RPH-F: `rph_features/`, `rph-f`) and labels/training (RPH-ML: `rph_ml/`, `rph-t`) -- the local RPH Service and, since 2026-12-10, three Tier-0 kernels. Feature extraction and ML training are therefore first-class packages here; the V4-era external companion `RPH_Postprocess` is historical (see "Feature extraction and ML training" below).

### Core capabilities

- Product-driven strategy: start from products and search reaction pathways backward
- Five-stage DFT pipeline: mechanism validation -> CENSO-LITE conformer search -> PEB retro scan -> low-level QC -> high-precision QC
- Fixed theory contract: CREST/GFN2 + B97-3c SP (S1), ORCA B97-3c -> r2SCAN-3c (S3), ORCA M062X -> ORCA wB97M-V (S4)
- Multi-engine support: Gaussian, ORCA, xTB, CREST
- Manifest-based checkpoint/resume with per-structure failure isolation
- WSL live status viewer (`rph_watch`)
- Dataset-only entry: no SMILES mode

### Use cases

- Mechanistic studies of organic reactions (cycloadditions, rearrangements, substitutions)
- Transition state prediction and validation
- Reaction dataset building and high-throughput screening
- Machine-learning dataset generation (features via `rph-f` / `rph_features`, labels and training via `rph-t` / `rph_ml` -- all in this repository)

---

## Key features

### V4 architecture — fixed S0-S4 pipeline

The V4 pipeline replaces the V3 Berny/QST2/IRC rescue chain and SMILES entry with a clean, reproducible protocol:

| Stage | Protocol | Detail |
|-------|----------|--------|
| S0 | Trusted dataset mechanism validation | Reads Reaxys-cleaned CSV; resolves forming bonds, atom mapping, reaction type |
| S1 | CENSO-LITE conformer search | CREST/GFN2 sampling + ORCA B97-3c SP ranking + xTB mRRHO. No DFT OPT/FREQ. |
| S2 | PEB retro scan | xTB potential-energy-bond scan from S1 selected conformer; produces TS guess + intermediate |
| S3 | Low-level QC | ORCA B97-3c OPT/OptTS + Freq; ORCA r2SCAN-3c SP (CPCM acetone) |
| S4 | High-precision QC | ORCA M062X OPT/OptTS + Freq; ORCA wB97M-V SP (CPCM acetone) |

Pipeline flow:

```
CSV reaction record -> S0 (mechanism) -> S1 (CENSO-LITE) -> S2 (PEB)
                                                              |
                                                              v
                                               S3 (B97-3c OPT + r2SCAN-3c SP)
                                                              |
                                                              v
                                               S4 (M062X OPT + wB97M-V SP)
                                                              |
                                                              v
                                               RPH-F / RPH-ML, in this repository (the V4-era
                                                 external RPH_Postprocess is historical)
                                                 -> features (`rph-f`), ML datasets (`rph-t`)
```

Historical note: until the V4 era the step after S4 was an external companion
package, `RPH_Postprocess` (command `rph-features extract`). Since round 3/4
feature extraction and ML training are first-class packages of this repository
(`rph_features/` / `bin/rph-f`, `rph_ml/` / `bin/rph-t`); the supported commands
are the V5 ones listed under "V5 stage 1" and "Feature extraction and ML
training" below.

### Removed V3 features

The following V3 capabilities are not part of V4:

- SMILES-only pipeline entry (removed; CSV dataset is the only input)
- Berny / QST2 rescue / IRC validation chain
- S1 DFT OPT or DFT SP (S1 is CENSO-LITE only)
- Two-stage conformer funnel (GFN0 -> GFN2 -> DFT)
- Lewis acid calibration subsystem
- `reaction_profiles` config section
- DR aggregator and condition_feature_merger
- `QCTaskRunner` and legacy `CheckpointManager`
- S4 as feature extraction (now high-precision QC)

### Technical highlights

- Molecular autonomy: each molecule has its own working directory (S1_ConfSearch/[molecule]/)
- Per-structure failure isolation: a failed S4 job never deletes usable S3 outputs
- Manifest-based handoffs: each stage writes a versioned manifest; the next stage reads it
- Sandbox isolation: each QC task runs in an isolated sandbox
- `pipeline.state` driven resumability: re-run the same command to continue

---

## Project Structure

```
ReactionProfileHunter/
├── rph_core/              # Core source — absolute imports only
│   ├── v4_orchestrator.py # V4 pipeline orchestration + CLI (V4Orchestrator)
│   ├── __main__.py        # python -m rph_core entry point
│   ├── v4_watch.py        # WSL live status viewer
│   ├── steps/             # S0-S4 implementations
│   │   ├── conformer_search/  # S1 CENSO-LITE engine
│   │   ├── mechanism_classifier/  # S0 mechanism validation
│   │   ├── step2_retro/       # S2 PEB scanner
│   │   ├── refinement/        # Unified S3/S4 RefinementEngine (3-pass DAG)
│   │   ├── step3_lowlevel/    # S3 backward-compat alias (LowLevelEngine)
│   │   ├── step4_highlevel/   # S4 backward-compat alias (HighLevelEngine)
│   │   └── fidelity_profile.py  # FidelityProfile — S3/S4 stage policy
│   └── utils/             # QC/IO/checkpoint infrastructure
│       ├── qc_interface.py     # All QC calls route here
│       ├── v4_checkpoint.py    # V4 manifest-based checkpoint
│       ├── qc_jobs.py          # QC job spec mapping
│       └── qc_models.py        # QC data models
├── rph_e/                # RPH-E: literature graph, workspace, review, mapping (library)
├── rph_features/         # RPH-F: intrinsic features (bin/rph-f)
├── rph_ml/               # RPH-ML: labels, folds, training (bin/rph-t)
├── rph_service/          # RPH Service: the only writer of research data (rph-serve, rph-compute)
├── acp_contracts/        # Tier-0 kernel: contracts (canonicalization, crosswalk, legacy hash wrappers)
├── acp_chem_core/        # Tier-0 kernel: units, geometry, identity, AtomUID maps, atom-map handling
├── acp_qc_io/            # Tier-0 kernel: read-only ORCA text parsing
├── contracts/            # Cross-language schema source of acp_contracts (JSON Schema, vectors, crosswalk)
├── packages/             # Distribution projects of the three kernels (packages/acp-*)
├── bin/                  # CLI wrappers (sys.path + main())
│   ├── rph-p, rph-c, rph-f, rph-t   # V5 domain CLIs (console scripts when installed)
│   ├── rph-serve         # Local service (FastAPI/uvicorn, /api/rph/v1)
│   ├── rph-compute       # ComputePort CLI (offline replay / dry run only)
│   ├── rph-flow          # Checkout-only composition script (E -> P -> C -> F -> ML)
│   ├── rph_run           # Frozen V4 entry point (reproduce past runs only)
│   └── rph_watch         # WSL live status viewer (frozen V4)
├── config/               # Runtime configuration (single source of truth)
│   └── defaults.yaml     # All config keys
├── tests/                # pytest test suite (flat layout; see tests/AGENTS.md)
│   ├── conftest.py       # Adds repo root to sys.path
│   └── fixtures/         # Static test data
├── scripts/              # Utility scripts & CI tools
│   ├── ci/check_imports.py   # Import style gate
│   └── *.py / *.sh           # Data build, analysis
├── rph_benchmark/        # Stand-alone evaluation suite
│   ├── confsearch/       # Conformer search protocol benchmarks
│   └── dft_theory/       # DFT method benchmarks
├── docs/                 # Design docs & analysis reports
├── AGENTS.md             # V4 agentic coding guide
├── README.md             # <- You are here
└── README.zh-CN.md       # Chinese version
```

---

## Quick start

### System requirements

| Component | Requirement |
|-----------|-------------|
| Operating system | Linux (Ubuntu 20.04+ or CentOS 7+ recommended) |
| Python | 3.11 or newer (enforced by `pyproject.toml`) |
| Memory | 16 GB minimum (64 GB recommended) |
| CPU | Multi-core CPU (16+ cores recommended) |

### Quantum chemistry dependencies

V4 requires all of the following for full S0-S4 operation:

- ORCA — S1 B97-3c ranking plus all S3/S4 DFT jobs
- xTB — S1 mRRHO thermochemistry, S2 PEB scan
- CREST — S1 conformer sampling

### Installation

1. Clone the repo
   ```bash
   git clone https://github.com/PengYangchao0808/ReactionProfileHunter.git
   cd ReactionProfileHunter
   ```

2. Install the package in editable mode (Python 3.11+). Each console script has
   its own dependency profile, so a domain CLI can run without the Web/ML stack:
   ```bash
   pip install -e .                 # core: rph-p + rph-c
   pip install -e ".[cli-f]"        # + rph-f (pandas/pyarrow tables)
   pip install -e ".[cli-t]"        # + rph-t (pandas/pyarrow/scikit-learn/openpyxl)
   pip install -e ".[service]"      # + rph-serve, rph-compute and every research command
   pip install -e ".[v4-legacy]"    # dependencies of the frozen V4 entries (run bin/rph_run from the checkout; not exported)
   pip install -e ".[full]"         # complete runtime set (pre-split install)
   pip install -e ".[test]"         # + pytest (combine freely with other extras)
   ```

   Editable mode is the supported form for pipeline execution: the V4/V5
   pipelines resolve `config/defaults.yaml` relative to the checkout, so the
   repository tree must stay the execution location. Installed CLIs accept
   explicit `--config` paths. `pip install -r requirements.txt` (no packaging)
   remains supported and keeps the `bin/` wrappers usable; it is generated from
   the base dependencies plus the `[full]` + `[test]` profiles.

   The distribution is `reaction-profile-hunter`; it provides the packages
   `rph_core`, `rph_e`, `rph_features`, `rph_ml`, `rph_service`, the three Tier-0
   kernels (`acp_contracts`, `acp_chem_core`, `acp_qc_io`; bundled automatically
   from this single source), and the console scripts `rph-p`, `rph-c`, `rph-f`,
   `rph-t`, `rph-serve` and `rph-compute` (the last two need the `[service]`
   profile for their dependencies)
   (`rph_benchmark/` is repository-internal and not packaged). `bin/rph-flow` is
   a **checkout-only** orchestration script: it is not installed as a console
   script and must be run as `python bin/rph-flow ...` from the checkout.

   Rule C-3: `rph-p`, `rph-c`, `rph-f`, `rph-t` and `bin/rph-flow` refuse to
   write into a data root owned by a live `rph-serve` (`forbidden_writer`, exit
   code 2); temporary development directories stay writable. The check lives in
   `rph_core/utils/write_guard.py` and has no Web-framework dependency. ComputePort
(`rph-compute`) uses its own exit classes 0-5: there the same condition
(`WriteForbidden`) maps to exit code **5**, not 2 (see "ComputePort" below).

3. Configure QC executables

   Edit `config/defaults.yaml` and fill in installed paths:
   ```yaml
   executables:
      orca:
       path: "/path/to/orca/orca"
       ld_library_path: "/path/to/orca"
     xtb:
       path: "/path/to/xtb/bin/xtb"
     crest:
       path: "/path/to/crest/crest"
   ```

4. Verify the environment
   ```bash
   python -m pytest -q
   ```

### Basic usage

#### CLI entry (dataset-only)

V4 does not accept SMILES input. You must provide a trusted Reaxys-cleaned CSV:

```bash
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001
```

#### Partial pipeline run

Use `--stop-after` to run only selected stages:

```bash
# Run S0 through S1 only (conformer search)
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s1

# Run through S3 only (skip high-precision S4)
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s3
```

Resume is strict by default. If a completed stage no longer matches the active
scientific configuration, RPH stops before launching QC and reports the
checkpoint difference. Choose the intended action explicitly:

```bash
# Recalculate S1 and invalidate S2-S4
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s2 --recompute-from s1

# Keep the completed S0/S1 artifacts and begin new work at S2
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --stop-after s2 --resume-policy use-existing-upstream --start-from s2
```

The first invocation also freezes its configuration in `run.config.json`.
All resumable stage and variant state is stored in `pipeline.state`; legacy
`.rph/checkpoint.json` files are imported read-only.

#### WSL live status viewer

While a pipeline is running, monitor progress in another terminal:

```bash
bin/rph_watch --output ./Output/RXN_000001 --watch
```

#### Custom config

```bash
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --config config/custom.yaml
```

#### Python API

```python
from pathlib import Path
from rph_core.v4_orchestrator import V4Orchestrator
from rph_core.steps.mechanism_classifier.s0_record import load_s0_reaction_record

record = load_s0_reaction_record(Path("data/trusted_reactions.csv"), "RXN_000001")
orchestrator = V4Orchestrator()
result = orchestrator.run(record, Path("./Output/RXN_000001"), stop_after="s4")
if result.get("success"):
    print(f"Pipeline completed. Manifests: {result}")
```

#### Entry points

| Method | Command | Notes |
|--------|---------|-------|
| CLI script | `bin/rph_run --csv <file> --rx-id <id> --output <dir>` | Adds repo root to sys.path |
| Retired | `bin/rph` (old V4 short alias) | Retired 2026-12-10: it imported the deleted `rph_core.orchestrator`; use `bin/rph_run` |
| Python module | `python -m rph_core --csv <file> --rx-id <id> --output <dir>` | Same flags, relies on Python path |
| Programmatic | `V4Orchestrator().run()` | Full control, returns dict |

---

## Detailed documentation

### Architecture overview

V4 is a sequential pipeline driven by manifest-based handoffs:

```
  CSV row
     |
     v
S0_Mechanism/mechanism.json -- forming_bonds, reaction_type, mapping
     |
     v
S1_ConfSearch/product/manifest.json -- selected.xyz, candidates, energies
     |
     v
S2_PEB/manifest.json -- peb_peak (TS guess), intermediate_seed, scan_profile
     |
     v
S3_LowLevel/manifest.json -- per-structure opt, freq, sp results
     |
     v
S4_HighLevel/manifest.json -- per-structure high-precision opt, freq, sp results
     |
     v
pipeline.result.json -- final summary
```

Stages are idempotent. Each writes its manifest and a signature. Re-running the same command reuses valid checkpoints and re-executes only incomplete stages.

### Inter-stage handoffs

| Source | Destination | Artifacts |
|--------|-------------|-----------|
| S0 record | S1 | forming_bonds (map-space), reaction_type |
| S1 manifest | S2 | `selected.xyz`, candidate energies |
| S2 manifest | S3 | `peb_peak` (TS guess), `intermediate_seed`, forming_bonds (xyz indices) |
| S3 manifest | S4 | Per-structure opt/sp/freq results, opt_xyz, status, usable_for_ml |
| S4 manifest | historical: the external `RPH_Postprocess` (V4 era) | High-precision energies, optimized geometries, frequency data. The supported in-repo feature path is the V5 one (`bin/rph-f extract` on `qc_asset.v1.json` assets, RPH-F); see "Feature extraction and ML training" below |

### Theory contract

```
S1: CREST/GFN2 conformational sampling
    + ORCA B97-3c single-point ranking
    + xTB GFN1 mRRHO thermochemistry
    No DFT optimization or DFT single-point for geometry refinement.

S3: ORCA B97-3c OPT (minimum) / OptTS (TS) + independent Freq (TS only)
    -> ORCA r2SCAN-3c SP
    Solvent: CPCM(acetone)

S4: ORCA M062X/def2-SVP OPT / OptTS + independent Freq (TS only)
    -> ORCA wB97M-V/def2-TZVPP SP
    Solvent: CPCM(acetone)
```

All methods, paths, resources and timeouts are defined in `config/defaults.yaml` under `theory.s3_low_level` and `theory.s4_high_precision`.

### Output contract

The pipeline produces these authoritative files:

```
Output/<rx_id>/
├── S0_Mechanism/mechanism.json
├── S1_ConfSearch/product/manifest.json
├── S2_PEB/manifest.json
├── S3_LowLevel/manifest.json
├── S4_HighLevel/manifest.json
├── pipeline.state
├── pipeline.result.json
├── rph_v4.log
```

`forming_bonds` are authoritative in the S0 manifest and use 0-based XYZ indices. Each S3/S4 structure record retains input geometry, optimized geometry (when available), output files, energies, status and `usable_for_ml`.

### Example output tree

```
Output/RXN_000001/
├── .rph_schema.json
├── pipeline.result.json
├── pipeline.state
├── rph_v4.log
├── S0_Mechanism/
│   ├── mechanism.json
├── S1_ConfSearch/
│   ├── product/
│   │   ├── manifest.json
│   │   ├── selected.xyz
│   │   └── raw_censo/
│   └── manifest.json
├── S2_PEB/
│   ├── manifest.json
│   ├── scan_profile.json
│   ├── ts_guess.xyz
│   └── intermediate.xyz
├── S3_LowLevel/
│   ├── manifest.json
│   ├── status.json
│   ├── events.jsonl
│   ├── product/
│   │   ├── opt/
│   │   └── sp/
│   ├── product_int/
│   │   ├── opt/
│   │   └── sp/
│   └── product_ts/
│       ├── opt_ts/
│       ├── freq/
│       └── sp/
├── S4_HighLevel/
│   ├── manifest.json
│   ├── status.json
│   ├── events.jsonl
│   ├── s4.log
│   ├── product/
│   │   ├── opt/
│   │   └── sp/
│   ├── product_int/
│   │   ├── opt/
│   │   └── sp/
│   └── product_ts/
│       ├── opt_ts/
│       ├── freq/
│       └── sp/
```

### Feature extraction and ML training (in this repository)

Feature extraction and label/training are first-class packages of this
repository since round 3/4: RPH-F (`rph_features/`, `bin/rph-f`) and RPH-ML
(`rph_ml/`, `bin/rph-t`). They read the V5 exchange files
(`reaction_graph.v1.json`, `qc_asset.v1.json`, `observations.parquet`), so they
need no separate package and no external companion:

```bash
bin/rph-f extract --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> --out <dir>
bin/rph-t import-workbook --workbook <workbook.xlsx> --out <dir>
bin/rph-t fit     --observations <observations.parquet> --features <feature-dir> --out <dir>
```

`rph-f extract` writes `features.v1.json`, `feature_provenance.v1.json` and the
`species_features.parquet` / `path_features.parquet` / `pair_features.parquet`
tables; `rph-t` writes `observations.parquet`, the fold and out-of-fold
prediction tables, `coverage.v1.json` and `models.v1.json` (see "V5 stage 1"
below and [`AGENTS.md`](AGENTS.md), "Final architecture").

Historical note: in the V4 era these steps were delegated to the external
companion `RPH_Postprocess` (command
`rph-features extract --rph-run <run> --output <dir>`, products
`features_raw.csv` / `features_mlr.csv` / `feature_meta.json`). That companion
is not part of this repository and is no longer the supported path; the
commands above are.

### V5 stage 1 — nitrone [3+2] full-table mechanism and training

V5 stage 1 turns the single-reaction V4 pipeline into a four-workstream, asset-driven
pipeline for the nitrone `[3+2]` table: chemistry definition (**P**), theory-level
planning/execution (**C**), independent intrinsic features (**F**) and label/training
(**T**).  All four workstreams exchange versioned files (`reaction_graph.v1.json`,
`qc_asset.v1.json`, `*_features.parquet`, `observations.parquet`) whose schemas live in
`rph_core/v5/contracts.py`.

```bash
# Four CLI entry points (thin wrappers in bin/)
bin/rph-p compile --candidates <structure_candidates.v1.json> --edits <approved_edits.v1.json> \
                  --template "[3+2]" --out <dir>
bin/rph-c plan    --graph <reaction_graph.v1.json> --level L2 --out <dir>
bin/rph-c run     --graph <reaction_graph.v1.json> --obligations <obligations.json> \
                  --out <dir> --dry-run
bin/rph-f extract --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> --out <dir>
bin/rph-t import-workbook --workbook <workbook.xlsx> --out <dir>
bin/rph-t fit     --observations <observations.parquet> --features <feature-dir> --out <dir>
```

The **dry-run** executor records contract-shaped QC assets with deterministic synthetic
evidence and never launches ORCA/CREST/xTB; it exists so P→C→F→T can be integrated and
tested without compute.  Real level jobs (L4 conformers, L2 standard mechanism, L3 fast
path search, L1 anchors) are planned for WSL/HPC execution.

End-to-end demo on synthetic fixtures:

```bash
python scripts/v5/m0_demo.py --out .v5_local/m0_demo
```

Documentation: [`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`](docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md)
(plan), [`docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md)
(exchange formats), [`docs/V5_STAGE1_IMPLEMENTATION_REPORT.md`](docs/V5_STAGE1_IMPLEMENTATION_REPORT.md)
(implementation status and M0 verification).

### Tier-0 kernels (runbook T04)

Three import packages live at the repository root next to `rph_core`, `rph_e`,
`rph_features`, `rph_ml` and `rph_service`, so a plain checkout works without
installation (`python -m ...` and the `bin/` wrappers see them). They hold the
existing pure functions, moved -- no new chemistry, no re-hashing.

| Kernel | What it is |
|---|---|
| `acp_contracts/` | Contracts: the named canonicalization `acp.canonical-json.v1+sha256`, the data-driven legacy ID/status crosswalk, generated Pydantic models, and named wrappers that reproduce the three LEGACY algorithms (JCS / V5 canonical / service sorted JSON). Existing ids and digests are never re-hashed. |
| `acp_chem_core/` | Chemistry and geometry: units with CODATA 2018, 3D geometry with Kabsch (`allow_reflection=False` default), six-level identity where `charge=None` / `multiplicity=None` stays `None`, the reversible AtomUID <-> source position <-> XYZ map, pure atom-map handling. RDKit is imported only by `acp_chem_core.topology`. |
| `acp_qc_io/` | Read-only ORCA text parsing: every parser returns a `ParseResult[T]` with `parse_state` (`complete` / `partial` / `failed`), `source_sha256`, diagnostics and termination evidence. A truncated or missing section never yields a fake `0.0` / `None` success; thermochemistry needs an explicit `ThermoProtocol`; the parser never issues a scientific verdict. |

- **Purity.** A kernel imports no `rph_*` package and no `subprocess`, `sqlite3`,
  `argparse` / `click`, environment, `print`, network or relative-parent paths.
  The only kernel-to-kernel edges the layering gate allows are
  `acp_chem_core -> acp_contracts` and `acp_qc_io -> acp_contracts` /
  `acp_chem_core`, each declared in that kernel's own `pyproject.toml`. Domain
  packages may import a kernel, never the reverse. Enforced by
  `tests/test_kernel_layering.py` plus each kernel's own purity test.
- **Where things live.** `packages/acp-contracts/`, `packages/acp-chem-core/` and
  `packages/acp-qc-io/` are the independently buildable distribution projects
  (`pyproject.toml` with `package-dir = {"" = "../.."}`, README, tests); the
  cross-language schema source is `contracts/` (JSON Schema, golden vectors,
  `crosswalk/legacy-status-crosswalk.v1.json`). The root distribution
  (`pip install reaction-profile-hunter`) bundles the three kernels from this
  single source. A standalone kernel **sdist is not a supported artifact yet**
  (wheel only). Module and function names: `packages/<name>/README.md`.
- **Tests** (each kernel's own suite; the root `tests/` suite does not collect
  them and only keeps the layering gate):

  ```bash
  python -m pytest -q packages/acp-contracts/tests
  python -m pytest -q packages/acp-chem-core/tests
  python -m pytest -q packages/acp-qc-io/tests
  ```

### ComputePort (runbook T06)

`rph-compute` (console script `rph_service.compute_cli:main`, checkout wrapper
`bin/rph-compute`, also `python -m rph_service.compute_cli`) is the protocol
front end of the RPH Service control plane: six commands `capabilities` /
`status` / `collect` / `submit` / `resume` / `cancel`.

- **Offline replay and dry run only.** `real` is refused (exit class 2); there is
  no permit path through ComputePort and `rph-compute` never launches a compute
  job itself.
- **One write entry.** Every state change goes through
  `rph_service.application.execute_command`; one static provider (`rph-c`), no
  fallback. Idempotent on `request_id`: the same payload replays the recorded
  outcome, a different payload with the same id is a conflict (exit class 2).
- **Envelope.** `--json` prints exactly one JSON line on stdout with seven
  top-level keys (`schema_version`, `command`, `ok`, `exit_code`, `error`,
  `request_id`, `data`); logs go to stderr.
- **The in-process CLI is a short-lived single writer.** While `rph-serve` owns
  the data root, `submit` / `resume` / `cancel` answer exit 4 (use HTTP);
  `status` / `collect` work read-only next to a live server.
- **HTTP.** `POST /api/rph/v1/compute` and
  `GET /api/rph/v1/compute/capabilities`, on the same FastAPI surface as the
  rest of `/api/rph/v1`; the HTTP status follows the exit class (0 -> 200,
  1 -> 500, 2 -> 400 with 401 / 403 / 404 / 409 for specific codes, 3 -> 422,
  4 -> 503, 5 -> 410).

```bash
# no data root, no input file, no QC binary
python -m rph_service.compute_cli --json capabilities

# the other five commands address a service data root
python -m rph_service.compute_cli --json --data-root <root> --token=<token> \
    submit --request-id req-1 --capability-id qc.geometry_opt@L2 --execution-mode dry_run --graph graph.json
python -m rph_service.compute_cli --json --data-root <root> --token=<token> status --request-id req-1
python -m rph_service.compute_cli --json --data-root <root> --token=<token> collect --request-id req-1
python -m rph_service.compute_cli --json --data-root <root> --token=<token> \
    cancel --request-id stop-1 --run-id req-1 --reason "..."
```

| Exit code | Meaning |
|---|---|
| 0 | the command was handled -- **not** "the science passed" (the outcome is in `data`) |
| 1 | program error (keep the logs, do not retry automatically) |
| 2 | contract or parameter error (bad JSON, unknown command / capability, refused execution mode, request conflict) |
| 3 | science validation failed; an automatic retry is forbidden |
| 4 | transient external failure (data root busy, database locked): may retry with the same `request_id` |
| 5 | retired-writer write forbidden (`WriteForbidden`). The domain CLIs `rph-p` / `rph-c` / `rph-f` / `rph-t` / `rph-flow` keep exit code 2 for the same condition. |

`rph-compute` is installed with the `[service]` profile (its write commands reach
the F/ML APIs); the `capabilities` one-liner itself runs on the base dependencies.
Implementation record:
[`docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md`](docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md).

---

## Configuration guide

### QC executables

```yaml
executables:
  gaussian:
    path: "/opt/software/gaussian/g16/g16"
    root: "/opt/software/gaussian/g16"
  orca:
    path: "/opt/software/orca/orca"
    ld_library_path: "/opt/software/orca"
  crest:
    path: "/opt/software/crest/crest"
  xtb:
    path: "/opt/software/xtb/bin/xtb"
```

### Resources

```yaml
resources:
  mem: "32GB"
  nproc: 16
  orca_maxcore_safety: 0.65
```

### S3 low-level theory

```yaml
theory:
  s3_low_level:
    optimization:
      engine: orca
      method: B97-3c
      solvent: acetone
      solvent_model: CPCM
      route_minimum: "Opt"
      route_ts: "OptTS"
      frequency:
        enabled_for_ts: true
        imaginary_cutoff_cm1: -50.0
    single_point:
      engine: orca
      method: r2SCAN-3c
      solvent: acetone
      solvent_model: CPCM
```

### S4 high-precision theory

```yaml
theory:
  s4_high_precision:
    optimization:
      engine: orca
      method: M062X
      basis: def2-SVP
      aux_basis: def2/J
      solvent: acetone
      solvent_model: CPCM
      route_minimum: Opt
      route_ts: OptTS
      grid: DefGrid3
      scf: TightSCF
      frequency:
        enabled_for_ts: true
        imaginary_cutoff_cm1: -50.0
    single_point:
      engine: orca
      method: wB97M-V
      basis: def2-TZVPP
      aux_basis: def2/J
      solvent: acetone
      solvent_model: CPCM
```

### S1 CENSO-LITE

```yaml
step1:
  protocol: censo_lite
  censo_lite:
    crest:
      gfn_level: 2
      search_mode: imtd_smtd
      energy_window_kcal: 6.0
      solvent: acetone
    ranking:
      engine: orca
      method: B97-3c
      solvent: acetone
    xtb_thermo:
      enabled: true
      gfn_level: 1
      temperature_k: 298.15
    deduplication:
      backend: torsion_signature
      heavy_atom_rmsd_prefilter_A: 0.25
      torsion_bin_deg: 20.0
```

### PEB scan

```yaml
step2:
  scan:
    topology_guard_enabled: true
    scan_start_distance: 4.0
    scan_end_distance: 1.5
    scan_steps: 24
    retry_on_boundary_maximum: true
```

### Config file locations

- Main config: `config/defaults.yaml`

---

## Tests

### Run Tests
```bash
# All tests
pytest -v tests/

# V4 protocol contract tests
pytest tests/test_v4_protocol_contract.py -v

# V4 checkpoint tests
pytest tests/test_v4_checkpoint.py -v

# V4 stage calculator tests
pytest tests/test_v4_stage_calculator.py -v

# With coverage
pytest --cov=rph_core --cov-report=html
```

### Import Style Check (CI Gate)
```bash
python scripts/ci/check_imports.py rph_core
```

### Notes
- `tests/conftest.py` adds the repo root to `sys.path`, so tests can run without editable install.
- Integration tests use mocked QC calculations and do not require real ORCA binaries.
- V3 tests have been removed; the full suite runs in-place under `tests/`.
- See [AGENTS.md](AGENTS.md) for verification commands.

---

## Troubleshooting

### 1. Optional Gaussian backend executable not found

The supported V4 S0-S4 runtime does not use Gaussian. This only applies when
calling the retained compatibility interface directly.

Error:
```
FileNotFoundError: Gaussian executable not found: /opt/software/gaussian/g16/g16
```

Fix:
- Verify `executables.gaussian.path` in `config/defaults.yaml`
- Ensure Gaussian is installed and environment variables are configured
- Try running `g16 < test.gjf` to validate availability

### 2. Out-of-memory errors

Error:
```
Error termination via Lnk1e in /root/g16/g16
```

Fix:
- Lower `resources.mem` and `resources.nproc`
- Reduce `orca_maxcore_safety` in resources
- Use fewer scan steps in `step2.scan`

### 3. CENSO-LITE conformer search fails

Error:
```
RuntimeError: S1 manifest has no selected candidate
```

Fix:
- Increase CREST sampling time or energy window in `step1.censo_lite.crest`
- Check that ORCA and xTB executables are configured correctly
- Verify the input CSV row has a valid product SMILES

### 4. S3/S4 optimization fails for a specific structure

The pipeline continues with remaining structures when `continue_on_structure_failure` is enabled (default). Check the per-structure status in the manifest:

- If `opt_status` is not `complete`, inspect the ORCA output in the opt directory
- If `sp_status` is not `complete`, check the single-point output
- If `ts_frequency_valid` is `false`, inspect the frequency output for the imaginary mode

### 5. Pipeline does not resume correctly

Delete the `pipeline.state` and target stage manifest, then re-run:

```bash
rm -f Output/RXN_000001/pipeline.state
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001
```

### 6. S2 ORCA GFN2-xTB scan aborts with "otool_xtb not available"

ORCA's GFN-xTB implementation is a wrapper around the external `xtb` binary,
and ORCA only looks for it **inside the ORCA binary directory** (never PATH).
If `otool_xtb`/`xtb` are missing there, the scan fails with:

```
WARNING: otool_xtb not available. Trying xtb instead ... failed!
  ===> : Please provide the xtb executables in the same path as where the orca binaries are located.
```

Fix — make `xtb` discoverable next to the ORCA executable (replace paths as
needed):

```bash
ln -s /opt/software/xtb/bin/xtb /opt/software/orca/xtb
```

Then re-run with `--refresh-stages s2`. The S2 GFN2-xTB scan uses ALPB
solvation (CPCM/SMD is rejected by ORCA's xTB implementation).

### Logs

V4 logs to `rph_v4.log` in the output directory:

```bash
tail -f Output/RXN_000001/rph_v4.log
```

### Debug mode

```bash
bin/rph_run --csv data/trusted_reactions.csv --rx-id RXN_000001 --output ./Output/RXN_000001 --log-level DEBUG
```

### Getting help

1. Check GitHub Issues: https://github.com/PengYangchao0808/ReactionProfileHunter/issues
2. Provide logs and config files
3. Provide a minimal reproducible example

---

## Documentation Index

| Document | Contents |
|----------|----------|
| [`AGENTS.md`](AGENTS.md) | V4 coding guide -- build/test commands, code style, conventions |
| [`rph_core/AGENTS.md`](rph_core/AGENTS.md) | Core package architecture & code map |
| [`rph_core/steps/AGENTS.md`](rph_core/steps/AGENTS.md) | Step architecture & output contracts |
| [`rph_core/steps/conformer_search/AGENTS.md`](rph_core/steps/conformer_search/AGENTS.md) | CENSO-LITE conformer search |
| [`rph_core/steps/step2_retro/AGENTS.md`](rph_core/steps/step2_retro/AGENTS.md) | PEB scanner |
| [`rph_core/steps/refinement/AGENTS.md`](rph_core/steps/refinement/AGENTS.md) | Unified S3/S4 RefinementEngine |
| [`rph_core/utils/AGENTS.md`](rph_core/utils/AGENTS.md) | QC/IO/checkpoint infra reference |
| [`config/AGENTS.md`](config/AGENTS.md) | Config structure notes |
| [`tests/AGENTS.md`](tests/AGENTS.md) | Test organization and conventions |
| [`scripts/AGENTS.md`](scripts/AGENTS.md) | Scripts & CI tools notes |
| [`rph_benchmark/AGENTS.md`](rph_benchmark/AGENTS.md) | Benchmark suite documentation |
| [`docs/RPH_V4_COMPLETION_MASTER_PLAN.md`](docs/RPH_V4_COMPLETION_MASTER_PLAN.md) | V4 architecture master plan |
| [`docs/WSL_TEST_PLAN_V4.md`](docs/WSL_TEST_PLAN_V4.md) | WSL test plan and gates T0-T6 |
| [`docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md`](docs/RPH_V5_STAGE1_DEVELOPMENT_PLAN.md) | V5 stage-1 plan: nitrone [3+2] full-table mechanism jobs and training |
| [`docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`](docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md) | V5 exchange formats, schemas and CLI contract |
| [`docs/V5_STAGE1_IMPLEMENTATION_REPORT.md`](docs/V5_STAGE1_IMPLEMENTATION_REPORT.md) | V5 stage-1 implementation report and M0 verification |
| [`docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md`](docs/RPH_POST_STAGE1_RESEARCH_ROADMAP.md) | Post-stage-1 research roadmap: WP0–WP10, falsifiable hypotheses H1–H6, M0–M6 gates, Phorbol prospective validation |
| [`docs/RPH_V5_Agentic_Architecture_Spec.md`](docs/RPH_V5_Agentic_Architecture_Spec.md) | Five-module agentic architecture spec: E/P/C/F/M boundaries, six iron rules, three-level physics equation IR, Orchestrator and Blackboard |
| [`docs/RPH_P_V5.2_DEVELOPMENT_PLAN.md`](docs/RPH_P_V5.2_DEVELOPMENT_PLAN.md) | RPH-P V5.2 development plan: minimal reaction classification, core competition graph, effective terminal-state model, residual-driven recursion and the `rph-p/5.2` contract |
| [`docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md`](docs/RPH_C_V5.1_DEVELOPMENT_PLAN.md) | RPH-C V5.1 development plan: CREST/GFN-FF conformer search, reverse single-ended GSM path search, multi-fidelity QC with cross-level reuse, F1–F4 descriptors, benchmark gates and the P0/P1/P2 boundary |
| [`docs/CLI_SERVICE_INDEPENDENCE_2026-12-10.md`](docs/CLI_SERVICE_INDEPENDENCE_2026-12-10.md) | CLI / Service dependency inversion, install profiles and the entry-point rulings (2026-12-10) |
| [`docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md`](docs/ACP_V3_KERNELS_AND_COMPUTEPORT_2026-12-10.md) | Implementation record of the three Tier-0 kernels and ComputePort (2026-12-10) |

---

## Citation

If you use ReactionProfileHunter in research, please cite:

```bibtex
@software{reactionprofilehunter2025,
  title = {ReactionProfileHunter: Automated Reaction Mechanism Exploration},
  author = {Peng Yangchao},
  year = {2026},
  url = {https://github.com/PengYangchao0808/ReactionProfileHunter},
  version = {4.0.1}
}
```

### Resources

- Theory background: Houk group methodology, Grimme GFN-xTB papers, wB97M-V benchmark reports
- Tool docs:
  - https://gaussian.com/man/
  - https://sites.google.com/site/orcainputlibrary/
  - https://xtb-docs.readthedocs.io/

---

## Contributing

1. Fork the repo
2. Create a feature branch: `git checkout -b feature/amazing-feature`
3. Commit changes: `git commit -m "Add amazing feature"`
4. Push: `git push origin feature/amazing-feature`
5. Open a pull request

### Code Standards

- Use `pathlib.Path` for all paths (no string paths)
- Use `logging.getLogger(__name__)` or `LoggerMixin` (no `print()` in library code)
- Keep output directories idempotent: reuse existing outputs to avoid reruns
- All QC calls must go through `utils/qc_interface.py`
- Route every external QC job through `qc_jobs.py` and the existing QC interfaces
- **Absolute imports only** -- no multi-dot relative imports (e.g., `from rph_core.utils...` not `from ...utils`)
- Never add `subprocess.run` to a stage module
- Preserve XYZ, output logs and failure diagnostics when a job degrades
- A failed S4 job must never delete or replace usable S3 outputs
- Every stage writes a versioned manifest and is resumable through `pipeline.state`
- See [AGENTS.md](AGENTS.md) for complete coding guidelines

### Tests

- New features must include unit tests
- All tests must pass: `python -m pytest -q`
- Keep coverage above 80%

### Documentation

- Update relevant `AGENTS.md` files
- Add usage examples for new features
- Update version in `rph_core/version.py` and README badges

---

## License

This project is released under the MIT License. See `LICENSE`.

---

## Contact

- Author: Peng Yangchao
- Project: https://github.com/PengYangchao0808/ReactionProfileHunter
- Issues: https://github.com/PengYangchao0808/ReactionProfileHunter/issues

---

## Acknowledgements

- Prof. Houk: dual-level computation guidance
- Grimme group: xTB and CREST
- Gaussian and ORCA teams: QC tooling
- Community contributors

---

<div align="center">

**If this project is useful, please star it.**

</div>
