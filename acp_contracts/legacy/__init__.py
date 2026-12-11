"""Named wrappers for the three LEGACY hash algorithms of RPH.

The contracts protocol hashes with ``acp.canonical-json.v1+sha256``
(:mod:`acp_contracts.canonical`).  That is a new algorithm.  Digests that
already exist were produced by other algorithms and must stay verifiable under
their own name, so each existing algorithm is reproduced here as a **verbatim
copy** of the original pure functions (see the ``legacy/_*.py`` modules, copied
by ``tools/sync_legacy_copies.py``) behind a named wrapper that returns a digest
record ``{"hash_algorithm", "sha256"}``.

===========================  =====================================  =================================================
wrapper                      ``hash_algorithm``                       reproduces
===========================  =====================================  =================================================
:func:`legacy_jcs_digest`    ``rfc8785-jcs+sha-256``                  RFC 8785 JCS + SHA-256 (ChemEx V2,
                                                                      ``rph_e/contracts/v2/jcs.py``)
:func:`legacy_v5_digest`      ``rph.v5.sorted-json+sha256``            RPH V5 canonical JSON, floats rounded
                                                                      to 8 decimals (``rph_core/v5/contracts.py``)
:func:`legacy_service_digest` ``rph.service.sorted-json+sha256``       RPH Service sorted JSON
                                                                      (``rph_service/util.py``)
===========================  =====================================  =================================================

Names.  ``rfc8785-jcs+sha-256`` is the tag the E layer already writes next to
every digest (``rph_e.contracts.HASH_ALGORITHM``).  The V5 and service
implementations carry no tag of their own; the two other labels are assigned
here for identification only.  Nothing in RPH is re-hashed and no existing id
changes.

Not interchangeable.  The four algorithms disagree on key order for astral
keys, on ``1.0``, on ``-0.0``, on ``1e-7``, on large integers, on tuples, sets
and non-string keys (see ``contracts/vectors/legacy-hash.v1.json``).  A digest
is meaningful only together with its algorithm name, and
:func:`acp_contracts.canonical.verify_digest` refuses a record that names
another algorithm.

Not wrapped on purpose (they are caller-specific compositions, not hash
algorithms): RPH V5 ``content_hash`` / ``stable_id`` / ``file_digest_id`` and
``assets.asset_id_for`` (``hash_json`` over a filtered payload or truncated to
12 hex characters), the service ``token_digest``, and PES2TS
``stable_json_dumps`` + SHA-256 (the ``content_sha256`` of PES2TS documents).
Call the verbatim ``legacy_v5_hash_json`` with the documented payload for the
first group; the others are outside this kernel.

This module is pure: standard library only.
"""

from __future__ import annotations

from typing import Any, Final

from acp_contracts.legacy import _jcs, _service, _v5

__all__ = [
    "JCS_HASH_ALGORITHM",
    "JcsContractError",
    "LEGACY_ALGORITHMS",
    "NOT_WRAPPED",
    "SERVICE_HASH_ALGORITHM",
    "V5_HASH_ALGORITHM",
    "V5ContractError",
    "legacy_jcs_canonical_text",
    "legacy_jcs_digest",
    "legacy_service_canonical_bytes",
    "legacy_service_digest",
    "legacy_v5_canonical_text",
    "legacy_v5_digest",
    "legacy_v5_hash_json",
]

#: Existing tag of the E layer (RPH/rph_e/contracts/__init__.py, HASH_ALGORITHM).
JCS_HASH_ALGORITHM: Final[str] = "rfc8785-jcs+sha-256"
#: Label assigned by this kernel to the RPH V5 canonical form (the implementation has no tag).
V5_HASH_ALGORITHM: Final[str] = "rph.v5.sorted-json+sha256"
#: Label assigned by this kernel to the RPH Service sorted JSON form (the implementation has no tag).
SERVICE_HASH_ALGORITHM: Final[str] = "rph.service.sorted-json+sha256"

#: The error classes of the verbatim copies (the service algorithm raises plain ValueError / TypeError).
JcsContractError = _jcs.ContractError
V5ContractError = _v5.ContractError

