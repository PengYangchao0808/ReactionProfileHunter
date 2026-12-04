"""Read-only evidence resolution for :mod:`rph_features`.

This module is the only place that knows how to turn the two upstream exchange
artifacts into evidence:

* ``qc_asset.v1.json`` (:mod:`rph_core.v5.contracts`) -- the *primary* data
  source.  Structured asset fields (``energy``, ``evidence``, ``units``,
  ``status``, ``role``, ``level``, ``geometry_sha256``, ``files``) are preferred;
  files are treated as optional provenance pointers because Agent C's dry-run
  assets intentionally need not materialise them.
* refinement manifests produced by :mod:`rph_core.steps.refinement.manifest_io`
  -- only referenced (and optionally validated) for F3.

Everything in this module is pure and read-only: no QC code is imported, no
subprocess is launched, nothing is written.  All file resolution goes through
the ``work_dir`` supplied by the caller.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rph_core.utils.constants import HARTREE_TO_KCAL
from rph_core.v5 import contracts

from rph_features import specs

logger = logging.getLogger(__name__)

#: Job types whose assets may define the F1 electronic-structure channel.
F1_CHANNEL_JOB_TYPES = frozenset(
    {"single_point", "geometry_opt", "frequency", "ts_opt", "irc"}
)

#: Valid ``energy.reference`` values kept when resolving reference energies.
ENERGY_REFERENCES = frozenset({"gas", "vacuum", "solvent", "implicit", "explicit", ""})


# ---------------------------------------------------------------------------
# Asset index normalization
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AssetContext:
    """Normalized, read-only view over a ``qc_asset.v1.json`` payload."""

    payload: Mapping[str, Any]
    assets: tuple[Mapping[str, Any], ...]
    work_dir: Path
    profile_id: str
    profile_ids: tuple[str, ...]
    run_id: str | None
    schema_version: str | None
    manifest_hints: tuple[Mapping[str, Any], ...] = ()

    def asset_by_id(self, asset_id: Any) -> Mapping[str, Any] | None:
        text = str(asset_id or "")
        for asset in self.assets:
            if str(asset.get("asset_id") or "") == text:
                return asset
        return None


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def as_mapping(value: Any) -> Mapping[str, Any]:
    """Public alias for :func:`_as_mapping` (evidence dictionaries)."""

    return _as_mapping(value)


def species_precursor_ids(species: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the precursor species ids declared on a derived species."""

    origin = _as_mapping(species.get("origin"))
    values = origin.get("precursor_species_ids")
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return ()
    return tuple(str(item) for item in values if str(item or "").strip())


def normalize_asset_index(asset_index: Any, *, work_dir: Path | str | None = None) -> AssetContext:
    """Normalize the many accepted ``asset_index`` shapes into a context.

    Accepted inputs:

    * the full ``qc_asset.v1.json`` payload (``{"assets": [...]}``),
    * a mapping ``{asset_id: asset_entry}``,
    * a sequence of asset entries,
    * a path to one of the JSON files above.
    """

    resolved_work_dir = Path(work_dir) if work_dir is not None else Path.cwd()
    payload: Mapping[str, Any] = {}
    raw_entries: Sequence[Any] = ()

    if asset_index is None:
        raw_entries = ()
    elif isinstance(asset_index, (str, Path)):
        payload = _read_json_mapping(Path(asset_index))
        raw_entries = payload.get("assets") or ()
    elif isinstance(asset_index, Mapping):
        if isinstance(asset_index.get("assets"), Sequence) and not isinstance(
            asset_index.get("assets"), (str, bytes)
        ):
            payload = asset_index
            raw_entries = asset_index.get("assets") or ()
        elif all(isinstance(item, Mapping) for item in asset_index.values()):
            raw_entries = list(asset_index.values())
        else:
            payload = asset_index
            raw_entries = asset_index.get("asset_index") or ()
    elif isinstance(asset_index, Sequence):
        raw_entries = asset_index
    else:  # pragma: no cover - defensive
        raise contracts.ContractError(
            f"asset_index must be a qc_asset payload, mapping, sequence or path; got {type(asset_index).__name__}"
        )

    entries: list[Mapping[str, Any]] = []
    for index, entry in enumerate(raw_entries):
        if not isinstance(entry, Mapping):
            raise contracts.ContractError(f"asset_index[{index}] is not a JSON object")
        entries.append(entry)
    entries.sort(key=lambda item: str(item.get("asset_id") or ""))

    profile_ids = tuple(
        sorted(
            {
                str(entry.get("profile_id") or "")
                for entry in entries
                if str(entry.get("profile_id") or "")
            }
        )
    )
    payload_profile = str(payload.get("profile_id") or "") if isinstance(payload, Mapping) else ""
    if payload_profile:
        profile_id = payload_profile
    elif profile_ids:
        profile_id = _most_common(
            [str(entry.get("profile_id") or "") for entry in entries if entry.get("profile_id")]
        )
    else:
        profile_id = "unprofiled"

    hints: list[Mapping[str, Any]] = []
    for key in ("manifests", "refinement_manifests"):
        value = payload.get(key) if isinstance(payload, Mapping) else None
        if isinstance(value, Mapping):
            for step_id, path_value in value.items():
                hints.append({"step_id": str(step_id), "path": str(path_value)})
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for item in value:
                if isinstance(item, Mapping):
                    hints.append(dict(item))

    return AssetContext(
        payload=payload,
        assets=tuple(entries),
        work_dir=resolved_work_dir,
        profile_id=profile_id,
        profile_ids=profile_ids,
        run_id=str(payload.get("run_id")) if payload.get("run_id") else None,
        schema_version=str(payload.get("schema_version")) if payload.get("schema_version") else None,
        manifest_hints=tuple(hints),
    )


