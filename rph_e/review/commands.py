"""``POST X/review`` — the one place a review command becomes a journal event.

TASKBOOK 3.3 concurrency protocol 2, in order, inside a single writer transaction:

1. **idempotency first**: look up the actor's ``client_op_id`` in the committed
   log. Same payload → return the original ACK; different payload → ``409``;
2. **claim**: the command's claim must be the effective one, held by this actor
   and unexpired (``423 claim_held`` / ``409 claim_expired`` / ``409
   claim_required``);
3. **CAS**: ``expected_version`` must equal the reaction's current version, else
   ``409 version_conflict`` carrying ``current_version`` — and nothing is written;
4. apply the operation, append the ``review`` journal line, update the projection
   and allocate the paper-level ``seq``.

The builder runs under the workspace writer lock, so two concurrent submissions
observe the same committed version and exactly one can win.

Identity (decision D-010, rule C3): the command boundary **requires an explicit
actor**. RPH-E never falls back to the ChemEx ``local-dev`` session identity;
the caller (later the ``rph_service`` credential layer, R4-1) injects it.
"""

from __future__ import annotations

import copy
import uuid
from datetime import datetime, timezone
from typing import Any

from rph_e.review.claims import ClaimStore
from rph_e.review.errors import ReviewError
from rph_e.review.operations import apply_operation, apply_undo, validate_operation
from rph_e.workspace import TransactionDuplicate, append_guarded, decode_reaction_id
from rph_e.workspace.hashing import canonical_json
from rph_e.workspace.paths import safe_segment

__all__ = ["apply_review_command", "review_command_required_fields"]

_REQUIRED = ("project_id", "paper_id", "reaction_id", "client_op_id", "claim_id", "expected_version", "operation")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def review_command_required_fields() -> tuple[str, ...]:
    return _REQUIRED


def _invalid(message: str) -> ReviewError:
    return ReviewError("invalid_payload", message)


def _require_actor(actor: object) -> dict[str, str]:
    """Reject a missing/loosely-typed actor at the command boundary (D-010).

    There is intentionally no default identity: rule C3 makes the caller's
    credential the only source of the subject, so an unauthenticated call must
    fail loudly instead of committing an event as ``local-dev``.
    """
    if not isinstance(actor, dict):
        raise ReviewError(
            "claim_required", "an explicit actor identity is required at the review command boundary"
        )
    actor_id = actor.get("actor_id")
    if not isinstance(actor_id, str) or not actor_id:
        raise ReviewError(
            "claim_required", "an explicit actor identity is required at the review command boundary"
        )
    display_name = actor.get("display_name") or actor_id
    if not isinstance(display_name, str) or not display_name:
        raise _invalid("actor.display_name must be a non-empty string when provided")
    return {"actor_id": actor_id, "display_name": display_name}


def _validate_command(command: object) -> dict[str, Any]:
    if not isinstance(command, dict):
        raise _invalid("ReviewCommand must be an object")
    missing = [field for field in _REQUIRED if field not in command]
    if missing:
        raise _invalid(f"ReviewCommand is missing {missing}")
    for field in ("project_id", "paper_id", "reaction_id", "client_op_id", "claim_id"):
        if not isinstance(command[field], str) or not command[field]:
            raise _invalid(f"ReviewCommand.{field} must be a non-empty string")
    expected = command["expected_version"]
    if not isinstance(expected, int) or isinstance(expected, bool) or expected < 1:
        raise _invalid("ReviewCommand.expected_version must be an integer >= 1")
    validate_operation(command["operation"])
    return command


def _same_payload(incoming: dict[str, Any], committed: dict[str, Any]) -> bool:
    """Is this retry the same command as the committed event?

    The event keeps ``operation`` and ``base_version``, so a retry is identical
    when both match. Anything else with the same ``client_op_id`` is a different
    payload (TASKBOOK: "载荷不同返回 409").
    """
    if canonical_json(incoming["operation"]) != canonical_json(committed.get("operation")):
        return False
    return incoming["expected_version"] == committed.get("base_version")


def _ack(event: dict[str, Any], seq: int) -> dict[str, Any]:
    return {"event": copy.deepcopy(event), "seq": seq}


