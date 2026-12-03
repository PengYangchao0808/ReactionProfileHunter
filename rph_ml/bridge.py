"""Identity bridge between graph-native entity ids and observation-scoped ids.

The V5 graph (Agent P) names its entities by construction, e.g.
``sp_row_039_1`` / ``st_row_039_cycloaddition`` / ``pw_row_039_main``, while the
T-owned observation ledger keys every row by *content hashes* of the chemistry:

* ``substrate_id = stable_id("sub", substrate_identity(raw_substrate))``
  (dot-joined, component-sorted canonical SMILES);
* ``product_id = stable_id("prod", canonicalize_smiles(raw_product))``;
* ``pathway_id`` is empty in the current workbook import, so a real graph row
  can only join its feature tables through a computed bridge.

This module computes that bridge from **identity, never from position**:

* a species is tried on both the substrate and the product side by hashing its
  canonical SMILES with exactly the same helper the ledger used;
* a step matches an observation only when the observation substrate matches the
  step reactant set **and** the observation product matches the step product
  set;
* a pathway matches through its declared product species (and cross-checks its
  steps, reporting an ``ambiguous`` entry when the two evidences disagree).

Every link records the canonical SMILES, the computed hashes, the matched sides
and a deterministic ``aliases`` list that :func:`rph_ml.features.build_feature_matrices`
can apply to a long feature table.  Entities that cannot be resolved are
reported as ``unmatched`` (or ``ambiguous``) with a reason instead of a guess.

The bridge payload is versioned ``identity_bridge.v1`` and is deterministic for
the same graph/observations: no timestamps or environment-specific values are
embedded beyond the optional source paths.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from rph_core.v5.contracts import (
    SCHEMA_OBSERVATIONS,
    SCHEMA_REACTION_GRAPH,
    ContractError,
    read_json,
    sha256_file,
    stable_id,
    write_json,
)
from rph_ml.observations import (
    canonicalize_smiles,
    load_observations,
    substrate_identity,
)

logger = logging.getLogger(__name__)

SCHEMA_IDENTITY_BRIDGE = "identity_bridge.v1"
FILE_IDENTITY_BRIDGE = "identity_bridge.v1.json"

_KIND_ORDER = {"species": 0, "step": 1, "pathway": 2}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _sorted_ids(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        return [values]
    return sorted({str(value) for value in values if value is not None and str(value) != "nan"})


def _observation_maps(observations: pd.DataFrame) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return ``substrate_id -> [observation_id]`` and the product equivalent."""

    by_substrate: dict[str, list[str]] = {}
    by_product: dict[str, list[str]] = {}
    for _, row in observations.iterrows():
        observation_id = str(row["observation_id"])
        substrate_id = row.get("substrate_id")
        if substrate_id is not None and not (isinstance(substrate_id, float) and pd.isna(substrate_id)):
            by_substrate.setdefault(str(substrate_id), []).append(observation_id)
        product_id = row.get("product_id")
        if product_id is not None and not (isinstance(product_id, float) and pd.isna(product_id)):
            by_product.setdefault(str(product_id), []).append(observation_id)
    for mapping in (by_substrate, by_product):
        for key in mapping:
            mapping[key] = sorted(set(mapping[key]))
    return by_substrate, by_product


