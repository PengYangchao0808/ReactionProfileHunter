"""F3 path descriptors and refinement-manifest validation.

F3 summarises one elementary step along one pathway: the electronic barrier
``Delta E = E_TS - sum(E_reactants)``, the reaction energy, the TS forming-bond
distances and asynchronicity, and the frequency/mode and IRC endpoint evidence.
Multi-step pathways are preserved as per-step rows ordered by
``F3.pathway_step_index``.

The TS is resolved from the graph when the graph declares a TS species
(``transition_state_id``); V5 graphs usually do not (S0 only gives endpoints),
so a **step-level TS asset fallback** is used: assets with ``species_id=null``,
a ``step_id`` and ``role="ts"`` produced by Agent C's L2 profile.  In that mode
the TS energy must share the reactants' method/level/reference (otherwise
``missing`` / ``energy_reference_mismatch``).  The chosen source and its
evidence status are recorded in ``features.v1.json.provenance.f3_evidence``.

A refinement manifest -- when the assets declare one -- is read through
:func:`rph_core.steps.refinement.manifest_io.read_refinement_manifest` and
validated for schema, geometry hash, theory level and two-endpoint identity.
An invalid declared manifest turns the step's F3 data features into ``missing``
with the validation reason.  Without a manifest the structured asset evidence is
authoritative (``evidence_ok`` records the verdict), exactly as requested for
M0.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.steps.refinement.manifest_io import read_refinement_manifest
from rph_core.utils.constants import HARTREE_TO_KCAL

from rph_features import sources, specs

logger = logging.getLogger(__name__)

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok

_F3_DATA_FEATURE_IDS = tuple(
    definition["feature_id"]
    for definition in specs.feature_defs("path")
    if definition["feature_id"] != "F3.pathway_step_index"
)
_F3_FEATURE_IDS = tuple(
    definition["feature_id"] for definition in specs.feature_defs("path")
)

_VALID_IRC_STATUSES = frozenset({"complete", "completed", "done", "converged", "ok"})
_INVALID_IDENTITY_STATUSES = frozenset({"identity_drift", "mismatch", "failed"})


# ---------------------------------------------------------------------------
# Step / TS resolution
# ---------------------------------------------------------------------------


def resolve_ts_species_id(
    step: Mapping[str, Any], graph: Mapping[str, Any]
) -> str | None:
    """Return the transition-state species id declared by the graph, if any.

    V5 reaction graphs often have **no TS species at all** (S0 only knows the
    endpoints; S2 generates the TS).  Only explicit declarations count here:
    ``step.transition_state_id`` or a product species with role ``ts``.  There
    is deliberately no global "first TS species" scan -- that used to attach an
    unrelated TS to steps that had no explicit one.  Step-level TS assets with
    ``species_id=null`` are resolved separately by :func:`resolve_ts_assets`.
    """

    explicit = step.get("transition_state_id")
    if explicit:
        return str(explicit)
    species_lookup = sources.species_by_id(graph)
    for product_id in step.get("products") or ():
        species = species_lookup.get(str(product_id))
        if species and str(species.get("role") or "") == "ts":
            return str(product_id)
    return None


def resolve_ts_assets(
    ctx: sources.AssetContext,
    step: Mapping[str, Any],
    ts_species_id: str | None,
) -> tuple[Mapping[str, Any], ...]:
    """Return the TS assets relevant to a step, best first.

    Combines graph-TS-species assets with **step-level** TS assets
    (``species_id=null``, ``step_id`` set, ``role="ts"``) emitted by Agent C's
    L2 dry-run when the graph has no TS species.
    """

    assets: dict[str, Mapping[str, Any]] = {}
    if ts_species_id:
        for asset in sources.assets_for_species(ctx, ts_species_id):
            assets[sources.asset_id(asset)] = asset
    step_id = str(step.get("step_id") or "")
    if step_id:
        for asset in sources.assets_for_step(ctx, step_id):
            if (
                sources.asset_role(asset) == "ts"
                or "ts" in sources.asset_job_type(asset)
                or not sources.asset_species_id(asset)
            ):
                assets[sources.asset_id(asset)] = asset
    return tuple(sorted(assets.values(), key=sources.asset_sort_key))


# ---------------------------------------------------------------------------
# Refinement-manifest validation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ManifestGate:
    """Outcome of looking for and validating a step's refinement manifest."""

    status: str  # "not_declared" | "valid" | "unavailable" | "invalid"
    reason: str | None = None
    path: str | None = None
    source_asset_id: str | None = None
    schema_version: str | None = None

    @property
    def invalid(self) -> bool:
        return self.status == "invalid"


