"""Compatibility projection: RPH-P Minimal graph -> legacy ``reaction_graph.v1``.

The Minimal workstream keeps the single authoritative
:class:`~rph_core.v5.mechanism.minimal.models.CoreReactionGraph` /
:class:`~rph_core.v5.mechanism.minimal.models.CompletedReactionGraph`.  The
existing RPH-C planner consumes ``reaction_graph.v1``; this module is the
*only* bridge.  It is intentionally lossy in one direction only: the minimal
graph is the authority, the legacy graph is a disposable projection.

Projection rules
----------------
* Only ``READY`` graphs are projected (downstream receives audited objects).
* Only ``approved`` pathways are projected.
* Atom endpoints are converted from inherited ``AtomUID`` occurrences to the
  1-based external atom-map numbers carried by each species; the legacy
  ``BondEdit`` also receives product-SMILES indices.
* One minimal pathway becomes one legacy pathway with *its own* ``pathway_id``
  and step id, so two attack paths to the same product keep independent TS
  work orders (the planner's cache key includes the step identity).
* Peripheral/dissipation species never enter the core projection; they are
  handled by ``compute_spec`` (``DESCRIPTOR_ONLY`` / ``NO_COMPUTE``).
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models

logger = logging.getLogger(__name__)


def _mapped_smiles(species: Mapping[str, Any]) -> str | None:
    """Return the SMILES with external atom-map numbers, or ``None``."""

    atom_maps = species.get("atom_maps") or []
    if not atom_maps or any(map_number is None for map_number in atom_maps):
        return None
    smiles = str(species.get("smiles") or "")
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise contracts.ContractError(
            f"cannot project species {species.get('species_id')!r}: invalid SMILES {smiles!r}"
        )
    if molecule.GetNumAtoms() != len(atom_maps):
        raise contracts.ContractError(
            f"species {species.get('species_id')!r}: atom_maps length {len(atom_maps)} "
            f"does not match {molecule.GetNumAtoms()} atoms"
        )
    for atom, map_number in zip(molecule.GetAtoms(), atom_maps, strict=True):
        atom.SetAtomMapNum(int(map_number))
    return Chem.MolToSmiles(molecule, isomericSmiles=True)


def _legacy_species(species: Mapping[str, Any]) -> dict[str, Any]:
    smiles = str(species["smiles"])
    mapped = _mapped_smiles(species)
    return {
        "species_id": str(species["species_id"]),
        "role": str(species["role"]),
        "smiles": smiles,
        "mapped_smiles": mapped or "",
        "canonical_smiles": smiles,
        "formula": str(species.get("formula") or ""),
        "charge": int(species.get("charge") or 0),
        "multiplicity": int(species.get("multiplicity") or 1),
        "stereo_defined": bool(species.get("stereo_defined")),
        "identity_hash": models.species_identity_hash(
            smiles,
            int(species.get("charge") or 0),
            int(species.get("multiplicity") or 1),
        ),
        "origin": {
            "precursor_species_ids": [str(item) for item in species.get("precursor_ids") or []]
        },
    }


def _atom_lookup(species_list: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {str(item["species_id"]): item for item in species_list}


def _map_number(lookup: Mapping[str, Mapping[str, Any]], atom_uid: str) -> int:
    parsed = models.AtomUID.parse(atom_uid)
    species = lookup.get(parsed.species_id)
    if species is None:
        raise contracts.ContractError(f"bond-change endpoint {atom_uid!r} references an unknown species")
    atom_maps = list(species.get("atom_maps") or [])
    if parsed.atom_index >= len(atom_maps) or parsed.atom_index < 0:
        raise contracts.ContractError(
            f"bond-change endpoint {atom_uid!r} is outside species {parsed.species_id!r} atom range"
        )
    map_number = atom_maps[parsed.atom_index]
    if map_number is None:
        raise contracts.ContractError(
            f"bond-change endpoint {atom_uid!r} has no external atom-map number; "
            "the core graph is not projectable"
        )
    return int(map_number)


def _product_local_index(
    product_species: Mapping[str, Any] | None, map_number: int
) -> int | None:
    if product_species is None:
        return None
    atom_maps = list(product_species.get("atom_maps") or [])
    for index, candidate in enumerate(atom_maps):
        if candidate is not None and int(candidate) == int(map_number):
            return index
    return None


def _legacy_step(
    step: Mapping[str, Any],
    lookup: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    product_species = None
    for species_id in step.get("products") or []:
        product_species = lookup.get(str(species_id)) or product_species
    edits: list[dict[str, Any]] = []
    forming: list[list[int]] = []
    for change in step.get("bond_changes") or []:
        edit = models.BondChange.from_dict(change)
        left_map = _map_number(lookup, str(edit.a))
        right_map = _map_number(lookup, str(edit.b))
        edits.append(
            {
                "op": edit.op,
                "a": left_map,
                "b": right_map,
                "order": float(edit.order),
                "a_smiles_idx": _product_local_index(product_species, left_map),
                "b_smiles_idx": _product_local_index(product_species, right_map),
                "a_xyz_idx": edit.a_xyz_index,
                "b_xyz_idx": edit.b_xyz_index,
            }
        )
        if edit.op in ("form", "change_order"):
            forming.append([left_map, right_map])
    return {
        "step_id": str(step["step_id"]),
        "pathway_id": str(step["pathway_id"]),
        "reactants": [str(item) for item in step.get("reactants") or []],
        "products": [str(item) for item in step.get("products") or []],
        "bond_edits": edits,
        "atom_map_pairs": forming,
        "transition_state_id": step.get("transition_state_id"),
        "template_rule": str(step.get("template_rule") or ""),
        "step_type": "cycloaddition",
        "review_status": "approved",
    }


def project_reaction_graph(graph: Mapping[str, Any]) -> dict[str, Any]:
    """Project a READY minimal core/completed graph to ``reaction_graph.v1``.

    Raises :class:`rph_core.v5.contracts.ContractError` when the graph is not
    projectable (not READY, no approved pathway, missing atom maps, ...).
    """

    contracts.require_mapping(graph, "minimal graph")
    schema = str(graph.get("schema_version") or "")
    if schema == models.SCHEMA_COMPLETED_GRAPH:
        models.validate_completed_graph(graph)
        core = graph.get("core_graph")
        if not isinstance(core, Mapping):
            raise contracts.ContractError("completed graph has no embedded core graph")
        if str(core.get("status")) != "READY":
            raise contracts.ContractError(
                f"core graph status is {core.get('status')!r}; only READY graphs are projected"
            )
        validation = graph.get("validation") or {}
        if isinstance(validation, Mapping) and validation:
            if str(validation.get("status") or "READY") != "READY":
                raise contracts.ContractError(
                    f"completed graph validation status is {validation.get('status')!r}; "
                    "only audited graphs are projected"
                )
    elif schema == models.SCHEMA_CORE_GRAPH:
        models.validate_core_graph(graph)
        if str(graph.get("status")) != "READY":
            raise contracts.ContractError(
                f"core graph status is {graph.get('status')!r}; only READY graphs are projected"
            )
        core = graph
    else:
        raise contracts.ContractError(f"cannot project schema {schema!r}")

    species_list = [dict(item) for item in core.get("species") or [] if isinstance(item, Mapping)]
    lookup = _atom_lookup(species_list)
    steps = [dict(item) for item in core.get("steps") or [] if isinstance(item, Mapping)]
    pathways = [
        dict(item)
        for item in core.get("pathways") or []
        if isinstance(item, Mapping)
        and str(item.get("review_status") or "approved") == "approved"
    ]
    if not pathways:
        raise contracts.ContractError("core graph has no approved pathway to project")
    pathway_ids = {str(item["path_id"]) for item in pathways}

    referenced_species: set[str] = set()
    for pathway in pathways:
        referenced_species.add(str(pathway["product_species_id"]))
    projected_steps: list[dict[str, Any]] = []
    projected_pathway_payloads: list[dict[str, Any]] = []
    for pathway in pathways:
        step_ids = [str(item) for item in pathway.get("step_ids") or []]
        if not step_ids:
            raise contracts.ContractError(f"pathway {pathway['path_id']!r} has no steps")
        for step in steps:
            if str(step.get("pathway_id")) != str(pathway["path_id"]):
                continue
            projected = _legacy_step(step, lookup)
            projected_steps.append(projected)
            referenced_species.update(str(item) for item in step.get("reactants") or [])
            referenced_species.update(str(item) for item in step.get("products") or [])
            for change in step.get("bond_changes") or []:
                referenced_species.add(models.AtomUID.parse(change["a"]).species_id)
                referenced_species.add(models.AtomUID.parse(change["b"]).species_id)
        projected_pathway_payloads.append(
            {
                "pathway_id": str(pathway["path_id"]),
                "kind": str(pathway.get("kind") or "main"),
                "product_species_id": str(pathway["product_species_id"]),
                "step_ids": step_ids,
                "endpoint_basis": "explicit_product",
                "review_status": "approved",
            }
        )
        if not any(
            step["pathway_id"] == str(pathway["path_id"]) for step in projected_steps
        ):
            raise contracts.ContractError(
                f"pathway {pathway['path_id']!r} references steps that are not in the graph"
            )
    missing = sorted(referenced_species - set(lookup))
    if missing:
        raise contracts.ContractError(f"projected graph references unknown species {missing}")

    reaction_type = str(core.get("reaction_type") or "")
    template_name = models.REACTION_TYPE_TO_TEMPLATE.get(reaction_type)
    if template_name is None:
        raise contracts.ContractError(f"unknown reaction_type {reaction_type!r}")
    graph_hash = str(core.get("core_graph_hash") or models.core_graph_hash(core))
    revision = int((core.get("extras") or {}).get("revision") or 1)
    source = dict(core.get("source") or {})
    legacy: dict[str, Any] = {
        "schema_version": contracts.SCHEMA_REACTION_GRAPH,
        "graph_id": models.make_id(
            "rg",
            {
                "core_graph_hash": graph_hash,
                "pathways": sorted(str(item["path_id"]) for item in pathways),
            },
        ),
        "revision": revision,
        "reaction_type": template_name,
        "template": {
            "name": template_name,
            "rule_id": str(core.get("template_rule") or ""),
            "steps": 1,
            "bond_edits_per_step": 2,
        },
        "species": [
            _legacy_species(species)
            for species in species_list
            if str(species["species_id"]) in referenced_species
        ],
        "steps": sorted(projected_steps, key=lambda item: item["step_id"]),
        "pathways": sorted(projected_pathway_payloads, key=lambda item: item["pathway_id"]),
        "source": {
            "rows": [str(item) for item in source.get("source_rows") or []],
            "record_id": str(source.get("record_id") or ""),
            "core_graph_hash": graph_hash,
            "projection": "rph_p_minimal",
        },
        "review": {"unresolved": [], "divergent_pairs": [], "pending_branches": []},
        "provenance": {
            "source_schema": schema,
            "rule_set_version": models.RULE_SET_VERSION,
            "rules": [dict(item) for item in core.get("rules") or []],
        },
    }
    legacy["content_hash"] = contracts.content_hash(legacy)
    contracts.validate_reaction_graph(legacy)
    return legacy


__all__ = ["project_reaction_graph"]
