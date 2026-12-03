"""Full-graph compiler for RPH-P Minimal V1.0 (Agent D).

``compile_completed_graph(core_graph, dissipation, species_candidates)`` is the
fifth tool of the Minimal pipeline (``api.compile_graph`` dispatches here).
It turns the authoritative core graph plus the peripheral dissipation spec into
one :class:`~rph_core.v5.mechanism.minimal.models.CompletedReactionGraph`
carrying the three frozen downstream specifications:

* **compute_spec** - one ``FULL_CORE_PES`` declaration per approved core path
  (``peb_scan`` / ``ts_opt`` / ``frequency`` / ``irc``) so same-product attack
  paths keep independent TS jobs, plus ``DESCRIPTOR_ONLY`` / ``NO_COMPUTE``
  declarations for peripheral channels.
* **feature_spec** - species features by role and per-path descriptor slots.
* **model_spec** - ``models.MODEL_EQUATION`` + ``models.MODEL_LOSS_EQ``, exactly
  stages 1/2/3, denominator sets that never merge different reactant reference
  states, masks, parameters and the evaluation protocol (units from
  ``config/defaults.yaml``, never hardcoded).

The compiler never self-certifies: ``validation`` is a placeholder
``{"status": "READY"/<own status>, "report_id": null}`` that the independent
audit workstream signs after merge.  Output is deterministic; experimental
conditions, observed yields and timestamps never enter the core/graph hash or
the compute job declarations.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import dissipation as dissipation_tool
from rph_core.v5.mechanism.minimal import models

logger = logging.getLogger(__name__)

#: ``kind`` of every core reaction node (frozen vocabulary).
CORE_REACTION_KIND = "core_cycloaddition"

#: Jobs declared for every approved core pathway (order is frozen).
CORE_JOB_PLAN: tuple[tuple[str, str], ...] = (
    ("peb_scan", "independent attack initial guess"),
    ("ts_opt", "one TS per attack path"),
    ("frequency", "one imaginary mode"),
    ("irc", "bidirectional endpoint identity"),
)

#: Descriptive target used by the frozen model equation.
MODEL_TARGET = (
    "P_target = sum_i g_i * exp(-beta * dG_i^ddagger) over the denominator set"
)

#: Species feature slots by role (``None`` = feature not yet computed).
SPECIES_FEATURE_SLOTS: dict[str, dict[str, list[str]]] = {
    "active_species": {
        "electronic": ["homo", "lumo", "partial_charges", "dipole_moment"],
        "conformer": ["relative_energy", "population_proxy"],
    },
    "dipolarophile": {
        "electronic": ["homo", "lumo", "partial_charges", "dipole_moment"],
        "conformer": ["relative_energy", "population_proxy"],
    },
    "product": {
        "electronic": ["partial_charges"],
        "conformer": ["relative_energy"],
        "thermochemistry": ["reaction_energy"],
    },
    "precursor": {
        "electronic": ["partial_charges", "dipole_moment"],
        "conformer": ["relative_energy"],
        "route": ["activation_energy_proxy", "precursor_stability"],
    },
    "byproduct": {
        "electronic": ["partial_charges"],
        "route": ["formation_free_energy"],
    },
    "spectator": {
        "electronic": ["partial_charges"],
        "concentration": ["fraction"],
    },
    "intermediate": {
        "electronic": ["partial_charges"],
        "conformer": ["relative_energy"],
    },
    "complex": {
        "electronic": ["partial_charges"],
        "conformer": ["relative_energy"],
    },
    "ts": {
        "electronic": ["partial_charges"],
        "geometry": ["forming_bond_lengths"],
    },
}

_FALLBACK_SPECIES_FEATURES: dict[str, list[str]] = {"electronic": ["partial_charges"]}

#: Scoped diagnostics emitted by the compiler (documented in the rule pack).
DIAG_DISSIPATION_MISSING = "DISSIPATION_NOT_PROVIDED"
DIAG_DISSIPATION_INCOMPLETE = "DISSIPATION_COVERAGE_INCOMPLETE"
DIAG_CORE_NOT_READY = "CORE_GRAPH_NOT_READY"
DIAG_REFERENCE_STATE_MISMATCH = "REFERENCE_STATE_MISMATCH"
DIAG_PATH_STEP_MISMATCH = "PATH_STEP_MISMATCH"
DIAG_PATH_NOT_COMPUTABLE = "PATH_NOT_COMPUTABLE"
DIAG_PATH_COVERAGE_INCOMPLETE = "PATH_COVERAGE_INCOMPLETE"
DIAG_NO_APPROVED_PATH = "NO_APPROVED_CORE_PATH"
DIAG_RECOVERY_STEP_INCOMPLETE = "RECOVERY_STEP_INCOMPLETE"


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _diagnostic(
    code: str,
    message: str,
    *,
    severity: str = "warning",
    scope: str = "completed_graph",
    **evidence: Any,
) -> dict[str, Any]:
    return models.diagnostic(code, message, severity=severity, scope=scope, evidence=evidence)


def _sorted_diagnostics(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        (dict(item) for item in items),
        key=lambda item: (
            str(item.get("code", "")),
            str(item.get("scope", "")),
            str(item.get("message", "")),
        ),
    )


def _side(refs: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "species_id": str(item["species_id"]),
            "stoichiometry": int(item.get("stoichiometry", 1) or 1),
        }
        for item in refs
    ]


def _merge_sides(*sides: Iterable[Any]) -> list[dict[str, Any]]:
    totals: dict[str, int] = {}
    for side in sides:
        for item in side:
            if isinstance(item, Mapping):
                species_id = str(item["species_id"])
                stoichiometry = int(item.get("stoichiometry", 1) or 1)
            else:
                species_id = str(item)
                stoichiometry = 1
            totals[species_id] = totals.get(species_id, 0) + stoichiometry
    return [
        {"species_id": species_id, "stoichiometry": totals[species_id]}
        for species_id in sorted(totals)
    ]


#: Dissipation edge kind -> reaction-node evidence state vocabulary.  The
#: dissipation spec keeps its own edge evidence wording ("pending"), while the
#: completed graph (and the independent audit) uses the frozen node vocabulary.
NODE_EVIDENCE_STATE_BY_EDGE_KIND = {
    "EXPLICIT_EDGE": "confirmed",
    "HYPOTHETICAL_EDGE": "hypothetical",
    "EFFECTIVE_CHANNEL": "effective",
}


def _evidence_state_for_edge(edge: Mapping[str, Any]) -> str:
    """Evidence state implied by a dissipation edge, enforcing its own kind.

    A hypothetical edge mislabelled as explicit (or an explicit edge without a
    passing conservation check) is a contract error: the compiler refuses to
    turn pending evidence into a confirmed reaction node.
    """

    kind = str(edge.get("kind"))
    expected = dissipation_tool.EVIDENCE_STATE_BY_KIND.get(kind)
    if expected is None:
        raise contracts.ContractError(f"dissipation edge has unknown kind {kind!r}")
    evidence = edge.get("evidence")
    evidence = dict(evidence) if isinstance(evidence, Mapping) else {}
    state = evidence.get("state")
    if state is not None and str(state) != expected:
        raise contracts.ContractError(
            f"dissipation edge {edge.get('edge_id')!r} kind {kind!r} requires "
            f"evidence.state {expected!r}, got {state!r}"
        )
    if kind == "EXPLICIT_EDGE":
        conservation = evidence.get("conservation")
        if not isinstance(conservation, Mapping) or not conservation.get("checked"):
            raise contracts.ContractError(
                f"explicit dissipation edge {edge.get('edge_id')!r} has no conservation check"
            )
        if not conservation.get("passes"):
            raise contracts.ContractError(
                f"explicit dissipation edge {edge.get('edge_id')!r} failed element conservation"
            )
    return NODE_EVIDENCE_STATE_BY_EDGE_KIND[kind]


def _evaluation_protocol() -> dict[str, Any]:
    """Evaluation protocol taken from ``config/defaults.yaml`` when available."""

    energy_unit = "hartree"
    temperature_unit = "kelvin"
    try:
        from rph_core.utils.config_loader import load_config

        config = load_config()
        units = ((config or {}).get("v5") or {}).get("units") or {}
        if isinstance(units, Mapping):
            energy_unit = str(units.get("energy") or energy_unit) or energy_unit
    except (OSError, ValueError, contracts.ContractError):  # pragma: no cover - config-less runs
        logger.debug("evaluation protocol fell back to defaults: config unavailable")
    return {
        "temperature_unit": temperature_unit,
        "energy_unit": energy_unit,
        "beta": "1/(R*T)",
        "error_model": "log-residual",
    }


def _merge_rule_refs(*groups: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for group in groups:
        for ref in group:
            if not isinstance(ref, Mapping):
                continue
            rule_id = str(ref.get("rule_id") or "").strip()
            if not rule_id:
                continue
            version = str(ref.get("version") or "").strip()
            key = (rule_id, version)
            merged.setdefault(
                key,
                {
                    "rule_id": rule_id,
                    "version": version,
                    "content_hash": str(ref.get("content_hash") or ""),
                    "kind": str(ref.get("kind") or ""),
                    "family": str(ref.get("family") or ""),
                },
            )
    return sorted(
        merged.values(),
        key=lambda item: (item["kind"], item["rule_id"], item["version"]),
    )


# ---------------------------------------------------------------------------
# Species / reaction-node construction
# ---------------------------------------------------------------------------


def _peripheral_species(
    core: Mapping[str, Any], candidates: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    species: dict[str, dict[str, Any]] = {}
    for item in core.get("species") or []:
        if isinstance(item, Mapping) and item.get("species_id"):
            species[str(item["species_id"])] = dict(item)
    if isinstance(candidates, Mapping):
        for item in candidates.get("candidates") or []:
            if not isinstance(item, Mapping) or not item.get("species_id"):
                continue
            species.setdefault(str(item["species_id"]), dict(item))
    return [species[species_id] for species_id in sorted(species)]


def _steps_by_path(
    core: Mapping[str, Any],
    approved_paths: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, list[Mapping[str, Any]]], list[dict[str, Any]]]:
    """Resolve each approved pathway's steps, using ``path.step_ids`` as authority."""

    steps = [dict(item) for item in core.get("steps") or [] if isinstance(item, Mapping)]
    by_id = {str(step.get("step_id")): step for step in steps}
    diagnostics: list[dict[str, Any]] = []
    resolved: dict[str, list[Mapping[str, Any]]] = {}
    for path in approved_paths:
        path_id = str(path["path_id"])
        path_steps: list[Mapping[str, Any]] = []
        for step_id in path.get("step_ids") or []:
            step = by_id.get(str(step_id))
            if step is None:
                diagnostics.append(
                    _diagnostic(
                        DIAG_PATH_STEP_MISMATCH,
                        f"pathway {path_id!r} references missing step {step_id!r}",
                        severity="error",
                        path_id=path_id,
                        step_id=str(step_id),
                    )
                )
                continue
            declared = str(step.get("pathway_id") or "")
            if declared != path_id:
                diagnostics.append(
                    _diagnostic(
                        DIAG_PATH_STEP_MISMATCH,
                        f"step {step_id!r} declares pathway {declared!r} but belongs to "
                        f"{path_id!r}; the pathway is used as the authority",
                        severity="warning",
                        path_id=path_id,
                        step_id=str(step_id),
                        declared_pathway_id=declared,
                    )
                )
            path_steps.append(step)
        if not path_steps:
            diagnostics.append(
                _diagnostic(
                    DIAG_PATH_NOT_COMPUTABLE,
                    f"pathway {path_id!r} has no resolvable core step",
                    severity="error",
                    path_id=path_id,
                )
            )
        resolved[path_id] = path_steps
    return resolved, diagnostics