@dataclass(frozen=True)
class StepFeatureResult:
    """F3 features of one step plus provenance used by F4 and the index."""

    features: Mapping[str, specs.FeatureValue]
    manifest: ManifestGate
    method: str | None = None
    level: str | None = None
    #: ``graph_ts_species`` | ``step_ts_asset`` | ``none``
    ts_source: str = "none"
    ts_asset_ids: tuple[str, ...] = ()
    #: Whether structured TS evidence (frequency/mode) validates the step when
    #: no refinement manifest is declared.
    evidence_ok: bool | None = None


def _as_manifest_structure_list(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    structures = payload.get("structures")
    if isinstance(structures, Mapping):
        structures = list(structures.values())
    if not isinstance(structures, Sequence) or isinstance(structures, (str, bytes)):
        return []
    return [item for item in structures if isinstance(item, Mapping)]


def select_ts_structure(
    payload: Mapping[str, Any],
    ts_species_id: str | None,
) -> Mapping[str, Any] | None:
    """Select the TS structure record of a manifest (id, then role, then kind)."""

    structures = _as_manifest_structure_list(payload)
    if ts_species_id:
        for structure in structures:
            if str(structure.get("id") or structure.get("structure_id") or "") == ts_species_id:
                return structure
    for structure in structures:
        if str(structure.get("role") or "").lower() == "ts":
            return structure
    for structure in structures:
        if str(structure.get("kind") or "").lower() == "ts":
            return structure
    return None


def _manifest_pairs(structure: Mapping[str, Any]) -> tuple[tuple[int, int], ...]:
    pairs: list[tuple[int, int]] = []
    raw = structure.get("forming_bonds")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    for item in raw:
        if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) < 2:
            continue
        try:
            pair = (int(item[0]), int(item[1]))
        except (TypeError, ValueError):
            continue
        if pair[0] != pair[1]:
            pairs.append(pair)
    return tuple(sorted(pairs))


def _manifest_frequencies(structure: Mapping[str, Any]) -> tuple[list[float], list[float]]:
    frequencies: list[float] = []
    for key in ("canonical_frequencies_cm1", "frequencies_cm1"):
        raw = structure.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            values: list[float] = []
            for item in raw:
                try:
                    values.append(float(item))
                except (TypeError, ValueError):
                    values = []
                    break
            if values:
                frequencies = values
                break
    imaginary: list[float] = []
    for key in ("canonical_imaginary_frequencies_cm1", "imaginary_frequencies_cm1"):
        raw = structure.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for item in raw:
                try:
                    value = float(item)
                except (TypeError, ValueError):
                    continue
                if value < 0.0:
                    imaginary.append(value)
    if not imaginary and frequencies:
        imaginary = [value for value in frequencies if value < 0.0]
    return frequencies, imaginary


def _manifest_endpoints(structure: Mapping[str, Any]) -> Mapping[str, Any]:
    endpoints = structure.get("irc_endpoints")
    return endpoints if isinstance(endpoints, Mapping) else {}


def _truthy_path(value: Any) -> bool:
    if not value:
        return False
    if isinstance(value, Mapping):
        return bool(value.get("path") or value.get("xyz") or value)
    return bool(str(value).strip())


