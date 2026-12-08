"""F2 conformer-ensemble descriptors.

The F2 family describes the *conformer ensemble* of a species without any QC
call: relative electronic energies, reaction-center distance/angle statistics,
the fraction of conformers that satisfy a versioned geometry rule, and the
preorganisation energy of the lowest hit conformer.

Data sources, in resolution order:

* per-conformer assets (``conformer_id`` set) and their structured evidence
  (``energy.hartree``, ``forming_distances_angstrom`` / ``center_angle_degree``)
  -- the contract path,
* an ensemble declared by a ``conformer_search`` asset
  (``evidence["conformer_ensemble"]``) or hinted by
  ``evidence["conformer_source"]``,
* the conventional CREST job layout
  ``<work_dir>/work/jobs/<obligation_id>/crest_conformers.xyz``
  (plus ``crest.energies``),
* ``missing`` + reason.

A multi-frame XYZ is parsed deterministically: every frame must carry the
species' atom count (a mismatching frame is skipped and counted), the frame
comment carries the absolute GFN2-xTB energy in hartree, and the parsed
ensemble is capped at :data:`ENSEMBLE_CONFORMER_CAP` members.  Reaction-centre
distances and angles are measured in *the species' own geometry order*,
resolved through :mod:`rph_features.sources`' map-table helpers -- a product's
conformers are embedded from the product's mapped SMILES, so the reactant's
index space must never be reused.

Only electronic energies are used -- no population, thermal or Gibbs
corrections, and no experimental temperature is ever read.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.utils.constants import HARTREE_TO_KCAL

from rph_features import sources, specs

logger = logging.getLogger(__name__)

_MISSING = specs.FeatureValue.missing
_OK = specs.FeatureValue.ok

#: Hard cap on conformers expanded from one ensemble file.  A larger ensemble
#: is deterministically truncated and ``truncated`` is recorded in the feature
#: provenance, so a consumer can tell a capped ensemble from a complete one.
ENSEMBLE_CONFORMER_CAP = 1000

#: Energy differences smaller than this are numerical noise, not a reordering.
_ENERGY_TOLERANCE_HARTREE = 1e-6

#: A decimal float (a plain integer is not treated as an energy hint).
_DECIMAL_FLOAT = re.compile(r"[-+]?\d+\.\d+(?:[eE][-+]?\d+)?")

#: Conventional CREST file names inside ``<work_dir>/work/jobs/<obligation>/``.
_CONVENTIONAL_GEOMETRY_NAME = "crest_conformers.xyz"
_CONVENTIONAL_ENERGY_NAME = "crest.energies"
_JOB_DIR_PARTS = ("work", "jobs")

_F2_FEATURE_IDS = tuple(
    definition["feature_id"]
    for definition in specs.feature_defs("species")
    if definition["family"] == "F2"
)


@dataclass(frozen=True)
class ConformerRecord:
    """One conformer viewed as an ensemble member."""

    asset_id: str
    level: str
    method: str | None
    energy_hartree: float | None
    usable: bool
    distances: tuple[float, ...] | None = None
    angle: float | None = None
    geometry_source: str | None = None


@dataclass(frozen=True)
class XyzFrame:
    """One frame of a multi-frame XYZ file."""

    geometry: sources.XyzGeometry
    energy_hartree: float | None
    comment: str = ""


@dataclass(frozen=True)
class XyzEnsemble:
    """Deterministically parsed multi-frame XYZ ensemble."""

    frames: tuple[XyzFrame, ...] = ()
    n_frames_total: int = 0
    n_frames_skipped: int = 0
    truncated: bool = False
    source: str | None = None


@dataclass(frozen=True)
class EnsembleSource:
    """Where a conformer ensemble was found and how to interpret it."""

    geometry_path: Path
    energy_path: Path | None = None
    method: str | None = None
    n_conformers_declared: int | None = None
    origin: str = "conventional"


@dataclass(frozen=True)
class ConformerCollection:
    """Conformer records of one species plus why an ensemble stayed unusable."""

    records: tuple[ConformerRecord, ...] = ()
    reason: str | None = None
    provenance: Mapping[str, Any] = field(default_factory=dict)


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
    2. the species' *own* mapped-SMILES index space (``species_map_table``)
       translated through the step's bond edits, so a product's conformers are
       never measured with the reactant's atom indices,
    3. the explicit ``a_xyz_idx``/``b_xyz_idx`` pairs recorded by the executor.

    Atom indices must fit the available geometry; otherwise ``None`` is
    returned and F2 geometry features become ``missing``.
    """

    pairs, _source, _reason = _resolve_species_center_pairs_status(
        graph, species, natoms=natoms
    )
    return pairs


