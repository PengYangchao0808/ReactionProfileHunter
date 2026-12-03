---
name: rph-p-minimal
description: >-
  Use when asked to derive reaction mechanism paths, TS work orders, or yield-model
  specifications for nitrone [3+2] or oxyallyl [4+3] cycloadditions with RPH-P
  Minimal V1.0. Runs the deterministic six-tool pipeline
  inspect → transform → identify → dissipation → compile → validate, projects
  audited core graphs into legacy reaction_graph.v1 for RPH-C planning, and
  refuses to hand unvalidated graphs to computation.
---

# RPH-P Minimal V1.0

RPH-P Minimal turns curated structure records into **audited** reaction graphs:
active species and core pathways first, peripheral dissipation and model specs
second, verification always.  The single authority is your repository's
`rph_core/v5/mechanism/minimal/` package; this skill only orchestrates it.

## When to use

- A record lists reactant/active structures (and, for EXPLAIN, an observed
  product) for a nitrone [3+2] or oxyallyl [4+3] cycloaddition, and you need
  enumerable attack paths, bond-edit evidence, TS job orders or dissipation /
  feature / model specifications.
- You must audit an existing minimal core/completed graph.
- You must register a chemistry rule (new family or corrected scope) — only
  through the human-approved rule workflow below.

Do **not** use it for: arbitrary reaction families without a registered rule,
yield prediction directly from SMILES, or anything requiring new quantum
chemistry beyond emitting RPH-C obligations.

## Environment

```powershell
$py = '.\.venv\Scripts\python.exe'    # from the RPH repository root
$out = '.v5_local/rph-p-minimal/<run-name>'
```

All P tools are deterministic: the same record + mode + rule versions give
byte-identical artifacts.  Provenance (timestamps, source rows) never enters a
chemistry content hash.  Real workbook data and run products stay in
`.v5_local/` and are never committed.

## Protocol

### 0. Read the record contract

A record is `rph_p_record.v1` (`rph_core/v5/mechanism/minimal/models.py`):

```json
{
  "schema_version": "rph_p_record.v1",
  "record_id": "unique-id",
  "reaction_type": "nitrone_3_2",
  "activation_mode": "DIRECT | OXIDATION | CONDENSATION",
  "compounds": [{"role": "active_species", "smiles": "..."}, ...],
  "observed": {"product_smiles": "..."},
  "conditions": {"temperature_c": 25.0, "solvent": "CH2Cl2", "time_h": 12.0},
  "source_rows": ["row-id"]
}
```

`PREDICT` records must not carry `observed` product chemistry; `EXPLAIN`
records should.  Both modes share the same core enumeration.

### 1. `inspect` — diagnose, never guess

```powershell
& $py bin/rph-p inspect $record --mode explain --out $out
```

Read `inspection.json`: `status`, `missing`, `balance`, `candidate_rule_ids`,
`diagnostics`.  Stop and ask for data when status is `INVALID`,
`UNSUPPORTED`, or `REVIEW_REQUIRED` for a chemistry reason you cannot resolve
from the record (ambiguous structure, undetermined key stereochemistry).
`NEEDS_COMPLETION` with `MISSING_ACTIVE_SPECIES` is the normal entry point for
in-situ routes → continue to `transform`.

### 2. `transform` — recover the active species (only when needed)

```powershell
& $py bin/rph-p transform $record --mode explain --rule nitrone_condensation --inspection $out/inspection.json --out $out
```

Read `species_candidates.json`: `candidates`, `role_assignments`, `recovery`,
`alternatives`, `observed`.  Preconditions of every recovery rule are recorded;
never extend a recovery by hand outside the rule file.  Multiple compatible
candidates stay as `alternatives` + `REVIEW_REQUIRED` until a human picks one.

### 3. `identify` — enumerate every rule-legal core path

```powershell
& $py bin/rph-p identify $out/species_candidates.json --mode explain --out $out
```

Read `core_graph.json`: `status`, `pathways` (site/regio/stereo, `degeneracy`),
`steps[].bond_changes` (AtomUID endpoints), `coverage`.  Requirements:

- every enumerated path must replay from its declared reactants to its declared
  product (the audit step proves this);
- two different attack paths to the same product must remain two `path_id`s
  with distinct TS work orders — never merge them;
- symmetric equivalents may be collapsed only with a recorded equivalence class
  and `degeneracy`; unsupported stereo freedom is a `COVERAGE_TRUNCATED`
  diagnostic, not a silent drop.

### 4. `dissipation` — first-order peripheral channels

```powershell
& $py bin/rph-p dissipation $bundle --out $out
```

