# `rph_e/contracts` — frozen ChemEx V2 contract (vendored)

Authority decision: `_plan_state/04_DECISIONS.md` **D-002**.

## What is authoritative where

| Copy | Location | Status |
|---|---|---|
| Python authority | `rph_e/contracts/v2/**` (this directory) | vendored byte-for-byte from ChemEx `ce90eff`; RPH owns it from now on |
| TypeScript read-only | `dsh-plugin-chemdata/contracts/v2/**` | frozen; kept only so the TS/cloud side can keep reading the same schemas |

`jcs.py` (RFC 8785 canonical JSON + SHA-256), `schema-manifest.json`, the 14
`schemas/*.schema.json` files and the 11 `fixtures/*.json` files are copied
byte-for-byte. Never edit a vendored file by hand: re-vendor from a pinned
ChemEx commit and let the drift gate fail if the copies disagree.

## How the copy is located

`rph_e.contracts` resolves every path from `__file__` only (`conf.py`-style
explicit locators). There is **no** parent-directory walk and **no**
`CHEMEX_CONTRACTS_JCS`-style environment override: the contract shipped inside
the package is the one that is used. This replaces
`chemex_local.workspace.hashing`'s repository-root search (recon §3.4).

## Drift gates

`tests/test_rph_e_contracts.py` asserts:

1. every vendored file is byte-identical (`sha256`) to the ChemEx source copy
   (read-only; the source tree is never written);
2. `schema-manifest.json` hashes still match the vendored `schemas/**`;
3. replaying `fixtures/journal-chain.json` through the vendored `jcs.py`
   reproduces `fixtures/journal-chain.expected.json` (line hashes, body hashes,
   previous-hash chain, last line hash) and the RFC 8785 sample digests;
4. the replay is idempotent (two runs produce identical digests).

## Hash families

E-layer digests are tagged `rph_e.contracts.HASH_ALGORITHM ==
"rfc8785-jcs+sha-256"` (JCS family, plan §9.3). RPH V5 digests use a different,
sorted-JSON family and must not be mixed with these.

## What is *not* vendored

`runtime.mjs`, `api.ts`, `model.ts` and `build-*.mjs` stay in the frozen ChemEx
tree: they are the TypeScript runtime/types, not the Python contract. Python
code must never depend on a ChemEx checkout at runtime.
