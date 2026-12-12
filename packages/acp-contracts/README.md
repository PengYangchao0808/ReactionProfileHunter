# acp-contracts

The contracts kernel (Tier 0, runbook T04-A) of ReactionProfileHunter / ACP.

**One new contract source, not a universal schema; frozen old formats stay readable and
migrate through adapters.** The specification is `RPH/contracts/` (JSON Schema draft
2020-12, golden vectors, the ID/status crosswalk, `PROTOCOL.md`). This directory is the
kernel's *distribution project*; the import package itself is `RPH/acp_contracts/` at the
repository root, next to `rph_core` and `rph_e`.

## What it provides

| Module | Purpose |
|---|---|
| `acp_contracts.canonical` | `acp.canonical-json.v1+sha256`: the named canonicalization / hashing algorithm (`canonical_bytes`, `digest`, `verify_digest`) |
| `acp_contracts.legacy` | Named wrappers reproducing the three LEGACY RPH algorithms **verbatim** (`rfc8785-jcs+sha-256`, `rph.v5.sorted-json+sha256`, `rph.service.sorted-json+sha256`) |
| `acp_contracts.crosswalk` | The data-driven legacy ID/status crosswalk (evidence-based, fail-closed) |
| `acp_contracts.models` | GENERATED Pydantic v2 models of the nine schemas plus the embedded crosswalk table |

Only dependency: `pydantic>=2.0`. No data files: the installed package works from the
generated module alone. The kernel is pure (standard library + pydantic; no subprocess,
sqlite3, argparse/click, environment, logging, network, `rph_*` or sibling-kernel imports,
no printing), enforced by `tests/test_acp_contracts_purity.py`.

## Layout

```
RPH/
  acp_contracts/                 import package (repository root, importable from a plain checkout)
  contracts/                     the specification source
    PROTOCOL.md                  the protocol: schemas, canonicalization rule, legacy algorithms, crosswalk rules
    schemas/*.schema.json        9 JSON Schema (draft 2020-12) files -- the cross-language source
    crosswalk/legacy-status-crosswalk.v1.json   the formal ID/status crosswalk (data, not code)
    vectors/*.json               golden vectors: canonical, legacy hash, crosswalk, compatibility
    generated/typescript/acp_contracts.d.ts      GENERATED TypeScript declarations (structural types)
  packages/acp-contracts/        this distribution project: pyproject.toml, README, tests/, tools/
```

## Use from a checkout (no installation needed)

```python
from acp_contracts import canonical, crosswalk, models
canonical.digest({"b": 1, "a": 2})          # {'hash_algorithm': 'acp.canonical-json.v1+sha256', 'sha256': ...}
crosswalk.map_legacy_record("rph_core_v5.asset", {"status": "done", "execution_mode": "dry_run"})
models.ComputeSpec.model_validate(spec)
```

## Build, install, verify

```powershell
# tests (standalone, from the RPH checkout)
python -m pytest -q packages/acp-contracts/tests

# wheel (build outside the tree in this sandbox: see the report of the contracts agent)
python -m pip wheel packages/acp-contracts --no-deps -w dist
```

The **wheel is the verified artifact**: it was built from a byte-identical snapshot of the
checkout and installed into a throwaway venv with `pydantic` only, where every public
module imports, the vector checks pass and `rph_core` / `rph_e` / `rph_service` are not
importable. A standalone **sdist of this project is NOT verified**: the import package
sits outside the project directory (`package-dir = {"" = "../.."}`), so only the wheel
path was exercised. The repository-root distribution (`reaction-profile-hunter`) is meant
to bundle the same single source; wiring it into the root `pyproject.toml` is an edit for
the lead (see the report).

## Regenerate (never edit generated files)

```powershell
python packages/acp-contracts/tools/generate.py            # acp_contracts/models.py (deterministic)
node   packages/acp-contracts/tools/generate_ts.mjs        # contracts/generated/typescript/acp_contracts.d.ts
python packages/acp-contracts/tools/sync_legacy_copies.py  # verbatim copies of the three legacy algorithms
python packages/acp-contracts/tools/check_vectors.py contracts/vectors   # standalone vector check
```

`tools/generate.py --check` and `tools/generate_ts.mjs --check` exit 1 when a committed
file differs from a fresh generation; the zero-diff test does the same from pytest. The
TypeScript side needs Node; without Node those tests skip with a visible `NOT_VERIFIED`
reason and the `.d.ts` must be treated as unverified.

## Tools (dev-time only, never imported by the package)

| Tool | Purpose |
|---|---|
| `tools/generate.py` | JSON Schema (documented subset) -> Pydantic v2 `models.py`; refuses what it cannot map; holds the structural schema checker |
| `tools/generate_ts.mjs` | The same subset -> dependency-free TypeScript declarations (structural types; constraints and rules as JSDoc) |
| `tools/sync_legacy_copies.py` | Re-copies the cited line ranges of the three legacy algorithms byte for byte |
| `tools/generate_legacy_vectors.py` | Freezes `legacy-hash.v1.json` with the EXISTING implementations (imports `rph_e` / `rph_core` / `rph_service`) |
| `tools/canonical_oracle.mjs` | Independent Node implementation of `acp.canonical-json.v1` used as the cross-language oracle |
| `tools/check_vectors.py` | Standalone check of every vector with only `acp_contracts` (used by the wheel install proof) |
