"""RPH-E literature graph and observation-evidence projection (R3-1a S3).

Only ChemEx V2 reactions with ``status == "verified"`` enter these objects;
``pending``/``flagged``/``rejected`` reactions are counted in ``exclusions`` and
never contribute nodes, hyperedges or observations. This is the E-side answer to
plan §6.2: ``literature_graph.v1.json`` + ``observation_evidence.v1.json`` as the
literal E -> P hand-off, produced in process without a ZIP.

Design rules:

* observed structures only — a node is created from a ``canonical_smiles`` that
  the review actually reported. Unresolved structures are listed as unresolved
  participants, never invented;
* the E layer stores the reported ``Qty`` verbatim (raw text, operator, value,
  range, unit, plan §9.2). No conversion to percentage points happens here; that
  single conversion lives in :mod:`rph_e.observations` (decision D-007);
* every object carries a JCS/SHA-256 digest tagged with ``hash_algorithm``
  (plan §9.3). The digest excludes identity and timestamp fields
  (``graph_id``/``created_at``/``digest``) so the chemical content of two builds
  is comparable, following the V5 "content hashes exclude provenance" rule.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from rph_e.contracts import HASH_ALGORITHM, canonical_json, sha256_hex
from rph_e.schemas import (
    SCHEMA_LITERATURE_GRAPH,
    SCHEMA_OBSERVATION_EVIDENCE,
    validate_literature_graph,
    validate_observation_evidence,
)

__all__ = [
    "HASH_ALGORITHM",
    "SCHEMA_LITERATURE_GRAPH",
    "SCHEMA_OBSERVATION_EVIDENCE",
    "VERIFIED_STATUS",
    "build_literature_graph",
    "build_literature_graph_from_state",
    "build_observation_evidence",
    "build_observation_evidence_from_state",
    "literature_graph_digest",
    "observation_evidence_digest",
    "write_literature_graph",
    "write_observation_evidence",
]

VERIFIED_STATUS = "verified"

#: Fields excluded from content digests: identity + timestamp + digest itself.
_GRAPH_DIGEST_EXCLUDE = ("graph_id", "created_at", "digest")
_EVIDENCE_DIGEST_EXCLUDE = ("created_at", "digest")

_PARTICIPANT_GROUPS = ("reactants", "reagents", "products")
_MEASURE_KEYS = ("raw", "operator", "value", "range", "unit")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _digest(payload: Mapping[str, Any], *, exclude: tuple[str, ...]) -> str:
    content = {key: value for key, value in payload.items() if key not in exclude}
    return sha256_hex(canonical_json(content))


def _short_hash(*parts: object) -> str:
    return sha256_hex(canonical_json(list(parts)))[:16]


# --------------------------------------------------------------------------- #
# Shared reaction projection helpers
# --------------------------------------------------------------------------- #


def _require_reactions(reactions: object) -> list[dict[str, Any]]:
    if isinstance(reactions, Mapping):
        raise TypeError("build_* expects an iterable of Reactions, not a mapping")
    values = list(reactions)  # type: ignore[arg-type]
    for index, reaction in enumerate(values):
        if not isinstance(reaction, dict):
            raise TypeError(f"Reaction {index} is not an object")
    return values


def _status_counts(reactions: Iterable[dict[str, Any]]) -> dict[str, Any]:
    counts = {"pending": 0, "flagged": 0, "rejected": 0, "non_verified": 0, "verified": 0}
    for reaction in reactions:
        status = reaction.get("status")
        if status == VERIFIED_STATUS:
            counts["verified"] += 1
        elif status in ("pending", "flagged", "rejected"):
            counts[status] += 1
            counts["non_verified"] += 1
        else:
            counts["non_verified"] += 1
    return counts


def _verified(reactions: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [reaction for reaction in reactions if reaction.get("status") == VERIFIED_STATUS]


def _structure_smiles(participant: Mapping[str, Any]) -> str | None:
    structure = participant.get("structure")
    if not isinstance(structure, Mapping) or structure.get("state") != "reported":
        return None
    value = structure.get("value")
    if not isinstance(value, Mapping):
        return None
    smiles = value.get("canonical_smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    return smiles


def _node_id(smiles: str) -> str:
    return "mol_" + sha256_hex(smiles)[:16]


def _participant_role(participant: Mapping[str, Any]) -> str:
    role = participant.get("role")
    return role if isinstance(role, str) and role else "other"


def _evidence_map(reaction: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for evidence in reaction.get("evidence") or []:
        if isinstance(evidence, Mapping) and isinstance(evidence.get("evidence_id"), str):
            mapping[evidence["evidence_id"]] = evidence
    return mapping


def _evidence_ref(evidence: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "evidence_id": evidence["evidence_id"],
        "source_id": evidence.get("source_id"),
        "anchor": dict(evidence.get("anchor") or {}),
        "entry_label": evidence.get("entry_label"),
    }


def _evidence_refs(reaction: Mapping[str, Any], evidence_ids: Iterable[str]) -> list[dict[str, Any]]:
    resolved = _evidence_map(reaction)
    refs = []
    for evidence_id in sorted(set(evidence_ids)):
        evidence = resolved.get(evidence_id)
        if evidence is not None:
            refs.append(_evidence_ref(evidence))
    return refs


def _decision(reaction: Mapping[str, Any]) -> dict[str, Any]:
    last = reaction.get("last_decision")
    if not isinstance(last, Mapping):
        return {"event_id": None, "actor_id": None, "at": None, "tag": None, "note": None}
    return {
        "event_id": last.get("event_id"),
        "actor_id": last.get("actor_id"),
        "at": last.get("at"),
        "tag": last.get("tag"),
        "note": last.get("note"),
    }


# --------------------------------------------------------------------------- #
# literature_graph.v1
# --------------------------------------------------------------------------- #


def _graph_hyperedge(
    reaction: Mapping[str, Any],
    nodes: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    participants: dict[str, Any] = {"reactants": [], "reagents": [], "products": [], "unresolved": []}
    for group in _PARTICIPANT_GROUPS:
        for participant in reaction.get(group) or []:
            if not isinstance(participant, Mapping):
                continue
            smiles = _structure_smiles(participant)
            if smiles is None:
                participants["unresolved"].append(
                    {
                        "participant_id": participant.get("participant_id"),
                        "role": _participant_role(participant),
                        "label": participant.get("label"),
                    }
                )
                continue
            node_id = _node_id(smiles)
            node = nodes.setdefault(
                node_id,
                {"node_id": node_id, "node_kind": "observed_structure", "smiles": smiles, "roles": set()},
            )
            node["roles"].add(_participant_role(participant))
            if node_id not in participants[group]:
                participants[group].append(node_id)
    for group in _PARTICIPANT_GROUPS:
        participants[group] = sorted(participants[group])
    participants["unresolved"] = sorted(
        participants["unresolved"],
        key=lambda item: (
            str(item.get("participant_id")),
            str(item.get("role")),
        ),
    )
    reaction_id = str(reaction.get("reaction_id"))
    evidence_ids = [evidence_id for evidence_id in _evidence_map(reaction)]
    source_crops = sorted(
        str(crop.get("crop_id"))
        for crop in (reaction.get("source_crops") or [])
        if isinstance(crop, Mapping) and crop.get("crop_id")
    )
    edge = {
        "edge_id": "he_" + _short_hash(reaction_id, reaction.get("version")),
        "reaction_id": reaction_id,
        "entry_label": reaction.get("entry_label"),
        "scheme_label": reaction.get("scheme_label"),
        "template_ref": reaction.get("template_ref"),
        "version": reaction.get("version"),
        "status": VERIFIED_STATUS,
        "decision": _decision(reaction),
        "participants": participants,
        "conditions": dict(reaction.get("conditions") or {}),
        "outcomes": [dict(outcome) for outcome in (reaction.get("outcomes") or []) if isinstance(outcome, Mapping)],
        "evidence_refs": _evidence_refs(reaction, evidence_ids),
        "source_crop_ids": source_crops,
    }
    return edge


def build_literature_graph(
    reactions: Iterable[Mapping[str, Any]],
    *,
    project_id: str,
    paper_id: str,
    journal_seq: int = 0,
    journal_last_sha256: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Build a validated ``literature_graph.v1`` from committed Reactions.

    Only ``status == "verified"`` reactions become hyperedges. The returned
    object is deterministic for identical chemical input: node/edge/evidence
    lists are sorted and the digest excludes identity/timestamp fields.
    """
    values = _require_reactions(reactions)
    counts = _status_counts(values)
    nodes: dict[str, dict[str, Any]] = {}
    edges = [_graph_hyperedge(reaction, nodes) for reaction in _verified(values)]
    edges.sort(key=lambda edge: edge["reaction_id"])
    node_list = [
        {
            "node_id": node["node_id"],
            "node_kind": node["node_kind"],
            "smiles": node["smiles"],
            "observed_roles": sorted(node["roles"]),
        }
        for node in sorted(nodes.values(), key=lambda item: item["node_id"])
    ]
    content: dict[str, Any] = {
        "schema_version": SCHEMA_LITERATURE_GRAPH,
        "project_id": project_id,
        "paper_id": paper_id,
        "created_at": created_at or _utc_now(),
        "hash_algorithm": HASH_ALGORITHM,
        "source": {
            "journal_seq": journal_seq,
            "journal_last_sha256": journal_last_sha256,
        },
        "nodes": node_list,
        "hyperedges": edges,
        "exclusions": {
            "pending": counts["pending"],
            "flagged": counts["flagged"],
            "rejected": counts["rejected"],
            "non_verified": counts["non_verified"],
        },
    }
    digest = _digest(content, exclude=("created_at",))
    graph: dict[str, Any] = {
        "graph_id": "lg_" + digest[:24],
        **content,
        "digest": {"algorithm": HASH_ALGORITHM, "canonical_sha256": digest},
    }
    validate_literature_graph(graph)
    return graph


