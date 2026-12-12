"""Feature specifications for the independent :mod:`rph_features` package.

The V5 feature workstream (plan section 6, implementation contract section 3.3)
publishes three *long/tidy* parquet tables.  This module freezes

* the feature-version string and the schema identifier of ``features.v1.json``,
* the exact feature catalogue (family, id, unit, description) for every table,
* the versioned extraction *specifications* (geometry-rule thresholds, charge
  and bond-order source priorities, competition pairing rules),
* the closed vocabulary of machine-readable ``reason`` codes used whenever a
  feature is ``missing``,
* a tiny :class:`FeatureValue` value object shared by every extractor.

Nothing here parses files or touches QC code.  The module only depends on the
frozen exchange contract (:mod:`rph_core.v5.contracts`) and the standard
library, which keeps it importable by tests and by the ``rph-f`` CLI.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts

from rph_features import registry as _registry_module

#: Semantic version of the extracted feature semantics.  Bump the minor version
#: when a feature definition (not merely a threshold) changes.
#:
#: ``f1.3.0`` (round 3, D-026): the three published long tables gain the
#: ``execution_mode`` and ``derivation`` traceability columns, every feature row
#: records which execution mode it came from (design section 8.4) and the
#: extraction gate reads only real assets (rule A5).  The catalogue itself is
#: unchanged, so this is a minor bump.
FEATURE_VERSION = "f1.3.0"

#: Version of the specification bundle returned by :func:`default_feature_specs`.
SPEC_VERSION = "specs.f1.3.0"

#: Schema identifier written to ``features.v1.json`` (frozen by the contract).
SCHEMA_VERSION = contracts.SCHEMA_FEATURES_INDEX

#: Level used for ``missing`` rows when no source asset can define one.
DEFAULT_LEVEL = "L2"

#: Fidelity ordering: ``L1`` is the most precise level, ``L4`` the cheapest.
LEVEL_PRIORITY: Mapping[str, int] = {"L1": 0, "L2": 1, "L3": 2, "L4": 3}

#: Job types that may provide a usable electronic energy, best first.  A
#: single-point energy is preferred because it keeps the electronic structure
#: method fixed while removing geometry-optimisation noise.
ENERGY_JOB_PRIORITY: Mapping[str, int] = {
    "single_point": 0,
    "ts_opt": 1,
    "geometry_opt": 2,
    "frequency": 3,
    "irc": 4,
    "path_scan": 5,
    "peb_scan": 6,
    "conformer_search": 7,
}

#: Job types excluded when inferring the F1 reference method: conformer-search
#: energies belong to the conformer ensemble (F2), not the F1 electronic
#: structure channel.
F1_REFERENCE_JOB_EXCLUDE = frozenset({"conformer_search", "peb_scan", "path_scan"})

# ---------------------------------------------------------------------------
# Missing-value reason vocabulary
# ---------------------------------------------------------------------------

#: Closed vocabulary of machine-readable reason codes for ``status="missing"``
#: rows.  Values are short human explanations; the key is what downstream code
#: and tests match on.
MISSING_REASONS: Mapping[str, str] = {
    "no_asset": "no QC asset of the required kind is registered for this entity",
    "asset_not_usable": "the best available asset is not in status=done",
    "missing_energy": "the asset carries no finite electronic energy",
    "no_conformer_asset": "no conformer-search asset is registered for the species",
    "conformer_ensemble_unreadable": (
        "a declared conformer ensemble exists but cannot be read"
    ),
    "zero_valid_conformers": "conformer assets exist but none is usable (status/energy)",
    "zero_hits": "valid conformers exist but none satisfies the geometry rule",
    "no_reaction_center_definition": "the reaction center atoms/pairs are not declared",
    "geometry_unavailable": "no readable geometry or structured geometry evidence",
    "geometry_index_invalid": "declared reaction-center atom indices exceed the geometry",
    "missing_homo_lumo": "no HOMO/LUMO orbital energies could be resolved",
    "missing_charge_output": "no charge output of any requested model could be resolved",
    "missing_bond_order_output": "no bond-order output (or evidence) could be resolved",
    "spin_channel_mismatch": "asset spin channel/multiplicity disagrees with the graph",
    "method_mismatch": "no asset matches the fixed F1 reference method",
    "reference_mismatch": "energies do not share one reference method/level",
    "energy_reference_mismatch": "TS and reactant assets disagree on energy method/level/reference",
    "missing_ts_asset": "no asset is registered for the transition-state species",
    "missing_ts_energy": "no electronic energy is available for the transition state",
    "missing_reactant_energy": "a reactant reference energy is missing",
    "missing_product_energy": "a product reference energy is missing",
    "missing_frequency_evidence": "no frequency evidence is available",
    "missing_irc_evidence": "no IRC endpoint evidence is available",
    "ts_evidence_invalid": "TS frequency/mode evidence does not describe a valid target TS",
    "manifest_unavailable": "a refinement manifest was declared but cannot be read",
    "manifest_unreadable": "the refinement manifest file is not valid JSON",
    "manifest_schema_invalid": "the refinement manifest schema version is unsupported",
    "manifest_ts_structure_missing": "the refinement manifest has no TS structure record",
    "geometry_hash_missing": "the refinement manifest or asset has no geometry hash",
    "geometry_inconsistent": "manifest and asset geometry hashes disagree",
    "theory_level_mismatch": "manifest theory level/profile disagrees with the asset",
    "forming_bonds_mismatch": "manifest and graph forming bonds disagree",
    "endpoint_identity_mismatch": "IRC endpoints/identities do not validate the TS",
    "no_second_forming_bond": "fewer than two forming bonds; asynchronicity unavailable",
    "no_competition_path": "no competing pathway is declared for this main pathway",
    "missing_barrier": "a pathway barrier is unavailable for the comparison",
    "missing_reaction_energy": "a pathway reaction energy is unavailable",
    # --- round 3 (rule A5/A8, design sections 8.4/8.5, decisions D-015/22/23) --
    "not_converged": (
        "the source asset's engine reported a non-converged optimisation; its "
        "energy/geometry may not back a feature (rule A5, negative case A-1)"
    ),
    "execution_mode_not_real": (
        "the source asset was not produced by a real QC run (dry_run/skeleton); "
        "it may never back a feature admitted as real data (rule A5, D-015)"
    ),
    "legacy_unverified": (
        "the source asset predates the real-asset contract (execution_mode "
        "unknown / engine version never observed); readable but not real training data (A8)"
    ),
    "integrity_failed": (
        "the source asset failed the rule-A7 integrity re-check (missing file, "
        "hash mismatch) or carries no integrity evidence (rule A5)"
    ),
    "engine_reported_missing": (
        "the source asset does not record the engine's completion flags "
        "(engine_reported); a feature may not be admitted without them (rule A5)"
    ),
    "energy_kind_mismatch": (
        "the energies do not share one energy.kind (electronic_energy etc.); "
        "different energy kinds may not be subtracted (rule A-4)"
    ),
    "energy_reference_undeclared": (
        "the energies do not declare a non-empty common energy reference; "
        "an undefined reference may not be subtracted (rule A-4)"
    ),
    "standard_state_undeclared": (
        "mono- and bimolecular barriers were compared without a declared "
        "standard-state convention (rule A-5, decision D-022)"
    ),
    "stoichiometry_undeclared": (
        "the elementary step does not declare stoichiometry, so Delta E = sum "
        "nu_i E_i cannot be computed (decision D-023)"
    ),
    "derivation_forbidden": (
        "an explain-derived feature row may not enter predict training (rule B5)"
    ),
    "ensemble_scope_mismatch": (
        "a conformer/ensemble energy was used where a single-molecule electronic "
        "energy is required (or vice versa); rule A-6"
    ),
    "not_computed": "internal: feature was not computed",
    "not_finite": "internal: computed value was not finite",
}

# ---------------------------------------------------------------------------
# Feature catalogue (declared in :mod:`rph_features.registry`, re-exported here)
# ---------------------------------------------------------------------------

#: Frozen feature catalogue of ``species_features.parquet``, keyed by table.
#: The catalogue is declared in :mod:`rph_features.registry` (design section
#: 8.1); these aliases keep the historical import surface and the exact legacy
#: ``tuple[dict]`` shape consumed by the extractor and downstream tests.
_SPECIES_DEFS = _registry_module.DEFAULT_REGISTRY.defs("species")
_PATH_DEFS = _registry_module.DEFAULT_REGISTRY.defs("path")
_PAIR_DEFS = _registry_module.DEFAULT_REGISTRY.defs("pair")

SPECIES_FEATURE_DEFS: tuple[dict[str, str], ...] = tuple(
    definition.as_dict() for definition in _SPECIES_DEFS
)
PATH_FEATURE_DEFS: tuple[dict[str, str], ...] = tuple(
    definition.as_dict() for definition in _PATH_DEFS
)
PAIR_FEATURE_DEFS: tuple[dict[str, str], ...] = tuple(
    definition.as_dict() for definition in _PAIR_DEFS
)

FEATURE_DEFS: Mapping[str, tuple[dict[str, str], ...]] = {
    "species": SPECIES_FEATURE_DEFS,
    "path": PATH_FEATURE_DEFS,
    "pair": PAIR_FEATURE_DEFS,
}


def feature_registry() -> _registry_module.FeatureRegistry:
    """Return the frozen declarative registry (a copy callers may extend)."""

    return _registry_module.default_registry()


def feature_defs(table: str) -> tuple[dict[str, str], ...]:
    """Return the frozen feature catalogue for ``table``."""

    if table not in FEATURE_DEFS:
        raise contracts.ContractError(
            f"unknown feature table {table!r}; expected one of {sorted(FEATURE_DEFS)}"
        )
    return FEATURE_DEFS[table]


def feature_index(table: str) -> dict[str, dict[str, str]]:
    """Return ``{feature_id: definition}`` for one table."""

    return {definition["feature_id"]: definition for definition in feature_defs(table)}


# ---------------------------------------------------------------------------
# Extraction specifications
# ---------------------------------------------------------------------------


def default_feature_specs() -> dict[str, Any]:
    """Return the versioned default extraction specifications.

    The specification object is plain JSON data so it can be written next to the
    parquet bundle and hashed for provenance.  Callers may pass overrides to
    :func:`rph_features.extract_features`; :func:`merge_specs` performs a deep
    merge so a single threshold can be overridden without rebuilding the rest.
    """

    specs: dict[str, Any] = {
        "spec_version": SPEC_VERSION,
        "feature_version": FEATURE_VERSION,
        "schema_version": SCHEMA_VERSION,
        "default_level": DEFAULT_LEVEL,
        "levels": {"preferred": ["L1", "L2", "L3", "L4"]},
        "F1": {
            "reference_method": None,
            "charge_priority": ["NBO", "CM5", "MULLIKEN", "Hirshfeld", "Mayer"],
            "bond_order_priority": ["evidence", "NBO_Wiberg", "Mayer"],
            "bond_order_atom_index_base": "graph-0-based",
            "enforce_spin_channel": True,
        },
        "F2": {
            "conformer_job_types": ["conformer_search", "geometry_opt"],
            "energy_reference": "minimum",
            "geometry_rule": {
                # geomrule.2: ``forming_distance_min_angstrom`` is a *bond-length*
                # lower bound (a contact shorter than ~1.75 A is an existing
                # bond, not a forming one), and for forming pairs that share no
                # atom the angle is read at the virtual shared centre, i.e.
                # ``180 - angle(bond_vector_1, bond_vector_2)`` in [0, 180] --
                # invariant under swapping the two atoms of a pair.
                "rule_version": "geomrule.2",
                "forming_distance_min_angstrom": 1.75,
                "forming_distance_max_angstrom": 3.2,
                "angle_min_degree": 90.0,
                "angle_max_degree": 180.0,
                "require_all_forming_bonds": True,
            },
        },
        "F3": {
            "energy_job_type_priority": [
                "single_point",
                "ts_opt",
                "geometry_opt",
                "frequency",
                "irc",
                "path_scan",
                "peb_scan",
            ],
            "require_manifests_when_declared": True,
            "valid_manifest_schemas": [
                "refinement_manifest_v1",
                "s3_low_level_v3",
                "s4_high_level_v4",
            ],
            "valid_target_ts_labels": ["valid_target_ts"],
        },
        "F4": {
            "competition_kinds": [
                "competitive",
                "alternative",
                "side_reaction",
                "stereo_branch",
                "regio_branch",
            ],
            "main_kind": "main",
            "swap_ab": False,
            "require_same_reference": True,
            "pathway_barrier_aggregation": "sum_of_step_barriers",
            "pathway_reaction_energy_aggregation": "sum_of_step_reaction_energies",
            "pair_by": "reactant_chemical_identity",
        },
    }
    return copy.deepcopy(specs)


def merge_specs(
    base: Mapping[str, Any] | None, overrides: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Deep-merge ``overrides`` into a copy of ``base`` (mappings only)."""

    merged: dict[str, Any] = copy.deepcopy(dict(base or {}))
    if not overrides:
        return merged
    _deep_merge(merged, overrides)
    return merged


