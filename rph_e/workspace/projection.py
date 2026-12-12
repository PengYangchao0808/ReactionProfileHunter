"""Read-model projection: replay journal lines into ``paper.json``/``reactions.json``.

The projection is a pure function of the committed journal: replaying the same
lines from an empty state always yields the same documents (TASKBOOK 3.1). It is
also the recovery path when a Windows ``os.replace`` fails — the log is
authoritative and the projection is rebuilt on the next open.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "PaperState",
    "apply_body",
    "empty_state",
    "serialize_projection",
    "status_counts",
]

SCHEMA_VERSION = "2.0.0"


@dataclass
class PaperState:
    """In-memory projection of one paper's journal."""

    project_id: str
    paper_id: str
    seq: int = 0
    previous_sha256: str | None = None
    paper: dict[str, Any] | None = None
    reactions: dict[str, dict[str, Any]] = field(default_factory=dict)
    proposals: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: committed JournalLines in seq order (idempotent replay returns the original)
    journal_lines: list[dict[str, Any]] = field(default_factory=list)
    #: ``dedupe_key -> seq`` for idempotent appends
    dedupe: dict[str, int] = field(default_factory=dict)
    #: ``import_id -> {"seq": n, "reaction_ids": [...], "package_sha256": ...}``
    imports: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: ``"<actor_id>|<client_op_id>" -> {"event_id", "payload_sha256", "seq"}``
    client_ops: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    projection_dirty: bool = False
    #: True when the projection was replayed from the journal rather than loaded.
    replayed: bool = False

    def ref(self) -> dict[str, str]:
        return {"project_id": self.project_id, "paper_id": self.paper_id}

    def reaction(self, reaction_id: str) -> dict[str, Any] | None:
        return self.reactions.get(reaction_id)

    def next_seq(self) -> int:
        return self.seq + 1


def empty_state(project_id: str, paper_id: str) -> PaperState:
    return PaperState(project_id=project_id, paper_id=paper_id)


def _ingest(state: PaperState, payload: dict[str, Any]) -> None:
    """``kind: "ingest"`` — a package/paper baseline became a Paper + candidates.

    The wire body is shared by the historical V1 package import and by the
    native V2 ingest added in R3-1a. ``paper``/``candidates`` are the mandatory
    members; ``proposals`` is an optional addition of the native path (the V1
    body never carried it). Unknown proposals are kept as-is for the review
    layer to adopt; they are never treated as reactions.
    """
    paper = payload.get("paper")
    if isinstance(paper, dict):
        state.paper = paper
    candidates = payload.get("candidates") or []
    if not isinstance(candidates, list):
        raise ValueError("ingest.candidates must be a list")
    reaction_ids: list[str] = []
    for candidate in candidates:
        if not isinstance(candidate, dict) or "reaction_id" not in candidate:
            raise ValueError("ingest candidate must be a Reaction with a reaction_id")
        reaction_id = candidate["reaction_id"]
        if reaction_id in state.reactions:
            # A second package carrying an already-known reaction: the projection
            # keeps the existing row (an update must arrive as a proposal).
            continue
        state.reactions[reaction_id] = candidate
        reaction_ids.append(reaction_id)
    proposals = payload.get("proposals") or []
    if not isinstance(proposals, list):
        raise ValueError("ingest.proposals must be a list")
    for proposal in proposals:
        if not isinstance(proposal, dict) or not isinstance(proposal.get("proposal_id"), str):
            raise ValueError("ingest proposal must be an object with a proposal_id")
        state.proposals.setdefault(proposal["proposal_id"], proposal)
    state.imports[payload["import_id"]] = {
        "seq": state.seq,
        "reaction_ids": reaction_ids,
        "package_sha256": payload.get("package_sha256"),
    }
    state.dedupe[f"ingest:{payload['import_id']}"] = state.seq


def _review(state: PaperState, event: dict[str, Any]) -> bool:
    """``kind: "review"`` — one accepted ReviewEvent. Returns True if applied."""
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("review event requires event_id")
    if event_id in state.events:
        return False
    reaction_id = event.get("reaction_id")
    after = event.get("after")
    if not isinstance(after, dict):
        raise ValueError("review event requires after")
    state.reactions[reaction_id] = after
    state.events[event_id] = event
    template_added = event.get("template_added")
    if isinstance(template_added, dict) and isinstance(state.paper, dict):
        templates = state.paper.setdefault("templates", [])
        template_id = template_added.get("template_id")
        if not any(template.get("template_id") == template_id for template in templates):
            templates.append(template_added)
    actor_id = (event.get("actor") or {}).get("actor_id")
    client_op_id = event.get("client_op_id")
    if isinstance(actor_id, str) and isinstance(client_op_id, str):
        state.client_ops[f"{actor_id}|{client_op_id}"] = {
            "event_id": event_id,
            "seq": state.seq,
            "reaction_id": reaction_id,
        }
        state.dedupe[f"op:{actor_id}|{client_op_id}"] = state.seq
    return True


def apply_body(state: PaperState, line: dict[str, Any]) -> None:
    """Apply one committed JournalLine to *state* (seq/hash already advanced)."""
    body = line.get("body") or {}
    kind = body.get("kind")
    if kind == "ingest":
        _ingest(state, body.get("payload") or {})
    elif kind == "review":
        _review(state, body.get("payload") or {})
    elif kind == "apply_patch":
        patch_id = body.get("patch_id")
        for event in body.get("events") or []:
            _review(state, event)
        if isinstance(patch_id, str) and patch_id:
            state.dedupe[f"patch:{patch_id}"] = state.seq
    else:
        raise ValueError(f"unknown journal body kind: {kind!r}")


def serialize_projection(state: PaperState) -> dict[str, Any]:
    """Return the two projection documents for *state*.

    Keys are the on-disk file names so callers cannot mix them up:
    ``{"paper.json": Paper, "reactions.json": ReactionFile}``.
    """
    reactions = list(state.reactions.values())
    reaction_file = {
        "project_id": state.project_id,
        "paper_id": state.paper_id,
        "schema_version": SCHEMA_VERSION,
        "seq": state.seq,
        "reactions": reactions,
        "proposals": list(state.proposals.values()),
    }
    return {
        "paper.json": state.paper,
        "reactions.json": reaction_file,
    }


def status_counts(reactions: list[dict[str, Any]]) -> dict[str, int]:
    """``Counts`` for a reaction list (papers is filled in by the caller)."""
    counts = {
        "papers": 0,
        "reactions": len(reactions),
        "pending": 0,
        "verified": 0,
        "flagged": 0,
        "rejected": 0,
    }
    for reaction in reactions:
        status = reaction.get("status")
        if status in counts:
            counts[status] += 1
    return counts
