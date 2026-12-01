"""Feature extraction orchestration: ``extract_features``.

The extractor is deliberately *read-only*: it consumes a compiled
``reaction_graph.v1.json`` plus a ``qc_asset.v1.json`` index, resolves every F1
--F4 feature with explicit ``missing`` reasons, and returns three long/tidy
pandas frames.  It never imports or calls a QC executor, so re-extracting
already-computed assets always costs ``qc_calls == 0``.

Nothing here reads experimental temperatures, populations, Gibbs corrections or
measured values; those belong to Agent T.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import pandas as pd

from rph_core.v5 import contracts

from rph_features import charge, conformal, pairs, paths, sources, specs

logger = logging.getLogger(__name__)

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok


@dataclass
class ExtractionContext:
    """Shared read-only state for one extraction run."""

    graph: Mapping[str, Any]
    specs: Mapping[str, Any]
    assets: sources.AssetContext
    profile_id: str
    reference_method: str | None
    reference_level: str
    manifest_validation: dict[str, dict[str, Any]] = field(default_factory=dict)
    manifest_seen: set[str] = field(default_factory=set)
    f3_evidence: dict[str, dict[str, Any]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Row construction
# ---------------------------------------------------------------------------


def _rows_for(
    table: str,
    base: Mapping[str, Any],
    results: Mapping[str, specs.FeatureValue],
    *,
    feature_version: str,
    profile_id: str,
    default_level: str,
) -> list[dict[str, Any]]:
    """Materialize contract-ordered long rows for one entity."""

    columns = contracts.FEATURE_TABLE_COLUMNS[table]
    rows: list[dict[str, Any]] = []
    for definition in specs.feature_defs(table):
        feature_id = definition["feature_id"]
        value = results.get(feature_id)
        if value is None:
            value = _MISSING("not_computed", level=default_level)
        specs.validate_feature(value, definition["unit"])
        row: dict[str, Any] = {column: None for column in columns}
        row.update(base)
        row.update(
            {
                "feature_version": feature_version,
                "profile_id": profile_id,
                "level": value.level,
                "feature_family": definition["family"],
                "feature_id": feature_id,
                "value": value.value,
                "unit": definition["unit"],
                "status": value.status,
                "source_asset_ids": list(value.source_asset_ids),
                "reason": value.reason,
            }
        )
        rows.append({column: row[column] for column in columns})
    return rows


# ---------------------------------------------------------------------------
# F1 electronic structure
# ---------------------------------------------------------------------------


def _candidate_assets(
    ctx: ExtractionContext,
    assets: Sequence[Mapping[str, Any]],
    expected_multiplicity: int,
) -> tuple[list[Mapping[str, Any]], str | None]:
    """Return F1 candidate assets and the reason when none can be used.

    The F1 channel fixes atom identity, method, unit and spin channel: assets
    whose recorded multiplicity disagrees with the graph species are excluded
    so values from different spin surfaces are never mixed.
    """

    usable = [asset for asset in assets if sources.asset_is_usable(asset)]
    if not assets:
        return [], "no_asset"
    if not usable:
        return [], "asset_not_usable"
    reference = ctx.reference_method
    if reference is None:
        method_candidates = usable
    else:
        matching = [
            asset
            for asset in usable
            if sources.asset_energy_method(asset) == reference
        ]
        wildcard = [
            asset for asset in usable if sources.asset_energy_method(asset) is None
        ]
        method_candidates = matching or wildcard
        if not method_candidates:
            return [], "method_mismatch"
    enforce_spin = bool(
        sources.as_mapping(ctx.specs.get("F1")).get("enforce_spin_channel", True)
    )
    if enforce_spin:
        consistent = [
            asset
            for asset in method_candidates
            if sources.asset_multiplicity(asset) in (None, expected_multiplicity)
        ]
        if not consistent:
            return [], "spin_channel_mismatch"
        return consistent, None
    return method_candidates, None


def _f1_features(
    ctx: ExtractionContext,
    species: Mapping[str, Any],
) -> dict[str, specs.FeatureValue]:
    """Compute the F1 electronic-structure features for one species."""

    species_id = str(species.get("species_id") or "")
    assets = sources.assets_for_species(ctx.assets, species_id)
    expected_multiplicity = int(species.get("multiplicity") or 1)
    candidates, unavailable_reason = _candidate_assets(
        ctx, assets, expected_multiplicity
    )
    level_hint = ctx.reference_level
    results: dict[str, specs.FeatureValue] = {}

    def no_data(reason: str) -> dict[str, specs.FeatureValue]:
        for definition in specs.feature_defs("species"):
            if definition["family"] == "F1":
                results.setdefault(
                    definition["feature_id"],
                    _MISSING(reason, level=level_hint),
                )
        return results

    if not candidates:
        return no_data(unavailable_reason or "no_asset")

    # --- HOMO / LUMO / gap -------------------------------------------
    homo_value: specs.FeatureValue | None = None
    lumo_value: specs.FeatureValue | None = None
    for asset in candidates:
        homo, lumo, orbital_source = charge.resolve_orbitals(ctx.assets, asset)
        if homo is None and lumo is None:
            continue
        method = sources.asset_energy_method(asset)
        level = sources.asset_level(asset)
        source_ids = (sources.asset_id(asset),)
        if homo is not None and homo_value is None:
            homo_value = _OK(homo, level=level, method=method, source_asset_ids=source_ids)
        if lumo is not None and lumo_value is None:
            lumo_value = _OK(lumo, level=level, method=method, source_asset_ids=source_ids)
        if homo_value is not None and lumo_value is not None:
            break
    if homo_value is not None:
        results["F1.homo_hartree"] = homo_value
    else:
        results["F1.homo_hartree"] = _MISSING("missing_homo_lumo", level=level_hint)
    if lumo_value is not None:
        results["F1.lumo_hartree"] = lumo_value
    else:
        results["F1.lumo_hartree"] = _MISSING("missing_homo_lumo", level=level_hint)
    if homo_value is not None and lumo_value is not None:
        results["F1.homo_lumo_gap_hartree"] = _OK(
            float(lumo_value.value) - float(homo_value.value),
            level=lumo_value.level,
            method=lumo_value.method,
            source_asset_ids=tuple(
                sorted(set(homo_value.source_asset_ids) | set(lumo_value.source_asset_ids))
            ),
        )
    else:
        results["F1.homo_lumo_gap_hartree"] = _MISSING(
            "missing_homo_lumo", level=level_hint
        )

    # --- reaction-center charge --------------------------------------
    center_atoms = sources.resolve_species_center_atoms(ctx.assets, species, assets)
    if not center_atoms:
        results["F1.center_charge_e"] = _MISSING(
            "no_reaction_center_definition", level=level_hint
        )
    else:
        charge_value: specs.FeatureValue | None = None
        priority = list(sources.as_mapping(ctx.specs.get("F1")).get("charge_priority") or ())
        for asset in candidates:
            charges, model, _source_path = charge.resolve_charges(
                ctx.assets, asset, priority
            )
            if not charges:
                continue
            total = charge.sum_center_charge(charges, center_atoms)
            if total is None:
                continue
            charge_value = _OK(
                total,
                level=sources.asset_level(asset),
                method=sources.asset_energy_method(asset),
                charge_model=model,
                source_asset_ids=(sources.asset_id(asset),),
            )
            break
        if charge_value is not None:
            results["F1.center_charge_e"] = charge_value
        else:
            results["F1.center_charge_e"] = _MISSING(
                "missing_charge_output", level=level_hint
            )

    # --- reaction-center bond order ----------------------------------
    center_bonds = sources.resolve_species_center_bonds(ctx.assets, species, assets)
    if not center_bonds:
        results["F1.center_bond_order"] = _MISSING(
            "no_reaction_center_definition", level=level_hint
        )
    else:
        bond_value: specs.FeatureValue | None = None
        inspected: list[str] = []
        priority = list(
            sources.as_mapping(ctx.specs.get("F1")).get("bond_order_priority") or ()
        )
        for asset in candidates:
            inspected.append(sources.asset_id(asset))
            orders, model, _source_path = charge.resolve_bond_orders(
                ctx.assets, asset, priority
            )
            if not orders:
                continue
            mean = charge.mean_bond_order(orders, center_bonds)
            if mean is None:
                continue
            bond_value = _OK(
                mean,
                level=sources.asset_level(asset),
                method=sources.asset_energy_method(asset),
                source_asset_ids=(sources.asset_id(asset),),
                extra={"bond_order_model": model},
            )
            break
        if bond_value is not None:
            results["F1.center_bond_order"] = bond_value
        else:
            results["F1.center_bond_order"] = _MISSING(
                "missing_bond_order_output",
                level=level_hint,
                source_asset_ids=inspected,
            )

    for definition in specs.feature_defs("species"):
        if definition["family"] != "F1":
            continue
        results.setdefault(
            definition["feature_id"],
            _MISSING("not_computed", level=level_hint),
        )
    return results


# ---------------------------------------------------------------------------
# Missing summary / provenance
# ---------------------------------------------------------------------------


def _missing_summary(tables: Mapping[str, pd.DataFrame]) -> dict[str, Any]:
    total = 0
    missing = 0
    by_table: dict[str, dict[str, int]] = {}
    by_reason: dict[str, int] = {}
    by_feature: dict[str, int] = {}
    by_family: dict[str, int] = {}
    for name, frame in tables.items():
        table_total = int(len(frame))
        table_missing = int((frame["status"] == "missing").sum())
        total += table_total
        missing += table_missing
        by_table[name] = {
            "rows": table_total,
            "ok": table_total - table_missing,
            "missing": table_missing,
        }
        if table_missing:
            missing_frame = frame[frame["status"] == "missing"]
            for reason, count in missing_frame["reason"].fillna("not_computed").value_counts().items():
                key = str(reason)
                by_reason[key] = by_reason.get(key, 0) + int(count)
            for feature_id, count in missing_frame["feature_id"].value_counts().items():
                key = str(feature_id)
                by_feature[key] = by_feature.get(key, 0) + int(count)
            for family, count in missing_frame["feature_family"].value_counts().items():
                key = str(family)
                by_family[key] = by_family.get(key, 0) + int(count)
    return {
        "features_total": total,
        "ok_total": total - missing,
        "missing_total": missing,
        "by_table": by_table,
        "by_reason": dict(sorted(by_reason.items())),
        "by_feature": dict(sorted(by_feature.items())),
        "by_family": dict(sorted(by_family.items())),
    }


def _provenance(
    ctx: ExtractionContext,
    tables: Mapping[str, pd.DataFrame],
) -> dict[str, Any]:
    used_ids: set[str] = set()
    for name in tables:
        for values in tables[name]["source_asset_ids"]:
            if isinstance(values, (list, tuple)):
                used_ids.update(str(item) for item in values)
    source_assets: dict[str, Any] = {}
    for asset in ctx.assets.assets:
        identifier = sources.asset_id(asset)
        if not identifier:
            continue
        source_assets[identifier] = {
            "species_id": sources.asset_species_id(asset) or None,
            "step_id": sources.asset_step_id(asset) or None,
            "role": sources.asset_role(asset) or None,
            "level": sources.asset_level(asset),
            "job_type": sources.asset_job_type(asset) or None,
            "profile_id": sources.asset_profile_id(asset) or None,
            "method": sources.asset_energy_method(asset),
            "status": sources.asset_status(asset),
            "geometry_sha256": sources.asset_geometry_hash(asset) or None,
        }
    return {
        "reference_method": ctx.reference_method,
        "reference_level": ctx.reference_level,
        "profile_ids": list(ctx.assets.profile_ids),
        "asset_schema_version": ctx.assets.schema_version,
        "run_id": ctx.assets.run_id,
        "n_assets": len(ctx.assets.assets),
        "n_assets_used": len(used_ids),
        "pathways": {
            str(pathway.get("pathway_id") or ""): [
                str(step_id) for step_id in pathway.get("step_ids") or ()
            ]
            for pathway in sources.graph_pathways(ctx.graph)
        },
        "source_assets": source_assets,
        "manifest_validation": dict(sorted(ctx.manifest_validation.items())),
        "f3_evidence": dict(sorted(ctx.f3_evidence.items())),
        "f3_aggregation": {
            "F3.delta_e_barrier_kcal": "sum_of_step_barriers"
        },
        "f2_geometry_rule": dict(
            sources.as_mapping(ctx.specs.get("F2")).get("geometry_rule") or {}
        ),
        "f4_swap_ab": bool(sources.as_mapping(ctx.specs.get("F4")).get("swap_ab", False)),
        "f4_pairing": str(
            sources.as_mapping(ctx.specs.get("F4")).get("pair_by")
            or "reactant_chemical_identity"
        ),
        "f4_aggregation": {
            "F4.delta_delta_e_barrier_kcal": str(
                sources.as_mapping(ctx.specs.get("F4")).get("pathway_barrier_aggregation")
                or "sum_of_step_barriers"
            ),
            "F4.delta_delta_reaction_energy_kcal": str(
                sources.as_mapping(ctx.specs.get("F4")).get(
                    "pathway_reaction_energy_aggregation"
                )
                or "sum_of_step_reaction_energies"
            ),
        },
        "qc_calls": 0,
    }


# ---------------------------------------------------------------------------
# Public extraction entry point
# ---------------------------------------------------------------------------


def _require_graph(graph: Mapping[str, Any]) -> None:
    if not isinstance(graph, Mapping):
        raise contracts.ContractError("graph must be a JSON object")
    for key in ("species", "steps", "pathways"):
        value = graph.get(key)
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
            raise contracts.ContractError(f"graph.{key} must be a JSON array")


def extract_features(
    graph: Mapping[str, Any],
    asset_index: Mapping[str, Any] | Sequence[Any] | str | None,
    feature_specs: Mapping[str, Any] | None = None,
    *,
    work_dir: Any = None,
) -> dict[str, Any]:
    """Extract the F1--F4 feature bundle from a graph and a QC asset index.

    The function is strictly read-only and performs **zero** QC calls: all
    values come from structured asset fields (primary) or already-written QC
    files (optional enhancement).  Missing values are never fatal; they are
    reported as ``status="missing"`` rows with a ``reason``.
    """

    _require_graph(graph)
    specs_bundle = specs.resolve_feature_specs(feature_specs)
    asset_ctx = sources.normalize_asset_index(asset_index, work_dir=work_dir)
    reference_method = sources.as_mapping(specs_bundle.get("F1")).get("reference_method")
    if reference_method:
        reference_method = str(reference_method)
    else:
        reference_method = sources.infer_reference_method(asset_ctx)
    reference_level = sources.infer_reference_level(asset_ctx)
    ctx = ExtractionContext(
        graph=graph,
        specs=specs_bundle,
        assets=asset_ctx,
        profile_id=asset_ctx.profile_id,
        reference_method=reference_method,
        reference_level=reference_level,
    )
    feature_version = specs.feature_version_of(specs_bundle)
    default_level = str(specs_bundle.get("default_level") or specs.DEFAULT_LEVEL)

    species_rows: list[dict[str, Any]] = []
    for species in sources.graph_species(graph):
        species_id = str(species.get("species_id") or "")
        results = _f1_features(ctx, species)
        results.update(
            conformal.compute_conformer_features(
                asset_ctx, graph, species, specs_bundle
            )
        )
        species_rows.extend(
            _rows_for(
                "species",
                {"entity_id": species_id},
                results,
                feature_version=feature_version,
                profile_id=ctx.profile_id,
                default_level=default_level,
            )
        )

    steps_lookup = sources.step_by_id(graph)
    pathway_steps: dict[str, list[str]] = {}
    path_rows: list[dict[str, Any]] = []
    step_features: dict[tuple[str, str], Mapping[str, specs.FeatureValue]] = {}
    for pathway in sources.graph_pathways(graph):
        pathway_id = str(pathway.get("pathway_id") or "")
        ordered_steps = [
            str(step_id) for step_id in pathway.get("step_ids") or ()
        ]
        pathway_steps[pathway_id] = ordered_steps
        for step_index, step_id in enumerate(ordered_steps):
            step = steps_lookup.get(step_id)
            if step is None:
                logger.warning(
                    "pathway %s references unknown step %s; skipping", pathway_id, step_id
                )
                continue
            result = paths.compute_step_features(
                asset_ctx, graph, pathway, step, step_index, specs_bundle
            )
            step_features[(pathway_id, step_id)] = result.features
            _record_manifest(ctx, step_id, result.manifest)
            _record_step_evidence(ctx, step_id, result)
            path_rows.extend(
                _rows_for(
                    "path",
                    {
                        "entity_id": step_id,
                        "pathway_id": pathway_id,
                        "step_id": step_id,
                    },
                    result.features,
                    feature_version=feature_version,
                    profile_id=ctx.profile_id,
                    default_level=default_level,
                )
            )

    pair_rows: list[dict[str, Any]] = []
    for main_pathway, competitor_pathway in pairs.competition_pairs(graph, specs_bundle):
        main_id = str(main_pathway.get("pathway_id") or "")
        competitor_id = (
            str(competitor_pathway.get("pathway_id") or "")
            if competitor_pathway is not None
            else None
        )
        pair_result = pairs.compute_pair_features(
            main_pathway=main_pathway,
            competitor=competitor_pathway,
            pathway_steps=pathway_steps,
            step_features=step_features,
            specs_bundle=specs_bundle,
        )
        entity_id = main_id if competitor_id is None else f"{main_id}|{competitor_id}"
        base = {
            "entity_id": entity_id,
            "pathway_a": pair_result["pathway_a"],
            "pathway_b": pair_result["pathway_b"],
        }
        pair_rows.extend(
            _rows_for(
                "pair",
                base,
                pair_result["features"],
                feature_version=feature_version,
                profile_id=ctx.profile_id,
                default_level=default_level,
            )
        )

    tables = {
        "species": pd.DataFrame(
            species_rows, columns=list(contracts.SPECIES_FEATURE_COLUMNS)
        ),
        "path": pd.DataFrame(path_rows, columns=list(contracts.PATH_FEATURE_COLUMNS)),
        "pair": pd.DataFrame(pair_rows, columns=list(contracts.PAIR_FEATURE_COLUMNS)),
    }
    for name, frame in tables.items():
        _validate_frame(name, frame)

    bundle: dict[str, Any] = {
        "schema_version": contracts.SCHEMA_FEATURES_INDEX,
        "feature_version": feature_version,
        "profile_id": ctx.profile_id,
        "graph_id": str(graph.get("graph_id") or "") or None,
        "revision": graph.get("revision"),
        "tables": tables,
        "missing_summary": _missing_summary(tables),
        "qc_calls": 0,
        # Number of source assets that were fabricated without running QC.  A
        # non-zero value means the feature bundle must not be presented as a
        # computed result; consumers (T, reports) can gate on it.
        "synthetic_assets": sum(
            1 for asset in asset_ctx.assets if asset.get("synthetic") is True
        ),
        "feature_specs": specs_bundle,
        "provenance": _provenance(ctx, tables),
    }
    return bundle


def _record_manifest(
    ctx: ExtractionContext,
    step_id: str,
    gate: paths.ManifestGate,
) -> None:
    if step_id in ctx.manifest_seen:
        return
    ctx.manifest_seen.add(step_id)
    ctx.manifest_validation[step_id] = {
        "status": gate.status,
        "reason": gate.reason,
        "path": gate.path,
        "source_asset_id": gate.source_asset_id,
        "schema_version": gate.schema_version,
    }


def _record_step_evidence(
    ctx: ExtractionContext,
    step_id: str,
    result: paths.StepFeatureResult,
) -> None:
    """Record how F3 resolved its TS rather than hiding it in a column."""

    ctx.f3_evidence.setdefault(
        step_id,
        {
            "ts_source": result.ts_source,
            "ts_asset_ids": list(result.ts_asset_ids),
            "evidence_ok": result.evidence_ok,
            "manifest_status": result.manifest.status,
            "manifest_reason": result.manifest.reason,
        },
    )


def _validate_frame(name: str, frame: pd.DataFrame) -> None:
    expected = list(contracts.FEATURE_TABLE_COLUMNS[name])
    actual = [str(column) for column in frame.columns]
    if actual != expected:
        raise contracts.ContractError(
            f"{name} feature table columns {actual} do not match the contract {expected}"
        )
    if frame["status"].isna().any():
        raise contracts.ContractError(f"{name} feature table has a missing status value")
    missing_mask = frame["status"] == "missing"
    if frame.loc[missing_mask, "reason"].isna().any():
        raise contracts.ContractError(f"{name} feature table has missing rows without a reason")
    if frame.loc[missing_mask, "value"].notna().any():
        raise contracts.ContractError(f"{name} feature table has missing rows with a value")
    ok_mask = frame["status"] == "ok"
    if frame.loc[ok_mask, "value"].isna().any():
        raise contracts.ContractError(f"{name} feature table has ok rows without a value")
    if not frame.loc[ok_mask, "value"].apply(
        lambda value: isinstance(value, (int, float))
    ).all():
        raise contracts.ContractError(f"{name} feature table has non-numeric ok values")


__all__ = ["ExtractionContext", "extract_features"]
