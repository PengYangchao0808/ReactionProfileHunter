"""First-order peripheral dissipation enumeration (RPH-P Minimal V1.0, Agent D).

``enumerate_dissipation(core_graph, inspection, species_candidates)`` walks
the frozen :data:`~rph_core.v5.mechanism.minimal.models.DISSIPATION_STAGES`
taxonomy and emits :class:`~rph_core.v5.mechanism.minimal.models.DissipationSpec`
edges.  Chemistry knowledge (triggers, evidence requirements, descriptor
slots, compute class) lives in ``rules/dissipation.yaml``; this module is a
family-agnostic trigger evaluator:

* **stage 1** ``GENERATION_LOSS`` / ``PRECURSOR_DEGRADATION``: only when the
  species candidates carry a precursor route (``recovery.steps``).  A complete,
  element-conserving activation step gives an ``EXPLICIT_EDGE``; an incomplete
  route stays diagnostic instead of inventing an edge.
* **stage 2** ``ACTIVE_SPECIES_LOSS`` / ``NON_CORE_COMPETITION``: always
  enumerated as ``HYPOTHETICAL_EDGE`` with pending evidence; structural clues
  (water/protic medium, a competing dipolarophile) are recorded but Minimal
  V1.0 does not promote them to explicit edges.
* **stage 3** ``PRODUCT_DEGRADATION`` / ``REVERSE_PROCESS``: effective channels
  that record loss plus descriptor slots and never create a new QC job.

Mask semantics are frozen: ``direct_activation_closes_generation_loss`` is
true exactly for ``DIRECT`` activation, ``one_count_per_loss`` forbids two
edges for the same loss type, and every enumerated stage is recorded in
``masks.active_stages``.  Output is deterministic: the same inputs and rule
pack produce the same payload (the only identifier is derived from chemistry).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models, molecule, rules

logger = logging.getLogger(__name__)

#: Rule envelope kind handled by this module.
RULE_KIND = "dissipation"

#: Structural trigger tokens understood by :func:`enumerate_dissipation`.
KNOWN_TRIGGERS = frozenset(
    {
        "recovery_activation_step",
        "precursor_degradation_step",
        "precursor_species",
        "water_or_protic_medium",
        "alternative_dipolarophile",
        "product_lifetime",
        "reverse_cycloaddition",
    }
)

CONFIDENCE_LEVELS = ("verified", "provisional")

_ACTIVATION_STEP_TOKENS = ("condens", "activation", "generate", "generat", "hydroxylamine")
_DEGRADATION_STEP_TOKENS = ("degrad", "decomp", "side_reaction", "self_condens", "polymer")

#: Species roles that live outside the core graph.
PERIPHERAL_ROLES = ("precursor", "byproduct", "spectator", "intermediate", "complex")

#: Frozen evidence state carried by every edge (``kind`` -> ``evidence.state``).
EVIDENCE_STATE_BY_KIND = {
    "EXPLICIT_EDGE": "confirmed",
    "HYPOTHETICAL_EDGE": "pending",
    "EFFECTIVE_CHANNEL": "effective",
}

#: Scoped diagnostics emitted by this module (mirrored in the rule pack).
DIAG_RULES_MISSING = "DISSIPATION_RULES_MISSING"
DIAG_RULE_INCOMPLETE = "DISSIPATION_RULE_INCOMPLETE"
DIAG_RECOVERY_INCOMPLETE = "RECOVERY_ROUTE_INCOMPLETE"
DIAG_RECOVERY_IGNORED = "RECOVERY_ROUTE_IGNORED"
DIAG_CONSERVATION_FAILED = "CONSERVATION_FAILED"
DIAG_UNKNOWN_PROCESS = "UNKNOWN_PROCESS"


# ---------------------------------------------------------------------------
# Rule pack loading
# ---------------------------------------------------------------------------


def rules_directory() -> Path:
    """Rule directory used by the dissipation enumerator.

    ``RPH_P_RULES_DIR`` overrides the packaged ``minimal/rules`` directory (the
    same convention the other Minimal tools use for integration tests).
    """

    override = os.environ.get("RPH_P_RULES_DIR")
    if override:
        return Path(override)
    return rules.default_rules_dir()


def load_dissipation_rules(directory: Path | str | None = None) -> list[dict[str, Any]]:
    """Load and validate every ``kind: dissipation`` rule in ``directory``."""

    root = Path(directory) if directory is not None else rules_directory()
    documents = rules.load_rule_dir(root, kind=RULE_KIND)
    for document in documents:
        validate_dissipation_rule_document(document)
    return documents


def validate_dissipation_rule_content(
    content: Mapping[str, Any], *, label: str = "dissipation rule"
) -> None:
    """Validate the content body of a ``kind: dissipation`` rule."""

    contracts.require_mapping(content, label)
    contracts.require_keys(
        content, ("taxonomy", "channels", "masks"), label=label
    )
    taxonomy = contracts.require_mapping(content["taxonomy"], f"{label}.taxonomy")
    for stage, loss_types in models.DISSIPATION_STAGES.items():
        key = f"stage_{stage}"
        if key not in taxonomy:
            raise contracts.ContractError(f"{label}.taxonomy is missing {key}")
        declared = tuple(
            str(item)
            for item in contracts.require_sequence(
                taxonomy[key], f"{label}.taxonomy.{key}"
            )
        )
        if declared != tuple(loss_types):
            raise contracts.ContractError(
                f"{label}.taxonomy.{key} must be {list(loss_types)}, got {list(declared)}"
            )
    channels = contracts.require_sequence(content["channels"], f"{label}.channels")
    if not channels:
        raise contracts.ContractError(f"{label}.channels must not be empty")
    seen: dict[str, Mapping[str, Any]] = {}
    channel_ids: set[str] = set()
    for index, channel in enumerate(channels):
        channel_label = f"{label}.channels[{index}]"
        contracts.require_mapping(channel, channel_label)
        contracts.require_keys(
            channel,
            (
                "channel_id",
                "stage",
                "loss_type",
                "default_kind",
                "trigger",
                "evidence_requirement",
                "descriptor_slots",
                "compute_class",
                "confidence",
            ),
            label=channel_label,
        )
        channel_id = str(channel["channel_id"]).strip()
        if not channel_id or channel_id in channel_ids:
            raise contracts.ContractError(
                f"{channel_label}.channel_id must be non-empty and unique, got {channel['channel_id']!r}"
            )
        channel_ids.add(channel_id)
        try:
            stage = int(channel["stage"])
        except (TypeError, ValueError):
            raise contracts.ContractError(
                f"{channel_label}.stage must be an integer"
            ) from None
        if stage not in models.DISSIPATION_STAGES:
            raise contracts.ContractError(f"{channel_label} has unknown stage {stage}")
        loss_type = str(channel["loss_type"])
        if loss_type not in models.DISSIPATION_STAGES[stage]:
            raise contracts.ContractError(
                f"{channel_label}.loss_type {loss_type!r} is not a stage-{stage} loss"
            )
        if loss_type in seen:
            raise contracts.ContractError(
                f"{label} declares loss type {loss_type!r} more than once"
            )
        seen[loss_type] = channel
        if str(channel["default_kind"]) not in models.DISSIPATION_KINDS:
            raise contracts.ContractError(
                f"{channel_label}.default_kind {channel['default_kind']!r} is unknown"
            )
        if str(channel["compute_class"]) not in models.JOB_CLASSES:
            raise contracts.ContractError(
                f"{channel_label}.compute_class {channel['compute_class']!r} is unknown"
            )
        if str(channel["confidence"]) not in CONFIDENCE_LEVELS:
            raise contracts.ContractError(
                f"{channel_label}.confidence must be one of {list(CONFIDENCE_LEVELS)}"
            )
        if not str(channel["evidence_requirement"]).strip():
            raise contracts.ContractError(
                f"{channel_label}.evidence_requirement must be non-empty"
            )
        trigger = contracts.require_mapping(channel["trigger"], f"{channel_label}.trigger")
        contracts.require_keys(trigger, ("structural",), label=f"{channel_label}.trigger")
        structural = contracts.require_sequence(
            trigger["structural"], f"{channel_label}.trigger.structural"
        )
        if not structural:
            raise contracts.ContractError(
                f"{channel_label}.trigger.structural must not be empty"
            )
        for token in structural:
            if str(token) not in KNOWN_TRIGGERS:
                raise contracts.ContractError(
                    f"{channel_label}.trigger structural token {token!r} is unknown; "
                    f"expected one of {sorted(KNOWN_TRIGGERS)}"
                )
        slots = contracts.require_sequence(
            channel["descriptor_slots"], f"{channel_label}.descriptor_slots"
        )
        if not slots:
            raise contracts.ContractError(
                f"{channel_label}.descriptor_slots must not be empty"
            )
        normalized = [str(item).strip() for item in slots]
        if any(not item for item in normalized) or len(set(normalized)) != len(normalized):
            raise contracts.ContractError(
                f"{channel_label}.descriptor_slots must be unique non-empty names"
            )
    missing = [loss for loss in models.LOSS_TYPES if loss not in seen]
    if missing:
        raise contracts.ContractError(
            f"{label} does not cover every frozen loss type; missing {missing}"
        )
    masks = contracts.require_mapping(content["masks"], f"{label}.masks")
    contracts.require_keys(
        masks,
        ("direct_activation_closes_generation_loss", "one_count_per_loss"),
        label=f"{label}.masks",
    )
    if not isinstance(masks["direct_activation_closes_generation_loss"], bool):
        raise contracts.ContractError(
            f"{label}.masks.direct_activation_closes_generation_loss must be a boolean"
        )
    if not isinstance(masks["one_count_per_loss"], bool):
        raise contracts.ContractError(
            f"{label}.masks.one_count_per_loss must be a boolean"
        )


def validate_dissipation_rule_document(document: Mapping[str, Any]) -> None:
    """Validate a loaded ``kind: dissipation`` rule document."""

    contracts.require_mapping(document, "dissipation rule document")
    if str(document.get("kind")) != RULE_KIND:
        raise contracts.ContractError(
            f"dissipation rule {document.get('rule_id')!r} must declare kind: dissipation"
        )
    content = document.get("content")
    contracts.require_mapping(content, f"dissipation rule {document.get('rule_id')}.content")
    validate_dissipation_rule_content(
        content, label=f"dissipation rule {document.get('rule_id')}"
    )


def channels_by_loss(documents: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Return ``loss_type -> channel`` for the loaded rule pack."""

    mapping: dict[str, Mapping[str, Any]] = {}
    for document in documents:
        content = document.get("content") or {}
        for channel in content.get("channels") or []:
            if isinstance(channel, Mapping):
                mapping[str(channel["loss_type"])] = channel
    return mapping


