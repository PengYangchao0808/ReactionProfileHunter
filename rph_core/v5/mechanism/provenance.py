"""Provenance and content-hash helpers for ``reaction_graph.v1``.

The V5 exchange contract separates *chemical content* from *bookkeeping*:

* :func:`rph_core.v5.contracts.content_hash` drops the top-level keys named in
  :data:`rph_core.v5.contracts.GRAPH_HASH_EXCLUDE_KEYS`
  (``provenance``, ``review``, ``source``, ``created_utc``, ``content_hash``,
  ``notes``).  Consequently the compiler keeps every source-row reference, edit
  id and human note in the top-level ``provenance`` block instead of nested
  inside species/steps/pathways.  Changing labels, conditions or source-row
  notes therefore never changes the chemical content hash or the graph id.
* :func:`graph_content_hash` returns the ``sha256:<hex>`` value stored in the
  graph's ``content_hash`` field and is re-checked by
  :func:`rph_core.v5.contracts.validate_reaction_graph`.
* :func:`content_identity_payload` is the subset used to derive the stable
  ``graph_id`` (``rg_<12hex>``): schema, revision, reaction type, template,
  species, steps and pathways -- never provenance/source/review/timestamps.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from rph_core.v5 import contracts

#: Keys that make up the stable identity of a graph (see module docstring).
CONTENT_IDENTITY_KEYS = (
    "schema_version",
    "revision",
    "reaction_type",
    "template",
    "species",
    "steps",
    "pathways",
)

#: Top-level keys excluded from the graph content hash by the shared contract.
CONTENT_HASH_EXCLUDE_KEYS = contracts.GRAPH_HASH_EXCLUDE_KEYS


def content_identity_payload(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Return the content subset that determines ``graph_id``."""

    return {key: graph[key] for key in CONTENT_IDENTITY_KEYS if key in graph}


def stable_graph_id(graph: Mapping[str, Any]) -> str:
    """Return the deterministic ``rg_<12hex>`` id for a graph payload."""

    return contracts.stable_id("rg", content_identity_payload(graph), length=12)


def graph_content_hash(graph: Mapping[str, Any]) -> str:
    """Return ``sha256:<hex>`` for the chemical content of ``graph``.

    The value is exactly what :func:`rph_core.v5.contracts.content_hash`
    computes for the graph, so ``validate_reaction_graph`` accepts the graph
    even after provenance/source/review edits.
    """

    if not isinstance(graph, Mapping):
        raise contracts.ContractError("graph_content_hash expects a mapping payload")
    return "sha256:" + contracts.content_hash(graph)


@dataclass
class ProvenanceBuilder:
    """Collect the non-hashed provenance block of a reaction graph."""

    template_name: str
    revision: int
    candidates_schema_version: str | None = None
    edits_schema_version: str | None = None
    source_rows: list[str] = field(default_factory=list)
    species: dict[str, dict[str, Any]] = field(default_factory=dict)
    steps: dict[str, dict[str, Any]] = field(default_factory=dict)
    pathways: dict[str, dict[str, Any]] = field(default_factory=dict)
    edits: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    precursor_layers: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    net_change_notes: list[str] = field(default_factory=list)

    def add_source_row(self, source_row_id: str) -> None:
        if source_row_id not in self.source_rows:
            self.source_rows.append(str(source_row_id))

    def add_edit(
        self,
        source_row_id: str,
        edit_id: str,
        *,
        notes: str = "",
        review_status: str = "approved",
    ) -> None:
        bucket = self.edits.setdefault(str(source_row_id), [])
        bucket.append(
            {
                "edit_id": str(edit_id),
                "notes": str(notes),
                "review_status": str(review_status),
            }
        )

    def add_species(
        self,
        species_id: str,
        *,
        source_row_id: str,
        approved_edit_id: str,
        declared_id: str,
    ) -> None:
        entry = self.species.setdefault(
            str(species_id),
            {"declared_id": str(declared_id), "source_rows": [], "approved_edit_ids": []},
        )
        if source_row_id not in entry["source_rows"]:
            entry["source_rows"].append(str(source_row_id))
        if approved_edit_id and approved_edit_id not in entry["approved_edit_ids"]:
            entry["approved_edit_ids"].append(str(approved_edit_id))

    def add_step(
        self,
        step_id: str,
        *,
        source_row_id: str,
        approved_edit_id: str,
        derivation: str,
        step_type: str,
    ) -> None:
        self.steps[str(step_id)] = {
            "source_rows": [str(source_row_id)],
            "approved_edit_id": str(approved_edit_id),
            "derivation": str(derivation),
            "step_type": str(step_type),
        }

    def add_pathway(
        self,
        pathway_id: str,
        *,
        source_row_id: str,
        approved_edit_id: str,
        kind: str,
        notes: str = "",
    ) -> None:
        self.pathways[str(pathway_id)] = {
            "source_rows": [str(source_row_id)],
            "approved_edit_id": str(approved_edit_id),
            "kind": str(kind),
            "notes": str(notes),
        }

    def add_precursor_layer(self, active_species_id: str, precursor_ids: list[str]) -> None:
        if not precursor_ids:
            return
        bucket = self.precursor_layers.setdefault(str(active_species_id), [])
        for precursor_id in precursor_ids:
            if str(precursor_id) not in bucket:
                bucket.append(str(precursor_id))

    def add_note(self, note: str) -> None:
        text = str(note).strip()
        if text and text not in self.notes:
            self.notes.append(text)

    def add_net_change_note(self, note: str) -> None:
        text = str(note).strip()
        if text and text not in self.net_change_notes:
            self.net_change_notes.append(text)

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_name": self.template_name,
            "revision": int(self.revision),
            "candidates_schema_version": self.candidates_schema_version,
            "edits_schema_version": self.edits_schema_version,
            "source_rows": list(self.source_rows),
            "species": {key: dict(value) for key, value in self.species.items()},
            "steps": {key: dict(value) for key, value in self.steps.items()},
            "pathways": {key: dict(value) for key, value in self.pathways.items()},
            "edits": {key: [dict(item) for item in value] for key, value in self.edits.items()},
            "precursor_layers": {key: list(value) for key, value in self.precursor_layers.items()},
            "notes": list(self.notes),
            "net_change_notes": list(self.net_change_notes),
            "hash_excludes": list(CONTENT_HASH_EXCLUDE_KEYS),
        }


__all__ = [
    "CONTENT_HASH_EXCLUDE_KEYS",
    "CONTENT_IDENTITY_KEYS",
    "ProvenanceBuilder",
    "content_identity_payload",
    "graph_content_hash",
    "stable_graph_id",
]
