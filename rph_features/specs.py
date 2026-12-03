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

#: Semantic version of the extracted feature semantics.  Bump the minor version
#: when a feature definition (not merely a threshold) changes.
FEATURE_VERSION = "f1.2.0"

#: Version of the specification bundle returned by :func:`default_feature_specs`.
SPEC_VERSION = "specs.f1.2.0"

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
        "a declared or conventional conformer ensemble exists but cannot be read"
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
    "not_computed": "internal: feature was not computed",
    "not_finite": "internal: computed value was not finite",
}

# ---------------------------------------------------------------------------
# Feature catalogue
# ---------------------------------------------------------------------------

_ENERGY_HARTREE = contracts.UNITS["energy_hartree"]
_ENERGY_KCAL = contracts.UNITS["relative_energy_kcal"]
_BARRIER_KCAL = contracts.UNITS["barrier_kcal"]
_DISTANCE = contracts.UNITS["distance_angstrom"]
_ANGLE = contracts.UNITS["angle_degree"]
_CHARGE = contracts.UNITS["charge_elementary"]
_BOND_ORDER = contracts.UNITS["bond_order"]
_DIMENSIONLESS = contracts.UNITS["ratio_dimensionless"]


def _feature(family: str, feature_id: str, unit: str, description: str) -> dict[str, str]:
    return {
        "family": family,
        "feature_id": feature_id,
        "unit": unit,
        "description": description,
    }


#: ``species_features.parquet`` -- one row per (species, feature).
SPECIES_FEATURE_DEFS: tuple[dict[str, str], ...] = (
    _feature("F1", "F1.homo_hartree", _ENERGY_HARTREE, "HOMO orbital energy, fixed method/spin channel"),
    _feature("F1", "F1.lumo_hartree", _ENERGY_HARTREE, "LUMO orbital energy, fixed method/spin channel"),
    _feature("F1", "F1.homo_lumo_gap_hartree", _ENERGY_HARTREE, "LUMO - HOMO gap in hartree"),
    _feature("F1", "F1.center_charge_e", _CHARGE, "sum of atomic charges on the declared reaction-center atoms"),
    _feature("F1", "F1.center_bond_order", _BOND_ORDER, "mean bond order of the declared reaction-center bonds"),
    _feature("F2", "F2.n_valid_conformers", _DIMENSIONLESS, "conformer assets with status=done and a finite energy"),
    _feature("F2", "F2.n_geometry_valid_conformers", _DIMENSIONLESS, "conformers with usable reaction-center geometry"),
    _feature("F2", "F2.n_hit_conformers", _DIMENSIONLESS, "conformers satisfying the versioned geometry rule"),
    _feature("F2", "F2.hit_ratio", _DIMENSIONLESS, "n_hit / n_geometry_valid (0.0 when valid but no hit)"),
    _feature("F2", "F2.relative_energy_span_kcal", _ENERGY_KCAL, "E_max - E_min over valid conformers"),
    _feature("F2", "F2.relative_energy_mean_kcal", _ENERGY_KCAL, "mean(E_i - E_min) over valid conformers"),
    _feature(
        "F2",
        "F2.preorganization_energy_kcal",
        _ENERGY_KCAL,
        "lowest hit conformer relative to the lowest conformer (missing on zero hits)",
    ),
    _feature("F2", "F2.center_distance_min_angstrom", _DISTANCE, "minimum reaction-center distance over valid conformers"),
    _feature("F2", "F2.center_distance_mean_angstrom", _DISTANCE, "mean reaction-center distance over valid conformers"),
    _feature("F2", "F2.center_angle_mean_degree", _ANGLE, "mean reaction-center angle over conformers that define one"),
)

#: ``path_features.parquet`` -- one row per (pathway step, feature).
PATH_FEATURE_DEFS: tuple[dict[str, str], ...] = (
    _feature("F3", "F3.delta_e_barrier_kcal", _BARRIER_KCAL, "E_TS - sum(E_reactants), same reference"),
    _feature("F3", "F3.reaction_energy_kcal", _BARRIER_KCAL, "sum(E_products) - sum(E_reactants), same reference"),
    _feature("F3", "F3.ts_forming_distance_1_angstrom", _DISTANCE, "first forming-bond distance in the TS geometry"),
    _feature("F3", "F3.ts_forming_distance_2_angstrom", _DISTANCE, "second forming-bond distance in the TS geometry"),
    _feature("F3", "F3.ts_asynchronicity_angstrom", _DISTANCE, "|d1 - d2| of the two forming bonds"),
    _feature("F3", "F3.ts_n_imaginary_frequencies", _DIMENSIONLESS, "number of imaginary frequencies in the TS frequency job"),
    _feature("F3", "F3.ts_mode_valid", _DIMENSIONLESS, "1.0 when the imaginary mode is the target mode"),
    _feature("F3", "F3.irc_endpoint_ok", _DIMENSIONLESS, "1.0 when the IRC endpoints validate the TS"),
    _feature("F3", "F3.pathway_step_index", _DIMENSIONLESS, "0-based ordering of the step inside the pathway"),
)

#: ``pair_features.parquet`` -- one row per (pathway pair, feature).
PAIR_FEATURE_DEFS: tuple[dict[str, str], ...] = (
    _feature(
        "F4",
        "F4.delta_delta_e_barrier_kcal",
        _BARRIER_KCAL,
        "barrier(A) - barrier(B) with fixed A/B order and common reference",
    ),
    _feature(
        "F4",
        "F4.delta_delta_reaction_energy_kcal",
        _BARRIER_KCAL,
        "reaction_energy(A) - reaction_energy(B) with fixed A/B order",
    ),
)

FEATURE_DEFS: Mapping[str, tuple[dict[str, str], ...]] = {
    "species": SPECIES_FEATURE_DEFS,
    "path": PATH_FEATURE_DEFS,
    "pair": PAIR_FEATURE_DEFS,
}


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
    """One computed feature, either an ``ok`` numeric value or a reason."""

    value: float | None = None
    reason: str | None = None
    source_asset_ids: tuple[str, ...] = ()
    level: str = DEFAULT_LEVEL
    method: str | None = None
    charge_model: str | None = None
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
        **extra: Any,
    ) -> "FeatureValue":
        """Build a successful value; non-finite input degrades to ``missing``."""

        if value is None:
            return cls.missing("not_computed", level=level, source_asset_ids=source_asset_ids)
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            return cls.missing("not_computed", level=level, source_asset_ids=source_asset_ids)
        if not math.isfinite(numeric):
            return cls.missing("not_finite", level=level, source_asset_ids=source_asset_ids)
        return cls(
            value=numeric,
            reason=None,
            source_asset_ids=_clean_asset_ids(source_asset_ids),
            level=str(level or DEFAULT_LEVEL),
            method=None if method in (None, "") else str(method),
            charge_model=None if charge_model in (None, "") else str(charge_model),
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
            extra=dict(extra),
        )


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
    "feature_version_of",
    "job_priority",
    "level_priority",
    "merge_specs",
    "resolve_feature_specs",
    "validate_feature",
]