def rule_references(documents: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``rules`` block entries for the artifacts produced from this pack."""

    return rules.rule_refs(documents)


# ---------------------------------------------------------------------------
# Small structural helpers shared with ``minimal.compile``
# ---------------------------------------------------------------------------


def _species_refs(value: Any) -> list[tuple[str, int]]:
    """Normalize a step side to ``[(species_id, stoichiometry), ...]``."""

    refs: list[tuple[str, int]] = []
    if not isinstance(value, (list, tuple)):
        return refs
    for raw in value:
        if isinstance(raw, Mapping):
            species_id = str(
                raw.get("species_id") or raw.get("species") or raw.get("id") or ""
            ).strip()
            try:
                stoichiometry = int(raw.get("stoichiometry", raw.get("count", 1)) or 1)
            except (TypeError, ValueError):
                stoichiometry = 1
        else:
            species_id = str(raw).strip()
            stoichiometry = 1
        if species_id:
            refs.append((species_id, stoichiometry))
    return refs


def _step_type(step: Mapping[str, Any]) -> str:
    parts = [
        str(step.get(key) or "")
        for key in ("step_type", "kind", "type", "rule_id", "rule", "name")
    ]
    return " ".join(parts).lower()


def recovery_steps(candidates: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Normalize ``species_candidates.recovery.steps`` into step records.

    The recovery workstream owns the producer side; this reader is deliberately
    tolerant about field names (``step_type``/``kind``/``rule_id`` and
    ``reactants``/``products``/``byproducts``) so the compiler never guesses.
    """

    if not isinstance(candidates, Mapping):
        return []
    recovery = candidates.get("recovery")
    if not isinstance(recovery, Mapping):
        return []
    raw_steps = recovery.get("steps")
    if not isinstance(raw_steps, (list, tuple)):
        return []
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_steps):
        if not isinstance(raw, Mapping):
            continue
        step_id = str(
            raw.get("step_id") or raw.get("id") or f"recovery_step_{index + 1}"
        ).strip()
        reactants = _species_refs(
            raw.get("reactants") if "reactants" in raw else raw.get("substrates")
        )
        products = _species_refs(
            raw.get("products") if "products" in raw else raw.get("outputs")
        )
        byproducts = _species_refs(raw.get("byproducts"))
        step_type = _step_type(raw)
        normalized.append(
            {
                "step_id": step_id,
                "step_type": step_type,
                "reactants": reactants,
                "products": products,
                "byproducts": byproducts,
                "rule_id": str(raw.get("rule_id") or raw.get("rule") or ""),
                "version": str(raw.get("version") or raw.get("rule_version") or ""),
                "verified": bool(raw.get("verified", True)),
                "raw": dict(raw),
            }
        )

    # Recovery workstreams may record the activation as a *summary* (precursor
    # ids + leaving species + rule metadata) plus fine-grained edit operations
    # instead of a reactants->products step.  Derive the classified activation
    # step from that summary; the recovery payload stays the authority.
    if normalized and not any(step["reactants"] for step in normalized):
        precursors = [
            str(item)
            for item in recovery.get("precursor_ids") or []
            if str(item).strip()
        ]
        leaving = _species_refs(recovery.get("leaving_species"))
        active_ids = _active_species_ids(candidates)
        if precursors:
            family = str(recovery.get("family") or recovery.get("rule_id") or "").strip()
            activation_mode = str(recovery.get("activation_mode") or "").strip()
            step_type = " ".join(item for item in (family, activation_mode, "activation") if item)
            normalized.insert(
                0,
                {
                    "step_id": str(recovery.get("rule_id") or "recovery_activation"),
                    "step_type": step_type.lower(),
                    "reactants": [(species_id, 1) for species_id in precursors],
                    "products": [(species_id, 1) for species_id in active_ids],
                    "byproducts": list(leaving),
                    "rule_id": str(recovery.get("rule_id") or ""),
                    "version": str(recovery.get("rule_version") or ""),
                    "verified": bool(recovery.get("verified", True)),
                    "raw": {
                        "derived_from": "recovery_summary",
                        "precursor_ids": precursors,
                        "leaving_species": [
                            {"species_id": species_id, "stoichiometry": amount}
                            for species_id, amount in leaving
                        ],
                    },
                },
            )
    return normalized