def _deep_merge(target: dict[str, Any], overrides: Mapping[str, Any]) -> None:
    for key, value in overrides.items():
        if isinstance(value, Mapping) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def resolve_feature_specs(overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return the default specifications with ``overrides`` applied."""

    return merge_specs(default_feature_specs(), overrides)


def feature_version_of(specs: Mapping[str, Any]) -> str:
    """Return the feature version carried by a specification bundle."""

    version = str(specs.get("feature_version") or FEATURE_VERSION)
    return version


def level_priority(level: Any) -> int:
    """Sort key for a fidelity level (unknown levels sort last)."""

    return LEVEL_PRIORITY.get(str(level or ""), len(LEVEL_PRIORITY))


def job_priority(job_type: Any) -> int:
    """Sort key for a job type when choosing an energy provider."""

    return ENERGY_JOB_PRIORITY.get(str(job_type or ""), len(ENERGY_JOB_PRIORITY))


# ---------------------------------------------------------------------------
# Feature value object
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FeatureValue:
    """One computed feature, either an ``ok`` numeric value or a reason.

    ``execution_mode`` / ``derivation`` are the round-3 traceability fields
    (design section 8.4 / decision D-026): every row records which execution
    mode(s) backed the value (``real``/``dry_run``/``mixed``/``unknown``) and
    whether the value belongs to a predict or an explain derivation.  The
    default ``unknown`` is the safe value for a value that does not cite real
    assets; ML admission refuses it for real training (A8).
    """

    value: float | None = None
    reason: str | None = None
    source_asset_ids: tuple[str, ...] = ()
    level: str = DEFAULT_LEVEL
    method: str | None = None
    charge_model: str | None = None
    execution_mode: str = "unknown"
    derivation: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def status(self) -> str:
        return "ok" if self.reason is None and self.value is not None else "missing"

    @classmethod
    def ok(
        cls,
        value: float | int | None,
        *,
        level: Any = DEFAULT_LEVEL,
        method: Any = None,
        source_asset_ids: Iterable[Any] = (),
        charge_model: Any = None,
        execution_mode: Any = "unknown",
        derivation: Any = None,
        **extra: Any,
    ) -> "FeatureValue":
        """Build a successful value; non-finite input degrades to ``missing``."""

        if value is None:
            return cls.missing(
                "not_computed",
                level=level,
                source_asset_ids=source_asset_ids,
                execution_mode=execution_mode,
                derivation=derivation,
            )
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls.missing(
                "not_computed",
                level=level,
                source_asset_ids=source_asset_ids,
                execution_mode=execution_mode,
                derivation=derivation,
            )
        if not math.isfinite(numeric):
            return cls.missing(
                "not_finite",
                level=level,
                source_asset_ids=source_asset_ids,
                execution_mode=execution_mode,
                derivation=derivation,
            )
        return cls(
            value=numeric,
            reason=None,
            source_asset_ids=_clean_asset_ids(source_asset_ids),
            level=str(level or DEFAULT_LEVEL),
            method=None if method in (None, "") else str(method),
            charge_model=None if charge_model in (None, "") else str(charge_model),
            execution_mode=_clean_execution_mode(execution_mode),
            derivation=_clean_derivation(derivation),
            extra=dict(extra),
        )

    @classmethod
    def missing(
        cls,
        reason: str,
        *,
        level: Any = DEFAULT_LEVEL,
        method: Any = None,
        source_asset_ids: Iterable[Any] = (),
        execution_mode: Any = "unknown",
        derivation: Any = None,
        **extra: Any,
    ) -> "FeatureValue":
        """Build a missing value carrying a machine-readable reason code."""

        code = str(reason or "not_computed")
        if code not in MISSING_REASONS:
            # Unknown codes are still emitted (extraction must not crash) but are
            # normalised so downstream filtering stays predictable.
            code = code.strip() or "not_computed"
        return cls(
            value=None,
            reason=code,
            source_asset_ids=_clean_asset_ids(source_asset_ids),
            level=str(level or DEFAULT_LEVEL),
            method=None if method in (None, "") else str(method),
            execution_mode=_clean_execution_mode(execution_mode),
            derivation=_clean_derivation(derivation),
            extra=dict(extra),
        )


def _clean_execution_mode(value: Any) -> str:
    text = str(value or "").strip()
    if text in ("real", "dry_run", "skeleton", "mixed"):
        return text
    return "unknown"


def _clean_derivation(value: Any) -> str | None:
    text = str(value or "").strip()
    return text if text in ("predict", "explain") else None


def _clean_asset_ids(values: Iterable[Any]) -> tuple[str, ...]:
    cleaned: list[str] = []
    for value in values or ():
        text = str(value or "").strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return tuple(sorted(cleaned))


def validate_feature(value: FeatureValue, expected_unit: str) -> None:
    """Assert that a value respects the contract rule for ``missing`` rows."""

    if value.status == "ok":
        if value.value is None or not math.isfinite(value.value):
            raise contracts.ContractError("ok feature without a finite value")
    else:
        if value.value is not None:
            raise contracts.ContractError("missing feature must not carry a value")
        if not value.reason:
            raise contracts.ContractError("missing feature must carry a reason")
    if not expected_unit:
        raise contracts.ContractError("feature definition is missing its unit")
    if str(value.execution_mode) not in ("real", "dry_run", "skeleton", "mixed", "unknown"):
        raise contracts.ContractError(
            f"feature declares unknown execution_mode {value.execution_mode!r}"
        )
    if value.derivation not in (None, "predict", "explain"):
        raise contracts.ContractError(
            f"feature declares unknown derivation {value.derivation!r}"
        )


__all__ = [
    "DEFAULT_LEVEL",
    "ENERGY_JOB_PRIORITY",
    "F1_REFERENCE_JOB_EXCLUDE",
    "FEATURE_DEFS",
    "FEATURE_VERSION",
    "FeatureValue",
    "LEVEL_PRIORITY",
    "MISSING_REASONS",
    "PAIR_FEATURE_DEFS",
    "PATH_FEATURE_DEFS",
    "SCHEMA_VERSION",
    "SPECIES_FEATURE_DEFS",
    "SPEC_VERSION",
    "default_feature_specs",
    "feature_defs",
    "feature_index",
    "feature_registry",
    "feature_version_of",
    "job_priority",
    "level_priority",
    "merge_specs",
    "resolve_feature_specs",
    "validate_feature",
]