def _read_json_mapping(path: Path) -> Mapping[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise contracts.ContractError(f"asset index file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise contracts.ContractError(f"invalid JSON in asset index {path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise contracts.ContractError(f"asset index {path} must contain a JSON object")
    return data


def _most_common(values: Iterable[str]) -> str:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


# ---------------------------------------------------------------------------
# Small asset accessors
# ---------------------------------------------------------------------------


def asset_id(asset: Mapping[str, Any]) -> str:
    return str(asset.get("asset_id") or "")


def asset_status(asset: Mapping[str, Any]) -> str:
    return str(asset.get("status") or "")


def asset_is_usable(asset: Mapping[str, Any]) -> bool:
    """An asset is usable when its lifecycle status is ``done``."""

    return asset_status(asset) == "done"


def asset_level(asset: Mapping[str, Any]) -> str:
    return str(asset.get("level") or specs.DEFAULT_LEVEL)


def asset_role(asset: Mapping[str, Any]) -> str:
    return str(asset.get("role") or "")


def asset_job_type(asset: Mapping[str, Any]) -> str:
    return str(asset.get("job_type") or "")


def asset_species_id(asset: Mapping[str, Any]) -> str:
    return str(asset.get("species_id") or "")


def asset_step_id(asset: Mapping[str, Any]) -> str:
    return str(asset.get("step_id") or "")


def asset_profile_id(asset: Mapping[str, Any]) -> str:
    return str(asset.get("profile_id") or "")


def asset_geometry_hash(asset: Mapping[str, Any]) -> str:
    return str(asset.get("geometry_sha256") or "").replace("sha256:", "").strip()


def asset_evidence(asset: Mapping[str, Any]) -> Mapping[str, Any]:
    return _as_mapping(asset.get("evidence"))


def asset_units(asset: Mapping[str, Any]) -> Mapping[str, Any]:
    return _as_mapping(asset.get("units"))


def asset_energy_entry(asset: Mapping[str, Any]) -> Mapping[str, Any]:
    return _as_mapping(asset.get("energy"))


def asset_energy_hartree(asset: Mapping[str, Any]) -> float | None:
    """Return the structured electronic energy in hartree, if finite."""

    energy = asset_energy_entry(asset)
    value = energy.get("hartree")
    if value is None:
        evidence = asset_evidence(asset)
        value = evidence.get("energy_hartree")
        if value is None:
            value = evidence.get("electronic_energy_hartree")
    return _as_finite_float(value)


def asset_energy_method(asset: Mapping[str, Any]) -> str | None:
    energy = asset_energy_entry(asset)
    for value in (
        energy.get("method"),
        asset_evidence(asset).get("method"),
        asset_evidence(asset).get("energy_method"),
    ):
        text = str(value or "").strip()
        if text:
            return text
    return None


def asset_energy_reference(asset: Mapping[str, Any]) -> str | None:
    energy = asset_energy_entry(asset)
    for value in (energy.get("reference"), asset_evidence(asset).get("reference")):
        text = str(value or "").strip().lower()
        if text:
            return text
    return None


def asset_multiplicity(asset: Mapping[str, Any]) -> int | None:
    evidence = asset_evidence(asset)
    for value in (
        evidence.get("multiplicity"),
        evidence.get("spin_multiplicity"),
        asset.get("multiplicity"),
    ):
        try:
            number = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if number >= 1:
            return number
    return None


def asset_charge_model(asset: Mapping[str, Any]) -> str | None:
    evidence = asset_evidence(asset)
    for value in (
        evidence.get("charge_model"),
        evidence.get("charge_type"),
        asset.get("charge_model"),
    ):
        text = str(value or "").strip()
        if text:
            return text
    return None


def _as_finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


# ---------------------------------------------------------------------------
# File pointers (optional evidence; paths need not exist)
# ---------------------------------------------------------------------------


def resolve_path(ctx: AssetContext, value: Any) -> Path | None:
    """Resolve a context-level file pointer against ``work_dir`` (may not exist).

    Use :func:`resolve_asset_path` when the pointer belongs to one asset: a
    merged ``--assets`` payload records the directory each asset came from, and
    relative ``files[].path`` entries must be resolved against that directory
    rather than against the caller's current working directory.
    """

    text = str(value or "").strip()
    if not text:
        return None
    path = Path(text)
    if path.is_absolute():
        return path
    return ctx.work_dir / path


def asset_work_dirs(ctx: AssetContext, asset: Mapping[str, Any]) -> tuple[Path, ...]:
    """Work directories to search for one asset's declared files.

    A merged payload records the source directory of every asset under
    ``asset_work_dirs``; the context work dir remains the final fallback so a
    single-run payload keeps its historical behaviour.
    """

    dirs: list[Path] = []
    mapping = _as_mapping(ctx.payload.get("asset_work_dirs"))
    raw = mapping.get(asset_id(asset))
    if raw:
        annotated = Path(str(raw))
        if annotated not in dirs:
            dirs.append(annotated)
    if ctx.work_dir not in dirs:
        dirs.append(ctx.work_dir)
    return tuple(dirs)


def resolve_asset_path(
    ctx: AssetContext,
    asset: Mapping[str, Any],
    value: Any,
    *,
    must_exist: bool = False,
) -> Path | None:
    """Resolve one asset's file pointer, honouring its recorded work directory.

    Returns the first existing candidate among :func:`asset_work_dirs`.  When no
    candidate exists and ``must_exist`` is false, the unresolved
    ``ctx.work_dir`` path is returned so callers can still report the declared
    location instead of losing it.
    """

    text = str(value or "").strip()
    if not text:
        return None
    path = Path(text)
    if path.is_absolute():
        return path if (path.is_file() or not must_exist) else None
    fallback: Path | None = None
    for base in asset_work_dirs(ctx, asset):
        candidate = base / path
        if candidate.is_file():
            return candidate
        if fallback is None:
            fallback = candidate
    if must_exist:
        return None
    return fallback if fallback is not None else ctx.work_dir / path


def iter_asset_files(asset: Mapping[str, Any]) -> Iterable[tuple[str, str, Path]]:
    """Yield ``(kind, raw_path, resolved_path)`` for each declared file."""

    for entry in asset.get("files") or ():
        if not isinstance(entry, Mapping):
            continue
        kind = str(entry.get("kind") or "").strip().lower()
        raw = str(entry.get("path") or "").strip()
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            # ``iter_asset_files`` has no context; callers resolve with
            # :func:`resolve_asset_path` when a work directory is required.
            path = Path(raw)
        yield kind, raw, path


def find_asset_file(
    ctx: AssetContext,
    asset: Mapping[str, Any],
    *,
    kinds: Sequence[str] = (),
    suffixes: Sequence[str] = (),
    must_exist: bool = True,
) -> Path | None:
    """Return the first declared file matching ``kinds``/``suffixes``."""

    kind_set = {kind.lower() for kind in kinds}
    suffix_set = {suffix.lower() for suffix in suffixes}
    for kind, raw, _unused in iter_asset_files(asset):
        path = resolve_asset_path(ctx, asset, raw)
        if path is None:
            continue
        basename = path.name.lower()
        if kind_set and kind not in kind_set:
            continue
        if suffix_set and not any(basename.endswith(suffix) for suffix in suffix_set):
            continue
        if must_exist and not path.is_file():
            continue
        return path
    return None


def asset_file_kinds(asset: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(str(entry.get("kind") or "").lower() for entry in asset.get("files") or () if isinstance(entry, Mapping))


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class XyzGeometry:
    """Parsed XYZ geometry with element symbols and Cartesian coordinates."""

    atoms: tuple[tuple[str, float, float, float], ...]

    @property
    def natoms(self) -> int:
        return len(self.atoms)

    def distance(self, index_a: int, index_b: int) -> float:
        a = self.atoms[index_a]
        b = self.atoms[index_b]
        return math.dist(a[1:], b[1:])

    def angle(self, center: int, index_a: int, index_b: int) -> float:
        """Return the angle (degrees) at ``center`` between ``index_a``/``index_b``."""

        c = self.atoms[center]
        a = self.atoms[index_a]
        b = self.atoms[index_b]
        vector_a = tuple(a[i] - c[i] for i in (1, 2, 3))
        vector_b = tuple(b[i] - c[i] for i in (1, 2, 3))
        norm_a = math.sqrt(sum(component * component for component in vector_a))
        norm_b = math.sqrt(sum(component * component for component in vector_b))
        if norm_a <= 1e-12 or norm_b <= 1e-12:
            raise ValueError("degenerate reaction-center angle")
        cosine = sum(x * y for x, y in zip(vector_a, vector_b)) / (norm_a * norm_b)
        cosine = max(-1.0, min(1.0, cosine))
        return math.degrees(math.acos(cosine))


def read_xyz(path: Path) -> XyzGeometry:
    """Parse a standard XYZ file; raise :class:`ValueError` on malformed input."""

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError as exc:
        raise ValueError(f"xyz file not found: {path}") from exc
    if len(lines) < 2:
        raise ValueError(f"xyz file has no atom block: {path}")
    try:
        natoms = int(lines[0].split()[0])
    except (IndexError, ValueError) as exc:
        raise ValueError(f"invalid XYZ atom count in {path}") from exc
    atom_lines = lines[2 : 2 + natoms]
    if len(atom_lines) != natoms:
        raise ValueError(f"XYZ atom count mismatch in {path}: declared {natoms}, got {len(atom_lines)}")
    atoms: list[tuple[str, float, float, float]] = []
    for atom_line in atom_lines:
        parts = atom_line.split()
        if len(parts) < 4:
            raise ValueError(f"invalid XYZ atom line in {path}: {atom_line!r}")
        try:
            atoms.append((parts[0], float(parts[1]), float(parts[2]), float(parts[3])))
        except ValueError as exc:
            raise ValueError(f"invalid XYZ coordinate in {path}: {atom_line!r}") from exc
    return XyzGeometry(atoms=tuple(atoms))


_GEOMETRY_FILE_KINDS = frozenset(
    {
        "opt_xyz",
        "canonical_xyz",
        "input_xyz",
        "xyz",
        "geometry",
        "ts_xyz",
        "conformer_xyz",
    }
)

#: Which declared geometry wins when an asset carries several.  The optimized
#: geometry is the physical object; ``input_xyz`` is only the seed an
#: optimization or scan started from.  Declaration order must not decide this:
#: the V5 real executor always writes ``input_xyz`` before ``opt_xyz``, so a
#: first-match rule silently measured the seed (row_039 reported 2.275/2.275 A
#: with asynchronicity ~0 instead of the optimized 2.329/2.005 A).
_GEOMETRY_FILE_PRIORITY = (
    "opt_xyz",
    "canonical_xyz",
    "ts_xyz",
    "conformer_xyz",
    "geometry",
    "xyz",
    "input_xyz",
)


def asset_geometry(ctx: AssetContext, asset: Mapping[str, Any]) -> tuple[XyzGeometry | None, str | None]:
    """Return ``(geometry, declared_path)`` for an asset.

    Only declared files are consulted (never directories are scanned).  A
    missing or malformed file simply yields ``(None, path)`` so callers can emit
    ``missing`` with an explicit reason instead of failing the extraction.

    An optimized geometry always wins over the input it was computed from; see
    :data:`_GEOMETRY_FILE_PRIORITY`.
    """

    paths: list[Path] = []
    for kind in _GEOMETRY_FILE_PRIORITY:
        path = find_asset_file(ctx, asset, kinds=(kind,), must_exist=False)
        if path is not None and path not in paths:
            paths.append(path)
    fallback = find_asset_file(ctx, asset, suffixes=(".xyz",), must_exist=False)
    if fallback is not None and fallback not in paths:
        paths.append(fallback)

    for path in paths:
        if not path.is_file():
            return None, str(path)
        try:
            return read_xyz(path), str(path)
        except ValueError:
            logger.debug("unreadable xyz geometry declared by %s: %s", asset_id(asset), path)
            return None, str(path)
    return None, None


# ---------------------------------------------------------------------------
# Graph helpers
# ---------------------------------------------------------------------------


def graph_species(graph: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    return tuple(item for item in graph.get("species") or () if isinstance(item, Mapping))


def graph_steps(graph: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    return tuple(item for item in graph.get("steps") or () if isinstance(item, Mapping))


def graph_pathways(graph: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    return tuple(item for item in graph.get("pathways") or () if isinstance(item, Mapping))


def species_by_id(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(item.get("species_id")): item for item in graph_species(graph)}


def step_by_id(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(item.get("step_id")): item for item in graph_steps(graph)}


def pathway_by_id(graph: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(item.get("pathway_id")): item for item in graph_pathways(graph)}


def _geometry_index_pair(edit: Mapping[str, Any]) -> tuple[int, int] | None:
    """Return the 0-based geometry pair of one bond edit, or ``None``.

    ``a``/``b`` on a bond edit are **1-based atom-map numbers** (see
    ``rph_core.v5.mechanism.models.BondEdit``); they are a different index space
    from the geometry and must never be used as XYZ indices.  Only
    ``a_xyz_idx``/``b_xyz_idx`` denote geometry positions, and they stay ``None``
    until Agent C resolves them through the PEB pipeline.
    """

    left = edit.get("a_xyz_idx")
    right = edit.get("b_xyz_idx")
    if left is None or right is None:
        return None
    try:
        atom_a = int(left)
        atom_b = int(right)
    except (TypeError, ValueError):
        return None
    if atom_a == atom_b or atom_a < 0 or atom_b < 0:
        return None
    return (atom_a, atom_b)


#: Bond-edit operations whose atom pair is a *forming/breaking contact*: the
#: distance between the two atoms is the chemically meaningful TS coordinate.
FORMING_EDIT_OPS: tuple[str, ...] = ("form", "break")

#: Every operation that touches a bond.  ``change_order`` defines reaction-centre
#: atoms but is **not** a forming distance.
REACTION_CENTER_EDIT_OPS: tuple[str, ...] = ("form", "break", "change_order")


def map_table_from_mapped_smiles(mapped_smiles: Any) -> dict[int, int]:
    """Return ``{atom-map number: heavy-atom index}`` for a mapped SMILES.

    V5's geometry provider (:mod:`rph_core.v5.planning.geometry`) keeps the
    heavy-atom order of the mapped SMILES and appends hydrogens last, so for any
    geometry derived from that SMILES the XYZ index of the atom carrying map
    number ``n`` is that atom's index in the SMILES itself.  This is what makes
    the atom-map -> XYZ resolution deterministic instead of a guess.

    Returns ``{}`` when RDKit is unavailable, the SMILES is invalid, or it
    carries no atom maps.
    """

    text = str(mapped_smiles or "").strip()
    if not text:
        return {}
    try:  # RDKit is a declared dependency, but F must not hard-fail without it.
        from rdkit import Chem
    except ImportError:  # pragma: no cover - RDKit ships with the project venv
        logger.debug("RDKit unavailable; cannot build a map table")
        return {}
    molecule = Chem.MolFromSmiles(text)
    if molecule is None:
        logger.debug("unparsable mapped SMILES; no map table")
        return {}
    table: dict[int, int] = {}
    for index, atom in enumerate(molecule.GetAtoms()):
        number = int(atom.GetAtomMapNum())
        if number > 0:
            table.setdefault(number, index)
    return table


def species_map_table(species: Mapping[str, Any]) -> dict[int, int]:
    """Map table of one species' own geometry order."""

    if not isinstance(species, Mapping):
        return {}
    candidates: list[Any] = [species.get("mapped_smiles")]
    origin = _as_mapping(species.get("origin"))
    candidates.extend([origin.get("mapped_smiles"), origin.get("map_to_xyz")])
    for candidate in candidates:
        if isinstance(candidate, Mapping):
            table: dict[int, int] = {}
            for key, value in candidate.items():
                try:
                    table[int(key)] = int(value)
                except (TypeError, ValueError):
                    table = {}
                    break
            if table:
                return table
            continue
        table = map_table_from_mapped_smiles(candidate)
        if table:
            return table
    return {}


def step_reactant_map_table(
    step: Mapping[str, Any],
    species_lookup: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[int, int]:
    """Map table of the geometry a step's TS is built from.

    The real executor embeds the step's reactants in declared order (a
    bimolecular step is embedded as ``"reactant_a.reactant_b"``), so the TS
    geometry and the single-reactant active-species geometry share one index
    space: the react side's mapped-SMILES order.
    """

    if not isinstance(step, Mapping):
        return {}
    lookup = species_lookup or {}
    reactant_ids = [str(item) for item in step.get("reactants") or () if str(item)]
    if not reactant_ids:
        return {}
    molecules: list[str] = []
    for species_id in reactant_ids:
        species = lookup.get(species_id)
        mapped = "" if species is None else str(species.get("mapped_smiles") or "")
        if not mapped:
            return {}
        molecules.append(mapped.strip())
    if len(molecules) == 1:
        return map_table_from_mapped_smiles(molecules[0])
    return map_table_from_mapped_smiles(".".join(molecules))


def resolve_edit_geometry_pair(
    edit: Mapping[str, Any],
    map_table: Mapping[int, int] | None = None,
) -> tuple[int, int] | None:
    """Resolve one bond edit to a 0-based geometry pair.

    Priority: the explicitly resolved ``a_xyz_idx``/``b_xyz_idx`` (what Agent C
    records once a real geometry exists), then the atom-map numbers translated
    through ``map_table``.  The raw ``a``/``b`` are never returned as geometry
    indices -- that is the index-space bug this helper exists to prevent.
    """

    explicit = _geometry_index_pair(edit)
    if explicit is not None:
        return explicit
    if not map_table:
        return None
    try:
        atom_a = int(edit.get("a"))
        atom_b = int(edit.get("b"))
    except (TypeError, ValueError):
        return None
    left = map_table.get(atom_a)
    right = map_table.get(atom_b)
    if left is None or right is None:
        return None
    if int(left) == int(right) or int(left) < 0 or int(right) < 0:
        return None
    return (int(left), int(right))


def pairs_for_map_table(
    step: Mapping[str, Any],
    map_table: Mapping[int, int] | None = None,
    *,
    ops: Sequence[str] = FORMING_EDIT_OPS,
    natoms: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], str | None]:
    """Resolve a step's bond edits to geometry pairs in one index space.

    Returns ``(pairs, reason)``.  ``reason`` is ``None`` on success,
    ``"forming_bonds_unindexed"`` when at least one selected edit cannot be
    resolved (partial resolution is never returned -- a half-resolved pair set
    would silently compute half the chemistry), ``"geometry_index_invalid"``
    when a resolved pair exceeds ``natoms``, and ``"no_reaction_center_definition"``
    when the step declares no edit for the requested operations.
    """

    if not isinstance(step, Mapping):
        return (), "no_reaction_center_definition"
    editable = [edit for edit in (step.get("bond_edits") or ()) if isinstance(edit, Mapping)]
    selected = (
        [edit for edit in editable if str(edit.get("op") or "") in set(ops)]
        if ops
        else editable
    )
    if not selected:
        return (), "no_reaction_center_definition"

    pairs: list[tuple[int, int]] = []
    for edit in selected:
        pair = resolve_edit_geometry_pair(edit, map_table)
        if pair is None:
            return (), "forming_bonds_unindexed"
        if natoms is not None and (max(pair) >= int(natoms) or min(pair) < 0):
            return (), "geometry_index_invalid"
        if pair not in pairs and (pair[1], pair[0]) not in pairs:
            pairs.append(pair)
    if not pairs:
        return (), "no_reaction_center_definition"
    return tuple(pairs), None


def step_forming_pairs(step: Mapping[str, Any]) -> tuple[tuple[int, int], ...]:
    """Return the forming-bond geometry pairs of a step in declaration order.

    Only resolved XYZ indices count.  An edit whose ``a_xyz_idx``/``b_xyz_idx``
    is still ``None`` is skipped instead of guessing, because the atom-map
    numbers (``a``/``b``) live in a different index space and would silently
    measure the wrong atoms.  Use :func:`step_forming_pairs_status` when the
    caller needs to tell "no reaction center declared" apart from "declared but
    not yet resolved", and prefer :func:`step_forming_pairs_resolved` when the
    graph and the species' mapped SMILES are both available.
    """

    pairs: list[tuple[int, int]] = []

    def _collect(ops: tuple[str, ...]) -> None:
        for edit in step.get("bond_edits") or ():
            if not isinstance(edit, Mapping):
                continue
            if ops and str(edit.get("op") or "") not in ops:
                continue
            pair = _geometry_index_pair(edit)
            if pair is not None and pair not in pairs:
                pairs.append(pair)

    _collect(("form", "change_order"))
    if not pairs:
        # Fall back to any declared edit so a graph that only records, say,
        # breaking bonds still yields a usable reaction-center definition.
        _collect(())
    return tuple(pairs)


def _lenient_pairs(
    step: Mapping[str, Any],
    map_table: Mapping[int, int] | None,
    *,
    ops: Sequence[str],
    natoms: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], bool]:
    """Collect every *resolvable* edit pair, skipping unresolved ones.

    Returns ``(pairs, out_of_range)``.  This is the historical "best effort"
    behaviour used to declare a reaction centre; forming distances use the
    stricter :func:`pairs_for_map_table` instead.
    """

    if not isinstance(step, Mapping):
        return (), False
    pairs: list[tuple[int, int]] = []
    out_of_range = False
    for edit in step.get("bond_edits") or ():
        if not isinstance(edit, Mapping):
            continue
        if ops and str(edit.get("op") or "") not in set(ops):
            continue
        pair = resolve_edit_geometry_pair(edit, map_table)
        if pair is None:
            continue
        if natoms is not None and (max(pair) >= int(natoms) or min(pair) < 0):
            out_of_range = True
            continue
        if pair not in pairs and (pair[1], pair[0]) not in pairs:
            pairs.append(pair)
    return tuple(pairs), out_of_range


def step_forming_pairs_status(
    step: Mapping[str, Any],
    *,
    species_lookup: Mapping[str, Mapping[str, Any]] | None = None,
    natoms: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], str | None]:
    """Return ``(pairs, reason)`` for a step's reaction-centre bonds.

    ``reason`` is ``None`` when geometry pairs resolved, ``"forming_bonds_unindexed"``
    when the step declares bond edits that still lack XYZ indices, and
    ``"no_reaction_center_definition"`` when no edit is declared at all.
    Resolved edits are kept even when a sibling edit is unresolved (the
    historical reaction-centre behaviour); use
    :func:`step_forming_pairs_resolved` when a fully resolved forming-contact
    set is required.

    When ``species_lookup`` is supplied and the graph has no resolved
    ``a_xyz_idx`` yet, the pairs are resolved through the step's reactant
    mapped SMILES (see :func:`map_table_from_mapped_smiles`).  The two index
    spaces are never mixed: a pair is either explicit geometry or a translated
    atom-map pair.
    """

    table = step_reactant_map_table(step, species_lookup) if species_lookup else {}
    pairs, out_of_range = _lenient_pairs(
        step, table, ops=REACTION_CENTER_EDIT_OPS, natoms=natoms
    )
    if pairs:
        return pairs, None
    if out_of_range:
        return (), "geometry_index_invalid"
    fallback, fallback_out_of_range = _lenient_pairs(
        step, table, ops=(), natoms=natoms
    )
    if fallback:
        return fallback, None
    if fallback_out_of_range:
        return (), "geometry_index_invalid"
    declared = [
        edit for edit in (step.get("bond_edits") or ()) if isinstance(edit, Mapping)
    ]
    if declared:
        return (), "forming_bonds_unindexed"
    return (), "no_reaction_center_definition"


def step_forming_pairs_resolved(
    step: Mapping[str, Any],
    species_lookup: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    ops: Sequence[str] = FORMING_EDIT_OPS,
    natoms: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], str | None, str | None]:
    """Return ``(pairs, reason, space)`` for a step's forming/breaking contacts.

    ``space`` is ``"explicit_xyz"`` when every pair came from
    ``a_xyz_idx``/``b_xyz_idx``, ``"mapped_smiles"`` when the atom-map numbers
    were translated through the step's reactant map table, and ``None`` when
    nothing resolved.  Callers that write evidence should record ``space`` so a
    reader can audit which index space the distances belong to.
    """

    explicit, explicit_reason = pairs_for_map_table(
        step, None, ops=ops, natoms=natoms
    )
    if explicit_reason is None and explicit:
        return explicit, None, "explicit_xyz"
    table = step_reactant_map_table(step, species_lookup) if species_lookup else {}
    if table:
        translated, translated_reason = pairs_for_map_table(
            step, table, ops=ops, natoms=natoms
        )
        if translated_reason is None and translated:
            return translated, None, "mapped_smiles"
        if translated_reason is not None:
            return (), translated_reason, None
    return (), explicit_reason or "no_reaction_center_definition", None


def species_forming_pairs_status(
    species: Mapping[str, Any],
    step: Mapping[str, Any],
    *,
    natoms: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], str | None]:
    """Resolve a step's forming pairs in *one species'* geometry index space.

    F2 measures the reaction-centre geometry of a species' own conformers, and
    a conformer keeps its species' mapped-SMILES order; the product's geometry
    therefore needs the product's map table, not the reactant's.
    """

    table = species_map_table(species)
    if not table:
        return species_forming_pairs_bonds_only(species, natoms=natoms)
    pairs, reason = pairs_for_map_table(
        step, table, ops=FORMING_EDIT_OPS, natoms=natoms
    )
    if reason is None and pairs:
        return pairs, None
    pairs, reason = pairs_for_map_table(
        step, table, ops=REACTION_CENTER_EDIT_OPS, natoms=natoms
    )
    if reason is None and pairs:
        return pairs, None
    return (), reason or "forming_bonds_unindexed"


def species_forming_pairs_bonds_only(
    species: Mapping[str, Any],
    *,
    natoms: int | None = None,
) -> tuple[tuple[tuple[int, int], ...], str | None]:
    """Fall back to reaction-centre bonds declared on the species/asset evidence."""

    declared = species_reaction_center_bonds(species)
    if declared:
        if natoms is not None and any(
            max(pair) >= int(natoms) or min(pair) < 0 for pair in declared
        ):
            return (), "geometry_index_invalid"
        return declared, None
    return (), "no_reaction_center_definition"


def species_reaction_center_atoms(species: Mapping[str, Any]) -> tuple[int, ...] | None:
    """Return declared reaction-center atom indices for a species, if any."""

    candidates: list[Any] = [
        species.get("reaction_center_atoms"),
        _as_mapping(species.get("provenance")).get("reaction_center_atoms"),
    ]
    for candidate in candidates:
        indices = _as_int_tuple(candidate)
        if indices:
            return indices
    return None


def species_reaction_center_bonds(species: Mapping[str, Any]) -> tuple[tuple[int, int], ...] | None:
    """Return declared reaction-center bond pairs for a species, if any."""

    candidates: list[Any] = [
        species.get("reaction_center_bonds"),
        _as_mapping(species.get("provenance")).get("reaction_center_bonds"),
    ]
    for candidate in candidates:
        pairs = _as_pair_tuple(candidate)
        if pairs:
            return pairs
    return None


def _as_int_tuple(value: Any) -> tuple[int, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    indices: list[int] = []
    for item in value:
        try:
            indices.append(int(item))
        except (TypeError, ValueError):
            return ()
    return tuple(indices)


def _as_pair_tuple(value: Any) -> tuple[tuple[int, int], ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return ()
    pairs: list[tuple[int, int]] = []
    for item in value:
        if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) < 2:
            continue
        try:
            atom_a, atom_b = int(item[0]), int(item[1])
        except (TypeError, ValueError):
            continue
        if atom_a != atom_b:
            pairs.append((atom_a, atom_b))
    return tuple(pairs)


def asset_reaction_center_atoms(asset: Mapping[str, Any]) -> tuple[int, ...] | None:
    evidence = asset_evidence(asset)
    for key in ("reaction_center_atoms", "center_atoms", "reaction_center"):
        indices = _as_int_tuple(evidence.get(key))
        if indices:
            return indices
    return None


def asset_reaction_center_bonds(asset: Mapping[str, Any]) -> tuple[tuple[int, int], ...] | None:
    evidence = asset_evidence(asset)
    for key in ("reaction_center_bonds", "forming_bonds", "forming_bond_pairs", "center_bonds"):
        pairs = _as_pair_tuple(evidence.get(key))
        if pairs:
            return pairs
    return None


def resolve_species_center_atoms(
    ctx: AssetContext,
    species: Mapping[str, Any],
    assets: Sequence[Mapping[str, Any]] = (),
) -> tuple[int, ...] | None:
    """Resolve the reaction-center atom indices of a species.

    Order: graph species declaration -> asset ``evidence`` declaration ->
    (for a complex) all step forming-bond atoms that fit the species geometry.
    """

    declared = species_reaction_center_atoms(species)
    if declared:
        return declared
    for asset in sorted(assets, key=_asset_sort_key):
        declared = asset_reaction_center_atoms(asset)
        if declared:
            return declared
    return None


def resolve_species_center_bonds(
    ctx: AssetContext,
    species: Mapping[str, Any],
    assets: Sequence[Mapping[str, Any]] = (),
) -> tuple[tuple[int, int], ...] | None:
    """Resolve the reaction-center bond pairs of a species (for F1 bond order)."""

    declared = species_reaction_center_bonds(species)
    if declared:
        return declared
    for asset in sorted(assets, key=_asset_sort_key):
        declared = asset_reaction_center_bonds(asset)
        if declared:
            return declared
    return None


def natoms_hint(ctx: AssetContext, assets: Sequence[Mapping[str, Any]]) -> int | None:
    """Return a species atom count from evidence or a readable geometry."""

    for asset in sorted(assets, key=_asset_sort_key):
        geometry, _path = asset_geometry(ctx, asset)
        if geometry is not None:
            return geometry.natoms
    for asset in sorted(assets, key=_asset_sort_key):
        evidence = asset_evidence(asset)
        for key in ("natoms", "n_atoms", "atom_count"):
            try:
                count = int(evidence.get(key))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if count > 0:
                return count
    return None


# ---------------------------------------------------------------------------
# Asset selection
# ---------------------------------------------------------------------------


def _asset_sort_key(asset: Mapping[str, Any]) -> tuple[int, int, str]:
    return (
        specs.level_priority(asset_level(asset)),
        specs.job_priority(asset_job_type(asset)),
        asset_id(asset),
    )


def asset_sort_key(asset: Mapping[str, Any]) -> tuple[int, int, str]:
    """Public deterministic asset ordering used by every resolver."""

    return _asset_sort_key(asset)


def assets_for_species(ctx: AssetContext, species_id: Any) -> tuple[Mapping[str, Any], ...]:
    text = str(species_id or "")
    if not text:
        return ()
    return tuple(
        sorted(
            (asset for asset in ctx.assets if asset_species_id(asset) == text),
            key=_asset_sort_key,
        )
    )


def assets_for_step(ctx: AssetContext, step_id: Any) -> tuple[Mapping[str, Any], ...]:
    text = str(step_id or "")
    if not text:
        return ()
    return tuple(
        sorted(
            (asset for asset in ctx.assets if asset_step_id(asset) == text),
            key=_asset_sort_key,
        )
    )


def usable_assets(assets: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    return tuple(asset for asset in assets if asset_is_usable(asset))


def species_energy_assets(
    ctx: AssetContext,
    species_id: Any,
    *,
    job_types: Iterable[str] = (),
    method: str | None = None,
) -> tuple[Mapping[str, Any], ...]:
    """Usable assets of a species that carry a finite energy, best first."""

    allowed = {str(job_type) for job_type in job_types}
    result: list[Mapping[str, Any]] = []
    for asset in assets_for_species(ctx, species_id):
        if not asset_is_usable(asset):
            continue
        job_type = asset_job_type(asset)
        if allowed and job_type not in allowed:
            continue
        if asset_energy_hartree(asset) is None:
            continue
        if method is not None and asset_energy_method(asset) not in (None, method):
            continue
        result.append(asset)
    return tuple(result)


# ---------------------------------------------------------------------------
# Reference-energy resolution (F3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReferenceResolution:
    """Result of matching one reference method/level across several species."""

    #: ``species_id -> (hartree, method, level, job_type, asset_id, reference)``
    entries: Mapping[str, tuple[float, str | None, str, str, str, str | None]] = None  # type: ignore[assignment]
    method: str | None = None
    level: str | None = None
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.reason is None and bool(self.entries)

    @property
    def reference(self) -> str | None:
        """The common energy reference (e.g. ``gas``), if one is recorded."""

        values = {
            entry[5]
            for entry in (self.entries or {}).values()
            if entry[5] not in (None, "")
        }
        return sorted(values)[0] if values else None

    def energy(self, species_id: str) -> float | None:
        entry = (self.entries or {}).get(species_id)
        return entry[0] if entry else None

    def asset_id(self, species_id: str) -> str | None:
        entry = (self.entries or {}).get(species_id)
        return entry[4] if entry else None

    def source_asset_ids(self) -> tuple[str, ...]:
        return tuple(sorted({entry[4] for entry in (self.entries or {}).values()}))


def resolve_reference_energies(
    ctx: AssetContext,
    species_ids: Sequence[Any],
    *,
    job_types: Iterable[str] = (),
    preferred_method: str | None = None,
    preferred_level: str | None = None,
) -> ReferenceResolution:
    """Resolve one common ``(method, level)`` energy reference for ``species_ids``.

    The plan requires F3/F4 differences to share the same reference: the same
    electronic-structure method, the same fidelity level and the same unit
    (hartree).  This function returns the deterministic best match or a reason:

    * ``no_asset`` -- one species has no usable energy asset at all,
    * ``reference_mismatch`` -- no common method/level across the species.
    """

    ordered_ids: list[str] = []
    for species_id in species_ids:
        text = str(species_id or "")
        if text and text not in ordered_ids:
            ordered_ids.append(text)
    if not ordered_ids:
        return ReferenceResolution(reason="no_asset")

    # ``method`` may be unrecorded on some assets; those act as wildcards so a
    # partially annotated dry-run asset file does not poison the whole table.
    records: dict[str, list[tuple[str | None, str, str, float, str, str | None]]] = {}
    job_filter = {str(job_type) for job_type in job_types}
    for species_id in ordered_ids:
        candidates: list[tuple[str | None, str, str, float, str, str | None]] = []
        for asset in assets_for_species(ctx, species_id):
            if not asset_is_usable(asset):
                continue
            job_type = asset_job_type(asset)
            if job_filter and job_type not in job_filter:
                continue
            energy = asset_energy_hartree(asset)
            if energy is None:
                continue
            candidates.append(
                (
                    asset_energy_method(asset),
                    asset_level(asset),
                    job_type,
                    energy,
                    asset_id(asset),
                    asset_energy_reference(asset),
                )
            )
        if not candidates:
            return ReferenceResolution(reason="no_asset")
        records[species_id] = candidates

    method_sets = [
        {record[0] for record in candidates if record[0] is not None}
        for candidates in records.values()
    ]
    known_method_sets = [methods for methods in method_sets if methods]
    if known_method_sets:
        common_methods = set.intersection(*known_method_sets)
    else:
        common_methods = {None}  # type: ignore[arg-type]
    if not common_methods:
        return ReferenceResolution(reason="reference_mismatch")

    def method_order(method: str | None) -> tuple[int, str]:
        if method is None:
            return (2, "")
        if preferred_method and method == preferred_method:
            return (0, method)
        return (1, method)

    for method in sorted(common_methods, key=method_order):
        level_options: list[set[str]] = []
        for candidates in records.values():
            levels = {
                record[1] for record in candidates if record[0] in (method, None)
            }
            level_options.append(levels)
        common_levels = set.intersection(*level_options) if level_options else set()
        if not common_levels:
            continue
        level_order = sorted(
            common_levels,
            key=lambda level: (
                0 if preferred_level and level == preferred_level else 1,
                specs.level_priority(level),
                level,
            ),
        )
        for level in level_order:
            entries: dict[str, tuple[float, str | None, str, str, str, str | None]] = {}
            for species_id, candidates in records.items():
                matching = [
                    record
                    for record in candidates
                    if record[0] in (method, None) and record[1] == level
                ]
                if not matching:
                    break
                # Prefer an asset that records exactly the reference method;
                # wildcard (unrecorded) methods are only a fallback.
                matching.sort(
                    key=lambda record: (
                        0 if record[0] == method else 1,
                        specs.job_priority(record[2]),
                        record[4],
                    )
                )
                record = matching[0]
                entries[species_id] = (
                    record[3],
                    record[0],
                    record[1],
                    record[2],
                    record[4],
                    record[5],
                )
            else:
                references = {
                    entry[5]
                    for entry in entries.values()
                    if entry[5] not in (None, "")
                }
                if len(references) > 1:
                    continue
                return ReferenceResolution(
                    entries=entries,
                    method=method,
                    level=level,
                    reason=None,
                )
    return ReferenceResolution(reason="reference_mismatch")


# ---------------------------------------------------------------------------
# Refinement manifest resolution (F3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ManifestReference:
    """A declared refinement manifest for one graph step."""

    path: Path | None = None
    declared: bool = False
    source_asset_id: str | None = None
    evidence_key: str | None = None

    @property
    def exists(self) -> bool:
        return bool(self.path and self.path.is_file())


_MANIFEST_EVIDENCE_KEYS = (
    "refinement_manifest",
    "refinement_manifest_path",
    "manifest_path",
    "manifest",
)
_MANIFEST_FILE_KINDS = frozenset(
    {"refinement_manifest", "manifest", "refinement_manifest_json", "manifest_json"}
)


def resolve_refinement_manifest(
    ctx: AssetContext,
    step: Mapping[str, Any],
    *,
    pathway: Mapping[str, Any] | None = None,
) -> ManifestReference:
    """Locate the refinement manifest that validates one step's TS evidence.

    Resolution order (deterministic, first match wins):

    1. structured ``evidence`` pointers on any asset of the step/TS species,
    2. declared ``files`` whose kind/path names a manifest,
    3. top-level hint lists on the asset index (``manifests`` /
       ``refinement_manifests``).

    The returned path may be declared but missing; callers fall back to
    structured evidence in that case.
    """

    step_id = str(step.get("step_id") or "")
    ts_species = str(step.get("transition_state_id") or "")
    pathway_id = str((pathway or {}).get("pathway_id") or step.get("pathway_id") or "")

    candidates: list[Mapping[str, Any]] = []
    seen: set[str] = set()
    for asset in ctx.assets:
        if asset_step_id(asset) == step_id and step_id:
            candidates.append(asset)
            seen.add(asset_id(asset))
        if ts_species and asset_species_id(asset) == ts_species:
            candidates.append(asset)
            seen.add(asset_id(asset))
    candidates.sort(key=_asset_sort_key)

    for asset in candidates:
        evidence = asset_evidence(asset)
        for key in _MANIFEST_EVIDENCE_KEYS:
            raw = evidence.get(key)
            path = resolve_asset_path(ctx, asset, raw)
            if path is not None:
                return ManifestReference(path=path, declared=True, source_asset_id=asset_id(asset), evidence_key=key)
        for kind, raw, _unused in iter_asset_files(asset):
            path = resolve_asset_path(ctx, asset, raw)
            if path is None:
                continue
            basename = path.name.lower()
            if kind in _MANIFEST_FILE_KINDS or (
                basename.endswith(".json") and "manifest" in basename
            ):
                return ManifestReference(path=path, declared=True, source_asset_id=asset_id(asset), evidence_key=kind)

    for hint in ctx.manifest_hints:
        hint_step = str(hint.get("step_id") or hint.get("pathway_id") or "")
        hint_species = str(hint.get("species_id") or "")
        if hint_step == step_id or (ts_species and hint_species == ts_species):
            path = resolve_path(ctx, hint.get("path"))
            if path is not None:
                return ManifestReference(path=path, declared=True, evidence_key="asset_index")
        if not hint_step and not hint_species:
            path = resolve_path(ctx, hint.get("path"))
            if path is not None and pathway_id:
                # Unscoped hints are intentionally ignored; a manifest must be
                # attributable to a step or TS species.
                continue
    return ManifestReference(declared=False)


# ---------------------------------------------------------------------------
# Method / level inference
# ---------------------------------------------------------------------------


def infer_reference_method(
    ctx: AssetContext,
    *,
    exclude_job_types: Iterable[str] = specs.F1_REFERENCE_JOB_EXCLUDE,
) -> str | None:
    """Infer the dominant F1 electronic-structure method across usable assets."""

    excluded = {str(job_type) for job_type in exclude_job_types}
    # The F1 electronic-structure reference is defined by the *single-point*
    # channel.  Geometry/frequency/IRC jobs may use a cheaper method (e.g.
    # B97-3c geometry with r2SCAN-3c SPs) and must not outvote the SPs just
    # because there are more of them.
    sp_methods: list[str] = []
    for asset in ctx.assets:
        if not asset_is_usable(asset) or asset_job_type(asset) != "single_point":
            continue
        method = asset_energy_method(asset)
        if method:
            sp_methods.append(method)
    if sp_methods:
        return _most_common(sp_methods) or None
    # Backward-compatible fallback for asset sets without an SP.
    methods: list[str] = []
    for asset in ctx.assets:
        if not asset_is_usable(asset):
            continue
        if asset_job_type(asset) in excluded:
            continue
        method = asset_energy_method(asset)
        if method:
            methods.append(method)
    return _most_common(methods) or None


def infer_reference_level(ctx: AssetContext) -> str:
    levels = [asset_level(asset) for asset in ctx.assets if asset_is_usable(asset)]
    return _most_common(levels) or specs.DEFAULT_LEVEL


# ---------------------------------------------------------------------------
# Unit helpers
# ---------------------------------------------------------------------------


def hartree_to_kcal(value: float) -> float:
    """Convert an energy in hartree to kcal/mol."""

    return float(value) * HARTREE_TO_KCAL


def energy_unit_is_hartree(asset: Mapping[str, Any]) -> bool:
    """Return whether the asset declares hartree energies (default: assume yes)."""

    units = asset_units(asset)
    unit = str(units.get("energy") or "").strip().lower()
    return unit in ("", "hartree", "eh", "hartree/particle")


__all__ = [
    "AssetContext",
    "F1_CHANNEL_JOB_TYPES",
    "ManifestReference",
    "ReferenceResolution",
    "XyzGeometry",
    "asset_energy_hartree",
    "asset_energy_method",
    "asset_evidence",
    "asset_geometry",
    "asset_geometry_hash",
    "asset_id",
    "asset_is_usable",
    "asset_job_type",
    "asset_level",
    "asset_multiplicity",
    "asset_profile_id",
    "asset_role",
    "asset_species_id",
    "asset_step_id",
    "asset_units",
    "asset_work_dirs",
    "assets_for_species",
    "assets_for_step",
    "energy_unit_is_hartree",
    "find_asset_file",
    "graph_pathways",
    "graph_species",
    "graph_steps",
    "hartree_to_kcal",
    "infer_reference_level",
    "infer_reference_method",
    "iter_asset_files",
    "natoms_hint",
    "normalize_asset_index",
    "pathway_by_id",
    "read_xyz",
    "resolve_asset_path",
    "resolve_path",
    "resolve_reference_energies",
    "resolve_refinement_manifest",
    "resolve_species_center_atoms",
    "resolve_species_center_bonds",
    "species_by_id",
    "species_energy_assets",
    "species_reaction_center_atoms",
    "species_reaction_center_bonds",
    "step_by_id",
    "step_forming_pairs",
    "step_forming_pairs_status",
    "usable_assets",
]