def _resolve_species_center_pairs_status(
    graph: Mapping[str, Any],
    species: Mapping[str, Any],
    *,
    natoms: int | None = None,
) -> tuple[
    tuple[tuple[int, int], ...] | None,
    str | None,
    str | None,
]:
    """Return ``(pairs, index_space, reason)`` for the F2 geometry rule."""

    declared = sources.species_reaction_center_bonds(species)
    if declared:
        filtered = _filter_pairs(declared, natoms)
        if filtered:
            return filtered, "species_declaration", None
        return None, None, "geometry_index_invalid"

    species_id = str(species.get("species_id") or "")
    role = str(species.get("role") or "")
    precursors = set(sources.species_precursor_ids(species))

    reactant_steps: list[Mapping[str, Any]] = []
    product_steps: list[Mapping[str, Any]] = []
    for step in sources.graph_steps(graph):
        reactants = {str(item) for item in step.get("reactants") or ()}
        products = {str(item) for item in step.get("products") or ()}
        if role == "complex":
            if precursors and not (precursors & reactants):
                continue
            reactant_steps.append(step)
        elif species_id and reactants == {species_id}:
            reactant_steps.append(step)
        if species_id and species_id in products:
            product_steps.append(step)

    # 1. The species' own mapped-SMILES index space (the deterministic space of
    #    a conformer embedded from that species' mapped SMILES).  A product's
    #    conformers are embedded from the *product's* SMILES, so its own map
    #    table is the only correct index space.
    if sources.species_map_table(species):
        mapped_sets: list[tuple[tuple[int, int], ...]] = []
        last_reason: str | None = None
        ordered_steps: list[Mapping[str, Any]] = []
        for step in reactant_steps + product_steps:
            if not any(step is existing for existing in ordered_steps):
                ordered_steps.append(step)
        for step in ordered_steps:
            mapped, reason = sources.species_forming_pairs_status(
                species, step, natoms=natoms
            )
            if mapped:
                if tuple(sorted(mapped)) not in {
                    tuple(sorted(existing)) for existing in mapped_sets
                }:
                    mapped_sets.append(tuple(mapped))
            elif reason:
                last_reason = reason
        if len(mapped_sets) == 1:
            return mapped_sets[0], "mapped_smiles", None
        if len(mapped_sets) > 1:
            # Ambiguous center definitions are never guessed.
            return None, None, "ambiguous_reaction_center"
        if last_reason:
            # Fall through to explicit geometry, which may still be recorded.
            mapped_failure = last_reason
        else:
            mapped_failure = None
    else:
        mapped_failure = None

    # 2. Explicit executor-recorded XYZ indices (reactant/TS index space only).
    explicit_sets: list[tuple[tuple[int, int], ...]] = []
    for step in reactant_steps:
        explicit = sources.step_forming_pairs(step)
        if explicit and tuple(sorted(explicit)) not in {
            tuple(sorted(existing)) for existing in explicit_sets
        }:
            explicit_sets.append(tuple(explicit))
    if len(explicit_sets) == 1:
        filtered = _filter_pairs(explicit_sets[0], natoms)
        if filtered:
            return filtered, "explicit_xyz", None
        return None, None, "geometry_index_invalid"
    if len(explicit_sets) > 1:
        return None, None, "ambiguous_reaction_center"
    return None, None, mapped_failure or "no_reaction_center_definition"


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
    shared atom (the nitrone ``[3+2]`` signature).  Otherwise the angle is the
    one subtended at the *virtual shared centre* of the two approach vectors,
    ``180 - angle(v1, v2)``, which is invariant under swapping the two atoms of
    a pair (a forming bond is an unordered pair, so ``angle(v1, v2)`` alone
    would flip to ``180 - theta`` on a re-ordered edit).  ``None`` means the
    angle is undefined.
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
    vector_angle = _angle_between_vectors(vector_a, vector_b)
    if vector_angle is None:
        return None
    return 180.0 - vector_angle


