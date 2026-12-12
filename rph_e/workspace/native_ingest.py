"""Native ChemEx V2 ingest: ``Paper`` + ``ReactionFile`` -> one journal transaction.

This is the ZIP-free, in-process path promised by R3-1 (plan §12.3): no V1
``ReviewPackage``, no ``import_v1``/``migrate_v1`` and no archive round-trip.
The transaction body is the same ``kind: "ingest"`` wire body the journal has
always carried, so ``projection._ingest`` replays it unchanged; the only
addition is an optional ``proposals`` list, which the native ``ReactionFile``
may carry and the historical V1 body never did.

Determinism: the payload digest is ``sha256(canonical_json({paper,
reaction_file}))`` and the import id is derived from it, so ingesting the same
native files twice is detected as an idempotent retry (same ``import_id`` ->
same dedupe key). Digest width is 24 lowercase hex characters.
"""

from __future__ import annotations

import copy
from typing import Any

from rph_e.contracts import canonical_json, sha256_hex
from rph_e.workspace.hashing import decode_reaction_id, utc_now
from rph_e.workspace.paths import safe_segment
from rph_e.workspace.store import TransactionOutcome, Workspace, append_transaction_ex

__all__ = [
    "NATIVE_IMPORT_ID_PREFIX",
    "REVIEW_STATUSES",
    "SCHEMA_VERSION",
    "NativeIngestError",
    "build_native_ingest_payload",
    "ingest_native_v2",
    "native_import_id",
    "native_payload_sha256",
]

#: Frozen V2 wire version (``contracts/v2/model.ts``).
SCHEMA_VERSION = "2.0.0"

#: Reaction review statuses accepted from a native ``ReactionFile``.
REVIEW_STATUSES = ("pending", "verified", "flagged", "rejected")

#: Deterministic import-id prefix and digest width.
NATIVE_IMPORT_ID_PREFIX = "imp_"
NATIVE_IMPORT_ID_DIGEST_CHARS = 24


class NativeIngestError(ValueError):
    """A native Paper/ReactionFile violates the frozen V2 ingest contract."""

    code = "invalid_payload"

    def __init__(self, message: str, *, path: str = "$") -> None:
        super().__init__(f"{self.code}: {message} (at {path})")
        self.message = message
        self.path = path


def _invalid(message: str, *, path: str = "$") -> None:
    raise NativeIngestError(message, path=path)


def _require_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _invalid(f"{label} must be an object", path=label)
    return value


def _require_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        _invalid(f"{label} must be a non-empty string", path=label)
    return value


def _require_id(mapping: dict[str, Any], key: str, label: str) -> str:
    value = _require_string(mapping.get(key), f"{label}.{key}")
    return safe_segment(value, kind=key)


def _validate_paper(paper: object) -> dict[str, Any]:
    value = _require_mapping(paper, "paper")
    if value.get("schema_version") != SCHEMA_VERSION:
        _invalid(
            f"paper.schema_version must be {SCHEMA_VERSION!r}, got {value.get('schema_version')!r}",
            path="paper.schema_version",
        )
    _require_id(value, "project_id", "paper")
    _require_id(value, "paper_id", "paper")
    return value


def _validate_reaction(
    reaction: object,
    *,
    project_id: str,
    paper_id: str,
    index: int,
) -> dict[str, Any]:
    label = f"reaction_file.reactions[{index}]"
    value = _require_mapping(reaction, label)
    if value.get("schema_version") != SCHEMA_VERSION:
        _invalid(
            f"{label}.schema_version must be {SCHEMA_VERSION!r}",
            path=f"{label}.schema_version",
        )
    if _require_id(value, "project_id", label) != project_id:
        _invalid(f"{label}.project_id does not match the paper", path=f"{label}.project_id")
    if _require_id(value, "paper_id", label) != paper_id:
        _invalid(f"{label}.paper_id does not match the paper", path=f"{label}.paper_id")
    reaction_id = _require_string(value.get("reaction_id"), f"{label}.reaction_id")
    try:
        parts = decode_reaction_id(reaction_id)
    except ValueError as error:  # ContractError is a ValueError
        _invalid(f"{label}.reaction_id is not canonical: {error}", path=f"{label}.reaction_id")
    if parts["project_id"] != project_id or parts["paper_id"] != paper_id:
        _invalid(
            f"{label}.reaction_id does not belong to the project/paper",
            path=f"{label}.reaction_id",
        )
    version = value.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        _invalid(f"{label}.version must be an integer >= 1", path=f"{label}.version")
    if value.get("status") not in REVIEW_STATUSES:
        _invalid(
            f"{label}.status must be one of {list(REVIEW_STATUSES)}",
            path=f"{label}.status",
        )
    return value


def _validate_proposals(proposals: object) -> list[dict[str, Any]]:
    if not isinstance(proposals, list):
        _invalid("reaction_file.proposals must be a list", path="reaction_file.proposals")
    for index, proposal in enumerate(proposals):
        label = f"reaction_file.proposals[{index}]"
        value = _require_mapping(proposal, label)
        _require_string(value.get("proposal_id"), f"{label}.proposal_id")
        candidate = value.get("candidate")
        if not isinstance(candidate, dict) or not isinstance(candidate.get("reaction_id"), str):
            _invalid(f"{label}.candidate must be a Reaction with a reaction_id", path=label)
    return proposals