def apply_review_command(
    workspace,
    command: dict[str, Any],
    *,
    claims: ClaimStore,
    actor: dict[str, str],
    now: str | None = None,
) -> dict[str, Any]:
    """Validate, apply and durably commit one ``ReviewCommand``.

    ``actor`` is a required keyword (decision D-010): the caller must supply the
    authenticated subject, there is no local-dev fallback.
    """
    command = _validate_command(command)
    actor_payload = _require_actor(actor)
    project_id = safe_segment(command["project_id"], kind="project_id")
    paper_id = safe_segment(command["paper_id"], kind="paper_id")
    ref = {"project_id": project_id, "paper_id": paper_id}
    try:
        parts = decode_reaction_id(command["reaction_id"])
    except ValueError as error:
        raise _invalid(f"reaction_id is not canonical: {error}") from None
    if parts["project_id"] != project_id or parts["paper_id"] != paper_id:
        raise _invalid("reaction_id does not belong to the project/paper in the command")
    created_at = now or _utc_now()

    def builder(state) -> dict[str, Any]:
        # -- 1. claim (server clock, server-side subject) -------------------
        actor_id = actor_payload["actor_id"]
        claims.require(ref, command["claim_id"], actor_id)

        reaction = state.reactions.get(command["reaction_id"])
        if reaction is None:
            raise ReviewError(
                "not_found", f"reaction {command['reaction_id']!r} does not exist on this paper"
            )

        # -- 2. idempotency by (actor, client_op_id) -----------------------
        op_key = f"{actor_id}|{command['client_op_id']}"
        committed = state.client_ops.get(op_key)
        if committed is not None:
            event = state.events[committed["event_id"]]
            if _same_payload(command, event):
                raise TransactionDuplicate(state.journal_lines[committed["seq"] - 1])
            raise ReviewError(
                "version_conflict",
                "client_op_id was already used with a different payload",
                current_version=reaction.get("version"),
            )

        # -- 3. compare-and-set --------------------------------------------
        if command["expected_version"] != reaction.get("version"):
            raise ReviewError(
                "version_conflict",
                f"expected version {command['expected_version']} but the reaction is at "
                f"{reaction.get('version')}",
                current_version=reaction.get("version"),
            )

        # -- 4. apply -------------------------------------------------------
        operation = command["operation"]
        event_id = f"evt_{uuid.uuid4().hex[:20]}"
        template_added: dict[str, Any] | None = None
        if operation["kind"] == "undo":
            target_id = operation["target_event_id"]
            target = state.events.get(target_id)
            if target is None:
                raise ReviewError("not_found", f"event {target_id!r} does not exist")
            if target.get("reaction_id") != command["reaction_id"]:
                raise _invalid("undo can only target a decision on the same reaction")
            if (target.get("actor") or {}).get("actor_id") != actor_id:
                raise _invalid("undo can only retract your own decision")
            latest = (reaction.get("last_decision") or {}).get("event_id")
            if latest != target_id:
                raise ReviewError(
                    "version_conflict",
                    "only the latest decision of this reaction can be undone",
                    current_version=reaction.get("version"),
                )
            after = apply_undo(reaction, target, actor_id=actor_id, event_id=event_id, at=created_at)
        else:
            proposal = None
            if operation["kind"] == "adopt_proposal":
                proposal = state.proposals.get(operation["proposal_id"])
                if proposal is None:
                    raise ReviewError(
                        "not_found", f"proposal {operation['proposal_id']!r} does not exist"
                    )
            after, template_added = apply_operation(
                reaction,
                operation,
                actor_id=actor_id,
                event_id=event_id,
                at=created_at,
                proposal=proposal,
            )

        legacy = reaction.get("legacy") or {}
        event = {
            "project_id": project_id,
            "paper_id": paper_id,
            "reaction_id": command["reaction_id"],
            "event_id": event_id,
            "client_op_id": command["client_op_id"],
            "actor": actor_payload,
            "created_at": created_at,
            "base_version": reaction["version"],
            "next_version": after["version"],
            "baseline_sha256": legacy.get("baseline_sha256"),
            "operation": copy.deepcopy(operation),
            "before": copy.deepcopy(reaction),
            "after": after,
            "template_added": template_added,
        }
        return {"kind": "review", "payload": event}

    outcome = append_guarded(workspace, ref, builder)
    body = outcome.line.get("body") or {}
    event = body.get("payload") or {}
    return _ack(event, outcome.line["seq"])
