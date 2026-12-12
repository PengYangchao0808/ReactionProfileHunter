# ACP contracts protocol (T04-A)

**One new contract source, not a universal schema. Frozen old formats stay readable and
migrate through adapters.** This directory is the cross-language specification source;
`RPH/acp_contracts/` (shipped by `RPH/packages/acp-contracts/`) is its Python
implementation. Nothing that already exists is modified, re-hashed or renamed by it.

```
contracts/
  schemas/*.schema.json        JSON Schema files, draft 2020-12 -- the source
  crosswalk/legacy-status-crosswalk.v1.json   the formal ID/status crosswalk (data, not code)
  vectors/canonical.v1.json    golden vectors of acp.canonical-json.v1+sha256
  vectors/legacy-hash.v1.json  golden vectors of the three legacy algorithms (made by the ORIGINAL code)
  vectors/crosswalk.v1.json    one vector per legacy status, the incomplete-evidence and dry-run cases
  vectors/compat.v1.json       forward / backward compatibility: valid and invalid documents per schema
  generated/typescript/acp_contracts.d.ts   GENERATED (never edit)
```

## 1. Schemas

| Schema id | Title (generated model) | Purpose | Extra fields on read |
|---|---|---|---|
| `cli_envelope.v1` **(x-draft)** | `CliEnvelope` | the one JSON object a command prints with `--json` | **tolerated** (`allow`) |
| `states.v1` | `ComputationEvidenceState`, `ReviewState` | the orthogonal state axes | **tolerated** (`allow`) |
| `status_crosswalk.v1` | `StatusCrosswalkResult` | result of mapping one legacy record | **rejected** (`forbid`) |
| `legacy_status_crosswalk.v1` | `LegacyStatusCrosswalk` | shape of the crosswalk table itself | **rejected** (`forbid`) |
| `compute_spec.v1` **(x-draft)** | `ComputeSpec` | ComputePort request (ComputeSpec v0) | **rejected** (`forbid`) |
| `computation_asset.v1` | `ComputationAssetFile`, `ComputationAsset` | read model of `qc_asset.v1.json` | **tolerated** (`allow`) |
| `path_bundle.v1` | `PathBundle` | PES2TS PathBundle field semantics | rejected except `extensions` |
| `seed_proposal.v1` | `SeedProposal` | PES2TS SeedProposal field semantics | rejected except `extensions` |
| `validation_result.v1` | `ValidationResult` | PES2TS ValidationResult field semantics | rejected except `extensions` |
| `rph.reaction_graph.v2` | `ReactionGraphV2` | Preparation explicit-atom networks, Petri markings and calculation intents | rejected at the root |
| `rph.electron_flow_proposal.v1` | `ElectronFlowProposalV1` | revision-bound net graph changes or electron moves | rejected |

Policy (`x-extra-fields` in every schema): `allow` -- unknown fields are tolerated on read,
because the object is embedded in evolving records or must keep reading historical files;
`forbid` -- unknown fields are rejected with a structured error naming the field, because a
misspelled field in a request or in the crosswalk would otherwise be silently ignored;
`extensions` -- unknown fields are rejected except the namespaced `extensions` object
(PES2TS `validate_document` semantics). An optional non-nullable field is `absent = unknown`
and an explicit `null` is rejected; a missing required field is rejected with the field in
the error location. All three behaviours are pinned by `vectors/compat.v1.json`.

**Draft status.** `cli_envelope.v1` and `compute_spec.v1` carry `"x-draft": true`: their
first real consumers landed concurrently; the lead reconciles them (see the contracts
report for the exact differences).

**Generated code.** `RPH/acp_contracts/models.py` (Pydantic v2) and
`generated/typescript/acp_contracts.d.ts` are produced from the schemas and never edited:
`packages/acp-contracts/tools/generate.py` and `generate_ts.mjs` are deterministic, refuse
every construct they cannot map instead of approximating it, and are gated by a zero-diff
test. TypeScript types are structural: constraints and cross-field rules travel as JSDoc
and are enforced only by the Python models (TypeScript never normalises scientific data).

## 2. Canonicalization and hashing: `acp.canonical-json.v1+sha256`