def _validate_reaction_file(reaction_file: object, *, paper: dict[str, Any]) -> dict[str, Any]:
    value = _require_mapping(reaction_file, "reaction_file")
    if value.get("schema_version") != SCHEMA_VERSION:
        _invalid(
            "reaction_file.schema_version must be "
            f"{SCHEMA_VERSION!r}, got {value.get('schema_version')!r}",
            path="reaction_file.schema_version",
        )
    project_id = _require_id(value, "project_id", "reaction_file")
    paper_id = _require_id(value, "paper_id", "reaction_file")
    if project_id != paper["project_id"] or paper_id != paper["paper_id"]:
        _invalid(
            "reaction_file project/paper does not match the native Paper",
            path="reaction_file.project_id",
        )
    reactions = value.get("reactions")
    if not isinstance(reactions, list):
        _invalid("reaction_file.reactions must be a list", path="reaction_file.reactions")
    seen: set[str] = set()
    for index, reaction in enumerate(reactions):
        candidate = _validate_reaction(
            reaction, project_id=project_id, paper_id=paper_id, index=index
        )
        reaction_id = candidate["reaction_id"]
        if reaction_id in seen:
            _invalid(
                f"duplicate reaction_id {reaction_id!r}",
                path=f"reaction_file.reactions[{index}].reaction_id",
            )
        seen.add(reaction_id)
    proposals = value.get("proposals")
    if proposals is not None:
        _validate_proposals(proposals)
    return value


def _normalized_documents(paper: object, reaction_file: object) -> tuple[bytes, dict[str, Any], dict[str, Any]]:
    """Validate and return deep-copied ``(canonical_bytes, paper, reaction_file)``."""
    paper_value = copy.deepcopy(_validate_paper(paper))
    reaction_file_value = copy.deepcopy(_validate_reaction_file(reaction_file, paper=paper_value))
    canonical = canonical_json(
        {"paper": paper_value, "reaction_file": reaction_file_value}
    ).encode("utf-8")
    return canonical, paper_value, reaction_file_value


def native_payload_sha256(paper: object, reaction_file: object) -> str:
    """Deterministic digest of one native ``(Paper, ReactionFile)`` pair."""
    canonical, _, _ = _normalized_documents(paper, reaction_file)
    return sha256_hex(canonical)


def native_import_id(paper: object, reaction_file: object) -> str:
    """Deterministic ``import_id`` used as the idempotency dedupe key."""
    digest = native_payload_sha256(paper, reaction_file)
    return NATIVE_IMPORT_ID_PREFIX + digest[:NATIVE_IMPORT_ID_DIGEST_CHARS]


def build_native_ingest_payload(
    paper: object,
    reaction_file: object,
    *,
    import_id: str | None = None,
    package_sha256: str | None = None,
) -> dict[str, Any]:
    """Build the journal ``kind: "ingest"`` body for native V2 documents.

    ``import_id``/``package_sha256`` may be pinned by the caller (for byte-level
    interop with an already-frozen journal line); otherwise both are derived
    deterministically from the canonical documents.
    """
    canonical, paper_value, reaction_file_value = _normalized_documents(paper, reaction_file)
    resolved_import_id = import_id or (
        NATIVE_IMPORT_ID_PREFIX
        + sha256_hex(canonical)[:NATIVE_IMPORT_ID_DIGEST_CHARS]
    )
    resolved_package_sha256 = package_sha256 or sha256_hex(canonical)
    payload: dict[str, Any] = {
        "import_id": resolved_import_id,
        "package_sha256": resolved_package_sha256,
        "paper": paper_value,
        "candidates": copy.deepcopy(reaction_file_value["reactions"]),
    }
    proposals = reaction_file_value.get("proposals") or []
    if proposals:
        payload["proposals"] = copy.deepcopy(proposals)
    return payload


def ingest_native_v2(
    workspace: Workspace,
    paper: object,
    reaction_file: object,
    *,
    import_id: str | None = None,
    package_sha256: str | None = None,
    created_at: str | None = None,
) -> TransactionOutcome:
    """Append one native V2 ingest under the workspace writer lock.

    Re-ingesting the same canonical documents is an idempotent retry: the
    dedupe key is ``ingest:<import_id>``, so the original JournalLine is
    returned with ``created=False`` and the journal is not touched.
    """
    payload = build_native_ingest_payload(
        paper,
        reaction_file,
        import_id=import_id,
        package_sha256=package_sha256,
    )
    ref = {
        "project_id": payload["paper"]["project_id"],
        "paper_id": payload["paper"]["paper_id"],
    }
    return append_transaction_ex(
        workspace,
        ref,
        {"kind": "ingest", "payload": payload},
        dedupe_key=f"ingest:{payload['import_id']}",
        created_at=created_at or utc_now(),
    )