def _active_species_ids(candidates: Mapping[str, Any]) -> list[str]:
    assignments = candidates.get("role_assignments")
    if isinstance(assignments, Mapping):
        active = assignments.get("active_species")
        if isinstance(active, (list, tuple)) and active:
            return [str(item) for item in active if str(item).strip()]
    return [
        str(item.get("species_id"))
        for item in candidates.get("candidates") or []
        if isinstance(item, Mapping) and str(item.get("role")) == "active_species"
    ]


def classify_recovery_step(step: Mapping[str, Any], core_active_ids: set[str]) -> str:
    """Classify a recovery step: ``activation``, ``degradation`` or ``other``."""

    text = str(step.get("step_type") or "").lower()
    products = {species_id for species_id, _ in step.get("products") or []}
    if any(token in text for token in _DEGRADATION_STEP_TOKENS):
        return "degradation"
    if any(token in text for token in _ACTIVATION_STEP_TOKENS):
        return "activation"
    if products & core_active_ids:
        return "activation"
    return "other"


def _is_water(species: Mapping[str, Any] | None) -> bool:
    if not isinstance(species, Mapping):
        return False
    return str(species.get("formula") or "").strip() == "H2O"


def species_index(
    core: Mapping[str, Any], candidates: Mapping[str, Any] | None
) -> dict[str, dict[str, Any]]:
    """``species_id -> species payload`` over core species plus candidates."""

    index: dict[str, dict[str, Any]] = {}
    for species in core.get("species") or []:
        if isinstance(species, Mapping) and species.get("species_id"):
            index[str(species["species_id"])] = dict(species)
    if isinstance(candidates, Mapping):
        for species in candidates.get("candidates") or []:
            if not isinstance(species, Mapping) or not species.get("species_id"):
                continue
            species_id = str(species["species_id"])
            index.setdefault(species_id, dict(species))
    return index