def _species_identity(species: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return ``(canonical_smiles, identity_source)`` for one graph species."""

    canonical = species.get("canonical_smiles")
    if canonical is not None and str(canonical).strip():
        return str(canonical).strip(), "canonical_smiles"
    raw = species.get("smiles")
    if raw is not None and str(raw).strip():
        derived = canonicalize_smiles(raw)
        if derived:
            return str(derived), "smiles"
        return str(raw).strip(), "smiles"
    return None, None


def _observation_scoped_aliases(
    entity_id: str,
    observations_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, str]]:
    """Choose the join key(s) for a matched entity.

    Preference order:

    1. a single non-empty ``observations.pathway_id`` shared by every matched
       observation (the pathway-scoped identity the ledger already carries);
    2. otherwise the observation ids themselves (the ``observation_id``
       candidate key in ``features._candidate_keys``).

    Returns an empty list when the entity id already equals every target (no
    alias is needed).
    """

    pathway_values: set[str] = set()
    for observation_id in observations_by_id:
        pathway_id = observations_by_id[observation_id].get("pathway_id")
        if pathway_id is not None and not (isinstance(pathway_id, float) and pd.isna(pathway_id)):
            pathway_values.add(str(pathway_id))
    if len(pathway_values) == 1:
        id_type = "pathway_id"
        values = sorted(pathway_values)
    else:
        id_type = "observation_id"
        values = sorted(observations_by_id)
    aliases = [
        {"id_type": id_type, "value": value}
        for value in values
        if value and str(value) != str(entity_id)
    ]
    return aliases


# ---------------------------------------------------------------------------
# per-kind resolution
# ---------------------------------------------------------------------------


def _resolve_species(
    graph_species: Sequence[Mapping[str, Any]],
    by_substrate: Mapping[str, list[str]],
    by_product: Mapping[str, list[str]],
    observations_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for species in graph_species:
        entity_id = str(species.get("species_id") or species.get("entity_id") or "")
        if not entity_id:
            continue
        canonical, source = _species_identity(species)
        link: dict[str, Any] = {
            "entity_id": entity_id,
            "entity_kind": "species",
            "role": species.get("role"),
            "identity_source": source,
            "canonical_smiles": canonical,
            "identity": {"substrate_id": None, "product_id": None},
            "matched_sides": [],
            "observation_ids": [],
            "aliases": [],
            "reason": None,
        }
        if canonical is None:
            link["status"] = "unmatched"
            link["reason"] = "species carries neither 'canonical_smiles' nor 'smiles'"
            links.append(link)
            continue

        substrate_id = stable_id("sub", canonical)
        product_id = stable_id("prod", canonical)
        link["identity"] = {"substrate_id": substrate_id, "product_id": product_id}
        substrate_observations = list(by_substrate.get(substrate_id, []))
        product_observations = list(by_product.get(product_id, []))
        aliases: list[dict[str, str]] = []
        if substrate_observations:
            link["matched_sides"].append("substrate")
            aliases.append({"id_type": "substrate_id", "value": substrate_id})
        if product_observations:
            link["matched_sides"].append("product")
            aliases.append({"id_type": "product_id", "value": product_id})
        observation_ids = sorted(set(substrate_observations) | set(product_observations))
        link["observation_ids"] = observation_ids
        link["aliases"] = aliases
        if aliases:
            link["status"] = "linked"
        else:
            link["status"] = "unmatched"
            link["reason"] = (
                "no observation substrate_id/product_id equals "
                f"stable_id('sub'|'prod', {canonical!r})"
            )
        links.append(link)
    return links


def _step_identities(
    step: Mapping[str, Any],
    species_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[str | None, str | None, list[str]]:
    """Return ``(substrate_key, product_key, missing_species_ids)`` for a step."""

    reactant_ids = _sorted_ids(step.get("reactants"))
    product_ids = _sorted_ids(step.get("products"))
    missing = [species_id for species_id in reactant_ids + product_ids if species_id not in species_by_id]

    reactant_smiles: list[str] = []
    for species_id in reactant_ids:
        canonical, _ = _species_identity(species_by_id[species_id]) if species_id in species_by_id else (None, None)
        if canonical:
            reactant_smiles.append(canonical)
    product_smiles: list[str] = []
    for species_id in product_ids:
        canonical, _ = _species_identity(species_by_id[species_id]) if species_id in species_by_id else (None, None)
        if canonical:
            product_smiles.append(canonical)

    substrate_key = substrate_identity(".".join(reactant_smiles)) if reactant_smiles else None
    if len(product_smiles) == 1:
        product_key = product_smiles[0]
    elif product_smiles:
        product_key = canonicalize_smiles(".".join(product_smiles)) or ".".join(product_smiles)
    else:
        product_key = None
    return substrate_key, product_key, missing


def _resolve_steps(
    graph_steps: Sequence[Mapping[str, Any]],
    species_by_id: Mapping[str, Mapping[str, Any]],
    observations: pd.DataFrame,
    observations_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for step in graph_steps:
        entity_id = str(step.get("step_id") or "")
        if not entity_id:
            continue
        link: dict[str, Any] = {
            "entity_id": entity_id,
            "entity_kind": "step",
            "pathway_id": step.get("pathway_id"),
            "reactants": _sorted_ids(step.get("reactants")),
            "products": _sorted_ids(step.get("products")),
            "reactant_identity": {"key": None, "substrate_id": None},
            "product_identity": {"key": None, "product_id": None},
            "observation_ids": [],
            "aliases": [],
            "reason": None,
        }
        substrate_key, product_key, missing = _step_identities(step, species_by_id)
        if missing:
            link["status"] = "unmatched"
            link["reason"] = f"step references species that are not in the graph: {sorted(missing)}"
            links.append(link)
            continue
        substrate_id = stable_id("sub", substrate_key) if substrate_key else None
        product_id = stable_id("prod", product_key) if product_key else None
        link["reactant_identity"] = {"key": substrate_key, "substrate_id": substrate_id}
        link["product_identity"] = {"key": product_key, "product_id": product_id}
        if not substrate_key or not product_key:
            link["status"] = "unmatched"
            link["reason"] = "step reactant or product set has no usable canonical SMILES"
            links.append(link)
            continue

        substrate_observations = [
            str(row["observation_id"])
            for _, row in observations.iterrows()
            if str(row.get("substrate_id")) == substrate_id
        ]
        product_observations = [
            str(row["observation_id"])
            for _, row in observations.iterrows()
            if str(row.get("product_id")) == product_id
        ]
        matched = sorted(set(substrate_observations) & set(product_observations))
        link["matched_observations"] = {
            "reactant_set": sorted(set(substrate_observations)),
            "product_set": sorted(set(product_observations)),
        }
        if not matched:
            link["status"] = "unmatched"
            link["reason"] = (
                "no observation matches both the step reactant set "
                f"({len(set(substrate_observations))} row(s)) and the step product set "
                f"({len(set(product_observations))} row(s))"
            )
            links.append(link)
            continue

        link["observation_ids"] = matched
        link["aliases"] = _observation_scoped_aliases(
            entity_id,
            {observation_id: observations_by_id[observation_id] for observation_id in matched},
        )
        link["status"] = "linked"
        links.append(link)
    return links


def _resolve_pathways(
    graph_pathways: Sequence[Mapping[str, Any]],
    species_by_id: Mapping[str, Mapping[str, Any]],
    by_product: Mapping[str, list[str]],
    observations_by_id: Mapping[str, Mapping[str, Any]],
    step_links: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for pathway in graph_pathways:
        entity_id = str(pathway.get("pathway_id") or "")
        if not entity_id:
            continue
        link: dict[str, Any] = {
            "entity_id": entity_id,
            "entity_kind": "pathway",
            "kind": pathway.get("kind"),
            "product_species_id": pathway.get("product_species_id"),
            "product_identity": {"key": None, "product_id": None},
            "observation_ids": [],
            "aliases": [],
            "via": None,
            "evidence": {"product_species_observations": [], "step_observations": []},
            "reason": None,
        }
        product_species_id = pathway.get("product_species_id")
        product_key = None
        if product_species_id is not None and str(product_species_id) in species_by_id:
            product_key, _ = _species_identity(species_by_id[str(product_species_id)])
        product_id = stable_id("prod", product_key) if product_key else None
        link["product_identity"] = {"key": product_key, "product_id": product_id}
        product_observations = sorted(set(by_product.get(product_id, []))) if product_id else []

        step_observations: list[str] = []
        for step_id in _sorted_ids(pathway.get("step_ids")):
            step_link = step_links.get(str(step_id))
            if step_link is not None and step_link.get("status") == "linked":
                step_observations.extend(step_link.get("observation_ids", []))
        step_observations = sorted(set(step_observations))
        link["evidence"] = {
            "product_species_observations": product_observations,
            "step_observations": step_observations,
        }

        if product_observations and step_observations and not (
            set(product_observations) & set(step_observations)
        ):
            link["status"] = "ambiguous"
            link["reason"] = (
                "pathway product species links to "
                f"{product_observations} but its steps link to {step_observations}; "
                "refusing to pick one evidence"
            )
            links.append(link)
            continue

        combined = sorted(set(product_observations) | set(step_observations))
        if not combined:
            link["status"] = "unmatched"
            if product_species_id is None:
                link["reason"] = "pathway declares no product species and none of its steps linked"
            else:
                link["reason"] = (
                    "neither the pathway product species nor its steps identify an observation"
                )
            links.append(link)
            continue

        link["observation_ids"] = combined
        link["aliases"] = _observation_scoped_aliases(
            entity_id,
            {observation_id: observations_by_id[observation_id] for observation_id in combined},
        )
        link["status"] = "linked"
        link["via"] = "product_species+steps" if (product_observations and step_observations) else (
            "product_species" if product_observations else "steps"
        )
        if not product_observations and step_observations:
            link["reason"] = "pathway product_species_id is missing or unmatched; linked through its steps"
        links.append(link)
    return links


# ---------------------------------------------------------------------------
# public build / IO helpers
# ---------------------------------------------------------------------------


def _graph_payload(graph: Any) -> tuple[dict[str, Any], Path | None]:
    if isinstance(graph, Mapping):
        payload = dict(graph)
        path = None
    else:
        path = Path(graph)
        if not path.is_file():
            raise ContractError(f"reaction graph not found: {path}")
        payload = read_json(path)
        if not isinstance(payload, Mapping):
            raise ContractError(f"reaction graph must be a JSON object: {path}")
        payload = dict(payload)
    schema = payload.get("schema_version")
    if schema is not None and str(schema) != SCHEMA_REACTION_GRAPH:
        raise ContractError(
            f"unsupported graph schema_version {schema!r}; expected {SCHEMA_REACTION_GRAPH!r}"
        )
    if not str(payload.get("graph_id") or "").strip():
        raise ContractError("reaction graph is missing 'graph_id'")
    return payload, path


def _observation_payload(observations: Any) -> tuple[pd.DataFrame, Path | None]:
    path: Path | None = None
    if isinstance(observations, (str, Path)):
        path = Path(observations)
    elif isinstance(observations, Mapping) and "path" in observations and not isinstance(
        observations.get("observations"), pd.DataFrame
    ):
        candidate = observations.get("path")
        if candidate is not None:
            path = Path(candidate)
    frame = load_observations(observations)
    return frame, path


def build_identity_bridge(
    graph: Any,
    observations: Any,
    *,
    graph_path: Path | str | None = None,
    observation_path: Path | str | None = None,
) -> dict[str, Any]:
    """Build the deterministic ``identity_bridge.v1`` payload.

    ``graph`` accepts a ``reaction_graph.v1`` mapping or a JSON path;
    ``observations`` accepts a DataFrame / parquet path / ``{"observations": ...}``
    mapping.  The optional ``graph_path`` / ``observation_path`` arguments let a
    caller supply provenance when passing parsed objects.
    """

    graph_payload, discovered_graph_path = _graph_payload(graph)
    frame, discovered_observation_path = _observation_payload(observations)
    graph_path = Path(graph_path) if graph_path is not None else discovered_graph_path
    observation_path = (
        Path(observation_path) if observation_path is not None else discovered_observation_path
    )

    species = list(graph_payload.get("species") or [])
    steps = list(graph_payload.get("steps") or [])
    pathways = list(graph_payload.get("pathways") or [])
    species_by_id = {
        str(item.get("species_id")): item for item in species if item.get("species_id") is not None
    }
    observations_by_id = {
        str(row["observation_id"]): row for _, row in frame.iterrows()
    }
    by_substrate, by_product = _observation_maps(frame)

    species_links = _resolve_species(species, by_substrate, by_product, observations_by_id)
    step_links = _resolve_steps(steps, species_by_id, frame, observations_by_id)
    step_link_map = {str(link["entity_id"]): link for link in step_links}
    pathway_links = _resolve_pathways(
        pathways,
        species_by_id,
        by_product,
        observations_by_id,
        step_link_map,
    )

    links = sorted(
        species_links + step_links + pathway_links,
        key=lambda link: (_KIND_ORDER.get(str(link["entity_kind"]), 99), str(link["entity_id"])),
    )

    by_kind: dict[str, dict[str, int]] = {}
    for kind in ("species", "step", "pathway"):
        subset = [link for link in links if link["entity_kind"] == kind]
        by_kind[kind] = {
            "entities": len(subset),
            "linked": sum(1 for link in subset if link["status"] == "linked"),
            "ambiguous": sum(1 for link in subset if link["status"] == "ambiguous"),
            "unmatched": sum(1 for link in subset if link["status"] == "unmatched"),
        }
    linked_observation_ids = sorted(
        {
            observation_id
            for link in links
            if link["status"] == "linked"
            for observation_id in link.get("observation_ids", [])
        }
    )
    summary = {
        "entities": len(links),
        "linked": sum(1 for link in links if link["status"] == "linked"),
        "ambiguous": sum(1 for link in links if link["status"] == "ambiguous"),
        "unmatched": sum(1 for link in links if link["status"] == "unmatched"),
        "by_kind": by_kind,
        "n_aliases": sum(1 for link in links if link.get("aliases")),
        "linked_entity_ids": [link["entity_id"] for link in links if link["status"] == "linked"],
        "observation_ids": linked_observation_ids,
        "n_observation_ids": len(linked_observation_ids),
    }

    observation_sha256 = None
    if observation_path is not None and observation_path.is_file():
        observation_sha256 = sha256_file(observation_path)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_IDENTITY_BRIDGE,
        "graph_id": str(graph_payload.get("graph_id")),
        "graph_source": {
            "path": str(graph_path) if graph_path is not None else None,
            "schema_version": graph_payload.get("schema_version"),
            "content_hash": graph_payload.get("content_hash"),
        },
        "observation_source": {
            "path": str(observation_path) if observation_path is not None else None,
            "schema_version": SCHEMA_OBSERVATIONS,
            "n_observations": int(len(frame)),
            "sha256": observation_sha256,
        },
        "links": links,
        "summary": summary,
    }
    logger.info(
        "identity bridge %s: %d linked, %d ambiguous, %d unmatched (%d observation ids)",
        payload["graph_id"],
        summary["linked"],
        summary["ambiguous"],
        summary["unmatched"],
        summary["n_observation_ids"],
    )
    return payload


def validate_identity_bridge(payload: Mapping[str, Any]) -> None:
    """Validate the minimum ``identity_bridge.v1`` contract."""

    if not isinstance(payload, Mapping):
        raise ContractError("identity_bridge must be a JSON object")
    if str(payload.get("schema_version")) != SCHEMA_IDENTITY_BRIDGE:
        raise ContractError(
            f"unsupported identity bridge schema_version {payload.get('schema_version')!r}; "
            f"expected {SCHEMA_IDENTITY_BRIDGE!r}"
        )
    if not str(payload.get("graph_id") or "").strip():
        raise ContractError("identity_bridge is missing 'graph_id'")
    links = payload.get("links")
    if not isinstance(links, list):
        raise ContractError("identity_bridge is missing a 'links' list")
    for link in links:
        if not isinstance(link, Mapping) or not link.get("entity_id") or not link.get("entity_kind"):
            raise ContractError(f"identity_bridge link is missing entity_id/entity_kind: {link!r}")
        if str(link.get("status")) not in {"linked", "ambiguous", "unmatched"}:
            raise ContractError(f"identity_bridge link has an unknown status: {link!r}")
        if str(link.get("status")) == "linked" and not link.get("observation_ids"):
            raise ContractError(f"linked identity_bridge entry has no observation_ids: {link!r}")


def write_identity_bridge(bridge: Mapping[str, Any], out_dir: Path | str) -> Path:
    """Validate and write ``identity_bridge.v1.json`` under ``out_dir``."""

    validate_identity_bridge(bridge)
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    path = target / FILE_IDENTITY_BRIDGE
    write_json(path, dict(bridge))
    logger.info("wrote %s (%d links)", path, len(bridge.get("links", [])))
    return path


def load_identity_bridge(source: Any) -> dict[str, Any]:
    """Resolve an ``identity_bridge.v1`` mapping or JSON path."""

    if isinstance(source, Mapping):
        payload = dict(source)
    else:
        path = Path(source)
        if not path.is_file():
            raise ContractError(f"identity bridge not found: {path}")
        payload = read_json(path)
    validate_identity_bridge(payload)
    return payload


def aliases_from_bridge(bridge: Any) -> dict[str, list[str]]:
    """Return ``entity_id -> [observation-scoped id, ...]`` for linked entries."""

    payload = load_identity_bridge(bridge)
    aliases: dict[str, list[str]] = {}
    for link in payload.get("links", []):
        if str(link.get("status")) != "linked":
            continue
        entity_id = str(link["entity_id"])
        targets: list[str] = []
        for alias in link.get("aliases") or []:
            if not isinstance(alias, Mapping):
                continue
            value = alias.get("value")
            if value is not None and str(value) and str(value) != entity_id:
                targets.append(str(value))
        if targets:
            aliases[entity_id] = sorted(dict.fromkeys(targets))
    return aliases


__all__ = [
    "FILE_IDENTITY_BRIDGE",
    "SCHEMA_IDENTITY_BRIDGE",
    "aliases_from_bridge",
    "build_identity_bridge",
    "load_identity_bridge",
    "validate_identity_bridge",
    "write_identity_bridge",
]
