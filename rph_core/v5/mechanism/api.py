"""Public API of the V5 Agent P workstream (chemistry definition / S0).

Contract (``docs/V5_STAGE1_IMPLEMENTATION_CONTRACT.md`` section 3.1)::

    compile_graph(structure_candidates, approved_edits, template="[3+2]", *, revision=1)
    load_candidates(path)
    load_approved_edits(path)
    write_graph(graph, path)
    read_graph(path)
    graph_content_hash(graph)

The compiler itself lives in :mod:`rph_core.v5.mechanism.compile`; this module
is the stable import surface for the other V5 workstreams and the CLI.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

from rph_core.v5 import contracts
from rph_core.v5.mechanism import compile as compile_module
from rph_core.v5.mechanism.mapping import (
    MAPPING_REPORT_SCHEMA,
    MAPPING_SCHEMA,
    MappingResult,
    RowMapping,
    build_approved_edits,
    build_mapping_report,
    map_reaction,
    map_structure_rows,
)
from rph_core.v5.mechanism.models import BondEdit, CompiledPathway, CompiledSpecies, CompiledStep
from rph_core.v5.mechanism.peb_inputs import (
    PebInputError,
    build_peb_inputs,
    write_peb_inputs,
)
from rph_core.v5.mechanism.provenance import graph_content_hash
from rph_core.v5.mechanism.templates import MechanismTemplate, load_template, load_templates

logger = logging.getLogger(__name__)

SCHEMA_STRUCTURE_CANDIDATES = "structure_candidates.v1"
SCHEMA_APPROVED_EDITS = "approved_edits.v1"


def _validate_candidates_payload(payload: Mapping[str, Any], path: Path) -> None:
    contracts.require_mapping(payload, f"structure candidates {path}")
    schema = payload.get("schema_version")
    if schema is not None and schema != SCHEMA_STRUCTURE_CANDIDATES:
        raise contracts.ContractError(
            f"{path}: schema_version={schema!r}, expected {SCHEMA_STRUCTURE_CANDIDATES!r}"
        )
    rows = contracts.require_sequence(payload.get("rows"), f"structure candidates {path}.rows")
    for position, row in enumerate(rows):
        contracts.require_mapping(row, f"structure candidates {path}.rows[{position}]")
        if not str(row.get("source_row_id") or "").strip():
            raise contracts.ContractError(
                f"{path}: structure_candidates.rows[{position}] has no source_row_id"
            )


def _validate_edits_payload(payload: Mapping[str, Any], path: Path) -> None:
    contracts.require_mapping(payload, f"approved edits {path}")
    schema = payload.get("schema_version")
    if schema is not None and schema != SCHEMA_APPROVED_EDITS:
        raise contracts.ContractError(
            f"{path}: schema_version={schema!r}, expected {SCHEMA_APPROVED_EDITS!r}"
        )
    edits = contracts.require_sequence(payload.get("edits"), f"approved edits {path}.edits")
    for position, edit in enumerate(edits):
        contracts.require_mapping(edit, f"approved edits {path}.edits[{position}]")


def load_candidates(path: Path | str) -> dict[str, Any]:
    """Load and validate a ``structure_candidates.v1.json`` file."""

    source = Path(path)
    payload = contracts.read_json_mapping(source)
    _validate_candidates_payload(payload, source)
    return dict(payload)


def load_approved_edits(path: Path | str) -> dict[str, Any]:
    """Load and validate an ``approved_edits.v1.json`` file."""

    source = Path(path)
    payload = contracts.read_json_mapping(source)
    _validate_edits_payload(payload, source)
    return dict(payload)


def _coerce_candidates(value: Mapping[str, Any] | Path | str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        _validate_candidates_payload(value, Path("<memory>"))
        return value
    return load_candidates(Path(value))


def _coerce_edits(value: Mapping[str, Any] | Path | str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        _validate_edits_payload(value, Path("<memory>"))
        return value
    return load_approved_edits(Path(value))


def compile_graph(
    structure_candidates: Mapping[str, Any] | Path | str,
    approved_edits: Mapping[str, Any] | Path | str,
    template: str | Mapping[str, Any] = "[3+2]",
    *,
    revision: int = 1,
) -> dict[str, Any]:
    """Compile curated chemical decisions into a validated reaction graph.

    ``structure_candidates`` and ``approved_edits`` are the versioned exchange
    mappings (filesystem paths are accepted as a convenience).  The returned
    payload satisfies :func:`rph_core.v5.contracts.validate_reaction_graph`.
    """

    candidates = _coerce_candidates(structure_candidates)
    edits = _coerce_edits(approved_edits)
    graph = compile_module.compile_reaction_graph(candidates, edits, template, revision=revision)
    logger.debug(
        "compile_graph produced %s (%d species / %d pathways)",
        graph.get("graph_id"),
        len(graph.get("species") or []),
        len(graph.get("pathways") or []),
    )
    return graph


def _resolve_graph_target(path: Path | str) -> Path:
    target = Path(path)
    if target.exists() and target.is_dir():
        return target / contracts.FILE_REACTION_GRAPH
    if target.suffix.lower() == ".json":
        return target
    return target / contracts.FILE_REACTION_GRAPH


def write_graph(graph: Mapping[str, Any], path: Path | str = ".") -> Path:
    """Validate ``graph`` and atomically write it (directory or JSON file path)."""

    contracts.require_mapping(graph, "reaction graph")
    contracts.validate_reaction_graph(graph)
    target = _resolve_graph_target(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    contracts.write_json(target, dict(graph))
    return target


def read_graph(path: Path | str) -> dict[str, Any]:
    """Read and validate a ``reaction_graph.v1.json`` file."""

    source = Path(path)
    payload = contracts.read_json_mapping(source)
    contracts.validate_reaction_graph(payload)
    return dict(payload)


__all__ = [
    "BondEdit",
    "CompiledPathway",
    "CompiledSpecies",
    "CompiledStep",
    "MechanismTemplate",
    "PebInputError",
    "SCHEMA_APPROVED_EDITS",
    "SCHEMA_STRUCTURE_CANDIDATES",
    "build_peb_inputs",
    "compile_graph",
    "graph_content_hash",
    "load_approved_edits",
    "load_candidates",
    "load_template",
    "load_templates",
    "read_graph",
    "write_graph",
    "write_peb_inputs",
]
