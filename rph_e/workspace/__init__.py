"""RPH-E workspace layer (W1-A slice).

Public surface frozen by TASKBOOK 3.1 and narrowed for the R3-1a minimal slice:

``open_workspace(root)``
    Open/create a workspace root.
``append_transaction(ws, ref, body)``
    One durable transaction under the single writer lock.
``replay_paper(ws, ref)``
    Rebuild a paper's projection from its journal.
``serialize_projection(state)``
    The ``paper.json`` / ``reactions.json`` documents.
``ingest_native_v2(ws, paper, reaction_file)``
    Native ChemEx V2 ingest: Paper + ReactionFile -> journal ingest body, with no
    V1 package and no ZIP round-trip (R3-1a S1).

Deliberately **not** part of this slice (recon §2, deferred to S5):

* ``import_v1`` / ``migrate_v1`` — the V1 compatibility path needs ``jsonschema``;
* ``register_routes`` / ``open_workspace_from_app`` and any FastAPI import — the
  HTTP layer is retired with ``api/**`` (decision D-009). Importing this package
  must never require an HTTP framework.
"""

from __future__ import annotations

from rph_e.workspace.hashing import (
    ContractError,
    canonical_json,
    decode_reaction_id,
    encode_reaction_id,
    journal_line_hash,
    sha256_hex,
    utc_now,
)
from rph_e.workspace.journal import JournalCorrupt, build_line, scan_journal
from rph_e.workspace.native_ingest import (
    NativeIngestError,
    build_native_ingest_payload,
    ingest_native_v2,
    native_import_id,
    native_payload_sha256,
)
from rph_e.workspace.paths import (
    PathEscapeError,
    content_address,
    resolve_under,
    safe_segment,
)
from rph_e.workspace.projection import (
    PaperState,
    apply_body,
    empty_state,
    serialize_projection,
    status_counts,
)
from rph_e.workspace.store import (
    TransactionDuplicate,
    TransactionNoop,
    TransactionOutcome,
    Workspace,
    append_guarded,
    append_transaction,
    append_transaction_ex,
    archive_bytes,
    atomic_write_bytes,
    atomic_write_json,
    live_event,
    open_workspace,
    replay_paper,
    subscribe,
)

__all__ = [
    "ContractError",
    "JournalCorrupt",
    "NativeIngestError",
    "PaperState",
    "PathEscapeError",
    "TransactionDuplicate",
    "TransactionNoop",
    "TransactionOutcome",
    "Workspace",
    "append_guarded",
    "append_transaction",
    "append_transaction_ex",
    "apply_body",
    "archive_bytes",
    "atomic_write_bytes",
    "atomic_write_json",
    "build_line",
    "build_native_ingest_payload",
    "canonical_json",
    "content_address",
    "decode_reaction_id",
    "empty_state",
    "encode_reaction_id",
    "ingest_native_v2",
    "journal_line_hash",
    "live_event",
    "native_import_id",
    "native_payload_sha256",
    "open_workspace",
    "replay_paper",
    "resolve_under",
    "safe_segment",
    "scan_journal",
    "serialize_projection",
    "sha256_hex",
    "status_counts",
    "subscribe",
    "utc_now",
]
