# RPH-P Minimal V1.0 — Core Rule Content Schema (frozen in Wave 0)

This document is the **executor/chemistry interface**: Agent A implements one
family-agnostic executor, Agent C authors the registered core rules.  The
frozen Python contract is
`rph_core.v5.mechanism.minimal.models.validate_core_rule_content` — a rule
that does not pass it must be rejected at load time, never repaired silently.

Rule files live in `rph_core/v5/mechanism/minimal/rules/` and are loaded only
through `rph_core.v5.mechanism.minimal.rules.load_rule_dir(..., kind="core")`.
The envelope is:

```yaml
schema_version: rph_p_rule.v1
rule_id: <stable rule id>          # e.g. nitrone_3_2_direct
version: <semver-ish string>       # bump on any content change
kind: core
family: nitrone_3_2                # nitrone_3_2 | oxyallyl_4_3
description: <one line, non-hashed>
content: ...                       # schema below
```

`content_hash` is computed over the envelope minus provenance; editing
`description` does not change it, editing `content` does.

## 1. `content` schema

```yaml
reaction_type: nitrone_3_2 | oxyallyl_4_3
executor: concerted_cycloaddition          # frozen executor family
molecularity: [2]                          # 2 = intermolecular, 1 = intramolecular
active_species:
  role: active_species
  smarts: "<SMARTS for the 1,3-dipole / oxyallyl fragment>"
  atom_labels: [C1, N2, O3, C4]            # one unique label per *referenced* atom
dipolarophile:
  role: dipolarophile
  smarts: "<SMARTS for the alkene / furan partner>"
  atom_labels: [W1, W2]
site:
  site_id: "<stable site id>"              # recorded as step/path site_id
  description: "<human readable>"
bond_formation:                            # exactly two new sigma bonds
  - between: [active_species:C1, dipolarophile:W1]
    order: 1.0
  - between: [active_species:C4, dipolarophile:W2]
    order: 1.0
bond_order_changes:                        # may be empty
  - between: [active_species:C1, active_species:C4]
    order: 1.0
  - between: [dipolarophile:W1, dipolarophile:W2]
    order: 1.0
charge_changes:                            # may be empty
  - atom: active_species:N2
    to: 0
  - atom: active_species:O3
    to: 0
stereo:
  modes: [re, si]                          # allowed attack-face/master pairs
  product_stereo: unspecified              # unspecified | defined
regio:
  enumerate_orientations: true             # true = also enumerate swapped pairing
  allowed_orientations: []                 # [] = all; subset of [identity, swapped]
applicability:
  description: "<verified scope>"
  counterexamples: []                      # list of strings: known non-applicable cases
```

### Reference syntax

`<role>:<atom_label>` with `role ∈ {active_species, dipolarophile}`.  Labels
name `atom_labels` entries; the executor resolves a label to the concrete
matched atom of the current SMARTS match.  Labels must be unique per side.

### Executor semantics (frozen)

For a `species_candidates` payload (roles from the record):

0. `species_candidates.reaction_type`, when present, restricts rule matching to
   that family; rules whose `content.reaction_type` differs are skipped.
1. Match `active_species.smarts` against every candidate whose role is
   `active_species`; match `dipolarophile.smarts` against every candidate whose
   role is `dipolarophile`.
2. If `2 in molecularity`, pair every active-species match with every
   dipolarophile match from a *different* species.  If `1 in molecularity`,
   also consider matches of both SMARTS found *inside one species*
   (intramolecular); the two matches must not share atoms.
3. Enumerate dipolarophile orientations: `identity` binds labels as matched,
   `swapped` exchanges the two dipolarophile atom labels.  Skip orientations
   excluded by `regio.allowed_orientations` (empty = both).
4. Enumerate `stereo.modes`; each mode is one path (recorded as
   `stereo_id`) — the executor does not invent modes.
5. Build the product by copying the matched reactant mols with external atom
   maps (`1..n` for the active species, continuing for the dipolarophile;
   intramolecular: one mol), applying `bond_formation` (form), then
   `bond_order_changes`, then `charge_changes`, then sanitising.  The product
   species' `atom_maps` are aligned to its canonical SMILES parse order
   (see `models` module docstring).
