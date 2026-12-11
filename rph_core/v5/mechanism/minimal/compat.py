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
* The projected graph carries the rule-B2 ``derivation`` block
  ``{research_mode, input_digest}`` (``source_reaction_id`` for EXPLAIN).  When
  the caller does not supply it (``run_record`` supplies the record's own
  derivation), a deterministic fallback is derived from the graph source block.
* The projected graph carries the top-level ``mechanism_review_status``
  (decision D-013).  It is always ``machine_candidate`` in round 3; the
  per-pathway/step ``review_status`` stays ``approved`` so
  ``planning.obligations`` keeps its approved steps (risk R7).
* Every projected elementary step carries the optional ``stoichiometry`` list of
  decision D-023, derived from its reactants/products (positive coefficients, the
  side implied by the participant list; repeated participants counted, species
  listed on both sides cancelled and omitted) so that RPH-F can compute
  ``Delta E = sum(products nu E) - sum(reactants nu E)``.  A step whose
  participants cannot be turned into positive coefficients omits the field
  instead of guessing.
* A per-step ``standard_state`` declaration (decision D-022) is projected from
  two explicit sources and never inferred: the upstream minimal step itself and
  the ``provenance.standard_states`` carrier of the ``rph_p_record`` (D-051,
  written by the E -> P builder).  A record declaration is attached to the
  projected step with the same ``step_id``; a forward declaration for a step this
  projection does not contain is skipped.  An absent declaration leaves the field
  out (RPH-F then reports ``standard_state_undeclared`` for rule-A5 comparisons).
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models

logger = logging.getLogger(__name__)

#: Fields a caller-supplied derivation block may carry (rule B2).
_DERIVATION_KEYS = ("research_mode", "input_digest", "source_reaction_id")