Bundle: `{"core_graph": ..., "inspection": ..., "species_candidates": ...}`
(paths or inline objects).  Read `dissipation.json`: six loss types across the
three stages, each edge carrying `kind` (`EXPLICIT_EDGE` / `HYPOTHETICAL_EDGE` /
`EFFECTIVE_CHANNEL`), trigger, evidence, descriptor slots and compute class.
Hypothetical channels are never counted as observations.

### 5. `compile` — full graph + three specs

```powershell
& $py bin/rph-p compile --minimal $bundle --out $out
```

Read `completed_graph.json`: bipartite species/reaction graph, `compute_spec`
(one `FULL_CORE_PES` per approved path, `DESCRIPTOR_ONLY`/`NO_COMPUTE` for
peripheral channels), `feature_spec`, `model_spec`
(`Y_base = P_target * exp(-(L1+L2+L3))`, `Ls = ms*softplus(bs+ws^T zs)`, three
stages, denominator sets with one shared reactant reference state).  A
denominator set that violates the parallel-competition assumption must be split
and diagnosed, not merged.

### 6. `validate` — independent audit, hard gate

```powershell
& $py bin/rph-p validate $out/completed_graph.json --out $out
```

`validation.json` must have `valid: true` before anything downstream is
allowed.  Failures are reported per check and per path replay (structure,
formula, charge, spin, bond-edit consistency, spectator integrity, evidence
class, denominator consistency, golden path counts).  Never "fix" a failing
graph by editing the expected values.

### 7. Project for RPH-C (computation planning)

```python
from rph_core.v5.mechanism.minimal import api, compat
from rph_core.v5.planning import api as planning

graph = api.load_payload(".v5_local/rph-p-minimal/run/completed_graph.json")
legacy = compat.project_reaction_graph(graph)         # reaction_graph.v1
profile = planning.load_profile("L3")
obligations = planning.plan_jobs(legacy, profile)
```

Only `READY`/validated graphs project.  Each attack path keeps its own
`ts_opt`/`peb_scan` job key while endpoint species assets are reused.  Pass
`obligations` to the existing RPH-C runner; do not invent job specs outside
`config/defaults.yaml`.

### 8. Batch runs

```powershell
& $py bin/rph-p run $dataset --mode explain --output $out
```

A dataset is `{"records": [...]}`.  Per record the run writes
`inspection.json`, `species_candidates.json`, `core_graph.json`,
`dissipation.json`, `completed_graph.json`, `validation.json`,
`unresolved.jsonl`, and an aggregate `run_summary.json`.  A bad record never
aborts the batch: it lands in that record's `unresolved.jsonl` with reason.

## Registering or changing chemistry rules

Rules live in `rph_core/v5/mechanism/minimal/rules/*.yaml` with the frozen
`rph_p_rule.v1` envelope.  Core rules must pass
`models.validate_core_rule_document` (see
`docs/RPH_P_MINIMAL_V1_CORE_RULE_SCHEMA.md`).  Workflow:

1. propose the rule content + applicability scope + counterexamples;
2. get human chemistry review (golden answers, verified examples, known
   non-applicable cases);
3. add a regression test that independently builds the expected product from
   the rule and asserts SMARTS negatives;
4. bump `version` (content hash automagically changes every artifact that used
   the old rule), rerun the relevant golden set, and record the change in the
   delivery report.

Never edit a rule to make a failing case pass, and never silently widen
`applicability`.

## Guardrails

- Content hashes, path ids and job keys must be reproducible; no timestamps,
  random ids or input atom ordering in them.
- `PREDICT` input must not contain result fields; reject it rather than using
  them.
- Experimental observations (yield, rr/dr, products beyond the endpoint
  species) live in experiment records, not in the chemical graph.
- Unvalidated graphs are never projected for computation; all-dry-run
  obligations sign off engineering wiring only, not chemistry.
- Report per family and per record: `READY/inputs`,
  `correct READY/human-reviewed READY`, `correct READY/verified-in-rule`,
  `enumerated golden paths/registered golden paths`, plus unresolved reasons.

## Reference

- Contract + schemas: `rph_core/v5/mechanism/minimal/models.py`
- Core-rule interface: `docs/RPH_P_MINIMAL_V1_CORE_RULE_SCHEMA.md`
- Development/acceptance plan:
  `docs/RPH_P_Minimal_V1_Parallel_Development_and_Acceptance.md`
- Delivery evidence: `docs/RPH_P_MINIMAL_V1_DELIVERY.md`
- Contract fixtures: `tests/rph_p_fixtures/`; benchmark:
  `scripts/v5/benchmark_rph_p_minimal.py`