def validate_manifest(
    payload: Mapping[str, Any],
    *,
    step: Mapping[str, Any],
    ts_assets: Sequence[Mapping[str, Any]],
    specs_bundle: Mapping[str, Any],
) -> tuple[str | None, str | None]:
    """Validate a refinement manifest for one step; returns ``(reason, schema)``."""

    f3_specs = sources.as_mapping(specs_bundle.get("F3"))
    schema = str(payload.get("schema_version") or "")
    valid_schemas = {str(item) for item in f3_specs.get("valid_manifest_schemas", ())}
    if valid_schemas and schema not in valid_schemas:
        return "manifest_schema_invalid", schema

    ts_species_id = str(step.get("transition_state_id") or "").strip() or None
    ts_structure = select_ts_structure(payload, ts_species_id)
    if ts_structure is None:
        return "manifest_ts_structure_missing", schema

    # --- theory level / profile ---------------------------------------
    manifest_profile = str(payload.get("profile_id") or "").strip()
    if not manifest_profile:
        return "theory_level_mismatch", schema
    asset_profiles = {
        sources.asset_profile_id(asset)
        for asset in ts_assets
        if sources.asset_profile_id(asset)
    }
    if asset_profiles and manifest_profile not in asset_profiles:
        return "theory_level_mismatch", schema

    # --- geometry hash -------------------------------------------------
    manifest_hash = str(
        ts_structure.get("geometry_hash")
        or ts_structure.get("canonical_geometry_hash")
        or ""
    ).replace("sha256:", "").strip()
    asset_hashes = {
        sources.asset_geometry_hash(asset)
        for asset in ts_assets
        if sources.asset_geometry_hash(asset)
    }
    if not manifest_hash or not asset_hashes:
        return "geometry_hash_missing", schema
    if manifest_hash not in asset_hashes:
        return "geometry_inconsistent", schema

    # --- two-endpoint identity ----------------------------------------
    irc_status = str(ts_structure.get("irc_status") or "").strip().lower()
    if irc_status not in _VALID_IRC_STATUSES:
        return "endpoint_identity_mismatch", schema
    endpoints = _manifest_endpoints(ts_structure)
    forward = endpoints.get("forward") if endpoints else None
    reverse = endpoints.get("reverse") if endpoints else None
    if not (_truthy_path(forward) and _truthy_path(reverse)):
        return "endpoint_identity_mismatch", schema
    endpoint_ok = ts_structure.get("endpoint_ok")
    if endpoint_ok is None and endpoints:
        endpoint_ok = endpoints.get("endpoint_ok")
    if endpoint_ok is False:
        return "endpoint_identity_mismatch", schema
    identity_status = str(ts_structure.get("identity_status") or "").strip().lower()
    if identity_status in _INVALID_IDENTITY_STATUSES:
        return "endpoint_identity_mismatch", schema

    # --- forming bonds --------------------------------------------------
    declared_pairs = {tuple(sorted(pair)) for pair in sources.step_forming_pairs(step)}
    manifest_pairs = {tuple(sorted(pair)) for pair in _manifest_pairs(ts_structure)}
    if declared_pairs and manifest_pairs and declared_pairs != manifest_pairs:
        return "forming_bonds_mismatch", schema

    # --- target TS mode -------------------------------------------------
    _frequencies, imaginary = _manifest_frequencies(ts_structure)
    classification = ts_structure.get("ts_classification")
    classification = classification if isinstance(classification, Mapping) else {}
    stationary = str(classification.get("stationary_point_class") or "")
    valid_labels = {
        str(label) for label in f3_specs.get("valid_target_ts_labels", ("valid_target_ts",))
    }
    if stationary in valid_labels:
        return None, schema
    if len(imaginary) == 1:
        return None, schema
    return "ts_evidence_invalid", schema


def _build_manifest_gate(
    ctx: sources.AssetContext,
    step: Mapping[str, Any],
    pathway: Mapping[str, Any] | None,
    ts_assets: Sequence[Mapping[str, Any]],
    specs_bundle: Mapping[str, Any],
) -> tuple[ManifestGate, Mapping[str, Any] | None]:
    reference = sources.resolve_refinement_manifest(ctx, step, pathway=pathway)
    if not reference.declared:
        return ManifestGate(status="not_declared"), None
    path_text = str(reference.path) if reference.path else None
    if not reference.exists:
        return (
            ManifestGate(
                status="unavailable",
                reason="manifest_unavailable",
                path=path_text,
                source_asset_id=reference.source_asset_id,
            ),
            None,
        )
    try:
        payload = read_refinement_manifest(Path(reference.path))
    except Exception as exc:  # noqa: BLE001 - malformed JSON must degrade, not crash
        logger.warning("unreadable refinement manifest %s: %s", reference.path, exc)
        return (
            ManifestGate(
                status="invalid",
                reason="manifest_unreadable",
                path=path_text,
                source_asset_id=reference.source_asset_id,
            ),
            None,
        )
    if not isinstance(payload, Mapping):
        return (
            ManifestGate(
                status="invalid",
                reason="manifest_schema_invalid",
                path=path_text,
                source_asset_id=reference.source_asset_id,
            ),
            None,
        )
    reason, schema = validate_manifest(
        payload, step=step, ts_assets=ts_assets, specs_bundle=specs_bundle
    )
    if reason:
        return (
            ManifestGate(
                status="invalid",
                reason=reason,
                path=path_text,
                source_asset_id=reference.source_asset_id,
                schema_version=schema,
            ),
            payload,
        )
    return (
        ManifestGate(
            status="valid",
            path=path_text,
            source_asset_id=reference.source_asset_id,
            schema_version=schema,
        ),
        payload,
    )


# ---------------------------------------------------------------------------
# Evidence readers (structured asset fields first, then manifest)
# ---------------------------------------------------------------------------


def _float_list(value: Any) -> list[float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    values: list[float] = []
    for item in value:
        try:
            number = float(item)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number):
            return None
        values.append(number)
    return values or None


