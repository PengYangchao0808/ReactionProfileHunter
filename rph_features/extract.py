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
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

import pandas as pd

from rph_core.v5 import contracts

from rph_features import charge, conformal, pairs, paths, schema, sources, specs

logger = logging.getLogger(__name__)

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok

#: Frozen default registry used to validate every materialized row (design 8.1).
_REGISTRY = specs.feature_registry()


@dataclass
class ExtractionContext:
    """Shared read-only state for one extraction run."""

    graph: Mapping[str, Any]
    specs: Mapping[str, Any]
    assets: sources.AssetContext
    profile_id: str
    reference_method: str | None
    reference_level: str
    derivation: Mapping[str, Any] | None = None
    manifest_validation: dict[str, dict[str, Any]] = field(default_factory=dict)
    manifest_seen: set[str] = field(default_factory=set)
    f3_evidence: dict[str, dict[str, Any]] = field(default_factory=dict)
    f2_ensembles: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def derivation_mode(self) -> str | None:
        mode = sources.graph_derivation_mode(self.graph)
        return mode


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
    derivation: str | None = None,
) -> list[dict[str, Any]]:
    """Materialize contract-ordered long rows for one entity."""

    columns = schema.feature_columns(table)
    rows: list[dict[str, Any]] = []
    for definition in specs.feature_defs(table):
        feature_id = definition["feature_id"]
        value = results.get(feature_id)
        if value is None:
            value = _MISSING("not_computed", level=default_level)
        specs.validate_feature(value, definition["unit"])
        row_level = value.level
        row_derivation = value.derivation if value.derivation is not None else derivation
        _REGISTRY.validate_row(
            table,
            feature_id,
            unit=definition["unit"],
            status=value.status,
            reason=value.reason,
            source_asset_ids=value.source_asset_ids,
        )
        row: dict[str, Any] = {column: None for column in columns}
        row.update(base)
        row.update(
            {
                "feature_version": feature_version,
                "profile_id": profile_id,
                "level": row_level,
                "feature_family": definition["family"],
                "feature_id": feature_id,
                "value": value.value,
                "unit": definition["unit"],
                "status": value.status,
                "source_asset_ids": list(value.source_asset_ids),
                "reason": value.reason,
                "execution_mode": value.execution_mode,
                "derivation": row_derivation,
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

    Rule A5: only assets that pass :func:`rph_features.sources.asset_feature_usable`
    (done, real, integrity-verified, engine-reported) may back an F1 value.  When
    none passes, the most informative gate reason is returned instead of a
    generic ``asset_not_usable``.

    The F1 channel fixes atom identity, method, unit and spin channel: assets
    whose recorded multiplicity disagrees with the graph species are excluded so
    values from different spin surfaces are never mixed.
    """

    if not assets:
        return [], "no_asset"
    usable = [asset for asset in assets if sources.asset_feature_usable(ctx.assets, asset)]
    if not usable:
        return [], sources.first_gate_reason(ctx.assets, assets) or "asset_not_usable"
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


def _derived_center_declaration(
    ctx: ExtractionContext,
    species: Mapping[str, Any],
) -> tuple[tuple[int, ...] | None, tuple[tuple[int, int], ...] | None, str | None]:
    """Derive the reaction centre from the step's bond edits in the species' space.

    ``resolve_species_center_atoms``/``_bonds`` only read *declared* atom/pair
    lists, so a graph that declares its chemistry as bond edits (the normal V5
    output) leaves F1's charge/bond-order features reporting
    ``no_reaction_center_definition`` even though the reaction centre is fully
    defined.  Resolving the edits through the species' own mapped-SMILES index
    space gives the same indices a conformer or optimised geometry uses.

    Returns ``(atoms, pairs, reason)`` where ``reason`` is only set when nothing
    could be derived.
    """

    species_id = str(species.get("species_id") or "")
    if not species_id:
        return None, None, "no_reaction_center_definition"
    graph = ctx.graph if isinstance(ctx.graph, Mapping) else {}
    reason: str | None = "no_reaction_center_definition"
    for step in sources.graph_steps(graph):
        reactants = {str(item) for item in step.get("reactants") or ()}
        products = {str(item) for item in step.get("products") or ()}
        if species_id not in reactants and species_id not in products:
            continue
        pairs, step_reason = sources.species_forming_pairs_status(species, step)
        if pairs:
            atoms = tuple(sorted({int(atom) for pair in pairs for atom in pair}))
            return atoms, pairs, None
        if step_reason:
            reason = step_reason
    return None, None, reason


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
    derivation = ctx.derivation_mode
    usable_assets = [
        asset for asset in assets if sources.asset_feature_usable(ctx.assets, asset)
    ]
    mode_hint = sources.aggregate_execution_mode(
        sources.asset_execution_mode(asset)
        for asset in (usable_assets or assets)
    )

    def value_mode(asset: Mapping[str, Any] | None = None) -> str:
        if asset is None:
            return mode_hint
        return sources.aggregate_execution_mode(
            [sources.asset_execution_mode(asset), mode_hint]
        )

    def no_data(reason: str) -> dict[str, specs.FeatureValue]:
        for definition in specs.feature_defs("species"):
            if definition["family"] == "F1":
                results.setdefault(
                    definition["feature_id"],
                    _MISSING(
                        reason,
                        level=level_hint,
                        execution_mode=mode_hint,
                        derivation=derivation,
                    ),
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
            homo_value = _OK(
                homo,
                level=level,
                method=method,
                source_asset_ids=source_ids,
                execution_mode=value_mode(asset),
                derivation=derivation,
            )
        if lumo is not None and lumo_value is None:
            lumo_value = _OK(
                lumo,
                level=level,
                method=method,
                source_asset_ids=source_ids,
                execution_mode=value_mode(asset),
                derivation=derivation,
            )
        if homo_value is not None and lumo_value is not None:
            break
    if homo_value is not None:
        results["F1.homo_hartree"] = homo_value
    else:
        results["F1.homo_hartree"] = _MISSING(
            "missing_homo_lumo",
            level=level_hint,
            execution_mode=mode_hint,
            derivation=derivation,
        )
    if lumo_value is not None:
        results["F1.lumo_hartree"] = lumo_value
    else:
        results["F1.lumo_hartree"] = _MISSING(
            "missing_homo_lumo",
            level=level_hint,
            execution_mode=mode_hint,
            derivation=derivation,
        )
    if homo_value is not None and lumo_value is not None:
        results["F1.homo_lumo_gap_hartree"] = _OK(
            float(lumo_value.value) - float(homo_value.value),
            level=lumo_value.level,
            method=lumo_value.method,
            source_asset_ids=tuple(
                sorted(set(homo_value.source_asset_ids) | set(lumo_value.source_asset_ids))
            ),
            execution_mode=mode_hint,
            derivation=derivation,
        )
    else:
        results["F1.homo_lumo_gap_hartree"] = _MISSING(
            "missing_homo_lumo",
            level=level_hint,
            execution_mode=mode_hint,
            derivation=derivation,
        )

    # --- reaction-center charge --------------------------------------
    center_atoms = sources.resolve_species_center_atoms(ctx.assets, species, assets)
    derived_atoms: tuple[int, ...] | None = None
    derived_bonds: tuple[tuple[int, int], ...] | None = None
    derived_reason: str | None = None
    if not center_atoms:
        derived_atoms, derived_bonds, derived_reason = _derived_center_declaration(
            ctx, species
        )
        center_atoms = derived_atoms
    if not center_atoms:
        results["F1.center_charge_e"] = _MISSING(
            derived_reason or "no_reaction_center_definition",
            level=level_hint,
            execution_mode=mode_hint,
            derivation=derivation,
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
                execution_mode=value_mode(asset),
                derivation=derivation,
            )
            break
        if charge_value is not None:
            results["F1.center_charge_e"] = charge_value
        else:
            results["F1.center_charge_e"] = _MISSING(
                "missing_charge_output",
                level=level_hint,
                execution_mode=mode_hint,
                derivation=derivation,
            )

    # --- reaction-center bond order ----------------------------------
    center_bonds = sources.resolve_species_center_bonds(ctx.assets, species, assets)
    if not center_bonds and derived_bonds:
        center_bonds = derived_bonds
    if not center_bonds:
        results["F1.center_bond_order"] = _MISSING(
            derived_reason or "no_reaction_center_definition",
            level=level_hint,
            execution_mode=mode_hint,
            derivation=derivation,
        )
    else:
        bond_value: specs.FeatureValue | None = None
        inspected: list[str] = []
        saw_bond_order_table = False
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
            saw_bond_order_table = True
            mean = charge.mean_bond_order(orders, center_bonds)
            if mean is None:
                continue
            bond_value = _OK(
                mean,
                level=sources.asset_level(asset),
                method=sources.asset_energy_method(asset),
                source_asset_ids=(sources.asset_id(asset),),
                execution_mode=value_mode(asset),
                derivation=derivation,
                extra={"bond_order_model": model},
            )
            break
        if bond_value is not None:
            results["F1.center_bond_order"] = bond_value
        else:
            # A table exists but the declared centre pair is not bonded in this
            # species (e.g. the forming bonds of a reactant).  That is a
            # chemical fact, not a missing output, and the reason must say so.
            reason = (
                "reaction_center_bond_absent_in_species"
                if saw_bond_order_table
                else "missing_bond_order_output"
            )
            results["F1.center_bond_order"] = _MISSING(
                reason,
                level=level_hint,
                source_asset_ids=inspected,
                execution_mode=mode_hint,
                derivation=derivation,
            )

    for definition in specs.feature_defs("species"):
        if definition["family"] != "F1":
            continue
        results.setdefault(
            definition["feature_id"],
            _MISSING(
                "not_computed",
                level=level_hint,
                execution_mode=mode_hint,
                derivation=derivation,
            ),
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
        integrity_status, integrity_detail = sources.asset_integrity_status(
            ctx.assets, asset
        )
        gate_reason = sources.feature_gate_reason(ctx.assets, asset)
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
            # --- round 3 (rule A5/A6/A8, design 8.4, D-026) ----------------
            "execution_mode": sources.asset_execution_mode(asset),
            "observed_engine_version": sources.asset_observed_engine_version(asset),
            "integrity_status": integrity_status,
            "integrity_source": integrity_detail.get("source"),
            "integrity_ok": integrity_status == sources.INTEGRITY_VERIFIED,
            "energy_kind": sources.asset_energy_kind(asset),
            "ensemble_scope": sources.asset_ensemble_scope(asset),
            "derivation": sources.asset_derivation_mode(asset),
            "feature_usable": gate_reason is None,
            "gate_reason": gate_reason,
        }
    execution_modes = sources.summarize_execution_modes(ctx.assets.assets)
    return {
        "reference_method": ctx.reference_method,
        "reference_level": ctx.reference_level,
        "profile_ids": list(ctx.assets.profile_ids),
        "asset_schema_version": ctx.assets.schema_version,
        "run_id": ctx.assets.run_id,
        "n_assets": len(ctx.assets.assets),
        "n_assets_used": len(used_ids),
        "execution_modes": execution_modes,
        "derivation": dict(ctx.derivation or {}),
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
        "f2_conformer_ensembles": dict(sorted(ctx.f2_ensembles.items())),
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
# Asset index merging (repeatable ``--assets``)
# ---------------------------------------------------------------------------

#: Marker used for ``run_id`` when several merged payloads carry none.
MERGED_RUN_ID = "merged:qc_assets"


def merge_asset_payloads(
    payloads: Sequence[Mapping[str, Any]],
    *,
    source_dirs: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """Merge several ``qc_asset.v1.json`` payloads into one asset index.

    F is routinely handed one asset file per fidelity level (L2 assets plus the
    L4 CREST assets), so the payloads must be merged *without* flattening away
    which run directory each asset came from:

    * ``assets`` becomes the ordered union of every payload's assets (a
      duplicate ``asset_id`` is kept once, first occurrence wins);
    * each asset keeps its own ``level`` and ``profile_id`` untouched;
    * ``profile_ids`` is the ordered unique union of the payload and asset
      profile ids, so provenance never hides the mixed-fidelity bundle;
    * ``run_id`` is the first non-empty payload run id (or
      :data:`MERGED_RUN_ID`);
    * ``asset_work_dirs`` records ``asset_id -> source directory`` so the
      declared ensemble artifacts still resolve when the files live in
      different run directories.

    A payload that declares no ``assets`` key is treated as an empty index.
    """

    if not payloads:
        raise contracts.ContractError("at least one qc asset index payload is required")
    directories = list(source_dirs or ())
    ordered_profile_ids: list[str] = []
    run_ids: list[str] = []
    schema_versions: list[str] = []
    graph_ids: list[str] = []
    levels: list[str] = []
    created: list[str] = []
    units: dict[str, Any] = {}
    assets: list[Mapping[str, Any]] = []
    asset_work_dirs: dict[str, str] = {}
    seen_assets: set[str] = set()
    integrity: dict[str, Mapping[str, Any]] = {}
    derivations: list[Mapping[str, Any]] = []

    def _remember_profile(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in ordered_profile_ids:
            ordered_profile_ids.append(text)

    for index, payload in enumerate(payloads):
        if not isinstance(payload, Mapping):
            raise contracts.ContractError(
                f"asset index payload[{index}] must be a JSON object"
            )
        entries = payload.get("assets") or ()
        if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
            raise contracts.ContractError(
                f"asset index payload[{index}].assets must be a JSON array"
            )
        _remember_profile(payload.get("profile_id"))
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise contracts.ContractError(
                    f"asset index payload[{index}].assets entries must be JSON objects"
                )
            asset = dict(entry)
            identifier = sources.asset_id(asset)
            if identifier and identifier in seen_assets:
                logger.warning(
                    "merging asset index payloads: dropping duplicate asset_id %s", identifier
                )
                continue
            if identifier:
                seen_assets.add(identifier)
                if index < len(directories) and directories[index]:
                    asset_work_dirs[identifier] = str(Path(directories[index]))
            _remember_profile(asset.get("profile_id"))
            assets.append(asset)
        for key, bucket in (
            ("run_id", run_ids),
            ("schema_version", schema_versions),
            ("graph_id", graph_ids),
            ("level", levels),
            ("created_utc", created),
        ):
            value = str(payload.get(key) or "").strip()
            if value:
                bucket.append(value)
        for key, value in sources.as_mapping(payload.get("units")).items():
            units.setdefault(str(key), value)
        # Rule A7 evidence travels with the merged index so the A5 gate keeps
        # seeing it when F is handed one asset file per fidelity level.
        for asset_id, entry in sources._normalize_integrity(payload.get("integrity")).items():
            integrity.setdefault(asset_id, entry)
        derivation = payload.get("derivation")
        if isinstance(derivation, Mapping):
            derivations.append(derivation)

    modes = {
        str((derivation or {}).get("research_mode") or "")
        for derivation in derivations
        if derivation
    } - {""}
    if len(modes) > 1:
        raise contracts.ContractError(
            "cannot merge asset index files with different research derivations: "
            + ", ".join(sorted(modes))
        )

    if len(set(schema_versions)) > 1:
        raise contracts.ContractError(
            "cannot merge asset index files with different schema versions: "
            + ", ".join(sorted(set(schema_versions)))
        )
    if len(set(graph_ids)) > 1:
        raise contracts.ContractError(
            "cannot merge asset index files that describe different graphs: "
            + ", ".join(sorted(set(graph_ids)))
        )

    if len(ordered_profile_ids) == 1:
        profile_id = ordered_profile_ids[0]
    else:
        profile_id = "+".join(ordered_profile_ids) or "unprofiled"
    unique_levels = sorted(set(levels))
    merged: dict[str, Any] = {
        "schema_version": schema_versions[0] if schema_versions else contracts.SCHEMA_QC_ASSET,
        "run_id": run_ids[0] if run_ids else MERGED_RUN_ID,
        "profile_id": profile_id,
        "profile_ids": list(ordered_profile_ids),
        "units": units,
        "assets": assets,
    }
    if len(unique_levels) == 1:
        merged["level"] = unique_levels[0]
    if graph_ids:
        merged["graph_id"] = graph_ids[0]
    if created:
        merged["created_utc"] = max(created)
    if asset_work_dirs:
        merged["asset_work_dirs"] = asset_work_dirs
    if integrity:
        merged["integrity"] = integrity
    if derivations:
        merged["derivation"] = dict(derivations[0])
    return merged


def _declared_profile_ids(asset_index: Any) -> tuple[str, ...]:
    """Return the ordered ``profile_ids`` declared by a merged payload."""

    if not isinstance(asset_index, Mapping):
        return ()
    raw = asset_index.get("profile_ids")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    ordered: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in ordered:
            ordered.append(text)
    return tuple(ordered)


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
    integrity: Any = None,
) -> dict[str, Any]:
    """Extract the F1--F4 feature bundle from a graph and a QC asset index.

    The function is strictly read-only and performs **zero** QC calls: all
    values come from structured asset fields (primary) or already-written QC
    files (optional enhancement).  Missing values are never fatal; they are
    reported as ``status="missing"`` rows with a ``reason``.

    ``integrity`` optionally supplies the rule-A7 ``integrity_report.v1``
    evidence (payload, ``asset_id -> entry`` mapping or JSON path).  Without it
    the A5 gate re-hashes the declared files of every real asset; dry-run /
    skeleton / legacy assets are refused before that check (D-015/D-016).
    """

    _require_graph(graph)
    specs_bundle = specs.resolve_feature_specs(feature_specs)
    asset_ctx = sources.normalize_asset_index(
        asset_index, work_dir=work_dir, integrity=integrity
    )
    declared_profile_ids = _declared_profile_ids(asset_index)
    if declared_profile_ids:
        # A merged bundle declares the ordered union; keep it as encountered
        # instead of the alphabetically sorted asset-level fallback.
        asset_ctx = replace(asset_ctx, profile_ids=declared_profile_ids)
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
        derivation=sources.graph_derivation(graph),
    )
    feature_version = specs.feature_version_of(specs_bundle)
    default_level = str(specs_bundle.get("default_level") or specs.DEFAULT_LEVEL)
    derivation_mode = ctx.derivation_mode

    species_rows: list[dict[str, Any]] = []
    for species in sources.graph_species(graph):
        species_id = str(species.get("species_id") or "")
        results = _f1_features(ctx, species)
        results.update(
            conformal.compute_conformer_features(
                asset_ctx,
                graph,
                species,
                specs_bundle,
                provenance=ctx.f2_ensembles,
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
                derivation=derivation_mode,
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
                    derivation=derivation_mode,
                )
            )

    comparison_context = pairs.pathway_comparison_context(graph, pathway_steps)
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
            pathway_context=comparison_context,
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
                derivation=derivation_mode,
            )
        )

    tables = {
        "species": pd.DataFrame(
            species_rows, columns=list(schema.feature_columns("species"))
        ),
        "path": pd.DataFrame(path_rows, columns=list(schema.feature_columns("path"))),
        "pair": pd.DataFrame(pair_rows, columns=list(schema.feature_columns("pair"))),
    }
    for name, frame in tables.items():
        _validate_frame(name, frame)

    execution_modes = sources.summarize_execution_modes(asset_ctx.assets)
    provenance = _provenance(ctx, tables)
    provenance_payload = _feature_provenance_payload(
        ctx, tables, provenance, feature_version
    )
    bundle: dict[str, Any] = {
        "schema_version": contracts.SCHEMA_FEATURES_INDEX,
        "feature_version": feature_version,
        "profile_id": ctx.profile_id,
        "graph_id": str(graph.get("graph_id") or "") or None,
        "revision": graph.get("revision"),
        "tables": tables,
        "missing_summary": _missing_summary(tables),
        "qc_calls": 0,
        # Execution-mode propagation (design section 8.4, D-015): the counts are
        # authoritative, ``synthetic_assets`` is the read-only derivation.
        "execution_modes": execution_modes,
        # Number of source assets that were fabricated without running QC.  A
        # non-zero value means the feature bundle must not be presented as a
        # computed result; consumers (T, reports) can gate on it.
        "synthetic_assets": int(execution_modes.get("synthetic_assets", 0)),
        "derivation": dict(ctx.derivation or {}),
        "features_execution_mode": execution_modes.get("overall", "unknown"),
        "feature_provenance": provenance_payload,
        "provenance_file": schema.FILE_FEATURE_PROVENANCE,
        "feature_specs": specs_bundle,
        "provenance": provenance,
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
            "execution_mode": result.execution_mode,
        },
    )


def _json_rows_for_provenance(frame: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in frame.to_dict(orient="records"):
        source_ids = record.get("source_asset_ids") or []
        if isinstance(source_ids, (str, bytes)):
            source_ids = [source_ids]
        rows.append(
            {
                "table": str(record.get("__table", "")),
                "entity_id": str(record.get("entity_id") or ""),
                "feature_id": str(record.get("feature_id") or ""),
                "execution_mode": str(record.get("execution_mode") or "unknown"),
                "derivation": None if record.get("derivation") in (None, "") else str(record.get("derivation")),
                "source_asset_ids": [str(item) for item in source_ids],
            }
        )
    return rows


def _feature_provenance_payload(
    ctx: ExtractionContext,
    tables: Mapping[str, pd.DataFrame],
    provenance: Mapping[str, Any],
    feature_version: str,
) -> dict[str, Any]:
    """Build the deterministic ``feature_provenance.v1`` payload (D-026).

    Every long-table row appears exactly once with its aggregated execution
    mode, research derivation and source-asset citations.  The payload carries
    no timestamps or run ids, so re-extracting the same inputs is byte-identical.
    """

    rows: list[dict[str, Any]] = []
    for table_name in ("species", "path", "pair"):
        frame = tables.get(table_name)
        if frame is None:
            continue
        for record in _json_rows_for_provenance(frame):
            record["table"] = table_name
            rows.append(record)
    rows.sort(key=lambda row: (row["table"], row["entity_id"], row["feature_id"]))
    execution_modes = sources.summarize_execution_modes(ctx.assets.assets)
    payload: dict[str, Any] = {
        "schema_version": schema.SCHEMA_FEATURE_PROVENANCE,
        "feature_version": feature_version,
        "graph_id": str(ctx.graph.get("graph_id") or "") or None,
        "derivation": dict(ctx.derivation or {}),
        "execution_modes": execution_modes,
        "reference_method": ctx.reference_method,
        "reference_level": ctx.reference_level,
        "profile_ids": list(ctx.assets.profile_ids),
        "n_assets": len(ctx.assets.assets),
        "source_assets": provenance.get("source_assets", {}),
        "rows": rows,
    }
    return payload


def _validate_frame(name: str, frame: pd.DataFrame) -> None:
    schema.validate_feature_table_columns(name, frame.columns)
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
    # Round-3 traceability columns: mode and derivation are always materialized.
    if frame["execution_mode"].isna().any():
        raise contracts.ContractError(f"{name} feature table has rows without execution_mode")
    invalid_modes = set(frame["execution_mode"].astype(str)) - {
        "real",
        "dry_run",
        "skeleton",
        "mixed",
        "unknown",
    }
    if invalid_modes:
        raise contracts.ContractError(
            f"{name} feature table has unknown execution_mode values: {sorted(invalid_modes)}"
        )
    invalid_derivations = set(frame["derivation"].dropna().astype(str)) - {
        "predict",
        "explain",
    }
    if invalid_derivations:
        raise contracts.ContractError(
            f"{name} feature table has unknown derivation values: {sorted(invalid_derivations)}"
        )


__all__ = ["ExtractionContext", "extract_features", "merge_asset_payloads"]
