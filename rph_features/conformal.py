"""F2 conformer-ensemble descriptors.

The F2 family describes the *conformer ensemble* of a species without any QC
call: relative electronic energies, reaction-center distance/angle statistics,
the fraction of conformers that satisfy a versioned geometry rule, and the
preorganisation energy of the lowest hit conformer.

Data sources, in contract order:

* structured ``qc_asset.v1.json`` fields (``energy.hartree``, ``status``,
  ``level``, ``evidence.forming_distances_angstrom`` /
  ``evidence.center_angle_degree``),
* a readable XYZ geometry declared by the asset (optional enhancement),
* ``missing`` + reason.

Only electronic energies are used -- no population, thermal or Gibbs
corrections, and no experimental temperature is ever read.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from rph_core.utils.constants import HARTREE_TO_KCAL

from rph_features import sources, specs

logger = logging.getLogger(__name__)

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok

_F2_FEATURE_IDS = tuple(
    definition["feature_id"]
    for definition in specs.feature_defs("species")
    if definition["family"] == "F2"
)


@dataclass(frozen=True)
class ConformerRecord:
    """One conformer asset viewed as an ensemble member."""

    asset_id: str
    level: str
    method: str | None
    energy_hartree: float | None
    usable: bool
    distances: tuple[float, ...] | None = None
    angle: float | None = None
    geometry_source: str | None = None


# ---------------------------------------------------------------------------
# Reaction-center pair resolution for geometry rules
# ---------------------------------------------------------------------------


def resolve_species_center_pairs(
    graph: Mapping[str, Any],
    species: Mapping[str, Any],
    *,
    natoms: int | None = None,
) -> tuple[tuple[int, int], ...] | None:
    """Resolve the pairs used by the F2 geometry rule for one species.

    Priority:

    1. pairs declared on the species (``reaction_center_bonds`` / evidence),
    2. for a ``complex`` species: the forming-bond pairs of the steps whose
       reactants match the complex's precursor species (or, when unambiguous,
       the single forming-bond pair set shared by every step),
    3. for a species that is the *only* reactant of a step: that step's pairs.

    Atom indices must fit the available geometry; otherwise ``None`` is
    returned and F2 geometry features become ``missing``.
    """

    declared = sources.species_reaction_center_bonds(species)
    if declared:
        return _filter_pairs(declared, natoms)

    species_id = str(species.get("species_id") or "")
    role = str(species.get("role") or "")
    precursors = set(sources.species_precursor_ids(species))

    pair_sets: list[tuple[tuple[int, int], ...]] = []
    for step in sources.graph_steps(graph):
        pairs = sources.step_forming_pairs(step)
        if not pairs:
            continue
        reactants = {str(item) for item in step.get("reactants") or ()}
        if role == "complex":
            if precursors and not (precursors & reactants):
                continue
            pair_sets.append(pairs)
        elif species_id and reactants == {species_id}:
            pair_sets.append(pairs)

    if not pair_sets:
        return None
    unique = {tuple(sorted(pairs)) for pairs in pair_sets}
    if len(unique) == 1:
        return _filter_pairs(pair_sets[0], natoms)
    # Ambiguous center definitions are never guessed.
    return None


def _filter_pairs(
    pairs: Sequence[tuple[int, int]],
    natoms: int | None,
) -> tuple[tuple[int, int], ...] | None:
    if not pairs:
        return None
    if natoms is not None and any(
        int(a) >= natoms or int(b) >= natoms or int(a) < 0 or int(b) < 0 for a, b in pairs
    ):
        return None
    return tuple((int(a), int(b)) for a, b in pairs)


# ---------------------------------------------------------------------------
# Geometry-rule evaluation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GeometryRule:
    """Versioned F2 geometry rule."""

    rule_version: str
    distance_min: float
    distance_max: float
    angle_min: float
    angle_max: float
    require_all_forming_bonds: bool = True

    @classmethod
    def from_specs(cls, specs_bundle: Mapping[str, Any]) -> "GeometryRule":
        rule = sources.as_mapping(
            sources.as_mapping(specs_bundle.get("F2")).get("geometry_rule")
        )
        return cls(
            rule_version=str(rule.get("rule_version") or "geomrule.1"),
            distance_min=float(rule.get("forming_distance_min_angstrom", 0.0)),
            distance_max=float(rule.get("forming_distance_max_angstrom", 3.2)),
            angle_min=float(rule.get("angle_min_degree", 90.0)),
            angle_max=float(rule.get("angle_max_degree", 180.0)),
            require_all_forming_bonds=bool(rule.get("require_all_forming_bonds", True)),
        )

    def hit(self, distances: Sequence[float], angle: float | None) -> bool:
        if not distances:
            return False
        checks = [
            self.distance_min <= float(distance) <= self.distance_max
            for distance in distances
        ]
        distance_ok = all(checks) if self.require_all_forming_bonds else any(checks)
        if not distance_ok:
            return False
        if angle is not None and not (self.angle_min <= float(angle) <= self.angle_max):
            return False
        return True


def _angle_between_vectors(
    vector_a: Sequence[float], vector_b: Sequence[float]
) -> float | None:
    norm_a = math.sqrt(sum(component * component for component in vector_a))
    norm_b = math.sqrt(sum(component * component for component in vector_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return None
    cosine = sum(x * y for x, y in zip(vector_a, vector_b)) / (norm_a * norm_b)
    cosine = max(-1.0, min(1.0, cosine))
    return math.degrees(math.acos(cosine))


def reaction_center_angle(
    geometry: sources.XyzGeometry,
    pairs: Sequence[tuple[int, int]],
) -> float | None:
    """Reaction-center approach angle (degrees) from a geometry and center pairs.

    When the first two forming bonds share an atom, the angle is taken at that
    shared atom (the nitrone ``[3+2]`` signature).  Otherwise the angle between
    the two bond vectors is used.  ``None`` means the angle is undefined.
    """

    if len(pairs) < 2:
        return None
    first, second = pairs[0], pairs[1]
    shared = set(first) & set(second)
    if shared:
        center = shared.pop()
        atom_a = first[0] if first[1] == center else first[1]
        atom_b = second[0] if second[1] == center else second[1]
        if atom_a == atom_b:
            return None
        try:
            return geometry.angle(center, atom_a, atom_b)
        except ValueError:
            return None
    atom_a, atom_b = first
    atom_c, atom_d = second
    vector_a = tuple(
        geometry.atoms[atom_b][axis] - geometry.atoms[atom_a][axis] for axis in (1, 2, 3)
    )
    vector_b = tuple(
        geometry.atoms[atom_d][axis] - geometry.atoms[atom_c][axis] for axis in (1, 2, 3)
    )
    return _angle_between_vectors(vector_a, vector_b)


# ---------------------------------------------------------------------------
# Conformer collection
# ---------------------------------------------------------------------------


def _structured_geometry(
    evidence: Mapping[str, Any],
) -> tuple[tuple[float, ...] | None, float | None]:
    distances: tuple[float, ...] | None = None
    for key in ("forming_distances_angstrom", "center_distances_angstrom"):
        raw = evidence.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            values: list[float] = []
            for item in raw:
                try:
                    values.append(float(item))
                except (TypeError, ValueError):
                    values = []
                    break
            if values:
                distances = tuple(values)
                break
    angle: float | None = None
    for key in ("center_angle_degree", "forming_angle_degree"):
        try:
            angle = float(evidence.get(key))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            angle = None
        if angle is not None:
            break
    return distances, angle


def collect_conformers(
    ctx: sources.AssetContext,
    graph: Mapping[str, Any],
    species: Mapping[str, Any],
    specs_bundle: Mapping[str, Any],
) -> tuple[ConformerRecord, ...]:
    """Collect conformer assets for ``species`` as ensemble records."""

    species_id = str(species.get("species_id") or "")
    if not species_id:
        return ()
    job_types = {
        str(item)
        for item in sources.as_mapping(specs_bundle.get("F2")).get(
            "conformer_job_types", ("conformer_search",)
        )
    }
    selected: list[Mapping[str, Any]] = []
    for asset in sources.assets_for_species(ctx, species_id):
        job_type = sources.asset_job_type(asset)
        if job_type not in job_types:
            continue
        if job_type != "conformer_search" and not asset.get("conformer_id"):
            continue
        selected.append(asset)
    if not selected:
        return ()

    natoms = sources.natoms_hint(ctx, selected)
    pairs = resolve_species_center_pairs(graph, species, natoms=natoms) or ()

    records: list[ConformerRecord] = []
    for asset in selected:
        evidence = sources.asset_evidence(asset)
        energy = sources.asset_energy_hartree(asset)
        usable = sources.asset_is_usable(asset) and energy is not None
        distances, angle = _structured_geometry(evidence)
        geometry_source = "evidence" if distances is not None else None
        if distances is None:
            geometry, path = sources.asset_geometry(ctx, asset)
            if geometry is not None:
                if pairs and all(0 <= min(pair) and max(pair) < geometry.natoms for pair in pairs):
                    distances = tuple(geometry.distance(a, b) for a, b in pairs)
                    angle = reaction_center_angle(geometry, pairs)
                    geometry_source = path
        records.append(
            ConformerRecord(
                asset_id=sources.asset_id(asset),
                level=sources.asset_level(asset),
                method=sources.asset_energy_method(asset),
                energy_hartree=energy,
                usable=usable,
                distances=distances,
                angle=angle,
                geometry_source=geometry_source,
            )
        )
    return tuple(records)


# ---------------------------------------------------------------------------
# Feature computation
# ---------------------------------------------------------------------------


def _level_of(records: Sequence[ConformerRecord], specs_bundle: Mapping[str, Any]) -> str:
    for record in records:
        if record.usable:
            return record.level
    if records:
        return records[0].level
    return str(specs_bundle.get("default_level") or specs.DEFAULT_LEVEL)


def compute_conformer_features(
    ctx: sources.AssetContext,
    graph: Mapping[str, Any],
    species: Mapping[str, Any],
    specs_bundle: Mapping[str, Any],
) -> dict[str, specs.FeatureValue]:
    """Compute every F2 feature for one species."""

    records = collect_conformers(ctx, graph, species, specs_bundle)
    level = _level_of(records, specs_bundle)
    all_ids = tuple(sorted(record.asset_id for record in records))
    usable_ids = tuple(sorted(record.asset_id for record in records if record.usable))
    rule = GeometryRule.from_specs(specs_bundle)
    results: dict[str, specs.FeatureValue] = {}

    def fill_missing(reason: str) -> dict[str, specs.FeatureValue]:
        for feature_id in _F2_FEATURE_IDS:
            results.setdefault(
                feature_id,
                _MISSING(reason, level=level, source_asset_ids=all_ids),
            )
        return results

    if not records:
        return fill_missing("no_conformer_asset")

    energy_records = [
        record for record in records if record.usable and record.energy_hartree is not None
    ]
    n_valid = len(energy_records)
    results["F2.n_valid_conformers"] = _OK(n_valid, level=level, source_asset_ids=all_ids)

    geometry_records = [record for record in energy_records if record.distances]
    results["F2.n_geometry_valid_conformers"] = _OK(
        len(geometry_records), level=level, source_asset_ids=all_ids
    )

    if not energy_records:
        return fill_missing("zero_valid_conformers")

    energy_min = min(record.energy_hartree for record in energy_records)  # type: ignore[type-var]
    relative = {
        record.asset_id: (float(record.energy_hartree) - float(energy_min)) * HARTREE_TO_KCAL  # type: ignore[arg-type]
        for record in energy_records
    }
    values = list(relative.values())
    results["F2.relative_energy_span_kcal"] = _OK(
        max(values) - min(values), level=level, source_asset_ids=usable_ids
    )
    results["F2.relative_energy_mean_kcal"] = _OK(
        sum(values) / len(values), level=level, source_asset_ids=usable_ids
    )

    if not geometry_records:
        return fill_missing("geometry_unavailable")

    hits = [
        record
        for record in geometry_records
        if rule.hit(record.distances or (), record.angle)
    ]
    n_hit = len(hits)
    results["F2.n_hit_conformers"] = _OK(n_hit, level=level, source_asset_ids=all_ids)
    results["F2.hit_ratio"] = _OK(
        n_hit / len(geometry_records),
        level=level,
        source_asset_ids=usable_ids,
    )
    if n_hit == 0:
        results["F2.preorganization_energy_kcal"] = _MISSING(
            "zero_hits", level=level, source_asset_ids=usable_ids
        )
    else:
        results["F2.preorganization_energy_kcal"] = _OK(
            min(relative[record.asset_id] for record in hits),
            level=level,
            source_asset_ids=tuple(sorted(record.asset_id for record in hits)),
        )

    min_distances = [min(record.distances) for record in geometry_records if record.distances]
    mean_distances = [
        sum(record.distances) / len(record.distances)
        for record in geometry_records
        if record.distances
    ]
    results["F2.center_distance_min_angstrom"] = _OK(
        min(min_distances), level=level, source_asset_ids=usable_ids
    )
    results["F2.center_distance_mean_angstrom"] = _OK(
        sum(mean_distances) / len(mean_distances),
        level=level,
        source_asset_ids=usable_ids,
    )
    angles = [record.angle for record in geometry_records if record.angle is not None]
    if angles:
        results["F2.center_angle_mean_degree"] = _OK(
            sum(angles) / len(angles), level=level, source_asset_ids=usable_ids
        )
    else:
        results["F2.center_angle_mean_degree"] = _MISSING(
            "geometry_unavailable", level=level, source_asset_ids=usable_ids
        )
    return fill_missing("not_computed")


__all__ = [
    "ConformerRecord",
    "GeometryRule",
    "collect_conformers",
    "compute_conformer_features",
    "reaction_center_angle",
    "resolve_species_center_pairs",
]