def _first_ts_evidence(
    ts_assets: Sequence[Mapping[str, Any]],
    key: str,
) -> tuple[Any, Mapping[str, Any] | None]:
    # Same lifecycle rule as ``_collect_frequencies``: a failed or superseded
    # attempt must not pin a flag for the accepted TS just because its asset id
    # sorts first.
    usable = [asset for asset in ts_assets if sources.asset_is_usable(asset)]
    for asset in usable or list(ts_assets):
        evidence = sources.asset_evidence(asset)
        if key in evidence:
            return evidence.get(key), asset
    return None, None


def _collect_frequencies(
    ts_assets: Sequence[Mapping[str, Any]],
    manifest_structure: Mapping[str, Any] | None,
) -> tuple[list[float] | None, list[float] | None]:
    # Retried TS jobs leave failed/superseded attempts in the asset file, and
    # the deterministic level/job/asset_id order does not know about lifecycle:
    # a failed attempt's Hessian can sort before the accepted one.  Only a
    # ``done`` asset describes the TS that was actually selected.
    usable = [asset for asset in ts_assets if sources.asset_is_usable(asset)]
    for asset in usable or list(ts_assets):
        evidence = sources.asset_evidence(asset)
        for key in ("frequencies_cm1", "canonical_frequencies_cm1"):
            values = _float_list(evidence.get(key))
            if values:
                return values, [value for value in values if value < 0.0]
        imaginary = _float_list(evidence.get("imaginary_frequencies_cm1"))
        if imaginary:
            return None, [value for value in imaginary if value < 0.0]
    if manifest_structure is not None:
        frequencies, imaginary = _manifest_frequencies(manifest_structure)
        if frequencies or imaginary:
            return frequencies or None, imaginary or None
    return None, None


