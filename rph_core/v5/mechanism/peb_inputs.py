"""Thin adapter from reaction-graph forming bonds to the V4 PEB resolver.

The V5 plan section 4.3 requires that PEB inputs are never generated from
SMILES indices alone: before any PEB input is produced, the atom-map numbers in
the graph must be resolved through
:func:`rph_core.utils.atom_mapping.resolve_peb_forming_bonds`, which validates
the S0/S1 sidecars and binds the forming bonds to real product-XYZ indices.

This module is deliberately thin: it selects the graph step, calls the existing
resolver exactly once, cross-checks the resolved map-space bonds against the
graph declaration, and materializes the payload Agent C consumes.  It never
guesses indices and never runs QC.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

from rph_core.utils.atom_mapping import (
    PebMappingResult,
    PebResolutionError,
    resolve_peb_forming_bonds,
)
from rph_core.utils.json_io import write_json_atomic
from rph_core.v5 import contracts

logger = logging.getLogger(__name__)

PEB_INPUTS_SCHEMA = "peb_inputs.v1"


class PebInputError(RuntimeError):
    """Raised when PEB forming bonds cannot be bound to product XYZ indices."""


def _normalized_pair(pair: Any) -> tuple[int, int]:
    left, right = int(pair[0]), int(pair[1])
    return (left, right) if left <= right else (right, left)


def graph_form_bonds(step: Mapping[str, Any]) -> list[tuple[int, int]]:
    """Return the forming (``op == "form"``) atom-map pairs of one graph step."""

    pairs: list[tuple[int, int]] = []
    for edit in step.get("bond_edits") or []:
        if not isinstance(edit, Mapping) or str(edit.get("op")) != "form":
            continue
        pairs.append(_normalized_pair((edit.get("a"), edit.get("b"))))
    return pairs


def select_step(graph: Mapping[str, Any], step_id: str | None = None) -> Mapping[str, Any]:
    """Return the graph step to resolve; fail loudly when there is none."""

    contracts.validate_reaction_graph(graph)
    steps = [step for step in graph["steps"] if isinstance(step, Mapping)]
    if step_id is not None:
        for step in steps:
            if str(step.get("step_id")) == str(step_id):
                if not graph_form_bonds(step):
                    raise PebInputError(f"step {step_id!r} has no forming bonds to resolve")
                return step
        raise PebInputError(f"step {step_id!r} is not present in graph {graph.get('graph_id')!r}")
    for step in steps:
        if graph_form_bonds(step):
            return step
    raise PebInputError(
        f"graph {graph.get('graph_id')!r} has no step with forming bonds; PEB input is undefined"
    )


def build_peb_inputs(
    graph: Mapping[str, Any],
    *,
    atom_map_smiles_path: Path | str,
    smiles_to_xyz_map_path: Path | str,
    product_xyz_path: Path | str,
    step_id: str | None = None,
    allow_legacy_index_space: bool = False,
) -> dict[str, Any]:
    """Resolve one graph step's forming bonds into product-XYZ space.

    Raises:
        PebInputError: when the resolver is unavailable, rejects the sidecars, or
            returns bonds that do not match the graph declaration.
    """

    step = select_step(graph, step_id)
    forming_bonds = graph_form_bonds(step)
    s0_path = Path(atom_map_smiles_path)
    s1_path = Path(smiles_to_xyz_map_path)
    xyz_path = Path(product_xyz_path)
    try:
        result: PebMappingResult = resolve_peb_forming_bonds(
            atom_map_smiles_path=s0_path,
            smiles_to_xyz_map_path=s1_path,
            product_xyz_path=xyz_path,
            allow_legacy_index_space=allow_legacy_index_space,
        )
    except PebResolutionError as exc:
        raise PebInputError(
            f"PEB forming-bond resolution failed for step {step.get('step_id')!r}: {exc}"
        ) from exc

    resolved = [_normalized_pair(pair) for pair in result.forming_bonds_map_space]
    if set(resolved) != set(forming_bonds):
        raise PebInputError(
            f"resolved map-space bonds {sorted(resolved)} do not match graph step "
            f"{step.get('step_id')!r} forming bonds {sorted(forming_bonds)}; refusing to guess"
        )

    products = [str(item) for item in step.get("products") or []]
    payload: dict[str, Any] = {
        "schema_version": PEB_INPUTS_SCHEMA,
        "graph_id": str(graph.get("graph_id") or ""),
        "graph_content_hash": str(graph.get("content_hash") or ""),
        "step_id": str(step.get("step_id") or ""),
        "pathway_id": str(step.get("pathway_id") or ""),
        "product_species_id": products[-1] if products else "",
        "forming_bonds_map_space": [list(pair) for pair in forming_bonds],
        "forming_bonds_product_smiles": [list(pair) for pair in result.forming_bonds_product_smiles],
        "forming_bonds_product_xyz_0based": [
            list(pair) for pair in result.forming_bonds_product_xyz_0based
        ],
        "forming_bonds_product_xyz_1based": [
            list(pair) for pair in result.forming_bonds_product_xyz_1based
        ],
        "confidence": str(result.confidence),
        "index_spaces": {
            "map_numbers": "1-based atom-map numbers shared by the edit species",
            "product_smiles_idx": "0-based RDKit index in the product mapped SMILES",
            "product_xyz": "0-based and 1-based product XYZ indices (PEB uses 0-based)",
        },
        "resolution": "resolve_peb_forming_bonds",
        "resolver_sidecars": {
            "atom_map_smiles_path": str(s0_path),
            "smiles_to_xyz_map_path": str(s1_path),
            "product_xyz_path": str(xyz_path),
            "allow_legacy_index_space": bool(allow_legacy_index_space),
        },
        "qc_calls": 0,
    }
    return payload


def write_peb_inputs(payload: Mapping[str, Any], path: Path | str) -> Path:
    """Atomically write a PEB input payload and return the target path."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    return write_json_atomic(target, dict(payload))


__all__ = [
    "PEB_INPUTS_SCHEMA",
    "PebInputError",
    "build_peb_inputs",
    "graph_form_bonds",
    "select_step",
    "write_peb_inputs",
]