6. **PREDICT**: emit every enumerated path whose product sanitises and whose
   core edits conserve element/charge/spin within the matched fragments.
   **EXPLAIN**: additionally compare the constructed product with the record's
   observed product (isomeric canonical SMILES; stereo-undefined products
   compare connectivity only) and record `evidence.match` (`exact` /
   `connectivity` / `none`).  Paths with `none` stay in the graph only when no
   path matches, and the graph status becomes `REVIEW_REQUIRED`.
7. Paths get deterministic ids derived from
   `{product_species_id, kind, site_id, regio_id, stereo_id}` (see
   `models.make_id`); steps from
   `{pathway_id, reactants, products, bond_changes}`.  Different `path_id`s
   must never be merged into one step, even when they share a product.
8. Symmetry/atom-renumbering: compare paths by their canonical bond-change
   signature (element-labelled, stereo/regio aware).  Equivalent paths may be
   collapsed to one representative **only** when the equivalence class and
   degeneracy are recorded (`path.degeneracy > 1`); otherwise keep both.
9. Coverage: every matched site that the rule cannot support (e.g. an
   unsupported stereo combination) is a `COVERAGE_TRUNCATED` diagnostic and
   the graph `coverage.complete` is `false`; never silently drop a site.

### Step charge changes (contract revision 2)

Formal-charge edits are part of the elementary step and are recorded on the
step as::

    "charge_changes": [{"atom": "<AtomUID>", "to": 0}, ...]

They are validated by `models.validate_core_graph`, participate in
`models.core_graph_hash`, and must be applied by any independent replay (see
`molecule.replay_step` / the audit workstream).  This closes the contract gap
that let nitrone N+/O- neutralisation escape the content hash.

### Rule label arity

`atom_labels` must list **exactly one label per SMARTS atom, in SMARTS atom
order**; the executor resolves labels positionally.  A shorter/longer list is
a contract error at execution time, not a fuzzy match.

### Status rules for `identify_center`

| Situation | status |
| --- | --- |
| ≥1 approved path, coverage complete | `READY` |
| ≥1 path, coverage incomplete | `READY` + `coverage.complete=false` + warning |
| no rule matches any candidate | `UNSUPPORTED` |
| multiple chemically distinct products/paths, all valid, no EXPLAIN endpoint | `READY` (`PREDICT` enumerates all) |
| EXPLAIN endpoint not reproduced | `REVIEW_REQUIRED` + `PRODUCT_MISMATCH` |
| product sanitisation failed for a candidate | skip + diagnostic; `INVALID` only if every candidate fails |

## 2. Format example (not a verified rule)

The example below uses the synthetic Wave-0 fixture chemistry.  It documents
the syntax only; it is **not** a chemically reviewed rule and must not be
shipped as a golden answer.

```yaml
schema_version: rph_p_rule.v1
rule_id: nitrone_example_only
version: 0.0.1
kind: core
family: nitrone_3_2
description: "format example only; not a verified rule"
content:
  reaction_type: nitrone_3_2
  executor: concerted_cycloaddition
  molecularity: [2]
  active_species:
    role: active_species
    smarts: "[O-][N+]=C"
    atom_labels: [O, N, Calpha]
  dipolarophile:
    role: dipolarophile
    smarts: "C=C"
    atom_labels: [Wa, Wb]
  site:
    site_id: nitrone_C_N_O
    description: "1,3-dipolar nitrone centre"
  bond_formation:
    - {between: [active_species:O, dipolarophile:Wa], order: 1.0}
    - {between: [active_species:Calpha, dipolarophile:Wb], order: 1.0}
  bond_order_changes:
    - {between: [active_species:N, active_species:Calpha], order: 1.0}
    - {between: [dipolarophile:Wa, dipolarophile:Wb], order: 1.0}
  charge_changes:
    - {atom: active_species:N, to: 0}
    - {atom: active_species:O, to: 0}
  stereo:
    modes: [re, si]
    product_stereo: unspecified
  regio:
    enumerate_orientations: true
    allowed_orientations: []
  applicability:
    description: "format example"
    counterexamples: []
```

## 3. What is *not* frozen here

* `kind: transform` rules (missing-species recovery) and `kind: dissipation`
  rules are authored and executed by the same workstream; only the envelope
  (`rph_p_rule.v1`, `rule_id/version/kind/family/content`) is frozen.
* Rule file names are free; `rule_id` is the identity.
* Whether a rule is "verified" is a chemistry-review decision recorded in
  `applicability`/the delivery report, not a schema field.
