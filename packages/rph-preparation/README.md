# RPH-Preparation

Compile a reviewed reaction inventory into `rph.reaction_graph.v2` with the
standalone `rph-p` CLI. The graph carries explicit hydrogen and isotope
inventory, competing graph rewrites, atom bijections, Petri firing contexts,
and provider-neutral requests for later calculation.

## Install and run

Build the three wheels from the RPH checkout. Then install in a fresh environment.

```shell
python -m pip wheel --no-deps --wheel-dir dist ./packages/acp-contracts ./packages/acp-chem-core ./packages/rph-preparation
python -m pip install --find-links dist rph-preparation
rph-p capabilities --json
rph-p run --input reviewed.jsonl --output ./prepared --mode predict --json
rph-p verify --manifest ./prepared/manifest.json --json
```

The standalone wheel exports one command and uses the same source as the
RPH checkout. Use separate environments for the standalone wheel and the
full RPH distribution. The RPH checkout accepts the new flags through
`python bin/rph-p` and retains its historical positional commands while
older consumers migrate.

A reviewed inventory record can be one JSONL line:

```json
{"reaction_id":"example","reviewed":true,"reactants":[{"smiles":"C[N+]([O-])=C","role":"substrate"},{"smiles":"C=CC","role":"substrate"}]}
```

Counts represent integer particles in the declared Petri marking and default
to one per component. Supply counts explicitly for a particular inventory.
The compiler keeps spectators in the global inventory and uses matched
participants for local calculation intents. It tests a separate two-copy
scenario for a declared bifunctional substrate when a registered rule can
match both roles. Set `include_self_reaction_scenarios: false` in CLI
configuration to restrict enumeration to declared or explicit scenarios.
The default graph allows one activation phase step and one reaction phase
step. Configurable bounds include `activation_depth`, `reaction_depth`,
`reachability_depth`, `max_markings`, `max_candidates`,
`max_matches_per_site`, and `max_stereoisomers`.

`rph-p inspect --graph <artifact>` reports coverage and Petri witnesses.
`rph-p sites --graph <artifact>` returns canonical atom indices.
`rph-p apply --graph <artifact> --proposal <proposal>` previews a
proposal. Add `--output <directory>` to stage a validated new version.
The manifest records successful and partial scientific products alongside
input or validation failures. A staged copy uses raw SHA-256 and the
scientific topology ID reports a separate identity.

## Python and external model providers

`compile_reaction` and `compile_batch` compile reviewed data. Use
`prepare_species_with_map` to align source explicit atoms with canonical
indices. `find_reactive_sites`, `apply_rule`, and `enumerate_channels`
are rule queries. `validate_graph`, `get_reachable_markings`,
`build_reference_groups`, and `compile_compute_intents` are scientific
checks and projections. `preview_electron_flow` and `expand_graph`
replay revision-bound proposals without writing to scientific storage.

An isolated model runner can use `rph_preparation.provider_results` to
normalize supported Bookkeeper one-step arrows or FlowER bond–electron
matrices. It must supply the verified model-to-canonical atom numbering.
Only actual arrow lists are represented as arrows. A FlowER matrix
difference is a net-edit proposal. Run normalized proposals through
`preview_electron_flow` before submitting them to RPH Service.

## Supported scope

The rule data covers nitrone [3+2], charge-separated oxyallyl [4+3] with
furan or an acyclic diene, and net nitrone-condensation and DMDO activation
bookkeeping. Coarse activation entries retain their explicit coproducts and
have no TS-search intent. Rules and product configurations are chemical
hypotheses. Reported regio- and stereochemical outcomes can be evaluated in
EXPLAIN without filtering the blind graph.

RDKit handles the supported covalent replay path. NetworkX VF2 verifies
candidate equivalence with atom-labelled before/after graphs and local
stereochemical constraints. Arbitrary coordination and native arrow replay
through aromatic bond cells require additional support. SynKit integration
requires a locally verified wheel and explicit-hydrogen/stereo comparison.
Model dependencies and inference are external to the wheel.

RPH Service owns commits through commands and exposes the published graph
through its existing authenticated API. The existing ComputePort can run
a selected published V2 declared-inventory species minimum as
`qc.single_point@L3` in dry-run mode. The response identifies the persisted
run for status, collection and resume. TS search and generated-product
minima still need a provider-native admission path. Dry-run evidence is
synthetic.