def _structure_assets(
    ts_assets: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    """Order TS assets by how trustworthy their geometry is for F3 contacts.

    The forming-bond pairs are resolved in the geometry the TS optimisation
    started from, so the usable ``ts_opt`` asset is the one that defines them.
    Support jobs on the same edge (same-geometry bridge single points,
    frequencies, PEB scans, IRC) are only fallbacks -- otherwise an
    ``single_point`` asset can out-sort the TS structure and measure a
    different geometry.  Within a group the caller's deterministic order is
    preserved.
    """

    def _rank(asset: Mapping[str, Any]) -> tuple[int, int]:
        return (
            0 if sources.asset_is_usable(asset) else 1,
            0 if sources.asset_job_type(asset) == "ts_opt" else 1,
        )

    return tuple(sorted(ts_assets, key=_rank))


def _collect_distances(
    ctx: sources.AssetContext,
    ts_assets: Sequence[Mapping[str, Any]],
    pairs: Sequence[tuple[int, int]],
) -> tuple[tuple[float, ...] | None, str | None, Mapping[str, Any] | None]:
    """Resolve TS forming-bond distances from evidence or a declared geometry."""

    for asset in _structure_assets(ts_assets):
        evidence = sources.asset_evidence(asset)
        for key in ("forming_distances_angstrom", "center_distances_angstrom"):
            values = _float_list(evidence.get(key))
            if values:
                return tuple(values), "evidence", asset
    for asset in _structure_assets(ts_assets):
        geometry, path = sources.asset_geometry(ctx, asset)
        if geometry is None or not pairs:
            continue
        if all(0 <= min(pair) and max(pair) < geometry.natoms for pair in pairs):
            return tuple(geometry.distance(a, b) for a, b in pairs), path, asset
        return None, path, asset
    return None, None, None


def _endpoint_ok_from_evidence(
    evidence: Mapping[str, Any],
) -> bool | None:
    value = evidence.get("endpoint_ok")
    if isinstance(value, bool):
        return value
    endpoints = evidence.get("irc_endpoints")
    if isinstance(endpoints, Mapping):
        nested = endpoints.get("endpoint_ok")
        if isinstance(nested, bool):
            return nested
        forward = endpoints.get("forward")
        reverse = endpoints.get("reverse")
        if forward and reverse:
            return True
        return False
    if value is not None:
        return bool(value)
    return None


# ---------------------------------------------------------------------------
# Per-step feature computation
# ---------------------------------------------------------------------------


def _ts_level(
    ts_assets: Sequence[Mapping[str, Any]], specs_bundle: Mapping[str, Any]
) -> str:
    for asset in ts_assets:
        if sources.asset_is_usable(asset):
            return sources.asset_level(asset)
    if ts_assets:
        return sources.asset_level(ts_assets[0])
    return str(specs_bundle.get("default_level") or specs.DEFAULT_LEVEL)


def _ts_job_rank(job_type: str, reactant_job_types: Sequence[str]) -> int:
    """Prefer the TS energy type that matches the reactant reference type."""

    if reactant_job_types and all(
        job in ("single_point",) for job in reactant_job_types
    ):
        order = ("single_point", "ts_opt", "frequency", "irc")
    elif reactant_job_types and all(
        job in ("geometry_opt", "ts_opt") for job in reactant_job_types
    ):
        order = ("ts_opt", "single_point", "frequency", "irc")
    else:
        order = ("ts_opt", "single_point", "frequency", "irc")
    return order.index(job_type) if job_type in order else len(order)


def _step_ts_barrier(
    ctx: sources.AssetContext,
    reactants: Sequence[str],
    ts_assets: Sequence[Mapping[str, Any]],
) -> tuple[
    specs.FeatureValue | None,
    str | None,
    str | None,
    sources.ReferenceResolution | None,
]:
    """Compute a step barrier from step-level TS assets (no graph TS species).

    The reactant reference fixes method/level/reference; the TS asset must agree
    on all three (and, when recorded, on ``profile_id``).  A disagreement is a
    hard ``energy_reference_mismatch`` rather than a silently mixed value.
    """

    reference = sources.resolve_reference_energies(ctx, list(reactants))
    if not reference.ok:
        reason = (
            "energy_reference_mismatch"
            if reference.reason == "reference_mismatch"
            else "missing_reactant_energy"
        )
        return None, reason, None, reference
    reactant_energies = [reference.energy(species_id) for species_id in reactants]
    if any(energy is None for energy in reactant_energies):
        return None, "missing_reactant_energy", None, reference
    reactant_job_types = [
        entry[3] for entry in (reference.entries or {}).values()
    ]
    reactant_profiles: set[str] = set()
    for entry in (reference.entries or {}).values():
        asset = ctx.asset_by_id(entry[4])
        if asset is not None:
            profile = sources.asset_profile_id(asset)
            if profile:
                reactant_profiles.add(profile)

    compatible: list[Mapping[str, Any]] = []
    incompatible: list[Mapping[str, Any]] = []
    for asset in ts_assets:
        if not sources.asset_is_usable(asset):
            continue
        energy = sources.asset_energy_hartree(asset)
        if energy is None:
            continue
        level = sources.asset_level(asset)
        method = sources.asset_energy_method(asset)
        energy_reference = sources.asset_energy_reference(asset)
        profile = sources.asset_profile_id(asset)
        level_ok = not reference.level or level == reference.level
        method_ok = not reference.method or method in (None, reference.method)
        reference_ok = (
            not reference.reference
            or energy_reference in (None, reference.reference)
        )
        profile_ok = (
            not profile
            or not reactant_profiles
            or profile in reactant_profiles
        )
        if level_ok and method_ok and reference_ok and profile_ok:
            compatible.append(asset)
        else:
            incompatible.append(asset)
    if not compatible:
        reason = "energy_reference_mismatch" if incompatible else "missing_ts_energy"
        return None, reason, None, reference
    compatible.sort(
        key=lambda asset: (
            _ts_job_rank(sources.asset_job_type(asset), reactant_job_types),
            sources.asset_id(asset),
        )
    )
    chosen = compatible[0]
    chosen_energy = sources.asset_energy_hartree(chosen)
    value = (
        float(chosen_energy) - sum(float(energy) for energy in reactant_energies)
    ) * HARTREE_TO_KCAL
    feature = _OK(
        value,
        level=reference.level or sources.asset_level(chosen),
        method=reference.method or sources.asset_energy_method(chosen),
        source_asset_ids=(
            sources.asset_id(chosen),
            *reference.source_asset_ids(),
        ),
    )
    return feature, None, sources.asset_id(chosen), reference


def compute_step_features(
    ctx: sources.AssetContext,
    graph: Mapping[str, Any],
    pathway: Mapping[str, Any],
    step: Mapping[str, Any],
    step_index: int,
    specs_bundle: Mapping[str, Any],
) -> StepFeatureResult:
    """Compute every F3 feature for one pathway step."""

    ts_species_id = resolve_ts_species_id(step, graph)
    ts_assets = resolve_ts_assets(ctx, step, ts_species_id)
    ts_level = _ts_level(ts_assets, specs_bundle)
    gate, manifest_payload = _build_manifest_gate(
        ctx, step, pathway, ts_assets, specs_bundle
    )
    manifest_structure = (
        select_ts_structure(manifest_payload, ts_species_id)
        if manifest_payload is not None
        else None
    )
    # Forming distances are *contacts*: only ``form``/``break`` edits define
    # them (a ``change_order`` pair is a reaction-centre bond, not a distance),
    # in declaration order, resolved in the reactant geometry index space that
    # the step's TS shares.  ``step_forming_pairs_resolved`` is strict: one
    # unresolved edit leaves the whole set unresolved rather than silently
    # measuring the atom-map numbers as if they were XYZ indices.
    pairs, pairs_reason, pairs_space = sources.step_forming_pairs_resolved(
        step,
        sources.species_by_id(graph),
        ops=sources.FORMING_EDIT_OPS,
        natoms=sources.natoms_hint(ctx, ts_assets),
    )
    if pairs:
        logger.debug(
            "step %s forming pairs %s resolved in %s index space",
            step.get("step_id"),
            pairs,
            pairs_space,
        )
    results: dict[str, specs.FeatureValue] = {}

    def manifest_missing(reason: str) -> dict[str, specs.FeatureValue]:
        for feature_id in _F3_DATA_FEATURE_IDS:
            results[feature_id] = _MISSING(
                reason, level=ts_level, source_asset_ids=()
            )
        results["F3.pathway_step_index"] = _OK(step_index, level=ts_level)
        return results

    if gate.invalid:
        return StepFeatureResult(
            features=manifest_missing(gate.reason or "ts_evidence_invalid"),
            manifest=gate,
            level=ts_level,
            ts_source="none",
            ts_asset_ids=tuple(
                sorted(
                    sources.asset_id(asset)
                    for asset in ts_assets
                    if sources.asset_is_usable(asset)
                )
            ),
            evidence_ok=False,
        )

    reactants = [str(item) for item in step.get("reactants") or ()]
    products = [str(item) for item in step.get("products") or ()]

    # --- barrier ------------------------------------------------------
    # Two supported modes:
    #   * graph TS species (explicit ``transition_state_id`` / product role=ts),
    #   * step-level TS assets (``species_id=null``, ``step_id`` set) that Agent
    #     C emits when the graph has no TS species at all (V5 M0 default).
    ts_source = "none"
    ts_asset_ids: tuple[str, ...] = ()
    barrier_reason: str | None = None
    method: str | None = None
    level: str | None = None
    if not reactants:
        barrier_reason = "missing_reactant_energy"
    else:
        species_ts_assets = (
            sources.assets_for_species(ctx, ts_species_id) if ts_species_id else ()
        )
        if ts_species_id and species_ts_assets:
            reference = sources.resolve_reference_energies(
                ctx, [ts_species_id, *reactants]
            )
            if not reference.ok:
                barrier_reason = (
                    "energy_reference_mismatch"
                    if reference.reason == "reference_mismatch"
                    else (reference.reason or "reference_mismatch")
                )
            else:
                ts_energy = reference.energy(ts_species_id)
                reactant_energies = [
                    reference.energy(species_id) for species_id in reactants
                ]
                if ts_energy is None:
                    barrier_reason = "missing_ts_energy"
                elif any(energy is None for energy in reactant_energies):
                    barrier_reason = "missing_reactant_energy"
                else:
                    value = (ts_energy - sum(reactant_energies)) * HARTREE_TO_KCAL  # type: ignore[arg-type]
                    results["F3.delta_e_barrier_kcal"] = _OK(
                        value,
                        level=reference.level or ts_level,
                        method=reference.method,
                        source_asset_ids=reference.source_asset_ids(),
                    )
                    method = reference.method
                    level = reference.level or ts_level
                    ts_source = "graph_ts_species"
                    ts_asset_id = reference.asset_id(ts_species_id)
                    ts_asset_ids = (ts_asset_id,) if ts_asset_id else ()
        elif ts_assets:
            ts_source = "step_ts_asset"
            feature, fallback_reason, fallback_asset_id, fallback_reference = (
                _step_ts_barrier(ctx, reactants, ts_assets)
            )
            if feature is not None:
                results["F3.delta_e_barrier_kcal"] = feature
                method = feature.method
                level = feature.level
                ts_asset_ids = (fallback_asset_id,) if fallback_asset_id else ()
            else:
                barrier_reason = fallback_reason or "missing_ts_energy"
        else:
            barrier_reason = "missing_ts_asset"
    if "F3.delta_e_barrier_kcal" not in results:
        results["F3.delta_e_barrier_kcal"] = _MISSING(
            barrier_reason or "missing_ts_energy",
            level=ts_level,
            source_asset_ids=ts_asset_ids
            or tuple(
                sorted(
                    sources.asset_id(asset)
                    for asset in ts_assets
                    if sources.asset_is_usable(asset)
                )
            ),
        )

    # --- reaction energy ----------------------------------------------
    if not reactants or not products:
        results["F3.reaction_energy_kcal"] = _MISSING(
            "missing_product_energy" if not products else "missing_reactant_energy",
            level=level or ts_level,
        )
    else:
        reference = sources.resolve_reference_energies(ctx, [*reactants, *products])
        if not reference.ok:
            results["F3.reaction_energy_kcal"] = _MISSING(
                reference.reason or "reference_mismatch", level=ts_level
            )
        else:
            values = [reference.energy(species_id) for species_id in reactants + products]
            if any(value is None for value in values):
                results["F3.reaction_energy_kcal"] = _MISSING(
                    "missing_product_energy", level=ts_level
                )
            else:
                reactant_total = sum(reference.energy(species_id) for species_id in reactants)  # type: ignore[arg-type]
                product_total = sum(reference.energy(species_id) for species_id in products)  # type: ignore[arg-type]
                results["F3.reaction_energy_kcal"] = _OK(
                    (product_total - reactant_total) * HARTREE_TO_KCAL,
                    level=reference.level or ts_level,
                    method=reference.method,
                    source_asset_ids=reference.source_asset_ids(),
                )
                if method is None:
                    method = reference.method
                if level is None:
                    level = reference.level

    # --- TS forming distances -----------------------------------------
    distances, distance_source, distance_asset = _collect_distances(ctx, ts_assets, pairs)
    distance_source_ids = tuple(sorted(
        {
            sources.asset_id(asset)
            for asset in ts_assets
            if sources.asset_is_usable(asset)
        }
        | ({sources.asset_id(distance_asset)} if distance_asset else set())
    ))
    if not pairs:
        distance_reason = pairs_reason or "no_reaction_center_definition"
    elif distances is None:
        distance_reason = "geometry_unavailable"
    else:
        distance_reason = None
    if distance_reason:
        results["F3.ts_forming_distance_1_angstrom"] = _MISSING(
            distance_reason, level=ts_level, source_asset_ids=distance_source_ids
        )
        results["F3.ts_forming_distance_2_angstrom"] = _MISSING(
            distance_reason, level=ts_level, source_asset_ids=distance_source_ids
        )
        results["F3.ts_asynchronicity_angstrom"] = _MISSING(
            distance_reason, level=ts_level, source_asset_ids=distance_source_ids
        )
    else:
        values = distances or ()
        results["F3.ts_forming_distance_1_angstrom"] = _OK(
            values[0], level=ts_level, source_asset_ids=distance_source_ids
        )
        if len(pairs) < 2:
            results["F3.ts_forming_distance_2_angstrom"] = _MISSING(
                "no_second_forming_bond",
                level=ts_level,
                source_asset_ids=distance_source_ids,
            )
            results["F3.ts_asynchronicity_angstrom"] = _MISSING(
                "no_second_forming_bond",
                level=ts_level,
                source_asset_ids=distance_source_ids,
            )
        elif len(values) >= 2:
            results["F3.ts_forming_distance_2_angstrom"] = _OK(
                values[1], level=ts_level, source_asset_ids=distance_source_ids
            )
            results["F3.ts_asynchronicity_angstrom"] = _OK(
                abs(values[0] - values[1]),
                level=ts_level,
                source_asset_ids=distance_source_ids,
            )
        else:
            results["F3.ts_forming_distance_2_angstrom"] = _MISSING(
                "geometry_unavailable",
                level=ts_level,
                source_asset_ids=distance_source_ids,
            )
            results["F3.ts_asynchronicity_angstrom"] = _MISSING(
                "geometry_unavailable",
                level=ts_level,
                source_asset_ids=distance_source_ids,
            )

    # --- frequencies / target mode ------------------------------------
    frequencies, imaginary = _collect_frequencies(ts_assets, manifest_structure)
    frequency_ids = tuple(
        sorted(
            sources.asset_id(asset)
            for asset in ts_assets
            if sources.asset_is_usable(asset)
        )
    )
    if frequencies is not None:
        n_imaginary = len([value for value in frequencies if value < 0.0])
    elif imaginary is not None:
        n_imaginary = len(imaginary)
    else:
        n_imaginary = None
    if n_imaginary is None:
        results["F3.ts_n_imaginary_frequencies"] = _MISSING(
            "missing_frequency_evidence", level=ts_level, source_asset_ids=frequency_ids
        )
    else:
        results["F3.ts_n_imaginary_frequencies"] = _OK(
            n_imaginary, level=ts_level, source_asset_ids=frequency_ids
        )

    mode_flag = _mode_valid_flag(
        ts_assets, manifest_structure, n_imaginary, specs_bundle
    )
    if mode_flag is None:
        results["F3.ts_mode_valid"] = _MISSING(
            "missing_frequency_evidence", level=ts_level, source_asset_ids=frequency_ids
        )
    else:
        results["F3.ts_mode_valid"] = _OK(
            1.0 if mode_flag else 0.0,
            level=ts_level,
            source_asset_ids=frequency_ids,
        )

    # --- IRC endpoint evidence ----------------------------------------
    endpoint_flag, endpoint_source_ids = _endpoint_flag(
        ts_assets, manifest_structure
    )
    if endpoint_flag is None:
        results["F3.irc_endpoint_ok"] = _MISSING(
            "missing_irc_evidence", level=ts_level, source_asset_ids=frequency_ids
        )
    else:
        results["F3.irc_endpoint_ok"] = _OK(
            1.0 if endpoint_flag else 0.0,
            level=ts_level,
            source_asset_ids=endpoint_source_ids or frequency_ids,
        )

    results["F3.pathway_step_index"] = _OK(step_index, level=ts_level)
    for feature_id in _F3_FEATURE_IDS:
        results.setdefault(
            feature_id,
            _MISSING("not_computed", level=ts_level, source_asset_ids=()),
        )
    if gate.status == "valid":
        evidence_ok: bool | None = True
    elif mode_flag is not None:
        evidence_ok = bool(mode_flag)
    else:
        evidence_ok = None
    return StepFeatureResult(
        features=results,
        manifest=gate,
        method=method,
        level=level or ts_level,
        ts_source=ts_source,
        ts_asset_ids=ts_asset_ids,
        evidence_ok=evidence_ok,
    )


def _mode_valid_flag(
    ts_assets: Sequence[Mapping[str, Any]],
    manifest_structure: Mapping[str, Any] | None,
    n_imaginary: int | None,
    specs_bundle: Mapping[str, Any],
) -> bool | None:
    value, _asset = _first_ts_evidence(ts_assets, "ts_mode_valid")
    if isinstance(value, bool):
        return value
    if manifest_structure is not None:
        classification = manifest_structure.get("ts_classification")
        if isinstance(classification, Mapping):
            stationary = str(classification.get("stationary_point_class") or "")
            valid_labels = {
                str(label)
                for label in sources.as_mapping(specs_bundle.get("F3")).get(
                    "valid_target_ts_labels", ("valid_target_ts",)
                )
            }
            if stationary:
                return stationary in valid_labels
    if n_imaginary is not None:
        return n_imaginary == 1
    return None


def _endpoint_flag(
    ts_assets: Sequence[Mapping[str, Any]],
    manifest_structure: Mapping[str, Any] | None,
) -> tuple[bool | None, tuple[str, ...]]:
    """Return ``(endpoint_ok, source_asset_ids)`` for the step's IRC evidence.

    Usable (``status="done"``) assets are consulted first: a failed attempt can
    still record ``endpoint_ok=false`` -- or none at all -- and must never pin
    ``F3.irc_endpoint_ok`` to ``0`` merely because its ``asset_id`` sorts before
    the genuine done entry.  Only when no usable asset carries an endpoint flag
    do the remaining assets decide, which keeps the existing reason resolution
    for genuinely failed/absent evidence.  The returned asset id is the one the
    value actually came from, so ``source_asset_ids`` stays truthful.
    """

    usable = [asset for asset in ts_assets if sources.asset_is_usable(asset)]
    unusable = [asset for asset in ts_assets if not sources.asset_is_usable(asset)]
    for asset in (*usable, *unusable):
        evidence = sources.asset_evidence(asset)
        flag = _endpoint_ok_from_evidence(evidence)
        if flag is not None:
            return flag, (sources.asset_id(asset),)
    if manifest_structure is not None:
        endpoints = _manifest_endpoints(manifest_structure)
        forward = endpoints.get("forward") if endpoints else None
        reverse = endpoints.get("reverse") if endpoints else None
        if _truthy_path(forward) and _truthy_path(reverse):
            endpoint_ok = manifest_structure.get("endpoint_ok")
            if endpoint_ok is None and endpoints:
                endpoint_ok = endpoints.get("endpoint_ok")
            return (False if endpoint_ok is False else True), ()
    return None, ()


__all__ = [
    "ManifestGate",
    "StepFeatureResult",
    "compute_step_features",
    "resolve_ts_assets",
    "resolve_ts_species_id",
    "select_ts_structure",
    "validate_manifest",
]