def _sum_element_counts(
    refs: Sequence[tuple[str, int]], index: Mapping[str, Mapping[str, Any]]
) -> dict[str, int] | None:
    total: dict[str, int] = {}
    for species_id, stoichiometry in refs:
        species = index.get(str(species_id))
        if not isinstance(species, Mapping):
            return None
        try:
            counts = molecule.species_element_counts(species)
        except (ValueError, KeyError, contracts.ContractError):
            return None
        for element, amount in counts.items():
            total[element] = total.get(element, 0) + int(amount) * int(stoichiometry)
    return total


def conservation_check(
    reactants: Sequence[tuple[str, int]],
    products: Sequence[tuple[str, int]],
    index: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Element-conservation evidence for an explicit channel."""

    left = _sum_element_counts(reactants, index)
    right = _sum_element_counts(products, index)
    if left is None or right is None:
        return {
            "checked": False,
            "passes": None,
            "reactant_counts": left,
            "product_counts": right,
        }
    return {
        "checked": True,
        "passes": left == right,
        "reactant_counts": left,
        "product_counts": right,
    }


def _diagnostic(code: str, message: str, *, severity: str = "warning", scope: str = "dissipation", **evidence: Any) -> dict[str, Any]:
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


# ---------------------------------------------------------------------------
# Edge factories
# ---------------------------------------------------------------------------


def _side(refs: Sequence[tuple[str, int]]) -> list[dict[str, Any]]:
    return [
        {"species_id": str(species_id), "stoichiometry": int(stoichiometry)}
        for species_id, stoichiometry in refs
    ]


def _edge(
    *,
    channel: Mapping[str, Any],
    rule_document: Mapping[str, Any],
    kind: str,
    reactants: Sequence[tuple[str, int]],
    products: Sequence[tuple[str, int]],
    trigger_details: Mapping[str, Any],
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    loss_type = str(channel["loss_type"])
    return models.dissipation_edge(
        edge_id=f"de_{loss_type.lower()}",
        stage=int(channel["stage"]),
        loss_type=loss_type,
        kind=kind,
        reactants=_side(reactants),
        products=_side(products),
        trigger={
            "rule_id": str(rule_document.get("rule_id", "")),
            "version": str(rule_document.get("version", "")),
            "channel_id": str(channel["channel_id"]),
            **dict(trigger_details),
        },
        evidence=dict(evidence),
        descriptor_slots=[str(item) for item in channel["descriptor_slots"]],
        compute_class=str(channel["compute_class"]),
        details={
            "channel_confidence": str(channel["confidence"]),
            "evidence_requirement": str(channel["evidence_requirement"]),
        },
    )


# ---------------------------------------------------------------------------
# Public tool
# ---------------------------------------------------------------------------


def enumerate_dissipation(
    core_graph: Mapping[str, Any],
    inspection: Mapping[str, Any] | None = None,
    species_candidates: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Enumerate first-order peripheral dissipation channels.

    Returns a validated ``dissipation_spec.v1`` payload whose
    ``core_graph_hash`` is exactly the input core graph's chemistry hash.
    """

    core = dict(core_graph)
    models.validate_core_graph(core)
    candidates = dict(species_candidates) if isinstance(species_candidates, Mapping) else None
    inspect_payload = dict(inspection) if isinstance(inspection, Mapping) else None

    diagnostics: list[dict[str, Any]] = []
    documents = load_dissipation_rules()
    channels = channels_by_loss(documents)
    if not channels:
        diagnostics.append(
            _diagnostic(
                DIAG_RULES_MISSING,
                "no kind: dissipation rule pack was found; peripheral channels are not enumerated",
                severity="error",
            )
        )
        payload = models.DissipationSpec(
            spec_id="",
            core_graph_hash=str(core["core_graph_hash"]),
            status="REVIEW_REQUIRED",
            edges=(),
            masks={
                "direct_activation_closes_generation_loss": str(core["activation_mode"])
                == "DIRECT",
                "one_count_per_loss": True,
                "active_stages": [],
                "stage_loss_types": {"1": [], "2": [], "3": []},
            },
            diagnostics=tuple(_sorted_diagnostics(diagnostics)),
            coverage={
                "complete": False,
                "stages": {"1": False, "2": False, "3": False},
                "loss_types": [],
                "unknown_processes": ["dissipation_rule_pack_missing"],
            },
            rules=(),
        ).to_dict()
        models.validate_dissipation(payload)
        return payload

    rule_document = documents[0]
    index = species_index(core, candidates)
    core_species = [
        dict(item) for item in core.get("species") or [] if isinstance(item, Mapping)
    ]
    core_active_ids = {
        str(item["species_id"])
        for item in core_species
        if str(item.get("role")) == "active_species"
    }
    core_reactant_ids = sorted(
        {
            str(item["species_id"])
            for item in core_species
            if str(item.get("role")) in ("active_species", "dipolarophile")
        }
    )
    core_product_ids = [
        str(item["species_id"])
        for item in core_species
        if str(item.get("role")) == "product"
    ]
    activation_mode = str(core.get("activation_mode") or "DIRECT")
    direct_mask = activation_mode == "DIRECT"
    steps = recovery_steps(candidates)
    classified = [
        (step, classify_recovery_step(step, core_active_ids)) for step in steps
    ]
    activation_steps = sorted(
        (step for step, kind in classified if kind == "activation"),
        key=lambda item: str(item["step_id"]),
    )
    degradation_steps = sorted(
        (step for step, kind in classified if kind == "degradation"),
        key=lambda item: str(item["step_id"]),
    )

    edges: list[dict[str, Any]] = []
    edges_by_loss: dict[str, dict[str, Any]] = {}
    unknown_processes: list[str] = []

    def add_edge(loss_type: str, edge: dict[str, Any]) -> None:
        if loss_type in edges_by_loss:
            raise contracts.ContractError(
                f"loss type {loss_type!r} was enumerated more than once "
                "(the one-count-per-loss mask forbids this)"
            )
        edges_by_loss[loss_type] = edge
        edges.append(edge)

    # -- stage 1: only when a precursor route is present ---------------------
    if direct_mask:
        if activation_steps or degradation_steps:
            diagnostics.append(
                _diagnostic(
                    DIAG_RECOVERY_IGNORED,
                    "species candidates carry a precursor route but the core graph is "
                    "DIRECT; generation-loss channels are masked",
                    severity="info",
                    step_ids=[str(step["step_id"]) for step in steps],
                )
            )
    elif not activation_steps:
        if steps:
            diagnostics.append(
                _diagnostic(
                    DIAG_RECOVERY_INCOMPLETE,
                    "precursor route has no classified activation step; "
                    "generation-loss channel stays unenumerated",
                    severity="warning",
                    activation_mode=activation_mode,
                )
            )
            unknown_processes.append("precursor_activation_route")
        else:
            diagnostics.append(
                _diagnostic(
                    DIAG_RECOVERY_INCOMPLETE,
                    f"{activation_mode} activation declared but no recovery steps were supplied; "
                    "generation-loss channel stays unenumerated",
                    severity="warning",
                    activation_mode=activation_mode,
                )
            )
            unknown_processes.append("precursor_activation_route")
    else:
        route_incomplete = len(activation_steps) > 1
        if route_incomplete:
            unknown_processes.append("multiple_activation_steps")
        step = activation_steps[0]
        reactants = list(step["reactants"])
        products = list(step["products"]) + list(step["byproducts"])
        conservation = conservation_check(reactants, products, index)
        water_present = any(_is_water(index.get(species_id)) for species_id, _ in products)
        if activation_mode == "CONDENSATION" and products and not water_present:
            diagnostics.append(
                _diagnostic(
                    DIAG_RECOVERY_INCOMPLETE,
                    "CONDENSATION generation step does not list the water byproduct; "
                    "the generation-loss edge stays hypothetical",
                    severity="warning",
                    step_id=str(step["step_id"]),
                )
            )
            route_incomplete = True
        if conservation.get("checked") and not conservation.get("passes"):
            diagnostics.append(
                _diagnostic(
                    DIAG_CONSERVATION_FAILED,
                    "generation step stoichiometry does not conserve elements; "
                    "explicit edge refused",
                    severity="warning",
                    step_id=str(step["step_id"]),
                    conservation=conservation,
                )
            )
            unknown_processes.append("generation_conservation")
        if not route_incomplete and conservation.get("checked") and conservation.get("passes"):
            add_edge(
                "GENERATION_LOSS",
                _edge(
                    channel=channels["GENERATION_LOSS"],
                    rule_document=rule_document,
                    kind="EXPLICIT_EDGE",
                    reactants=reactants,
                    products=products,
                    trigger_details={
                        "activation_mode": activation_mode,
                        "step_id": str(step["step_id"]),
                        "step_type": str(step["step_type"]),
                        "recovery_rule_id": str(step.get("rule_id") or ""),
                        "recovery_rule_version": str(step.get("version") or ""),
                    },
                    evidence={
                        "state": "confirmed",
                        "verified": True,
                        "structural": True,
                        "conservation": conservation,
                        "requirement": str(channels["GENERATION_LOSS"]["evidence_requirement"]),
                    },
                ),
            )
        else:
            add_edge(
                "GENERATION_LOSS",
                _edge(
                    channel=channels["GENERATION_LOSS"],
                    rule_document=rule_document,
                    kind="HYPOTHETICAL_EDGE",
                    reactants=reactants,
                    products=products,
                    trigger_details={
                        "activation_mode": activation_mode,
                        "step_id": str(step["step_id"]),
                        "step_type": str(step["step_type"]),
                    },
                    evidence={
                        "state": "pending",
                        "verified": False,
                        "structural": True,
                        "conservation": conservation,
                        "requirement": str(channels["GENERATION_LOSS"]["evidence_requirement"]),
                        "pending_evidence": ["balanced activation stoichiometry"],
                    },
                ),
            )

        # precursor degradation: explicit only with a balanced degradation step
        precursor_ids = sorted(
            {
                species_id
                for species_id, _ in _activation_precursors(activation_steps, core_reactant_ids)
            }
        )
        if not precursor_ids:
            for species in (candidates or {}).get("candidates") or []:
                if isinstance(species, Mapping) and str(species.get("role")) == "precursor":
                    precursor_ids.append(str(species["species_id"]))
            precursor_ids = sorted(set(precursor_ids))
        if degradation_steps:
            degrade = degradation_steps[0]
            degrade_reactants = list(degrade["reactants"])
            degrade_products = list(degrade["products"]) + list(degrade["byproducts"])
            degrade_conservation = conservation_check(
                degrade_reactants, degrade_products, index
            )
            if degrade_conservation.get("checked") and degrade_conservation.get("passes"):
                add_edge(
                    "PRECURSOR_DEGRADATION",
                    _edge(
                        channel=channels["PRECURSOR_DEGRADATION"],
                        rule_document=rule_document,
                        kind="EXPLICIT_EDGE",
                        reactants=degrade_reactants,
                        products=degrade_products,
                        trigger_details={
                            "activation_mode": activation_mode,
                            "step_id": str(degrade["step_id"]),
                            "step_type": str(degrade["step_type"]),
                        },
                        evidence={
                            "state": "confirmed",
                            "verified": True,
                            "structural": True,
                            "conservation": degrade_conservation,
                            "requirement": str(
                                channels["PRECURSOR_DEGRADATION"]["evidence_requirement"]
                            ),
                        },
                    ),
                )
            else:
                diagnostics.append(
                    _diagnostic(
                        DIAG_CONSERVATION_FAILED,
                        "precursor-degradation step does not conserve elements; "
                        "explicit edge refused",
                        severity="warning",
                        step_id=str(degrade["step_id"]),
                        conservation=degrade_conservation,
                    )
                )
                unknown_processes.append("precursor_degradation_conservation")
                if precursor_ids:
                    add_edge(
                        "PRECURSOR_DEGRADATION",
                        _hypothetical_precursor_degradation(
                            channels["PRECURSOR_DEGRADATION"],
                            rule_document,
                            precursor_ids,
                            "confirmed degradation step failed the conservation check",
                        ),
                    )
        elif precursor_ids:
            add_edge(
                "PRECURSOR_DEGRADATION",
                _hypothetical_precursor_degradation(
                    channels["PRECURSOR_DEGRADATION"],
                    rule_document,
                    precursor_ids,
                    "precursor present; no characterized degradation step",
                ),
            )

    # -- stage 2: hypothetical concurrent losses ----------------------------
    stage2_structural: dict[str, bool] = {
        "ACTIVE_SPECIES_LOSS": _water_or_protic(
            index, candidates, inspect_payload
        ),
        "NON_CORE_COMPETITION": _alternative_dipolarophile(
            candidates, core_reactant_ids
        ),
    }
    if core_active_ids:
        add_edge(
            "ACTIVE_SPECIES_LOSS",
            _edge(
                channel=channels["ACTIVE_SPECIES_LOSS"],
                rule_document=rule_document,
                kind="HYPOTHETICAL_EDGE",
                reactants=[(species_id, 1) for species_id in sorted(core_active_ids)],
                products=[],
                trigger_details={
                    "activation_mode": activation_mode,
                    "structural_evidence": stage2_structural["ACTIVE_SPECIES_LOSS"],
                },
                evidence={
                    "state": "pending",
                    "verified": False,
                    "structural": stage2_structural["ACTIVE_SPECIES_LOSS"],
                    "conservation": {"checked": False, "passes": None},
                    "requirement": str(
                        channels["ACTIVE_SPECIES_LOSS"]["evidence_requirement"]
                    ),
                    "pending_evidence": ["characterized active-species loss product"],
                },
            ),
        )
    else:
        diagnostics.append(
            _diagnostic(
                DIAG_UNKNOWN_PROCESS,
                "core graph has no active_species; ACTIVE_SPECIES_LOSS is not enumerable",
                severity="warning",
            )
        )
        unknown_processes.append("active_species_missing")
    add_edge(
        "NON_CORE_COMPETITION",
        _edge(
            channel=channels["NON_CORE_COMPETITION"],
            rule_document=rule_document,
            kind="HYPOTHETICAL_EDGE",
            reactants=[(species_id, 1) for species_id in core_reactant_ids],
            products=[],
            trigger_details={
                "activation_mode": activation_mode,
                "structural_evidence": stage2_structural["NON_CORE_COMPETITION"],
            },
            evidence={
                "state": "pending",
                "verified": False,
                "structural": stage2_structural["NON_CORE_COMPETITION"],
                "conservation": {"checked": False, "passes": None},
                "requirement": str(
                    channels["NON_CORE_COMPETITION"]["evidence_requirement"]
                ),
                "pending_evidence": ["enumerated competing adduct"],
            },
        ),
    )

    # -- stage 3: effective channels ---------------------------------------
    if core_product_ids:
        add_edge(
            "PRODUCT_DEGRADATION",
            _edge(
                channel=channels["PRODUCT_DEGRADATION"],
                rule_document=rule_document,
                kind="EFFECTIVE_CHANNEL",
                reactants=[(species_id, 1) for species_id in core_product_ids],
                products=[],
                trigger_details={
                    "activation_mode": activation_mode,
                    "structural_evidence": True,
                },
                evidence={
                    "state": "effective",
                    "verified": False,
                    "structural": False,
                    "conservation": {"checked": False, "passes": None},
                    "requirement": str(
                        channels["PRODUCT_DEGRADATION"]["evidence_requirement"]
                    ),
                },
            ),
        )
        add_edge(
            "REVERSE_PROCESS",
            _edge(
                channel=channels["REVERSE_PROCESS"],
                rule_document=rule_document,
                kind="EFFECTIVE_CHANNEL",
                reactants=[(species_id, 1) for species_id in core_product_ids],
                products=[(species_id, 1) for species_id in core_reactant_ids],
                trigger_details={
                    "activation_mode": activation_mode,
                    "structural_evidence": True,
                },
                evidence={
                    "state": "effective",
                    "verified": False,
                    "structural": False,
                    "conservation": {"checked": False, "passes": None},
                    "requirement": str(channels["REVERSE_PROCESS"]["evidence_requirement"]),
                },
            ),
        )
    else:
        diagnostics.append(
            _diagnostic(
                DIAG_UNKNOWN_PROCESS,
                "core graph has no product; stage-3 effective channels are not enumerable",
                severity="warning",
            )
        )
        unknown_processes.append("core_product_missing")

    if not bool(core.get("coverage", {}).get("complete", True)):
        diagnostics.append(
            _diagnostic(
                DIAG_UNKNOWN_PROCESS,
                "core graph coverage is incomplete; peripheral coverage cannot be complete",
                severity="warning",
                core_coverage=dict(core.get("coverage") or {}),
            )
        )
        unknown_processes.append("core_coverage_incomplete")

    stage_loss_types = {
        str(stage): sorted(
            {
                str(edge["loss_type"])
                for edge in edges
                if int(edge["stage"]) == stage
            }
        )
        for stage in sorted(models.DISSIPATION_STAGES)
    }
    active_stages = [stage for stage, values in stage_loss_types.items() if values]
    masked_stages = [stage for stage, values in stage_loss_types.items() if not values]
    masks = {
        "direct_activation_closes_generation_loss": direct_mask,
        "one_count_per_loss": True,
        "active_stages": [int(stage) for stage in active_stages],
        "stage_loss_types": stage_loss_types,
        "masked_stages": [int(stage) for stage in masked_stages],
    }
    if direct_mask:
        masks["mask_reasons"] = {
            "1": "direct activation closes generation loss",
        }
    complete = not unknown_processes
    status = "READY" if complete else "REVIEW_REQUIRED"
    coverage = {
        "complete": complete,
        "stages": {
            str(stage): bool(stage_loss_types[str(stage)])
            for stage in sorted(models.DISSIPATION_STAGES)
        },
        "loss_types": sorted(str(edge["loss_type"]) for edge in edges),
        "unknown_processes": sorted(set(unknown_processes)),
        "activation_mode": activation_mode,
    }
    payload = models.DissipationSpec(
        spec_id="",
        core_graph_hash=str(core["core_graph_hash"]),
        status=status,
        edges=tuple(edges),
        masks=masks,
        diagnostics=tuple(_sorted_diagnostics(diagnostics)),
        coverage=coverage,
        rules=tuple(rule_references(documents)),
    ).to_dict()
    models.validate_dissipation(payload)
    return payload


def _hypothetical_precursor_degradation(
    channel: Mapping[str, Any],
    rule_document: Mapping[str, Any],
    precursor_ids: Sequence[str],
    reason: str,
) -> dict[str, Any]:
    return _edge(
        channel=channel,
        rule_document=rule_document,
        kind="HYPOTHETICAL_EDGE",
        reactants=[(species_id, 1) for species_id in precursor_ids],
        products=[],
        trigger_details={"structural_evidence": True},
        evidence={
            "state": "pending",
            "verified": False,
            "structural": True,
            "conservation": {"checked": False, "passes": None},
            "requirement": str(channel["evidence_requirement"]),
            "pending_evidence": [reason],
        },
    )


def _activation_precursors(
    activation_steps: Sequence[Mapping[str, Any]], core_reactant_ids: Sequence[str]
) -> list[tuple[str, int]]:
    core = set(core_reactant_ids)
    refs: list[tuple[str, int]] = []
    for step in activation_steps:
        for species_id, stoichiometry in step.get("reactants") or []:
            if species_id not in core:
                refs.append((str(species_id), int(stoichiometry)))
    return refs


def _water_or_protic(
    index: Mapping[str, Mapping[str, Any]],
    candidates: Mapping[str, Any] | None,
    inspection: Mapping[str, Any] | None,
) -> bool:
    for species in index.values():
        if _is_water(species):
            return True
    if isinstance(inspection, Mapping):
        for component in inspection.get("components") or []:
            if _is_water(component):
                return True
        roles = inspection.get("roles")
        if isinstance(roles, Mapping) and roles.get("solvent"):
            return True
    if isinstance(candidates, Mapping):
        recovery = candidates.get("recovery")
        conditions = recovery.get("conditions") if isinstance(recovery, Mapping) else None
        if isinstance(conditions, Mapping):
            solvent = str(conditions.get("solvent") or "").lower()
            if "water" in solvent or solvent in ("h2o", "aqueous"):
                return True
    return False


def _alternative_dipolarophile(
    candidates: Mapping[str, Any] | None, core_reactant_ids: Sequence[str]
) -> bool:
    if not isinstance(candidates, Mapping):
        return False
    core = set(core_reactant_ids)
    for species in candidates.get("candidates") or []:
        if not isinstance(species, Mapping):
            continue
        if str(species.get("role")) == "dipolarophile" and str(
            species.get("species_id")
        ) not in core:
            return True
    return bool(candidates.get("alternatives"))


__all__ = [
    "EVIDENCE_STATE_BY_KIND",
    "KNOWN_TRIGGERS",
    "PERIPHERAL_ROLES",
    "conservation_check",
    "channels_by_loss",
    "enumerate_dissipation",
    "load_dissipation_rules",
    "recovery_steps",
    "rule_references",
    "rules_directory",
    "species_index",
    "validate_dissipation_rule_content",
    "validate_dissipation_rule_document",
]
