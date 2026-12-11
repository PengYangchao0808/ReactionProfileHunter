"""Energy profile (design section 8.5) and ``energy_profile.v1``.

Relative energies are a *scientific calculation* and therefore belong to F, not
to the front end: ACP only renders the numbers.  The profile is built from the
elementary steps of ``reaction_graph.v1`` with

.. math:: \\Delta E = \\sum_i \\nu_i E_i

where the reference species and stoichiometry ``nu_i`` come from the *step*
(decision D-023) and the electronic energies come from rule-A5-usable assets
(real + integrity verified).

Hard rules implemented here:

* a step without ``stoichiometry`` cannot be summed -> ``stoichiometry_undeclared``
  (decision D-023);
* only single-molecule ``electronic_energy`` values with a common method, level
  and energy reference may be combined (rule A-4);
* a mono- vs bimolecular comparison requires a declared ``standard_state``
  convention (rule A-5, decision D-022) -> ``standard_state_undeclared``;
* the payload is deterministic: no timestamps, no run ids, sorted keys.

The artifact is a read-only projection (decision D-025): it is returned by
:func:`build_energy_profile` and written only on demand through
:func:`write_energy_profile`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.v5 import contracts

from rph_features import pairs, schema, sources, specs

logger = logging.getLogger(__name__)

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok

#: Energy kinds that may be combined in an energy profile (rule A-4).
PROFILE_ENERGY_KIND = "electronic_energy"


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


def step_stoichiometry(step: Mapping[str, Any]) -> tuple[dict[str, int] | None, str | None]:
    """Return ``({species_id: nu}, reason)`` for one elementary step (D-023)."""

    raw = step.get("stoichiometry")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None, "stoichiometry_undeclared"
    stoichiometry: dict[str, int] = {}
    for item in raw:
        if not isinstance(item, Mapping):
            return None, "stoichiometry_undeclared"
        species_id = str(item.get("species_id") or "").strip()
        nu = _int_or_none(item.get("nu"))
        if not species_id or nu is None or nu == 0:
            return None, "stoichiometry_undeclared"
        stoichiometry[species_id] = stoichiometry.get(species_id, 0) + nu
    if not stoichiometry:
        return None, "stoichiometry_undeclared"
    return stoichiometry, None


def _standard_state(step: Mapping[str, Any]) -> dict[str, Any] | None:
    declared = step.get("standard_state")
    if not isinstance(declared, Mapping):
        return None
    state = str(declared.get("state") or "").strip()
    if not state:
        return None
    normalized: dict[str, Any] = {"state": state}
    concentration = declared.get("concentration_molar")
    if concentration is not None:
        try:
            normalized["concentration_molar"] = float(concentration)
        except (TypeError, ValueError):
            pass
    if declared.get("declared_by") is not None:
        normalized["declared_by"] = str(declared["declared_by"])
    return normalized


def _signature_key(reference: sources.ReferenceResolution) -> tuple[Any, ...]:
    return (
        reference.method,
        reference.level,
        reference.energy_kind,
        reference.reference,
    )


def _mode_of_reference(
    ctx: sources.AssetContext, reference: sources.ReferenceResolution
) -> str:
    modes: list[str] = []
    for entry in (reference.entries or {}).values():
        asset = ctx.asset_by_id(entry[4])
        if asset is not None:
            modes.append(sources.asset_execution_mode(asset))
    return sources.aggregate_execution_mode(modes)


def _step_point(
    ctx: sources.AssetContext,
    step: Mapping[str, Any],
    *,
    pathway_id: str,
    step_index: int,
) -> dict[str, Any]:
    step_id = str(step.get("step_id") or "")
    reactants = [str(item) for item in step.get("reactants") or ()]
    products = [str(item) for item in step.get("products") or ()]
    stoichiometry, stoich_reason = step_stoichiometry(step)
    standard_state = _standard_state(step)
    point: dict[str, Any] = {
        "pathway_id": pathway_id,
        "step_id": step_id,
        "step_index": int(step_index),
        "reactants": reactants,
        "products": products,
        "stoichiometry": stoich_reason is None,
        "standard_state": standard_state,
        "delta_e_kcal": None,
        "reactant_energy_hartree": None,
        "product_energy_hartree": None,
        "status": "missing",
        "reason": None,
        "method": None,
        "level": None,
        "energy_kind": None,
        "reference": None,
        "execution_mode": "unknown",
        "derivation": None,
        "source_asset_ids": [],
    }
    if stoich_reason is not None:
        point["reason"] = stoich_reason
        return point
    referenced_ids = [*reactants, *products]
    reference = sources.resolve_reference_energies(ctx, referenced_ids)
    if not reference.ok:
        reason = reference.reason or "no_asset"
        if reason == "reference_mismatch":
            reason = "energy_reference_mismatch"
        point["reason"] = reason
        if reference.energy_kind:
            point["energy_kind"] = reference.energy_kind
        point["execution_mode"] = _mode_of_reference(ctx, reference)
        return point
    point.update(
        {
            "method": reference.method,
            "level": reference.level,
            "energy_kind": reference.energy_kind,
            "reference": reference.reference,
            "execution_mode": _mode_of_reference(ctx, reference),
            "source_asset_ids": list(reference.source_asset_ids()),
            "derivation": None,
        }
    )
    if reference.energy_kind != PROFILE_ENERGY_KIND:
        point["reason"] = "energy_kind_mismatch"
        return point
    reactant_total = 0.0
    product_total = 0.0
    missing_ids: list[str] = []
    for species_id, nu in stoichiometry.items():
        energy = reference.energy(species_id)
        if energy is None:
            missing_ids.append(species_id)
            continue
        side_total = nu * float(energy)
        if species_id in products:
            product_total += side_total
        if species_id in reactants:
            reactant_total += side_total
    # Every species with a stoichiometric coefficient must have a resolved
    # energy; a partial sum is never emitted.
    if missing_ids:
        point["reason"] = "missing_reaction_energy"
        return point
    if not any(species_id in products for species_id in stoichiometry):
        point["reason"] = "missing_product_energy"
        return point
    point["reactant_energy_hartree"] = reactant_total
    point["product_energy_hartree"] = product_total
    point["delta_e_kcal"] = (product_total - reactant_total) * HARTREE_TO_KCAL
    point["status"] = "ok"
    return point


def _pathway_signature(point: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        point.get("method"),
        point.get("level"),
        point.get("energy_kind"),
        point.get("reference"),
    )


def _pathway_summary(
    pathway: Mapping[str, Any],
    step_ids: Sequence[str],
    points_by_step: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    pathway_id = str(pathway.get("pathway_id") or "")
    points = [points_by_step.get(step_id) for step_id in step_ids]
    points = [point for point in points if point is not None]
    summary: dict[str, Any] = {
        "pathway_id": pathway_id,
        "kind": str(pathway.get("kind") or ""),
        "step_ids": list(step_ids),
        "status": "missing",
        "reason": None,
        "reference": None,
        "relative_energies_kcal": [],
        "cumulative_energies_kcal": [],
        "delta_e_kcal": None,
        "standard_state": None,
        "execution_mode": "unknown",
    }
    if not points:
        summary["reason"] = "no_step"
        return summary
    failed = [point for point in points if point.get("status") != "ok"]
    if failed:
        summary["reason"] = failed[0].get("reason") or "missing_reaction_energy"
        summary["execution_mode"] = sources.aggregate_execution_mode(
            point.get("execution_mode") for point in points
        )
        return summary
    signatures = {_pathway_signature(point) for point in points}
    if len(signatures) > 1:
        kinds = {point.get("energy_kind") for point in points}
        summary["reason"] = (
            "energy_kind_mismatch" if len(kinds) > 1 else "energy_reference_mismatch"
        )
        summary["execution_mode"] = sources.aggregate_execution_mode(
            point.get("execution_mode") for point in points
        )
        return summary
    standard_states = {str(point.get("standard_state") or "") for point in points}
    relative = [float(point["delta_e_kcal"]) for point in points]
    cumulative: list[float] = []
    running = 0.0
    for value in relative:
        running += value
        cumulative.append(running)
    summary.update(
        {
            "status": "ok",
            "reference": points[0].get("reference"),
            "relative_energies_kcal": relative,
            "cumulative_energies_kcal": cumulative,
            "delta_e_kcal": running,
            "standard_state": points[0].get("standard_state") if len(standard_states) == 1 else None,
            "execution_mode": sources.aggregate_execution_mode(
                point.get("execution_mode") for point in points
            ),
            "method": points[0].get("method"),
            "level": points[0].get("level"),
            "energy_kind": points[0].get("energy_kind"),
        }
    )
    return summary


def build_energy_profile(
    graph: Mapping[str, Any],
    ctx: sources.AssetContext,
    specs_bundle: Mapping[str, Any] | None = None,
    *,
    feature_version: str | None = None,
) -> dict[str, Any]:
    """Build the deterministic ``energy_profile.v1`` projection of one graph."""

    specs_bundle = specs_bundle or specs.default_feature_specs()
    version = feature_version or specs.feature_version_of(specs_bundle)
    steps_lookup = sources.step_by_id(graph)
    points: list[dict[str, Any]] = []
    points_by_step: dict[str, dict[str, Any]] = {}
    pathway_steps: dict[str, list[str]] = {}
    pathways: list[dict[str, Any]] = []
    for pathway in sources.graph_pathways(graph):
        pathway_id = str(pathway.get("pathway_id") or "")
        step_ids = [str(step_id) for step_id in pathway.get("step_ids") or ()]
        pathway_steps[pathway_id] = step_ids
        for step_index, step_id in enumerate(step_ids):
            step = steps_lookup.get(step_id)
            if step is None:
                logger.warning("pathway %s references unknown step %s", pathway_id, step_id)
                continue
            point = _step_point(
                ctx, step, pathway_id=pathway_id, step_index=step_index
            )
            point["derivation"] = sources.graph_derivation_mode(graph)
            points.append(point)
            points_by_step.setdefault(step_id, point)
        pathways.append(_pathway_summary(pathway, step_ids, points_by_step))

    comparison_context = pairs.pathway_comparison_context(graph, pathway_steps)
    comparisons: list[dict[str, Any]] = []
    for main_pathway, competitor_pathway in pairs.competition_pairs(graph, specs_bundle):
        if competitor_pathway is None:
            continue
        main_id = str(main_pathway.get("pathway_id") or "")
        competitor_id = str(competitor_pathway.get("pathway_id") or "")
        main_context = comparison_context.get(main_id) or {}
        competitor_context = comparison_context.get(competitor_id) or {}
        main_summary = next(
            (item for item in pathways if item["pathway_id"] == main_id), None
        )
        competitor_summary = next(
            (item for item in pathways if item["pathway_id"] == competitor_id), None
        )
        comparison: dict[str, Any] = {
            "pathway_a": main_id,
            "pathway_b": competitor_id,
            "molecularity_a": main_context.get("molecularity"),
            "molecularity_b": competitor_context.get("molecularity"),
            "standard_state_a": bool(main_context.get("standard_state_declared")),
            "standard_state_b": bool(competitor_context.get("standard_state_declared")),
            "delta_delta_e_kcal": None,
            "status": "missing",
            "reason": None,
        }
        if (
            comparison["molecularity_a"] is not None
            and comparison["molecularity_b"] is not None
            and int(comparison["molecularity_a"]) != int(comparison["molecularity_b"])
            and not (
                comparison["standard_state_a"] and comparison["standard_state_b"]
            )
        ):
            comparison["reason"] = "standard_state_undeclared"
            comparisons.append(comparison)
            continue
        if main_summary is None or competitor_summary is None:
            comparison["reason"] = "no_pathway"
            comparisons.append(comparison)
            continue
        if main_summary.get("status") != "ok" or competitor_summary.get("status") != "ok":
            comparison["reason"] = (
                (main_summary.get("reason") if main_summary.get("status") != "ok" else None)
                or competitor_summary.get("reason")
                or "missing_reaction_energy"
            )
            comparisons.append(comparison)
            continue
        if main_summary.get("reference") != competitor_summary.get("reference") or (
            main_summary.get("method"),
            main_summary.get("level"),
            main_summary.get("energy_kind"),
        ) != (
            competitor_summary.get("method"),
            competitor_summary.get("level"),
            competitor_summary.get("energy_kind"),
        ):
            kinds = {main_summary.get("energy_kind"), competitor_summary.get("energy_kind")}
            comparison["reason"] = (
                "energy_kind_mismatch" if len(kinds) > 1 else "energy_reference_mismatch"
            )
            comparisons.append(comparison)
            continue
        comparison["delta_delta_e_kcal"] = float(main_summary["delta_e_kcal"]) - float(
            competitor_summary["delta_e_kcal"]
        )
        comparison["status"] = "ok"
        comparisons.append(comparison)
    comparisons.sort(key=lambda item: (item["pathway_a"], item["pathway_b"]))
    pathways.sort(key=lambda item: item["pathway_id"])

    references = {
        point.get("reference")
        for point in points
        if point.get("status") == "ok"
    }
    signatures = {
        _pathway_signature(point) for point in points if point.get("status") == "ok"
    }
    reference_block: dict[str, Any] | None = None
    if len(signatures) == 1:
        method, level, energy_kind, reference = next(iter(signatures))
        reference_block = {
            "method": method,
            "level": level,
            "energy_kind": energy_kind,
            "reference": reference,
        }
    payload: dict[str, Any] = {
        "schema_version": schema.SCHEMA_ENERGY_PROFILE,
        "graph_id": str(graph.get("graph_id") or "") or None,
        "feature_version": version,
        "reference": reference_block,
        "references_seen": sorted(str(item) for item in references if item),
        "derivation": dict(sources.graph_derivation(graph) or {}),
        "execution_modes": sources.summarize_execution_modes(ctx.assets),
        "points": points,
        "pathways": pathways,
        "comparisons": comparisons,
        "deterministic": True,
    }
    schema.validate_energy_profile(payload)
    return payload


def write_energy_profile(payload: Mapping[str, Any], out_dir: Path) -> Path:
    """Write ``energy_profile.v1.json`` (on-demand read projection, D-025)."""

    schema.validate_energy_profile(payload)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    path = out_path / schema.FILE_ENERGY_PROFILE
    contracts.write_json(path, payload)
    return path


__all__ = [
    "PROFILE_ENERGY_KIND",
    "build_energy_profile",
    "step_stoichiometry",
    "write_energy_profile",
]
