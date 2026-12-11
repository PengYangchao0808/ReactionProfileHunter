"""Declarative scalar-descriptor registry (design section 8.1).

The V5 feature catalogue used to be three frozen module-level tuples in
:mod:`rph_features.specs`.  This module turns the catalogue into a
*declarative registry*:

* every descriptor is one :class:`FeatureDef` declaration (table, family,
  ``feature_id``, unit, description and where its value comes from),
* registration validates the catalogue invariants once instead of hoping every
  tuple stays consistent: the ``feature_id`` is unique, the family is one of
  :data:`rph_core.v5.contracts.FEATURE_FAMILIES`, the unit is one of
  :data:`rph_core.v5.contracts.UNITS` and a table key is one of the three
  published long tables,
* the long-table *format* and column contract are untouched: the registry is
  the source of the same frozen catalogue dictionaries that
  :mod:`rph_features.specs` re-exports for backwards compatibility.

A registry never parses QC files and never launches anything; it only freezes
metadata.  ``register`` is intentionally strict: a typo in a unit would
otherwise silently produce a feature table whose values a consumer cannot
compare against the contract vocabulary.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts

#: Published long tables (one parquet file each).
FEATURE_TABLES: tuple[str, ...] = ("species", "path", "pair")

#: Where a descriptor's numeric value may come from.  ``asset`` descriptors are
#: computed from ``qc_asset.v1`` evidence and therefore must cite the source
#: assets on every ``ok`` row (design section 8.1); ``graph`` descriptors are
#: pure graph indices (for example ``F3.pathway_step_index``) and have no asset
#: provenance to cite.
FEATURE_SOURCES: tuple[str, ...] = ("asset", "graph")


@dataclass(frozen=True)
class FeatureDef:
    """One registered scalar descriptor.

    ``feature_id`` is the stable key of the long tables; ``family`` is the
    F1--F4 family used by the ablation; ``unit`` is one of the canonical unit
    strings of :data:`rph_core.v5.contracts.UNITS` values.
    """

    table: str
    family: str
    feature_id: str
    unit: str
    description: str
    source: str = "asset"

    def as_dict(self) -> dict[str, str]:
        """Return the legacy catalogue entry shape used by ``rph_features.specs``."""

        return {
            "family": self.family,
            "feature_id": self.feature_id,
            "unit": self.unit,
            "description": self.description,
        }

    def validate(self) -> None:
        """Raise :class:`ContractError` when the declaration violates the registry contract."""

        if self.table not in FEATURE_TABLES:
            raise contracts.ContractError(
                f"feature {self.feature_id!r} declares unknown table {self.table!r}; "
                f"expected one of {list(FEATURE_TABLES)}"
            )
        if self.family not in contracts.FEATURE_FAMILIES:
            raise contracts.ContractError(
                f"feature {self.feature_id!r} declares unknown family {self.family!r}; "
                f"expected one of {list(contracts.FEATURE_FAMILIES)}"
            )
        if not str(self.feature_id or "").strip():
            raise contracts.ContractError("feature definitions require a non-empty feature_id")
        if self.unit not in set(contracts.UNITS.values()):
            raise contracts.ContractError(
                f"feature {self.feature_id!r} declares unknown unit {self.unit!r}; "
                f"expected one of {sorted(set(contracts.UNITS.values()))}"
            )
        if self.source not in FEATURE_SOURCES:
            raise contracts.ContractError(
                f"feature {self.feature_id!r} declares unknown source {self.source!r}; "
                f"expected one of {list(FEATURE_SOURCES)}"
            )
        if not str(self.description or "").strip():
            raise contracts.ContractError(
                f"feature {self.feature_id!r} requires a description"
            )


class FeatureRegistry:
    """Deterministic, validated catalogue of :class:`FeatureDef` declarations."""

    def __init__(self, definitions: Iterable[FeatureDef] = ()) -> None:
        self._definitions: list[FeatureDef] = []
        self._by_table: dict[str, list[FeatureDef]] = {table: [] for table in FEATURE_TABLES}
        self._by_id: dict[str, FeatureDef] = {}
        for definition in definitions:
            self.register(definition)

    # -- registration ----------------------------------------------------
    def register(self, definition: FeatureDef) -> FeatureDef:
        """Validate and append one declaration; duplicates are a contract error."""

        if not isinstance(definition, FeatureDef):
            raise contracts.ContractError("feature definitions must be FeatureDef instances")
        definition.validate()
        if definition.feature_id in self._by_id:
            raise contracts.ContractError(
                f"duplicate feature_id {definition.feature_id!r} in the feature registry"
            )
        self._definitions.append(definition)
        self._by_table[definition.table].append(definition)
        self._by_id[definition.feature_id] = definition
        return definition

    def register_many(self, definitions: Iterable[FeatureDef]) -> None:
        for definition in definitions:
            self.register(definition)

    def copy(self) -> "FeatureRegistry":
        """Return an independent copy (callers may extend a private catalogue)."""

        return FeatureRegistry(self._definitions)

    # -- read access -----------------------------------------------------
    @property
    def definitions(self) -> tuple[FeatureDef, ...]:
        return tuple(self._definitions)

    def defs(self, table: str) -> tuple[FeatureDef, ...]:
        if table not in self._by_table:
            raise contracts.ContractError(
                f"unknown feature table {table!r}; expected one of {list(FEATURE_TABLES)}"
            )
        return tuple(self._by_table[table])

    def index(self, table: str) -> dict[str, FeatureDef]:
        return {definition.feature_id: definition for definition in self.defs(table)}

    def feature(self, feature_id: str) -> FeatureDef:
        try:
            return self._by_id[str(feature_id)]
        except KeyError as exc:
            raise contracts.ContractError(
                f"feature_id {feature_id!r} is not registered"
            ) from exc

    def tables(self) -> tuple[str, ...]:
        return FEATURE_TABLES

    def rows_for(self, table: str) -> tuple[dict[str, str], ...]:
        """Return the legacy ``tuple[dict]`` catalogue of one table."""

        return tuple(definition.as_dict() for definition in self.defs(table))

    # -- row-level validation -------------------------------------------
    def validate_row(
        self,
        table: str,
        feature_id: str,
        *,
        unit: str,
        status: str,
        reason: str | None,
        source_asset_ids: Sequence[str],
    ) -> None:
        """Validate one long-table row against the registry contract.

        Invariants (design section 8.1 / section 8.4):

        * the ``feature_id`` belongs to ``table`` and its unit matches the
          declaration,
        * an ``ok`` row of an ``asset``-sourced descriptor cites at least one
          source asset id,
        * a ``missing`` row carries a machine-readable reason.
        """

        definition = self.feature(feature_id)
        if definition.table != table:
            raise contracts.ContractError(
                f"feature {feature_id!r} belongs to table {definition.table!r}, not {table!r}"
            )
        if str(unit) != definition.unit:
            raise contracts.ContractError(
                f"feature {feature_id!r} declares unit {unit!r}; the registry declares "
                f"{definition.unit!r}"
            )
        if status == "ok":
            if definition.source == "asset" and not tuple(source_asset_ids or ()):
                raise contracts.ContractError(
                    f"ok row of asset-sourced feature {feature_id!r} must cite source_asset_ids"
                )
        elif status == "missing":
            if not str(reason or "").strip():
                raise contracts.ContractError(
                    f"missing row of feature {feature_id!r} must carry a reason code"
                )
        else:
            raise contracts.ContractError(
                f"feature {feature_id!r} has unknown status {status!r}; expected ok/missing"
            )


# ---------------------------------------------------------------------------
# Frozen catalogue (the former ``specs.SPECIES/PATH/PAIR_FEATURE_DEFS``)
# ---------------------------------------------------------------------------

_ENERGY_HARTREE = contracts.UNITS["energy_hartree"]
_ENERGY_KCAL = contracts.UNITS["relative_energy_kcal"]
_BARRIER_KCAL = contracts.UNITS["barrier_kcal"]
_DISTANCE = contracts.UNITS["distance_angstrom"]
_ANGLE = contracts.UNITS["angle_degree"]
_CHARGE = contracts.UNITS["charge_elementary"]
_BOND_ORDER = contracts.UNITS["bond_order"]
_DIMENSIONLESS = contracts.UNITS["ratio_dimensionless"]


def _f(
    table: str,
    family: str,
    feature_id: str,
    unit: str,
    description: str,
    *,
    source: str = "asset",
) -> FeatureDef:
    return FeatureDef(
        table=table,
        family=family,
        feature_id=feature_id,
        unit=unit,
        description=description,
        source=source,
    )


SPECIES_FEATURE_DEFS: tuple[FeatureDef, ...] = (
    _f("species", "F1", "F1.homo_hartree", _ENERGY_HARTREE, "HOMO orbital energy, fixed method/spin channel"),
    _f("species", "F1", "F1.lumo_hartree", _ENERGY_HARTREE, "LUMO orbital energy, fixed method/spin channel"),
    _f("species", "F1", "F1.homo_lumo_gap_hartree", _ENERGY_HARTREE, "LUMO - HOMO gap in hartree"),
    _f("species", "F1", "F1.center_charge_e", _CHARGE, "sum of atomic charges on the declared reaction-center atoms"),
    _f("species", "F1", "F1.center_bond_order", _BOND_ORDER, "mean bond order of the declared reaction-center bonds"),
    _f("species", "F2", "F2.n_valid_conformers", _DIMENSIONLESS, "conformer assets with status=done and a finite energy"),
    _f("species", "F2", "F2.n_geometry_valid_conformers", _DIMENSIONLESS, "conformers with usable reaction-center geometry"),
    _f("species", "F2", "F2.n_hit_conformers", _DIMENSIONLESS, "conformers satisfying the versioned geometry rule"),
    _f("species", "F2", "F2.hit_ratio", _DIMENSIONLESS, "n_hit / n_geometry_valid (0.0 when valid but no hit)"),
    _f("species", "F2", "F2.relative_energy_span_kcal", _ENERGY_KCAL, "E_max - E_min over valid conformers"),
    _f("species", "F2", "F2.relative_energy_mean_kcal", _ENERGY_KCAL, "mean(E_i - E_min) over valid conformers"),
    _f(
        "species",
        "F2",
        "F2.preorganization_energy_kcal",
        _ENERGY_KCAL,
        "lowest hit conformer relative to the lowest conformer (missing on zero hits)",
    ),
    _f("species", "F2", "F2.center_distance_min_angstrom", _DISTANCE, "minimum reaction-center distance over valid conformers"),
    _f("species", "F2", "F2.center_distance_mean_angstrom", _DISTANCE, "mean reaction-center distance over valid conformers"),
    _f("species", "F2", "F2.center_angle_mean_degree", _ANGLE, "mean reaction-center angle over conformers that define one"),
)

PATH_FEATURE_DEFS: tuple[FeatureDef, ...] = (
    _f("path", "F3", "F3.delta_e_barrier_kcal", _BARRIER_KCAL, "E_TS - sum(E_reactants), same reference"),
    _f("path", "F3", "F3.reaction_energy_kcal", _BARRIER_KCAL, "sum(E_products) - sum(E_reactants), same reference"),
    _f("path", "F3", "F3.ts_forming_distance_1_angstrom", _DISTANCE, "first forming-bond distance in the TS geometry"),
    _f("path", "F3", "F3.ts_forming_distance_2_angstrom", _DISTANCE, "second forming-bond distance in the TS geometry"),
    _f("path", "F3", "F3.ts_asynchronicity_angstrom", _DISTANCE, "|d1 - d2| of the two forming bonds"),
    _f("path", "F3", "F3.ts_n_imaginary_frequencies", _DIMENSIONLESS, "number of imaginary frequencies in the TS frequency job"),
    _f("path", "F3", "F3.ts_mode_valid", _DIMENSIONLESS, "1.0 when the imaginary mode is the target mode"),
    _f("path", "F3", "F3.irc_endpoint_ok", _DIMENSIONLESS, "1.0 when the IRC endpoints validate the TS"),
    _f(
        "path",
        "F3",
        "F3.pathway_step_index",
        _DIMENSIONLESS,
        "0-based ordering of the step inside the pathway",
        source="graph",
    ),
)

PAIR_FEATURE_DEFS: tuple[FeatureDef, ...] = (
    _f(
        "pair",
        "F4",
        "F4.delta_delta_e_barrier_kcal",
        _BARRIER_KCAL,
        "barrier(A) - barrier(B) with fixed A/B order and common reference",
    ),
    _f(
        "pair",
        "F4",
        "F4.delta_delta_reaction_energy_kcal",
        _BARRIER_KCAL,
        "reaction_energy(A) - reaction_energy(B) with fixed A/B order",
    ),
)

#: Frozen default registry (the single source of the published catalogue).
DEFAULT_REGISTRY = FeatureRegistry(
    [*SPECIES_FEATURE_DEFS, *PATH_FEATURE_DEFS, *PAIR_FEATURE_DEFS]
)


def default_registry() -> FeatureRegistry:
    """Return the frozen default registry (a copy so callers may extend it)."""

    return DEFAULT_REGISTRY.copy()


def registry_for_tables(
    tables: Mapping[str, Sequence[FeatureDef]] | None = None,
) -> FeatureRegistry:
    """Build a registry from an explicit ``{table: defs}`` mapping (or the default)."""

    if tables is None:
        return default_registry()
    definitions: list[FeatureDef] = []
    for table in FEATURE_TABLES:
        definitions.extend(tables.get(table, ()))
    return FeatureRegistry(definitions)


def validate_registry(registry: FeatureRegistry) -> None:
    """Re-validate every declaration of an existing registry."""

    if not isinstance(registry, FeatureRegistry):
        raise contracts.ContractError("expected a FeatureRegistry instance")
    for definition in registry.definitions:
        definition.validate()


def replace_definition(definition: FeatureDef, **changes: Any) -> FeatureDef:
    """Return a copy of ``definition`` with ``changes`` applied (tests/tools)."""

    return replace(definition, **changes)


__all__ = [
    "DEFAULT_REGISTRY",
    "FEATURE_SOURCES",
    "FEATURE_TABLES",
    "FeatureDef",
    "FeatureRegistry",
    "PAIR_FEATURE_DEFS",
    "PATH_FEATURE_DEFS",
    "SPECIES_FEATURE_DEFS",
    "default_registry",
    "registry_for_tables",
    "replace_definition",
    "validate_registry",
]