def _step_stoichiometry(step: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Derive the per-step ``[{species_id, nu}]`` coefficients (decision D-023).

    ``nu`` is the positive stoichiometric coefficient of the species in the
    elementary step; the side (reactant vs product) is implied by the step's
    ``reactants``/``products`` lists, exactly the convention
    ``rph_features.profile`` implements when it forms
    ``Delta E = sum(products nu E) - sum(reactants nu E)`` (D-023).  Repeated
    occurrences are counted as coefficients; a species listed on both sides
    cancels and is omitted (the F contract forbids zero coefficients).  The
    result is sorted by ``species_id`` so the projection stays byte-deterministic.
    """

    reactant_counts: dict[str, int] = {}
    product_counts: dict[str, int] = {}
    for raw in step.get("reactants") or []:
        species_id = str(raw)
        reactant_counts[species_id] = reactant_counts.get(species_id, 0) + 1
    for raw in step.get("products") or []:
        species_id = str(raw)
        product_counts[species_id] = product_counts.get(species_id, 0) + 1
    coefficients: dict[str, int] = {}
    for species_id, count in product_counts.items():
        if species_id not in reactant_counts:
            coefficients[species_id] = count
    for species_id, count in reactant_counts.items():
        if species_id not in product_counts:
            coefficients[species_id] = count
    return [
        {"species_id": species_id, "nu": nu}
        for species_id, nu in sorted(coefficients.items())
        if nu > 0
    ]


def _normalized_standard_state(
    declared: Any, *, label: str
) -> dict[str, Any]:
    """Validate and normalize one D-022 ``standard_state`` declaration.

    The declared values are passed through unchanged (only whitespace around
    ``state``/``declared_by`` is stripped) and the field order is fixed so the
    projected graph is byte-deterministic.  A malformed declaration is a contract
    error, never silently dropped.
    """

    contracts.validate_standard_state_declaration(declared, label=label)
    block: dict[str, Any] = {"state": str(declared["state"]).strip()}
    if declared.get("concentration_molar") is not None:
        block["concentration_molar"] = declared["concentration_molar"]
    if declared.get("declared_by") is not None:
        block["declared_by"] = str(declared["declared_by"]).strip()
    return block


def _step_standard_state(step: Mapping[str, Any]) -> dict[str, Any] | None:
    """Normalize the *declared* per-step standard state of the minimal step.

    ``None`` means the upstream graph declares nothing: the field is omitted (no
    inference).
    """

    declared = step.get("standard_state")
    if declared is None:
        return None
    return _normalized_standard_state(
        declared, label=f"step {str(step.get('step_id') or '')!r}.standard_state"
    )


def _record_standard_states(record: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Read the D-051 step declarations carried by a P record (R3-2c carrier).

    The E -> P builder stores ``record["provenance"]["standard_states"]`` as a
    ``{forward_step_id: {state, concentration_molar?, declared_by?}}`` mapping.
    Only declared entries are returned (an absent/empty block means "nothing
    declared", never inference); every declaration is shape-checked with the
    frozen contract validator.
    """

    if record is None:
        return {}
    contracts.require_mapping(record, "record")
    provenance = record.get("provenance")
    if not isinstance(provenance, Mapping):
        return {}
    raw = provenance.get("standard_states")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise contracts.ContractError(
            "record.provenance.standard_states must be an object mapping step ids "
            "to standard-state declarations"
        )
    declarations: dict[str, dict[str, Any]] = {}
    for raw_step_id in sorted(raw, key=lambda item: str(item)):
        step_id = str(raw_step_id or "").strip()
        if not step_id:
            raise contracts.ContractError(
                "record.provenance.standard_states keys must be non-empty step ids"
            )
        declarations[step_id] = _normalized_standard_state(
            raw[raw_step_id], label=f"record.provenance.standard_states[{step_id!r}]"
        )
    return declarations


def _apply_record_standard_states(
    projected_steps: list[dict[str, Any]], record: Mapping[str, Any] | None
) -> None:
    """Attach the record-carried D-051 declarations to the projected steps.

    A declaration is attached only to the step whose ``step_id`` it names; a
    forward declaration for a step this projection does not contain (stale
    revision / other graph) is skipped with a warning instead of inventing a step.
    A declaration that contradicts an already-declared minimal-step standard state
    is a contract error.
    """

    declarations = _record_standard_states(record)
    if not declarations:
        return
    steps_by_id = {str(step["step_id"]): step for step in projected_steps}
    for step_id, declaration in declarations.items():
        step = steps_by_id.get(step_id)
        if step is None:
            logger.warning(
                "record standard_state declaration for unknown step %s is not attached "
                "(the projection has no such step)",
                step_id,
            )
            continue
        existing = step.get("standard_state")
        if existing is not None and existing != declaration:
            raise contracts.ContractError(
                f"step {step_id!r} declares conflicting standard states: "
                f"{existing!r} (graph) vs {declaration!r} (record)"
            )
        step["standard_state"] = declaration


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
    # Identity null semantics (design section 6.5): never collapse an undeclared
    # charge/spin into 0/1 -- the projection carries the null forward so the
    # planning layer and the rule-A4 dispatch gate can see it.
    charge = species.get("charge")
    multiplicity = species.get("multiplicity")
    charge = None if charge is None else int(charge)
    multiplicity = None if multiplicity is None else int(multiplicity)
    return {
        "species_id": str(species["species_id"]),
        "role": str(species["role"]),
        "smiles": smiles,
        "mapped_smiles": mapped or "",
        "canonical_smiles": smiles,
        "formula": str(species.get("formula") or ""),
        "charge": charge,
        "multiplicity": multiplicity,
        "stereo_defined": bool(species.get("stereo_defined")),
        "identity_hash": models.species_identity_hash(
            smiles,
            charge,
            multiplicity,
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
    """Project one minimal elementary step (D-022/D-023 optional fields included)."""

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
    payload: dict[str, Any] = {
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
    stoichiometry = _step_stoichiometry(step)
    if stoichiometry:
        payload["stoichiometry"] = stoichiometry
    standard_state = _step_standard_state(step)
    if standard_state is not None:
        payload["standard_state"] = standard_state
    return payload


def _fallback_input_digest(core: Mapping[str, Any], research_mode: str) -> str:
    """Deterministic input digest used when the caller supplies no derivation.

    Manual projections (tests, ``scripts/v5/rph_p_minimal_smoke.py``) only have
    the graph; ``run_record`` always supplies the record's own derivation, which
    is the authoritative value.  The fallback never reads timestamps or run ids,
    so it stays deterministic (risk R8).
    """

    source = dict(core.get("source") or {})
    payload = {
        "research_mode": research_mode,
        "source": source,
        "core_graph_hash": str(core.get("core_graph_hash") or ""),
    }
    return "sha256:" + contracts.hash_json(payload)


def _derivation_block(
    core: Mapping[str, Any], derivation: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Return the rule-B2 ``derivation`` block of the projected graph."""

    if derivation is not None:
        contracts.require_mapping(derivation, "derivation")
        unknown = sorted(set(derivation) - set(_DERIVATION_KEYS))
        if unknown:
            raise contracts.ContractError(f"derivation has unknown fields {unknown}")
        research_mode = str(derivation.get("research_mode") or "")
        if research_mode not in models.MODES:
            raise contracts.ContractError(
                f"derivation.research_mode must be one of {list(models.MODES)}, "
                f"got {research_mode!r}"
            )
        core_mode = str(core.get("mode") or "")
        if core_mode and core_mode != research_mode:
            raise contracts.ContractError(
                f"derivation.research_mode {research_mode!r} does not match the "
                f"graph mode {core_mode!r}"
            )
        input_digest = derivation.get("input_digest")
        if not isinstance(input_digest, str) or not input_digest.strip():
            raise contracts.ContractError(
                "derivation.input_digest must be a non-empty string"
            )
        source_reaction_id = derivation.get("source_reaction_id")
        if source_reaction_id is not None and not isinstance(source_reaction_id, str):
            raise contracts.ContractError(
                "derivation.source_reaction_id must be a string when present"
            )
        block: dict[str, Any] = {
            "research_mode": research_mode,
            "input_digest": input_digest.strip(),
        }
        if research_mode == "explain":
            if source_reaction_id is None:
                raise contracts.ContractError(
                    "an explain derivation must carry source_reaction_id (rule B2)"
                )
            block["source_reaction_id"] = source_reaction_id
        return block
    research_mode = str(core.get("mode") or "predict")
    if research_mode not in models.MODES:
        raise contracts.ContractError(
            f"graph mode must be one of {list(models.MODES)}, got {research_mode!r}"
        )
    block = {
        "research_mode": research_mode,
        "input_digest": _fallback_input_digest(core, research_mode),
    }
    if research_mode == "explain":
        block["source_reaction_id"] = str((core.get("source") or {}).get("reaction_id") or "")
    return block


def project_reaction_graph(
    graph: Mapping[str, Any],
    *,
    derivation: Mapping[str, Any] | None = None,
    record: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project a READY minimal core/completed graph to ``reaction_graph.v1``.

    ``derivation`` is the optional rule-B2 ``{research_mode, input_digest}``
    block (``source_reaction_id`` for EXPLAIN); when omitted a deterministic
    fallback derived from the graph source is written instead.

    ``record`` is the optional ``rph_p_record`` whose
    ``provenance.standard_states`` declarations (D-051, the R3-2c carrier) are
    attached to the projected steps by ``step_id``.  An absent declaration leaves
    the step without a ``standard_state`` (nothing is inferred); a malformed one
    raises :class:`rph_core.v5.contracts.ContractError`.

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

    # D-051: attach the step standard-state declarations carried by the P record
    # (R3-2c carrier).  No declaration -> the field is simply absent; the shape is
    # re-validated with the frozen contract helper.  This must happen before the
    # content hash so the declaration is covered by it.
    _apply_record_standard_states(projected_steps, record)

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
    # Rule B2 derivation + D-013 mechanism review status.  Both are derived from
    # the run inputs only (no timestamps/run ids) so the projection is byte
    # deterministic (risk R8).  Pathway/step ``review_status`` stays "approved".
    legacy["derivation"] = _derivation_block(core, derivation)
    legacy["mechanism_review_status"] = models.DEFAULT_MECHANISM_REVIEW_STATUS
    legacy["content_hash"] = contracts.content_hash(legacy)
    contracts.validate_reaction_graph(legacy)
    return legacy


__all__ = ["project_reaction_graph"]
