"""acp-contracts -- the contracts kernel (Tier 0, runbook T04-A).

A single new contract source, not a universal schema.  The specification lives
in ``RPH/contracts/`` (JSON Schema draft 2020-12, golden vectors, the ID/status
crosswalk, ``PROTOCOL.md``); this package is its Python implementation and
carries no data files.  The import package sits at the repository root next to
``rph_core`` so that a plain checkout works without installation; the
distribution project that ships it is ``packages/acp-contracts``.

``acp_contracts.canonical``
    ``acp.canonical-json.v1+sha256``: the named canonicalization / hashing
    algorithm of the protocol (``canonical_bytes``, ``digest``, ``verify_digest``).
``acp_contracts.legacy``
    Named wrappers that reproduce the three LEGACY RPH algorithms verbatim
    (JCS, V5 canonical, service sorted JSON).  Existing ids, digests and
    canonical forms are never re-hashed.
``acp_contracts.crosswalk``
    The data-driven legacy ID/status crosswalk.
``acp_contracts.models``
    GENERATED Pydantic v2 models (``GENERATED - do not edit``) plus the
    embedded crosswalk table.
``acp_contracts._schema_runtime``
    Strict-JSON typing helpers used by the generated models (private).

Purity (enforced by ``packages/acp-contracts/tests/test_acp_contracts_purity.py``
with ``ast``): the package imports only the standard library and ``pydantic``;
it never imports ``rph_*``, a sibling kernel (``acp_chem_core``, ``acp_qc_io``),
``subprocess``, ``sqlite3``, ``argparse`` / ``click``, the environment, logging
or the network, and it never prints.
"""

from __future__ import annotations

from acp_contracts.canonical import (
    HASH_ALGORITHM,
    CanonicalizationError,
    canonical_bytes,
    canonical_text,
    digest,
    verify_digest,
)

__version__ = "0.2.0"

__all__ = [
    "HASH_ALGORITHM",
    "CanonicalizationError",
    "__version__",
    "canonical_bytes",
    "canonical_text",
    "digest",
    "verify_digest",
]