def _core_reaction_nodes(
    core: Mapping[str, Any],
    approved_paths: Sequence[Mapping[str, Any]],
    steps_by_path: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Build ``core_cycloaddition`` nodes, merging only chemically identical paths."""

    groups: dict[str, dict[str, Any]] = {}
    for path in sorted(approved_paths, key=lambda item: str(item["path_id"])):
        path_id = str(path["path_id"])
        path_steps = list(steps_by_path.get(path_id) or [])
        if not path_steps:
            continue
        chemistry = [
            {
                "reactants": sorted(str(item) for item in step.get("reactants") or []),
                "products": sorted(str(item) for item in step.get("products") or []),
                "bond_changes": [
                    {
                        "op": str(change.get("op") or ""),
                        "a": str(change.get("a") or ""),
                        "b": str(change.get("b") or ""),
                        "order": float(change.get("order") or 0.0),
                    }
                    for change in step.get("bond_changes") or []
                    if isinstance(change, Mapping)
                ],
                "site_id": str(step.get("site_id") or ""),
                "regio_id": str(step.get("regio_id") or ""),
                "stereo_id": str(step.get("stereo_id") or ""),
            }
            for step in path_steps
        ]
        key = contracts.canonical_json(chemistry)
        group = groups.setdefault(
            key, {"chemistry": chemistry, "paths": [], "steps": path_steps}
        )
        group["paths"].append(path_id)
    nodes: list[dict[str, Any]] = []
    path_to_nodes: dict[str, list[str]] = {str(path["path_id"]): [] for path in approved_paths}
    for key in sorted(groups):
        group = groups[key]
        steps = group["steps"]
        reaction_id = models.make_id("rn_core", {"chemistry": group["chemistry"]})
        reactants = _merge_sides(*(step.get("reactants") or [] for step in steps))
        products = _merge_sides(*(step.get("products") or [] for step in steps))
        bond_changes: list[dict[str, Any]] = []
        for step in steps:
            for change in step.get("bond_changes") or []:
                if isinstance(change, Mapping):
                    bond_changes.append(dict(change))
        node = models.reaction_node(
            reaction_id=reaction_id,
            kind=CORE_REACTION_KIND,
            stage=None,
            reactants=[
                {"species_id": item["species_id"], "stoichiometry": item["stoichiometry"]}
                for item in reactants
            ],
            products=[
                {"species_id": item["species_id"], "stoichiometry": item["stoichiometry"]}
                for item in products
            ],
            bond_changes=bond_changes,
            path_ids=sorted(group["paths"]),
            edge_ids=[],
            evidence_state="confirmed",
            trigger={},
            description=(
                f"core {core.get('reaction_type', '')} cycloaddition "
                f"({len(group['paths'])} attack path(s))"
            ),
        )
        nodes.append(node)
        for path_id in group["paths"]:
            path_to_nodes[path_id].append(reaction_id)
    return nodes, path_to_nodes


def _precursor_nodes(
    candidates: Mapping[str, Any] | None,
    dissipation_edges: Sequence[Mapping[str, Any]],
    core_active_ids: set[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    """``precursor_activation`` nodes for every recovered activation step."""

    nodes: list[dict[str, Any]] = []
    linked_edges: set[str] = set()
    explicit_generation = {
        str(edge["edge_id"]): edge
        for edge in dissipation_edges
        if int(edge["stage"]) == 1
        and str(edge["loss_type"]) == "GENERATION_LOSS"
        and str(edge["kind"]) == "EXPLICIT_EDGE"
    }
    steps = dissipation_tool.recovery_steps(candidates)
    for step in steps:
        if dissipation_tool.classify_recovery_step(step, core_active_ids) != "activation":
            continue
        step_id = str(step["step_id"])
        reactants = step.get("reactants") or []
        products = list(step.get("products") or []) + list(step.get("byproducts") or [])
        edge_ids: list[str] = []
        for edge_id, edge in explicit_generation.items():
            trigger = edge.get("trigger") or {}
            if str(trigger.get("step_id") or "") == step_id:
                edge_ids.append(edge_id)
                linked_edges.add(edge_id)
        nodes.append(
            models.reaction_node(
                reaction_id=models.make_id(
                    "rn_precursor", {"step_id": step_id, "reactants": sorted(
                        species_id for species_id, _ in reactants
                    )}
                ),
                kind="precursor_activation",
                stage=1,
                reactants=[
                    {"species_id": species_id, "stoichiometry": stoichiometry}
                    for species_id, stoichiometry in reactants
                ],
                products=[
                    {"species_id": species_id, "stoichiometry": stoichiometry}
                    for species_id, stoichiometry in products
                ],
                bond_changes=[],
                path_ids=[],
                edge_ids=sorted(edge_ids),
                evidence_state="confirmed" if step.get("verified") else "hypothetical",
                trigger={
                    "rule_id": str(step.get("rule_id") or ""),
                    "version": str(step.get("version") or ""),
                    "step_id": step_id,
                    "step_type": str(step.get("step_type") or ""),
                },
                description="recovered precursor activation step",
            )
        )
    # Fallback: a dissipation-only bundle still gets its explicit generation
    # edge represented as a precursor node.
    if not nodes:
        for edge_id in sorted(explicit_generation):
            edge = explicit_generation[edge_id]
            linked_edges.add(edge_id)
            nodes.append(
                models.reaction_node(
                    reaction_id=models.make_id("rn_precursor", {"edge_id": edge_id}),
                    kind="precursor_activation",
                    stage=1,
                    reactants=_side(edge.get("reactants") or []),
                    products=_side(edge.get("products") or []),
                    bond_changes=[],
                    path_ids=[],
                    edge_ids=[edge_id],
                    evidence_state="confirmed",
                    trigger=dict(edge.get("trigger") or {}),
                    description="explicit generation-loss edge from precursor route",
                )
            )
    return nodes, linked_edges


def _dissipation_nodes(
    dissipation_edges: Sequence[Mapping[str, Any]],
    linked_edges: set[str],
) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for edge in sorted(dissipation_edges, key=lambda item: str(item["edge_id"])):
        edge_id = str(edge["edge_id"])
        if edge_id in linked_edges:
            continue
        nodes.append(
            models.reaction_node(
                reaction_id=models.make_id(
                    "rn_dissipation",
                    {
                        "edge_id": edge_id,
                        "stage": int(edge["stage"]),
                        "loss_type": str(edge["loss_type"]),
                    },
                ),
                kind="dissipation",
                stage=int(edge["stage"]),
                reactants=_side(edge.get("reactants") or []),
                products=_side(edge.get("products") or []),
                bond_changes=[],
                path_ids=[],
                edge_ids=[edge_id],
                evidence_state=_evidence_state_for_edge(edge),
                trigger={
                    **dict(edge.get("trigger") or {}),
                    "loss_type": str(edge["loss_type"]),
                    "edge_kind": str(edge["kind"]),
                },
                description=f"{edge['kind']}: {edge['loss_type']}",
            )
        )
    return nodes


# ---------------------------------------------------------------------------
# Downstream specifications
# ---------------------------------------------------------------------------


def _compute_spec(
    approved_paths: Sequence[Mapping[str, Any]],
    path_to_nodes: Mapping[str, Sequence[str]],
    dissipation_edges: Sequence[Mapping[str, Any]],
    diagnostics: list[dict[str, Any]],
) -> dict[str, Any]:
    pathways: list[dict[str, Any]] = []
    for path in sorted(approved_paths, key=lambda item: str(item["path_id"])):
        path_id = str(path["path_id"])
        reaction_ids = sorted(path_to_nodes.get(path_id) or [])
        if not reaction_ids:
            diagnostics.append(
                _diagnostic(
                    DIAG_PATH_NOT_COMPUTABLE,
                    f"approved pathway {path_id!r} has no core reaction node; "
                    "FULL_CORE_PES cannot be declared",
                    severity="error",
                    path_id=path_id,
                )
            )
        pathways.append(
            {
                "path_id": path_id,
                "job_class": "FULL_CORE_PES",
                "reaction_ids": reaction_ids,
                "jobs": [
                    {"job_type": job_type, "reason": reason}
                    for job_type, reason in CORE_JOB_PLAN
                ],
            }
        )
    edges = [
        {
            "edge_id": str(edge["edge_id"]),
            "job_class": str(edge["compute_class"]),
            "descriptor_slots": [str(item) for item in edge.get("descriptor_slots") or []],
        }
        for edge in sorted(dissipation_edges, key=lambda item: str(item["edge_id"]))
    ]
    resolution = {
        "endpoint_assets_reused": True,
        "ts_jobs_per_path": 1,
        "core_paths": len(pathways),
        "full_core_pes_paths": sum(
            1 for item in pathways if item["job_class"] == "FULL_CORE_PES"
        ),
        "dissipation_edges": len(edges),
        "descriptor_only_edges": sum(
            1 for item in edges if item["job_class"] == "DESCRIPTOR_ONLY"
        ),
        "no_compute_edges": sum(1 for item in edges if item["job_class"] == "NO_COMPUTE"),
    }
    return {
        "schema_version": models.SCHEMA_COMPUTE_SPEC,
        "level": None,
        "pathways": pathways,
        "edges": edges,
        "resolution": resolution,
    }


def _reference_states(
    approved_paths: Sequence[Mapping[str, Any]],
    steps_by_path: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, list[str]]:
    states: dict[str, list[str]] = {}
    for path in approved_paths:
        path_id = str(path["path_id"])
        reactants: set[str] = set()
        for step in steps_by_path.get(path_id) or []:
            for species_id in step.get("reactants") or []:
                reactants.add(str(species_id))
        states[path_id] = sorted(reactants)
    return states


def _denominator_sets(
    approved_paths: Sequence[Mapping[str, Any]],
    reference_states: Mapping[str, Sequence[str]],
    diagnostics: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[tuple[str, ...], list[str]] = {}
    for path in sorted(approved_paths, key=lambda item: str(item["path_id"])):
        path_id = str(path["path_id"])
        key = tuple(str(item) for item in reference_states.get(path_id) or [])
        groups.setdefault(key, []).append(path_id)
    sets: list[dict[str, Any]] = []
    for key in sorted(groups):
        reference_state = {
            "reactants": list(key),
            "approximation": "parallel_competition",
        }
        set_id = models.make_id("den", {"reference_state": reference_state})
        sets.append(
            {
                "set_id": set_id,
                "path_ids": sorted(groups[key]),
                "reference_state": reference_state,
                "parallel_competition_assumed": True,
            }
        )
    if len(sets) > 1:
        diagnostics.append(
            _diagnostic(
                DIAG_REFERENCE_STATE_MISMATCH,
                "approved core paths use different reactant reference states; they are "
                "split into separate denominator sets and must not be merged",
                severity="warning",
                scope="model_spec",
                reference_states={item["set_id"]: item["reference_state"] for item in sets},
            )
        )
    return sets


def _feature_spec(
    species: Sequence[Mapping[str, Any]],
    approved_paths: Sequence[Mapping[str, Any]],
    denominator_sets: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    species_features = []
    for item in sorted(species, key=lambda entry: str(entry["species_id"])):
        role = str(item.get("role") or "")
        slots = SPECIES_FEATURE_SLOTS.get(role, _FALLBACK_SPECIES_FEATURES)
        species_features.append(
            {
                "species_id": str(item["species_id"]),
                "role": role,
                "features": {
                    category: list(names) for category, names in slots.items()
                },
            }
        )
    pathways = []
    for path in sorted(approved_paths, key=lambda item: str(item["path_id"])):
        pathways.append(
            {
                "path_id": str(path["path_id"]),
                "features": {
                    "barrier_kcal": None,
                    "reaction_energy_kcal": None,
                    "ts_geometry": None,
                    "attack_site": str(path.get("site_id") or ""),
                    "attack_regio": str(path.get("regio_id") or ""),
                    "attack_stereo": str(path.get("stereo_id") or ""),
                    "degeneracy": int(path.get("degeneracy", 1) or 1),
                },
            }
        )
    competition_sets = [
        {
            "set_id": str(item["set_id"]),
            "path_ids": list(item["path_ids"]),
            "reference_state": dict(item["reference_state"]),
        }
        for item in denominator_sets
    ]
    return {
        "schema_version": models.SCHEMA_FEATURE_SPEC,
        "species": species_features,
        "pathways": pathways,
        "competition_sets": competition_sets,
    }


def _model_spec(
    core: Mapping[str, Any],
    dissipation_edges: Sequence[Mapping[str, Any]],
    denominator_sets: Sequence[Mapping[str, Any]],
    diagnostics: list[dict[str, Any]],
) -> dict[str, Any]:
    stage_edges: dict[int, list[Mapping[str, Any]]] = {1: [], 2: [], 3: []}
    for edge in dissipation_edges:
        stage_edges[int(edge["stage"])].append(edge)
    stages: list[dict[str, Any]] = []
    feature_order: dict[str, list[str]] = {}
    for stage in (1, 2, 3):
        edges = stage_edges[stage]
        loss_terms = sorted({str(edge["loss_type"]) for edge in edges})
        features = sorted(
            {
                str(slot)
                for edge in edges
                for slot in edge.get("descriptor_slots") or []
            }
        )
        feature_order[str(stage)] = features
        applies = bool(edges)
        stage_payload: dict[str, Any] = {
            "stage": stage,
            "loss_terms": loss_terms,
            "features": features,
            "mask": {"applies": applies},
        }
        if not applies:
            reason = "no enumerated loss channel for this stage"
            if stage == 1 and str(core.get("activation_mode")) == "DIRECT":
                reason = "direct activation closes generation loss"
            stage_payload["mask"] = {"applies": False, "reason": reason}
        stages.append(stage_payload)
    direct_mask = str(core.get("activation_mode")) == "DIRECT"
    model_diagnostics = [item for item in diagnostics if item.get("scope") == "model_spec"]
    return {
        "schema_version": models.SCHEMA_MODEL_SPEC,
        "equation": models.MODEL_EQUATION,
        "loss_equation": models.MODEL_LOSS_EQ,
        "target": MODEL_TARGET,
        "stages": stages,
        "denominator_sets": [dict(item) for item in denominator_sets],
        "masks": {
            "direct_activation_closes_generation_loss": direct_mask,
            "one_count_per_loss": True,
            "single_observation_shared_stage_parameters": True,
        },
        "parameters": {
            "loss_weights": {
                str(stage): [
                    f"ws{stage}_{index + 1}" for index in range(len(feature_order[str(stage)]))
                ]
                for stage in (1, 2, 3)
            },
            "loss_bias": {str(stage): f"bs{stage}" for stage in (1, 2, 3)},
            "scales": {str(stage): f"ms{stage}" for stage in (1, 2, 3)},
            "feature_order": feature_order,
            "parameter_sharing": {
                "enabled": True,
                "reason": "single observed final yield",
                "stages": [1, 2, 3],
            },
        },
        "evaluation_protocol": _evaluation_protocol(),
        "diagnostics": _sorted_diagnostics(model_diagnostics),
    }


# ---------------------------------------------------------------------------
# Public tool
# ---------------------------------------------------------------------------


def compile_completed_graph(
    core_graph: Mapping[str, Any],
    dissipation: Mapping[str, Any] | None = None,
    species_candidates: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile the bipartite graph and the three frozen downstream specs."""

    core = dict(core_graph)
    models.validate_core_graph(core)
    core_hash = str(core["core_graph_hash"])
    diss = dict(dissipation) if isinstance(dissipation, Mapping) else None
    candidates = dict(species_candidates) if isinstance(species_candidates, Mapping) else None
    diagnostics: list[dict[str, Any]] = []

    if diss is not None:
        models.validate_dissipation(diss)
        if str(diss["core_graph_hash"]) != core_hash:
            raise contracts.ContractError(
                "dissipation spec does not belong to the supplied core graph: "
                f"{diss['core_graph_hash']!r} != {core_hash!r}"
            )
        seen_loss: set[tuple[int, str]] = set()
        for edge in diss.get("edges") or []:
            pair = (int(edge["stage"]), str(edge["loss_type"]))
            if pair in seen_loss:
                raise contracts.ContractError(
                    f"dissipation spec counts loss type {pair[1]!r} twice "
                    "(one-count-per-loss mask violated)"
                )
            seen_loss.add(pair)
            _evidence_state_for_edge(edge)

    edges: list[dict[str, Any]] = [dict(item) for item in (diss or {}).get("edges") or []]

    # -- species set -------------------------------------------------------
    species_payloads = _peripheral_species(core, candidates)
    for item in species_payloads:
        models.validate_species(item, label=f"completed graph species {item.get('species_id')!r}")
    species_ids = {str(item["species_id"]) for item in species_payloads}

    # -- core reaction nodes ----------------------------------------------
    approved_paths = [
        dict(item)
        for item in core.get("pathways") or []
        if isinstance(item, Mapping)
        and str(item.get("review_status") or "approved") == "approved"
    ]
    if not approved_paths:
        diagnostics.append(
            _diagnostic(
                DIAG_NO_APPROVED_PATH,
                "core graph has no approved pathway; no FULL_CORE_PES declaration exists",
                severity="error",
            )
        )
    steps_by_path, path_diagnostics = _steps_by_path(core, approved_paths)
    diagnostics.extend(path_diagnostics)
    core_nodes, path_to_nodes = _core_reaction_nodes(core, approved_paths, steps_by_path)

    # -- peripheral reaction nodes ----------------------------------------
    core_active_ids = {
        str(item["species_id"])
        for item in core.get("species") or []
        if isinstance(item, Mapping) and str(item.get("role")) == "active_species"
    }
    precursor_nodes, linked_edges = _precursor_nodes(
        candidates, edges, core_active_ids
    )
    dissipation_nodes = _dissipation_nodes(edges, linked_edges)
    reactions = core_nodes + precursor_nodes + dissipation_nodes

    # -- reference closure -------------------------------------------------
    edge_ids = {str(edge["edge_id"]) for edge in edges}
    path_ids = {str(path["path_id"]) for path in approved_paths}
    for node in reactions:
        for side in ("reactants", "products"):
            for ref in node.get(side) or []:
                species_id = str(ref["species_id"])
                if species_id not in species_ids:
                    raise contracts.ContractError(
                        f"reaction node {node['reaction_id']!r} references species "
                        f"{species_id!r} that is not in the completed graph"
                    )
        for path_id in node.get("path_ids") or []:
            if str(path_id) not in path_ids:
                raise contracts.ContractError(
                    f"reaction node {node['reaction_id']!r} references unknown pathway {path_id!r}"
                )
        for edge_id in node.get("edge_ids") or []:
            if str(edge_id) not in edge_ids:
                raise contracts.ContractError(
                    f"reaction node {node['reaction_id']!r} references unknown dissipation edge "
                    f"{edge_id!r}"
                )

    # -- specs -------------------------------------------------------------
    compute_spec = _compute_spec(approved_paths, path_to_nodes, edges, diagnostics)
    reference_states = _reference_states(approved_paths, steps_by_path)
    denominator_sets = _denominator_sets(approved_paths, reference_states, diagnostics)
    feature_spec = _feature_spec(species_payloads, approved_paths, denominator_sets)
    model_spec = _model_spec(core, edges, denominator_sets, diagnostics)

    # -- status ------------------------------------------------------------
    status = "READY"
    if str(core.get("status")) == "INVALID":
        status = "INVALID"
        diagnostics.append(
            _diagnostic(
                DIAG_CORE_NOT_READY,
                "core graph is INVALID; the completed graph cannot be READY",
                severity="error",
            )
        )
    elif str(core.get("status")) != "READY":
        status = "REVIEW_REQUIRED"
        diagnostics.append(
            _diagnostic(
                DIAG_CORE_NOT_READY,
                f"core graph status is {core.get('status')!r}; review required",
                severity="warning",
            )
        )
    if diss is None:
        status = "REVIEW_REQUIRED" if status == "READY" else status
        diagnostics.append(
            _diagnostic(
                DIAG_DISSIPATION_MISSING,
                "no dissipation spec was supplied; peripheral channels are undeclared",
                severity="warning",
            )
        )
    elif str(diss.get("status")) != "READY":
        status = "REVIEW_REQUIRED" if status == "READY" else status
        diagnostics.append(
            _diagnostic(
                DIAG_DISSIPATION_INCOMPLETE,
                f"dissipation status is {diss.get('status')!r}; peripheral coverage is incomplete",
                severity="warning",
                dissipation_coverage=dict(diss.get("coverage") or {}),
            )
        )
    for path in approved_paths:
        if str(path.get("coverage") or "complete") != "complete":
            status = "REVIEW_REQUIRED" if status == "READY" else status
            diagnostics.append(
                _diagnostic(
                    DIAG_PATH_COVERAGE_INCOMPLETE,
                    f"approved pathway {path['path_id']!r} has coverage "
                    f"{path.get('coverage')!r}; its FULL_CORE_PES declaration is provisional",
                    severity="warning",
                    path_id=str(path["path_id"]),
                )
            )
    if not approved_paths:
        status = "REVIEW_REQUIRED" if status == "READY" else status
    if any(item["job_class"] != "FULL_CORE_PES" for item in compute_spec["pathways"]):
        status = "REVIEW_REQUIRED" if status == "READY" else status
    if len(denominator_sets) > 1:
        status = "REVIEW_REQUIRED" if status == "READY" else status
    if not compute_spec["pathways"]:
        status = "REVIEW_REQUIRED" if status == "READY" else status

    unknown_processes: list[str] = []
    if isinstance(diss, Mapping):
        for item in (diss.get("coverage") or {}).get("unknown_processes") or []:
            unknown_processes.append(str(item))
    coverage = {
        "complete": status == "READY",
        "core_paths": len(approved_paths),
        "dissipation_edges": len(edges),
        "core_reactions": len(core_nodes),
        "peripheral_reactions": len(precursor_nodes) + len(dissipation_nodes),
        "denominator_sets": len(denominator_sets),
        "unknown_processes": sorted(set(unknown_processes)),
    }
    rules_block = _merge_rule_refs(
        core.get("rules") or [],
        (diss or {}).get("rules") or [],
        (candidates or {}).get("rules") or [],
    )
    graph = models.CompletedReactionGraph(
        graph_id="",
        status=status,
        core_graph=core,
        species=tuple(models.Species.from_dict(item) for item in species_payloads),
        reactions=tuple(reactions),
        compute_spec=compute_spec,
        feature_spec=feature_spec,
        model_spec=model_spec,
        validation={"status": status, "report_id": None},
        diagnostics=tuple(_sorted_diagnostics(diagnostics)),
        coverage=coverage,
        rules=tuple(rules_block),
    ).to_dict()
    models.validate_completed_graph(graph)
    return graph


#: The mission brief names this entry point ``compile_graph``; the frozen
#: ``api._TOOLS`` dispatch expects ``compile_completed_graph``.  Both names
#: resolve to the same implementation.
compile_graph = compile_completed_graph


__all__ = [
    "CORE_JOB_PLAN",
    "MODEL_TARGET",
    "SPECIES_FEATURE_SLOTS",
    "compile_completed_graph",
    "compile_graph",
]