def build_literature_graph_from_state(state, *, created_at: str | None = None) -> dict[str, Any]:
    """Build the graph from a :class:`rph_e.workspace.PaperState` projection."""
    return build_literature_graph(
        state.reactions.values(),
        project_id=state.project_id,
        paper_id=state.paper_id,
        journal_seq=state.seq,
        journal_last_sha256=state.previous_sha256,
        created_at=created_at,
    )


def literature_graph_digest(graph: Mapping[str, Any]) -> str:
    """Recompute the content digest of a literature graph (drift check helper)."""
    return _digest(graph, exclude=tuple(_GRAPH_DIGEST_EXCLUDE))


# --------------------------------------------------------------------------- #
# observation_evidence.v1
# --------------------------------------------------------------------------- #


def _observation_id(reaction_id: str, outcome_id: str, metric: str, index: int) -> str:
    return "obs_" + _short_hash(reaction_id, outcome_id, metric, index)


def _measure(value: Mapping[str, Any]) -> dict[str, Any]:
    measure = value.get("measure")
    if not isinstance(measure, Mapping):
        return {}
    return {key: measure.get(key) for key in _MEASURE_KEYS}


def _yield_observations(
    reaction: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    observations: list[dict[str, Any]] = []
    not_reported = 0
    reaction_id = str(reaction.get("reaction_id"))
    decision_event_id = (reaction.get("last_decision") or {}).get("event_id")
    for outcome in reaction.get("outcomes") or []:
        if not isinstance(outcome, Mapping):
            continue
        outcome_id = str(outcome.get("outcome_id"))
        yield_field = outcome.get("yield")
        if not isinstance(yield_field, Mapping) or yield_field.get("state") != "reported":
            not_reported += 1
            continue
        value = yield_field.get("value")
        measure = _measure(value) if isinstance(value, Mapping) else {}
        if not measure:
            not_reported += 1
            continue
        evidence_ids = [str(item) for item in (yield_field.get("evidence_ids") or [])]
        observations.append(
            {
                "observation_id": _observation_id(reaction_id, outcome_id, "yield", 0),
                "reaction_id": reaction_id,
                "outcome_id": outcome_id,
                "product_id": outcome.get("product_id"),
                "metric": "yield",
                "status": VERIFIED_STATUS,
                "decision_event_id": decision_event_id,
                "evidence_ids": sorted(set(evidence_ids)),
                "evidence": _evidence_refs(reaction, evidence_ids),
                "qty": measure,
                "basis": value.get("basis") if isinstance(value, Mapping) else None,
                "scope": value.get("scope") if isinstance(value, Mapping) else None,
            }
        )
        selectivity_field = outcome.get("selectivity")
        if isinstance(selectivity_field, Mapping) and selectivity_field.get("state") == "reported":
            selectivity_items = selectivity_field.get("value") or []
            if isinstance(selectivity_items, list):
                selectivity_evidence = [
                    str(item) for item in (selectivity_field.get("evidence_ids") or [])
                ]
                for index, item in enumerate(selectivity_items):
                    if not isinstance(item, Mapping):
                        continue
                    observations.append(
                        {
                            "observation_id": _observation_id(
                                reaction_id, outcome_id, "selectivity", index
                            ),
                            "reaction_id": reaction_id,
                            "outcome_id": outcome_id,
                            "product_id": outcome.get("product_id"),
                            "metric": "selectivity",
                            "status": VERIFIED_STATUS,
                            "decision_event_id": decision_event_id,
                            "evidence_ids": sorted(set(selectivity_evidence)),
                            "evidence": _evidence_refs(reaction, selectivity_evidence),
                            "selectivity": {
                                "kind": item.get("kind"),
                                "raw": item.get("raw"),
                                "ratio_parts": item.get("ratio_parts"),
                                "percent": item.get("percent"),
                                "assignment": item.get("assignment"),
                            },
                        }
                    )
    return observations, not_reported


def _unresolved_structures(reaction: Mapping[str, Any]) -> int:
    count = 0
    for group in _PARTICIPANT_GROUPS:
        for participant in reaction.get(group) or []:
            if not isinstance(participant, Mapping):
                continue
            if _structure_smiles(participant) is None:
                count += 1
    return count


def build_observation_evidence(
    reactions: Iterable[Mapping[str, Any]],
    *,
    project_id: str,
    paper_id: str,
    journal_seq: int = 0,
    journal_last_sha256: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Build a validated ``observation_evidence.v1`` from committed Reactions.

    The reported ``Qty`` is copied verbatim (plan §9.2): this projection is the E
    layer ledger, so it never multiplies by 100 and never takes a range midpoint.
    Only verified reactions contribute.
    """
    values = _require_reactions(reactions)
    counts = _status_counts(values)
    observations: list[dict[str, Any]] = []
    not_reported_outcomes = 0
    unresolved_structures = 0
    for reaction in _verified(values):
        reaction_observations, not_reported = _yield_observations(reaction)
        observations.extend(reaction_observations)
        not_reported_outcomes += not_reported
        unresolved_structures += _unresolved_structures(reaction)
    observations.sort(key=lambda item: item["observation_id"])
    content: dict[str, Any] = {
        "schema_version": SCHEMA_OBSERVATION_EVIDENCE,
        "project_id": project_id,
        "paper_id": paper_id,
        "created_at": created_at or _utc_now(),
        "hash_algorithm": HASH_ALGORITHM,
        "source": {
            "journal_seq": journal_seq,
            "journal_last_sha256": journal_last_sha256,
        },
        "observations": observations,
        "exclusions": {
            "non_verified_reactions": counts["non_verified"],
            "not_reported_outcomes": not_reported_outcomes,
            "unresolved_structures": unresolved_structures,
        },
    }
    digest = _digest(content, exclude=("created_at",))
    evidence: dict[str, Any] = {
        **content,
        "digest": {"algorithm": HASH_ALGORITHM, "canonical_sha256": digest},
    }
    validate_observation_evidence(evidence)
    return evidence


def build_observation_evidence_from_state(state, *, created_at: str | None = None) -> dict[str, Any]:
    """Build the observation-evidence projection from a ``PaperState``."""
    return build_observation_evidence(
        state.reactions.values(),
        project_id=state.project_id,
        paper_id=state.paper_id,
        journal_seq=state.seq,
        journal_last_sha256=state.previous_sha256,
        created_at=created_at,
    )


def observation_evidence_digest(evidence: Mapping[str, Any]) -> str:
    """Recompute the content digest of an observation-evidence document."""
    return _digest(evidence, exclude=tuple(_EVIDENCE_DIGEST_EXCLUDE))


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #


def write_literature_graph(graph: Mapping[str, Any], path: str | Path) -> Path:
    """Validate, then atomically write a ``literature_graph.v1.json`` file."""
    from rph_e.workspace.store import atomic_write_json

    validate_literature_graph(graph)
    target = Path(path)
    atomic_write_json(target, dict(graph))
    return target


def write_observation_evidence(evidence: Mapping[str, Any], path: str | Path) -> Path:
    """Validate, then atomically write an ``observation_evidence.v1.json`` file."""
    from rph_e.workspace.store import atomic_write_json

    validate_observation_evidence(evidence)
    target = Path(path)
    atomic_write_json(target, dict(evidence))
    return target