#: Machine-readable descriptor of every wrapped legacy algorithm.
LEGACY_ALGORITHMS: Final[tuple[dict[str, str], ...]] = (
    {
        "hash_algorithm": JCS_HASH_ALGORITHM,
        "wrapper": "acp_contracts.legacy.legacy_jcs_digest",
        "reproduces": "rph_e.contracts.canonical_json + rph_e.contracts.sha256_hex",
        "source": "RPH/rph_e/contracts/v2/jcs.py",
        "copy": "acp_contracts/legacy/_jcs.py",
        "status": "reproduced (verbatim copy)",
    },
    {
        "hash_algorithm": V5_HASH_ALGORITHM,
        "wrapper": "acp_contracts.legacy.legacy_v5_digest",
        "reproduces": "rph_core.v5.contracts.hash_json",
        "source": "RPH/rph_core/v5/contracts.py",
        "copy": "acp_contracts/legacy/_v5.py",
        "status": "reproduced (verbatim copy)",
    },
    {
        "hash_algorithm": SERVICE_HASH_ALGORITHM,
        "wrapper": "acp_contracts.legacy.legacy_service_digest",
        "reproduces": "rph_service.util.payload_digest",
        "source": "RPH/rph_service/util.py",
        "copy": "acp_contracts/legacy/_service.py",
        "status": "reproduced (verbatim copy)",
    },
)

#: Existing hash-like helpers that are compositions over an algorithm, not algorithms.
NOT_WRAPPED: Final[tuple[dict[str, str], ...]] = (
    {
        "symbol": "rph_core.v5.contracts.content_hash / stable_id / file_digest_id",
        "algorithm": V5_HASH_ALGORITHM,
        "reason": "hash_json over a payload with top-level keys excluded, or truncated; call legacy_v5_hash_json with the documented payload",
    },
    {
        "symbol": "rph_core.v5.planning.assets.asset_id_for",
        "algorithm": V5_HASH_ALGORITHM,
        "reason": "stable_id('qc', {'job_key': ...}) truncated to 12 hex characters; an id builder, not a hash algorithm",
    },
    {
        "symbol": "rph_service.util.token_digest",
        "algorithm": "sha256 of raw UTF-8 bytes",
        "reason": "sha256 over unhashed token bytes, no canonical form involved",
    },
    {
        "symbol": "pes2ts_core.utils.hashing.stable_json_dumps + sha256",
        "algorithm": "PES2TS content_sha256",
        "reason": "PES2TS seal_document digest: sorted compact JSON like the service form but NaN is serialised, not rejected; a fourth legacy algorithm outside this kernel's three",
    },
)


def legacy_jcs_canonical_text(value: Any) -> str:
    """RFC 8785 JCS canonical text (verbatim copy of ``rph_e/contracts/v2/jcs.py``)."""

    return _jcs.canonical_json(value)


def legacy_jcs_digest(value: Any) -> dict[str, str]:
    """Digest record under ``rfc8785-jcs+sha-256`` (the tag the E layer already writes)."""

    return {
        "hash_algorithm": JCS_HASH_ALGORITHM,
        "sha256": _jcs.sha256_hex(_jcs.canonical_json(value)),
    }


def legacy_v5_canonical_text(value: Any, *, drop_none: bool = False) -> str:
    """RPH V5 canonical text: sorted, compact, floats rounded to ``HASH_FLOAT_DECIMALS``."""

    return _v5.canonical_json(value, drop_none=drop_none)


def legacy_v5_hash_json(value: Any, *, length: int | None = None, drop_none: bool = False) -> str:
    """Verbatim ``rph_core.v5.contracts.hash_json``: a hex digest, truncated to ``length`` when given.

    This is the legacy *id* form. It is deliberately not a digest record: a
    truncated value is not a SHA-256.
    """

    return _v5.hash_json(value, length=length, drop_none=drop_none)


def legacy_v5_digest(value: Any) -> dict[str, str]:
    """Digest record under ``rph.v5.sorted-json+sha256`` (full 64-hex ``hash_json``)."""

    return {"hash_algorithm": V5_HASH_ALGORITHM, "sha256": _v5.hash_json(value)}


def legacy_service_canonical_bytes(value: Any) -> bytes:
    """RPH Service canonical bytes: ``json.dumps(sort_keys, compact, ensure_ascii=False, allow_nan=False)``."""

    return _service.canonical_json(value)


def legacy_service_digest(value: Any) -> dict[str, str]:
    """Digest record under ``rph.service.sorted-json+sha256`` (verbatim ``payload_digest``)."""

    return {"hash_algorithm": SERVICE_HASH_ALGORITHM, "sha256": _service.payload_digest(value)}