Every digest is a record `{"hash_algorithm": "<name>", "sha256": "<64 lowercase hex>"}`;
the algorithm name is part of the record because four algorithms coexist.

Rule for `hash_algorithm = "acp.canonical-json.v1+sha256"` (SHA-256 over the UTF-8 bytes of
the canonical text):

1. object keys are sorted by Unicode code point (not by UTF-16 code unit);
2. UTF-8, no insignificant whitespace;
3. strings are escaped minimally as JSON requires: `"`, `\` and U+0000..U+001F only;
   every other code point, including astral characters, is kept literal (no `\uXXXX`
   escape, no Unicode normalisation);
4. integers and floats are distinguished: `1` stays `1`, `1.0` stays `1.0`;
5. a float is written with its shortest round-trip digits in the ECMAScript
   `Number::toString` layout, with `.0` appended when that layout would look like an integer
   (`1e-7`, `1e+300`, `-0.0`, `0.30000000000000004`, `100000000000000000000.0`);
6. NaN and Infinity are rejected with an error and never serialised;
7. `null` is preserved.

Also rejected (never approximated): an integer outside ±9007199254740991, a string with a
surrogate code point, a non-string object key, any value that is not a JSON value
(`None`, `bool`, `int`, `float`, `str`, list/tuple, string-keyed dict, including subclasses
of those exact JSON types). Tuples are arrays. Errors carry a stable code and a path.

`verify_digest(obj, record)` returns `True` only when `record` names this algorithm and
carries the matching digest; it returns `False` (never raises) for a malformed record, for
a record naming another algorithm, and for a mismatch. `False` means "not verified by this
implementation", not "tampered".

## 3. Legacy algorithms (frozen, reproduced verbatim, never re-hashed)

| Name | Original | Kernel wrapper | Differs from the protocol algorithm in |
|---|---|---|---|
| `rfc8785-jcs+sha-256` (the tag `rph_e.contracts.HASH_ALGORITHM` already writes) | `rph_e/contracts/v2/jcs.py` lines 30-176 | `acp_contracts.legacy.legacy_jcs_digest` | keys by UTF-16 code unit; `1.0` -> `1`; `-0.0` -> `0`; integers beyond 2^53-1 rounded; tuples accepted, sets / non-string keys / NaN rejected |
| `rph.v5.sorted-json+sha256` (label assigned here) | `rph_core/v5/contracts.py` lines 75-76, 95-96, 418-419, 422-423, 437-486 | `legacy_v5_digest` | floats rounded to 8 decimals; Python float repr (`1e-07`); tuples -> lists, sets -> sorted lists, non-string keys stringified, other objects -> `str()`; `drop_none` variant |
| `rph.service.sorted-json+sha256` (label assigned here) | `rph_service/util.py` lines 47-48, 51-61, 64-67 | `legacy_service_digest` | Python float repr; integer keys sorted as integers then stringified; no NaN |

Each wrapper is a byte-identical copy of the cited lines (`legacy/_*.py`, copied by
`tools/sync_legacy_copies.py`); `tests/test_acp_contracts_legacy*.py` prove wrapper ==
frozen vector == live original. The four algorithms give four different digests for the same
value, so **a digest without its algorithm name is meaningless** and no existing id, digest
or canonical form is ever recomputed. Not wrapped on purpose: `content_hash` / `stable_id` /
`asset_id_for` (compositions over the V5 algorithm) and PES2TS `content_sha256`
(`stable_json_dumps`, a fourth legacy algorithm outside this kernel).

## 4. Orthogonal states

`execution_state` (pending, running, completed, failed, cancelled, skipped, unknown),
`validation_state` (not_run, incomplete, passed, failed) and `execution_mode`
(real, dry_run, skeleton, unknown) are independent axes; nothing is ever inferred from
another axis.

* **Structural (encoded in `states.v1`)**: evidence whose `execution_mode` is `dry_run` or
  `skeleton` never carries `validation_state = passed`. `synthetic` in RPH is the derived
  boolean `execution_mode != real`, so dry-run / skeleton / synthetic assets are covered by
  the same rule. `unknown` is not forbidden: the axes are orthogonal and a validator may
  record a passed validation of evidence whose production mode the record does not carry
  (a PES2TS `ValidationResult`); that `passed` is the validator's statement, never inferred
  from the execution.
* **Protocol**: `completed` never implies `passed`; `unknown` means the source records no
  outcome and is never replaced by a default; `offline-replay` is a ComputePort *request*
  mode (`compute_spec.v1`), not an evidence mode; a replayed result inherits the replayed
  artifact's provenance and is `unknown` unless independently established.
* **Review axes**: `lifecycle_stage` (draft, in_review, decided) and `review_verdict`
  (unreviewed, flagged, verified, rejected). Only draft/unreviewed, in_review/flagged,
  decided/verified and decided/rejected are legal, and every verdict other than
  `unreviewed` needs all four pieces of evidence: `reviewer`, `reviewed_at`,
  `content_sha256`, `event_id`.

## 5. ID/status crosswalk (`crosswalk/legacy-status-crosswalk.v1.json`)

The crosswalk is data evaluated by `acp_contracts.crosswalk`; every result is validated
against `status_crosswalk.v1`. Source-side literals (cited per source in the table):
ChemEx V2 / RPH-E `pending | verified | flagged | rejected`; ChemEx V1
`machine | imported | needs_review | human_confirmed | human_rejected`; LitScout
`DISCOVERED | PENDING | ANCHOR | ACCEPTED | EXCLUDED`; ACP Studio `accepted |
changesRequested` (cited from the T00 writer registry; the Studio source was not read);
RPH-P `machine_candidate | human_approved`; RPH-C asset statuses and integrity statuses;
RPH Service command statuses; PES2TS ExecutionRecord and ValidationResult statuses.

Rules (runbook T03 / T04-A):

1. legacy statuses of different systems are **never interchangeable by name** -- in
   particular LitScout `ACCEPTED`, ChemEx V1 `human_confirmed`, Studio `accepted` and
   ChemEx V2 `verified` map only through their own rule and their own evidence;
2. a record without complete reviewer + time + content hash + event evidence is
   `draft` / `unreviewed`; its old status survives only in `legacy_provenance`;
3. a historical dry-run / skeleton / unknown asset is never `real`; `real` only when the
   legacy record literally says `real` (a `synthetic: true` contradicting it fails closed);
4. an execution that completed is never thereby scientifically validated; integrity alone
   is `incomplete`, never `passed`;
5. an unknown source system raises; an unmapped status fails closed (`unreviewed`, or
   `unknown` / `not_run`) with the note `unmapped_legacy_status`; a malformed evidence slot
   counts as missing and is not copied.

## 6. Compatibility policy

A schema id ending in `.v1` may only gain **optional** fields. Adding a required field,
removing a field or changing a meaning is a new schema id. Readers of an `allow` schema
must ignore unknown fields; readers of a `forbid` schema reject them. Documents carry
their own version literal (`schema_version`); the ComputeSpec keeps the `"1.0"` literal of
`COMPUTE_PORT_MAPPING.md` section 5 and the PES2TS objects keep `pes2ts_contracts_v1`.
Generated files are regenerated, never patched; when a schema changes, both generators are
run and the zero-diff test proves the committed files match.

## 7. Limits (stated, not hidden)

* The schemas are checked with a small structural checker in `tools/generate.py`; the
  `jsonschema` package is not installed and the official 2020-12 metaschema validation was
  **not** run (`NOT_VERIFIED`).
* `path_bundle.v1`, `seed_proposal.v1`, `validation_result.v1` reuse the PES2TS **field
  semantics**; rules that need cross-object arithmetic (frame lengths equal `n_atoms`, one
  element order across frames, mixed methods in an energy channel, full passed-validation
  evidence) stay with the PES2TS validator and are documented, not re-expressed.
* `computation_asset.v1` encodes the structural rules of `validate_qc_asset`; evidence
  validation, superseded-target and duplicate-done checks (which need the graph or the file
  system) stay in `rph_core.v5.planning.assets.validate_asset_file`.
* The crosswalk was derived from the runbook rules and the cited source literals; no
  `legacy-status-crosswalk.v0.json` exists in this checkout to reconcile against.
* TypeScript declarations are structural only and need Node to be regenerated or verified.