# ---------------------------------------------------------------------------
# Multi-frame XYZ parsing
# ---------------------------------------------------------------------------


def _energy_from_comment(comment: str) -> float | None:
    """Read the electronic energy (hartree) from a frame comment, if present."""

    text = str(comment or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    match = _DECIMAL_FLOAT.search(text)
    if match is None:
        return None
    try:
        return float(match.group(0))
    except ValueError:  # pragma: no cover - regex guarantees a float
        return None


def _parse_atom_block(
    lines: Sequence[str], start: int, natoms: int, *, path: Path
) -> tuple[tuple[str, float, float, float], ...]:
    atoms: list[tuple[str, float, float, float]] = []
    for offset, atom_line in enumerate(lines[start : start + natoms]):
        parts = atom_line.split()
        if len(parts) < 4:
            raise ValueError(
                f"invalid XYZ atom line at frame line {start + offset + 1}: {atom_line!r}"
            )
        try:
            atoms.append(
                (parts[0], float(parts[1]), float(parts[2]), float(parts[3]))
            )
        except ValueError as exc:
            raise ValueError(
                f"invalid XYZ coordinate at frame line {start + offset + 1}: {atom_line!r}"
            ) from exc
    return tuple(atoms)


def read_xyz_ensemble(
    path: Path,
    *,
    expected_natoms: int | None = None,
    cap: int | None = None,
) -> XyzEnsemble:
    """Parse a multi-frame XYZ file deterministically.

    A frame whose declared atom count differs from ``expected_natoms`` is
    skipped and counted (never silently merged); when ``expected_natoms`` is
    ``None`` the first readable frame fixes it.  Frame comments are read as the
    absolute electronic energy in hartree (a plain float, or the first decimal
    float inside a longer comment).  Parsing stops storing frames after ``cap``
    members but keeps scanning the file so ``truncated`` can be reported.
    """

    resolved_cap = ENSEMBLE_CONFORMER_CAP if cap is None else int(cap)
    if resolved_cap < 1:
        raise ValueError("conformer ensemble cap must be positive")

    xyz_path = Path(path)
    try:
        lines = xyz_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError as exc:
        raise ValueError(f"xyz file not found: {xyz_path}") from exc

    frames: list[XyzFrame] = []
    n_total = 0
    n_skipped = 0
    truncated = False
    expected = expected_natoms
    position = 0
    while position < len(lines):
        header = lines[position].strip()
        if not header:
            position += 1
            continue
        try:
            declared = int(header.split()[0])
        except (IndexError, ValueError) as exc:
            raise ValueError(
                f"invalid XYZ atom count at line {position + 1} of {xyz_path}"
            ) from exc
        if declared < 1:
            raise ValueError(
                f"invalid XYZ atom count {declared} at line {position + 1} of {xyz_path}"
            )
        comment = lines[position + 1].strip() if position + 1 < len(lines) else ""
        block_start = position + 2
        block_end = block_start + declared
        if block_end > len(lines):
            raise ValueError(
                f"truncated XYZ frame at line {position + 1} of {xyz_path}"
            )
        position = block_end
        n_total += 1
        effective = expected if expected is not None else declared
        if declared != effective:
            n_skipped += 1
            logger.debug(
                "skipping XYZ frame %d of %s: %d atoms != species %d",
                n_total,
                xyz_path,
                declared,
                effective,
            )
            continue
        if expected is None:
            expected = declared
        try:
            atoms = _parse_atom_block(lines, block_start, declared, path=xyz_path)
        except ValueError as exc:
            n_skipped += 1
            logger.warning("skipping malformed XYZ frame in %s: %s", xyz_path, exc)
            continue
        if len(frames) >= resolved_cap:
            truncated = True
            continue
        frames.append(
            XyzFrame(
                geometry=sources.XyzGeometry(atoms=atoms),
                energy_hartree=_energy_from_comment(comment),
                comment=comment,
            )
        )
    if n_skipped:
        logger.warning(
            "conformer ensemble %s: skipped %d of %d frames",
            xyz_path,
            n_skipped,
            n_total,
        )
    return XyzEnsemble(
        frames=tuple(frames),
        n_frames_total=n_total,
        n_frames_skipped=n_skipped,
        truncated=truncated,
        source=str(xyz_path),
    )


def _read_crest_energies(path: Path) -> tuple[float, ...] | None:
    """Read relative energies (kcal/mol) from a ``crest.energies`` table."""

    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    values: list[float] = []
    for line in lines:
        columns = line.split()
        if len(columns) < 2:
            continue
        try:
            values.append(float(columns[1]))
        except ValueError:
            continue
    return tuple(values) if values else None


def _crosscheck_energy_file(
    ensemble: XyzEnsemble, energy_path: Path | None
) -> str | None:
    """Confirm the first frame is the lowest conformer (frame comments rule)."""

    if energy_path is None or not ensemble.frames:
        return None
    if _read_crest_energies(energy_path) is None:
        logger.debug("unreadable crest.energies alongside %s", energy_path)
        return None
    first_energy = ensemble.frames[0].energy_hartree
    energies = [
        frame.energy_hartree
        for frame in ensemble.frames
        if frame.energy_hartree is not None
    ]
    if first_energy is None or not energies:
        return None
    if first_energy > min(energies) + _ENERGY_TOLERANCE_HARTREE:
        logger.warning(
            "conformer ensemble %s: first frame (%r hartree) is not the lowest of "
            "the ensemble; using the frame comments as recorded",
            ensemble.source,
            first_energy,
        )
        return "first_frame_not_minimum"
    return "first_frame_is_minimum"


# ---------------------------------------------------------------------------
# Ensemble file resolution
# ---------------------------------------------------------------------------


def _work_dirs_for_asset(ctx: sources.AssetContext, asset: Mapping[str, Any]) -> tuple[Path, ...]:
    """Work directories to search for one asset's files (see sources)."""

    return sources.asset_work_dirs(ctx, asset)


def _resolve_against(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    value: Any,
) -> Path | None:
    return sources.resolve_asset_path(ctx, asset, value, must_exist=True)


def _display_path(
    ctx: sources.AssetContext, asset: Mapping[str, Any], path: Path
) -> str:
    """Render ``path`` relative to the asset's work dir when possible."""

    target = Path(path)
    for base in _work_dirs_for_asset(ctx, asset):
        try:
            return str(target.relative_to(base))
        except ValueError:
            continue
    return str(target)


def _as_positive_int(value: Any) -> int | None:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _ensemble_method(
    asset: Mapping[str, Any], declared: Mapping[str, Any]
) -> str | None:
    options = sources.as_mapping(asset.get("job_spec_options"))
    for value in (
        declared.get("energy_method"),
        sources.asset_energy_method(asset),
        options.get("method"),
    ):
        text = str(value or "").strip()
        if text:
            return text
    return None


def _ensemble_hint_path(
    ctx: sources.AssetContext, asset: Mapping[str, Any]
) -> Path | None:
    """Locate a conventional ensemble named by ``evidence.conformer_source``."""

    evidence = sources.asset_evidence(asset)
    raw = str(evidence.get("conformer_source") or "")
    if ".xyz" not in raw.lower():
        return None
    obligation_id = str(asset.get("obligation_id") or "").strip()
    for name in re.findall(r"[A-Za-z0-9_.\-]+\.xyz", raw):
        for base in _work_dirs_for_asset(ctx, asset):
            candidates = [base / name]
            if obligation_id:
                candidates.append(base.joinpath(*_JOB_DIR_PARTS, obligation_id, name))
            for candidate in candidates:
                if candidate.is_file():
                    return candidate
    return None


def _conventional_ensemble_paths(
    ctx: sources.AssetContext, asset: Mapping[str, Any]
) -> tuple[Path, Path | None] | None:
    obligation_id = str(asset.get("obligation_id") or "").strip()
    if not obligation_id:
        return None
    for base in _work_dirs_for_asset(ctx, asset):
        job_dir = base.joinpath(*_JOB_DIR_PARTS, obligation_id)
        geometry = job_dir / _CONVENTIONAL_GEOMETRY_NAME
        if not geometry.is_file():
            continue
        energy = job_dir / _CONVENTIONAL_ENERGY_NAME
        return geometry, energy if energy.is_file() else None
    return None


def _resolve_ensemble_source(
    ctx: sources.AssetContext, asset: Mapping[str, Any]
) -> tuple[EnsembleSource | None, str | None]:
    """Resolve one conformer_search asset to an ensemble file.

    Returns ``(source, failure_reason)``: ``failure_reason`` is set only when an
    ensemble was *declared* (or the conventional file exists) but cannot be
    reached, so a caller can tell "no ensemble" from "broken ensemble".
    """

    evidence = sources.asset_evidence(asset)
    declared = sources.as_mapping(evidence.get("conformer_ensemble"))
    failure: str | None = None
    if declared:
        raw_geometry = declared.get("geometry_file") or declared.get("geometry")
        n_declared = _as_positive_int(declared.get("n_conformers"))
        method = _ensemble_method(asset, declared)
        geometry_path = _resolve_against(ctx, asset, raw_geometry)
        if geometry_path is not None:
            energy_path: Path | None = None
            raw_energy = declared.get("energy_file") or declared.get("energies_file")
            if raw_energy:
                energy_path = _resolve_against(ctx, asset, raw_energy)
            return (
                EnsembleSource(
                    geometry_path=geometry_path,
                    energy_path=energy_path,
                    method=method,
                    n_conformers_declared=n_declared,
                    origin="evidence",
                ),
                None,
            )
        failure = "conformer_ensemble_unreadable"

    hint_path = _ensemble_hint_path(ctx, asset)
    if hint_path is not None:
        energy_path = hint_path.parent / _CONVENTIONAL_ENERGY_NAME
        return (
            EnsembleSource(
                geometry_path=hint_path,
                energy_path=energy_path if energy_path.is_file() else None,
                method=_ensemble_method(asset, {}),
                n_conformers_declared=None,
                origin="conformer_source",
            ),
            None,
        )

    conventional = _conventional_ensemble_paths(ctx, asset)
    if conventional is not None:
        geometry_path, energy_path = conventional
        return (
            EnsembleSource(
                geometry_path=geometry_path,
                energy_path=energy_path,
                method=_ensemble_method(asset, {}),
                n_conformers_declared=None,
                origin="conventional",
            ),
            None,
        )
    return None, failure


def _load_ensemble(
    source: EnsembleSource, natoms: int | None
) -> tuple[XyzEnsemble | None, str | None]:
    try:
        ensemble = read_xyz_ensemble(
            source.geometry_path,
            expected_natoms=natoms,
            cap=ENSEMBLE_CONFORMER_CAP,
        )
    except (OSError, ValueError) as exc:
        logger.warning(
            "unreadable conformer ensemble %s: %s", source.geometry_path, exc
        )
        return None, "conformer_ensemble_unreadable"
    if not ensemble.frames:
        logger.warning(
            "conformer ensemble %s contains no usable frame", source.geometry_path
        )
        return None, "conformer_ensemble_unreadable"
    if (
        source.n_conformers_declared is not None
        and source.n_conformers_declared != ensemble.n_frames_total
    ):
        logger.warning(
            "conformer ensemble %s declares %d conformers but holds %d frames",
            source.geometry_path,
            source.n_conformers_declared,
            ensemble.n_frames_total,
        )
    return ensemble, None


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


def _center_geometry(
    geometry: sources.XyzGeometry,
    pairs: Sequence[tuple[int, int]],
) -> tuple[tuple[float, ...] | None, float | None]:
    if not pairs:
        return None, None
    if any(
        int(a) < 0 or int(b) < 0 or max(int(a), int(b)) >= geometry.natoms
        for a, b in pairs
    ):
        return None, None
    return (
        tuple(geometry.distance(a, b) for a, b in pairs),
        reaction_center_angle(geometry, pairs),
    )


def _legacy_record(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    pairs: Sequence[tuple[int, int]],
) -> ConformerRecord:
    """The contract path: one asset == one conformer."""

    evidence = sources.asset_evidence(asset)
    energy = sources.asset_energy_hartree(asset)
    usable = sources.asset_is_usable(asset) and energy is not None
    distances, angle = _structured_geometry(evidence)
    geometry_source = "evidence" if distances is not None else None
    if distances is None:
        geometry, path = sources.asset_geometry(ctx, asset)
        if geometry is not None:
            distances, angle = _center_geometry(geometry, pairs)
            if distances is not None:
                geometry_source = path
    return ConformerRecord(
        asset_id=sources.asset_id(asset),
        level=sources.asset_level(asset),
        method=sources.asset_energy_method(asset),
        energy_hartree=energy,
        usable=usable,
        distances=distances,
        angle=angle,
        geometry_source=geometry_source,
    )


def _ensemble_records(
    asset: Mapping[str, Any],
    source: EnsembleSource,
    ensemble: XyzEnsemble,
    pairs: Sequence[tuple[int, int]],
) -> list[ConformerRecord]:
    level = sources.asset_level(asset)
    asset_id = sources.asset_id(asset)
    records: list[ConformerRecord] = []
    for index, frame in enumerate(ensemble.frames):
        distances, angle = _center_geometry(frame.geometry, pairs)
        records.append(
            ConformerRecord(
                asset_id=asset_id,
                level=level,
                method=source.method,
                energy_hartree=frame.energy_hartree,
                usable=True,
                distances=distances,
                angle=angle,
                geometry_source=f"{source.geometry_path}#frame={index}",
            )
        )
    return records


def collect_conformer_ensemble(
    ctx: sources.AssetContext,
    graph: Mapping[str, Any],
    species: Mapping[str, Any],
    specs_bundle: Mapping[str, Any],
) -> ConformerCollection:
    """Collect the conformer ensemble of ``species`` as ensemble records.

    Per-conformer assets keep the contract path.  A usable ``conformer_search``
    asset with a resolvable ensemble file is expanded into one record per frame
    instead; the rest of its metadata (level/method/path) stays attached.
    """

    species_id = str(species.get("species_id") or "")
    if not species_id:
        return ConformerCollection()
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
        return ConformerCollection()

    natoms = sources.natoms_hint(ctx, selected)
    pairs, pairs_source, pairs_reason = _resolve_species_center_pairs_status(
        graph, species, natoms=natoms
    )
    center_pairs = pairs or ()

    records: list[ConformerRecord] = []
    ensemble_info: list[dict[str, Any]] = []
    ensemble_reason: str | None = None
    for asset in selected:
        if sources.asset_job_type(asset) == "conformer_search" and sources.asset_is_usable(asset):
            source, failure = _resolve_ensemble_source(ctx, asset)
            ensemble: XyzEnsemble | None = None
            if source is not None:
                ensemble, load_failure = _load_ensemble(source, natoms)
                if ensemble is None:
                    failure = load_failure
            if source is not None and ensemble is not None:
                records.extend(
                    _ensemble_records(asset, source, ensemble, center_pairs)
                )
                asset_evidence = sources.asset_evidence(asset)
                ensemble_evidence = sources.as_mapping(
                    asset_evidence.get("conformer_ensemble")
                )
                thermo_evidence = sources.as_mapping(
                    asset_evidence.get("thermochemistry")
                )
                ensemble_info.append(
                    {
                        "asset_id": sources.asset_id(asset),
                        "origin": source.origin,
                        "geometry_file": _display_path(
                            ctx, asset, source.geometry_path
                        ),
                        "energy_file": (
                            _display_path(ctx, asset, source.energy_path)
                            if source.energy_path is not None
                            else None
                        ),
                        "energy_method": source.method,
                        # D5/D18 provenance: the free-energy basis and the
                        # thermo scope are part of how this ensemble was made,
                        # not just self-description.
                        "energy_basis": str(
                            ensemble_evidence.get("energy_basis") or ""
                        ),
                        "thermo_scope_actual": str(
                            ensemble_evidence.get("thermo_scope_actual")
                            or thermo_evidence.get("thermo_scope_actual")
                            or ""
                        ),
                        "yield_tier": str(
                            asset_evidence.get("yield_tier") or ""
                        ),
                        "n_conformers_declared": source.n_conformers_declared,
                        "n_frames": len(ensemble.frames),
                        "n_frames_total": ensemble.n_frames_total,
                        "n_frames_skipped": ensemble.n_frames_skipped,
                        "n_frames_without_energy": sum(
                            1
                            for frame in ensemble.frames
                            if frame.energy_hartree is None
                        ),
                        "truncated": ensemble.truncated,
                        "energy_crosscheck": _crosscheck_energy_file(
                            ensemble, source.energy_path
                        ),
                    }
                )
                continue
            if failure:
                logger.warning(
                    "conformer_search asset %s of %s has no readable ensemble (%s); "
                    "falling back to its structured record",
                    sources.asset_id(asset),
                    species_id,
                    failure,
                )
                if ensemble_reason is None:
                    ensemble_reason = failure
        records.append(_legacy_record(ctx, asset, center_pairs))

    provenance: dict[str, Any] = {
        "natoms": natoms,
        "center_pairs": [list(pair) for pair in center_pairs],
        "center_pairs_source": pairs_source,
        "center_pairs_reason": pairs_reason,
        "ensemble_sources": ensemble_info,
        "n_conformer_records": len(records),
        "n_usable_conformer_records": sum(1 for record in records if record.usable),
    }
    if ensemble_reason:
        provenance["reason"] = ensemble_reason
    return ConformerCollection(
        records=tuple(records),
        reason=ensemble_reason,
        provenance=provenance,
    )


def collect_conformers(
    ctx: sources.AssetContext,
    graph: Mapping[str, Any],
    species: Mapping[str, Any],
    specs_bundle: Mapping[str, Any],
) -> tuple[ConformerRecord, ...]:
    """Collect conformer records for ``species`` (provenance-free wrapper)."""

    return collect_conformer_ensemble(ctx, graph, species, specs_bundle).records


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
    *,
    provenance: dict[str, Any] | None = None,
) -> dict[str, specs.FeatureValue]:
    """Compute every F2 feature for one species.

    ``provenance`` (optional) receives one entry per species describing how the
    ensemble was resolved: file, frame counts, truncation and the reaction
    centre index space.  It is the caller's job to expose it in the bundle.
    """

    collection = collect_conformer_ensemble(ctx, graph, species, specs_bundle)
    records = collection.records
    species_id = str(species.get("species_id") or "")
    if provenance is not None and species_id and collection.provenance:
        provenance[species_id] = dict(collection.provenance)
    level = _level_of(records, specs_bundle)
    all_ids = tuple(sorted({record.asset_id for record in records}))
    usable_ids = tuple(sorted({record.asset_id for record in records if record.usable}))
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
        return fill_missing(collection.reason or "no_conformer_asset")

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
        return fill_missing(collection.reason or "zero_valid_conformers")

    energy_min = min(record.energy_hartree for record in energy_records)  # type: ignore[type-var]
    relative_pairs = [
        (
            record,
            (float(record.energy_hartree) - float(energy_min)) * HARTREE_TO_KCAL,  # type: ignore[arg-type]
        )
        for record in energy_records
    ]
    values = [relative for _record, relative in relative_pairs]
    results["F2.relative_energy_span_kcal"] = _OK(
        max(values) - min(values), level=level, source_asset_ids=usable_ids
    )
    results["F2.relative_energy_mean_kcal"] = _OK(
        sum(values) / len(values), level=level, source_asset_ids=usable_ids
    )

    if not geometry_records:
        return fill_missing("geometry_unavailable")

    hits = [
        (record, relative)
        for record, relative in relative_pairs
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
            min(relative for _record, relative in hits),
            level=level,
            source_asset_ids=tuple(sorted({record.asset_id for record, _ in hits})),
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
    "ENSEMBLE_CONFORMER_CAP",
    "ConformerCollection",
    "ConformerRecord",
    "EnsembleSource",
    "GeometryRule",
    "XyzEnsemble",
    "XyzFrame",
    "collect_conformer_ensemble",
    "collect_conformers",
    "compute_conformer_features",
    "read_xyz_ensemble",
    "reaction_center_angle",
    "resolve_species_center_pairs",
]
