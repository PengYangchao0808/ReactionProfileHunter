"""Versioned exchange contracts shared by the four V5 stage-1 workstreams.

The V5 plan splits development across four owners (P/C/F/T) that exchange four
independently versioned assets.  This module is the single source of truth for

* artifact file names and schema identifiers,
* the canonical JSON/hash rules used for content hashes and cache keys,
* enum-like vocabularies (roles, levels, job types, statuses, value kinds),
* parquet column contracts for the feature and training artifacts,
* lightweight structural validators used at every module boundary.

Only the Python standard library is imported here.  Chemistry (RDKit) belongs
to :mod:`rph_core.v5.mechanism`; array/table formats are materialized with
pandas in :mod:`rph_features` and :mod:`rph_ml`.  Keeping this module
dependency-free lets every workstream (and every test) import it cheaply.

Canonicalization rules
----------------------
``hash_json`` normalizes a JSON-compatible payload to a *stable canonical form*
before hashing:

* mapping keys are sorted, ``None`` values are dropped only when the caller
  asks for it, tuples become lists, sets become sorted lists,
* floats are rounded to :data:`HASH_FLOAT_DECIMALS` decimals so that run-to-run
  floating point noise from different BLAS versions cannot change a cache key,
* the payload is serialized with ``json.dumps(..., sort_keys=True,
  ensure_ascii=False, separators=(",", ":"))`` and hashed as UTF-8 SHA-256.

Chemical content hashes must exclude provenance/label fields; callers pass
``exclude_keys`` for that purpose (see :data:`GRAPH_HASH_EXCLUDE_KEYS`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

V5_VERSION = "5.0.0-stage1"

# ---------------------------------------------------------------------------
# Schema identifiers and artifact file names
# ---------------------------------------------------------------------------

SCHEMA_REACTION_GRAPH = "reaction_graph.v1"
SCHEMA_QC_ASSET = "qc_asset.v1"
SCHEMA_FEATURES_INDEX = "features.v1"
SCHEMA_OBSERVATIONS = "observations.v1"
SCHEMA_FOLDS = "folds.v1"
SCHEMA_OOF = "oof.v1"
SCHEMA_COVERAGE = "coverage.v1"
SCHEMA_EVALUATION = "evaluation.v1"
SCHEMA_JOB_STATE = "job_state.v1"

FILE_REACTION_GRAPH = "reaction_graph.v1.json"
FILE_QC_ASSET = "qc_asset.v1.json"
FILE_SPECIES_FEATURES = "species_features.parquet"
FILE_PATH_FEATURES = "path_features.parquet"
FILE_PAIR_FEATURES = "pair_features.parquet"
FILE_FEATURES_INDEX = "features.v1.json"
FILE_OBSERVATIONS = "observations.parquet"
FILE_FOLD_ASSIGNMENTS = "fold_assignments.parquet"
FILE_OOF_PREDICTIONS = "oof_predictions.parquet"
FILE_COVERAGE = "coverage.v1.json"
FILE_EVALUATION = "evaluation.v1.json"
FILE_JOB_STORE = "job_state.sqlite"
FILE_RUN_MANIFEST = "run_manifest.v1.json"

#: Number of decimals kept when hashing floats.
HASH_FLOAT_DECIMALS = 8

#: Top-level keys that never participate in a reaction graph content hash
#: (provenance, review bookkeeping, timestamps, labels/conditions).
GRAPH_HASH_EXCLUDE_KEYS = (
    "content_hash",
    "created_utc",
    "provenance",
    "review",
    "source",
    "notes",
)

#: Keys that are review/bookkeeping metadata at *any* depth.  The graph keeps
#: ``review_status`` and ``notes`` on each species/step/pathway, so a top-level
#: exclusion alone let "pending -> approved" change the chemical content hash
#: (and, before V5 job keys stopped hashing the graph, every job key with it).
CONTENT_METADATA_KEYS = frozenset({"review_status", "notes", "source_rows"})


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ContractError(ValueError):
    """Raised when an exchange artifact violates its versioned contract."""


# ---------------------------------------------------------------------------
# Enumerated vocabularies (plain tuples so they serialize cleanly)
# ---------------------------------------------------------------------------

LEVELS = ("L4", "L3", "L2", "L1")
LEVEL_DESCRIPTIONS = {
    "L4": "conformer ensembles (AvgFlow 64M GPU generation + GFN2-xTB relaxation + HF-3c/GFN2-mRRHO free energies)",
    "L3": "fast path search (PEB/PATH + ORCA XTB2 OptTS NumFreq)",
    "L2": "standard mechanism (r2SCAN-3c Opt/OptTS/Freq + double-ended IRC)",
    "L1": "anchor refinement (wB97X-D4/def2-SVP + double hybrid SP)",
}

#: Chemical roles a species may carry inside a reaction graph.
SPECIES_ROLES = (
    "precursor",
    "active_species",
    "dipolarophile",
    "complex",
    "intermediate",
    "ts",
    "product",
    "byproduct",
    "spectator",
)

#: Job types that appear on a qc asset / planning obligation.
JOB_TYPES = (
    "conformer_generate",
    "conformer_search",
    "geometry_opt",
    "ts_opt",
    "frequency",
    "single_point",
    "irc",
    "peb_scan",
    "path_scan",
)

#: L4 conformer retention calibers (``conformer_search`` evidence).
#: ``electronic_energy_only`` ranks by the GFN2 electronic energy and skips the
#: HF-3c/mRRHO layer; ``free_energy_only`` keeps the free-energy ensemble.
DEFAULT_CONFORMER_RETENTION_RULE = "electronic_energy_only"
CONFORMER_RETENTION_RULES = ("electronic_energy_only", "free_energy_only")


def validate_conformer_retention_rule(value: Any) -> str:
    """Normalize and validate an L4 retention rule (raises ContractError)."""

    rule = str(value or "").strip().lower()
    if rule not in CONFORMER_RETENTION_RULES:
        raise ContractError(
            f"unsupported conformer retention_rule {value!r}; "
            f"expected one of {list(CONFORMER_RETENTION_RULES)}"
        )
    return rule


#: Lifecycle status shared by assets, obligations and jobs.
STATUSES = (
    "pending",
    "running",
    "done",
    "failed",
    "missing",
    "superseded",
    "skipped",
)

#: Pathway kinds.  ``main`` is the approved standard mechanism; everything else
#: must be backed by an explicit product structure, never an inferred dr value.
PATHWAY_KINDS = (
    "main",
    "competitive",
    "alternative",
    "side_reaction",
    "stereo_branch",
    "regio_branch",
)

REVIEW_STATUSES = ("approved", "pending", "rejected")

#: Measurement value kinds (see plan section 7, "标签与粒度").
VALUE_KINDS = (
    "point",
    "upper_bound",
    "lower_bound",
    "two_step_total",
    "mixture_total",
    "reported_sum",
    "non_reported",
    "not_determined",
    "missing",
)

#: Feature families (F1..F4) and their sources.
FEATURE_FAMILIES = ("F1", "F2", "F3", "F4")
FEATURE_FAMILY_DESCRIPTIONS = {
    "F1": "electronic structure (HOMO/LUMO, center charges and bond orders)",
    "F2": "conformer ensemble (relative energies, geometry-rule hits)",
    "F3": "path descriptors (barrier, reaction energy, TS geometry/evidence)",
    "F4": "competition descriptors (same-reference A-B differences)",
}

#: Canonical units per quantity; downstream code compares units by equality and
#: refuses to mix quantities whose units differ.
UNITS = {
    "energy_hartree": "hartree",
    "relative_energy_kcal": "kcal/mol",
    "barrier_kcal": "kcal/mol",
    "distance_angstrom": "angstrom",
    "angle_degree": "degree",
    "charge_elementary": "e",
    "bond_order": "dimensionless",
    "temperature_kelvin": "kelvin",
    "temperature_celsius": "degC",
    "yield_percent": "percent",
    "ratio_dimensionless": "dimensionless",
    "concentration_molar": "mol/L",
    "time_hour": "h",
}

#: Minimum evidence requirements per level; used by the artifact validators.
LEVEL_REQUIRED_JOB_TYPES = {
    "L4": ("conformer_search", "single_point"),
    "L3": ("ts_opt", "frequency"),
    "L2": ("geometry_opt", "ts_opt", "frequency", "irc"),
    "L1": ("geometry_opt", "single_point"),
}

# ---------------------------------------------------------------------------
# Parquet column contracts
# ---------------------------------------------------------------------------

#: Long/tidy species feature table columns.
SPECIES_FEATURE_COLUMNS = (
    "entity_id",
    "feature_version",
    "profile_id",
    "level",
    "feature_family",
    "feature_id",
    "value",
    "unit",
    "status",
    "source_asset_ids",
    "reason",
)

#: Long/tidy path feature table columns.
PATH_FEATURE_COLUMNS = (
    "entity_id",
    "pathway_id",
    "step_id",
    "feature_version",
    "profile_id",
    "level",
    "feature_family",
    "feature_id",
    "value",
    "unit",
    "status",
    "source_asset_ids",
    "reason",
)

#: Long/tidy pair (competition) feature table columns.
PAIR_FEATURE_COLUMNS = (
    "entity_id",
    "pathway_a",
    "pathway_b",
    "feature_version",
    "profile_id",
    "level",
    "feature_family",
    "feature_id",
    "value",
    "unit",
    "status",
    "source_asset_ids",
    "reason",
)

FEATURE_TABLE_COLUMNS = {
    "species": SPECIES_FEATURE_COLUMNS,
    "path": PATH_FEATURE_COLUMNS,
    "pair": PAIR_FEATURE_COLUMNS,
}

#: Observation table columns (the T-owned connection table plus label ledger).
OBSERVATION_COLUMNS = (
    "observation_id",
    "experiment_id",
    "source_row_id",
    "product_id",
    "pool_id",
    "condition_id",
    "substrate_id",
    "group_id",
    "reaction_id",
    "pathway_id",
    "value_kind",
    "value",
    "lower",
    "upper",
    "units",
    "yield_scope",
    "dr_raw",
    "dr_value",
    "dr_kind",
    "temperature_c",
    "solvent",
    "concentration",
    "reagents",
    "reaction_time",
    "doi",
    "source_sheet",
    "source_cell",
    "raw_text",
    "measurement_method",
    "mechanism_scope",
    "assigned",
    "inclusion_reason",
)

FOLD_COLUMNS = ("observation_id", "group_id", "fold_id", "split_role")
OOF_COLUMNS = (
    "observation_id",
    "model_id",
    "fold_id",
    "y_true",
    "y_pred",
    "residual",
    "y_kind",
    "split_role",
)

# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

_SAFE_ID_RE = re.compile(r"[^0-9a-zA-Z_.:-]+")


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 form (seconds precision)."""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sanitize_id(value: Any, *, max_length: int = 96) -> str:
    """Return ``value`` as a filesystem/URL-safe identifier fragment."""

    text = _SAFE_ID_RE.sub("-", str(value)).strip("-")
    if not text:
        text = "x"
    return text[:max_length]


def stable_id(prefix: str, payload: Any, *, length: int = 12) -> str:
    """Return ``prefix_<hash>`` built from the canonical form of ``payload``."""

    digest = hash_json(payload, length=length)
    return f"{prefix}_{digest}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path, *, buffer_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(buffer_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def normalize_payload(value: Any) -> Any:
    """Recursively normalize ``value`` for canonical hashing/serialization."""

    if isinstance(value, Mapping):
        return {str(key): normalize_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_payload(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(normalize_payload(item) for item in value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ContractError(f"non-finite float cannot be hashed: {value!r}")
        return round(value, HASH_FLOAT_DECIMALS)
    if isinstance(value, (int, str)):
        return value
    if hasattr(value, "item") and callable(value.item):  # numpy scalar
        return normalize_payload(value.item())
    return str(value)


def canonical_json(payload: Any, *, drop_none: bool = False) -> str:
    """Serialize ``payload`` deterministically (sorted keys, compact)."""

    normalized = normalize_payload(payload)
    if drop_none:
        normalized = _drop_none(normalized)
    return json.dumps(
        normalized,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _drop_none(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _drop_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_drop_none(item) for item in value]
    return value


def hash_json(payload: Any, *, length: int | None = None, drop_none: bool = False) -> str:
    """Return the SHA-256 hex digest of the canonical form of ``payload``."""

    digest = sha256_text(canonical_json(payload, drop_none=drop_none))
    return digest[:length] if length else digest


def _strip_content_metadata(value: Any) -> Any:
    """Recursively drop review/bookkeeping keys from a content payload."""

    if isinstance(value, Mapping):
        return {
            key: _strip_content_metadata(item)
            for key, item in value.items()
            if key not in CONTENT_METADATA_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_strip_content_metadata(item) for item in value]
    return value


def content_hash(
    payload: Any,
    *,
    exclude_keys: Iterable[str] = GRAPH_HASH_EXCLUDE_KEYS,
    length: int | None = None,
) -> str:
    """Hash ``payload`` after dropping metadata at every depth.

    This is the rule used by the reaction graph content hash: provenance,
    labels, review bookkeeping and condition notes never change the chemical
    content hash.  Top-level ``exclude_keys`` are dropped first; the
    :data:`CONTENT_METADATA_KEYS` (``review_status``/``notes``/``source_rows``)
    are dropped wherever they appear, because the graph carries them inside
    each species/step/pathway.
    """

    if not isinstance(payload, Mapping):
        raise ContractError("content_hash expects a mapping payload")
    excluded = set(exclude_keys)
    stripped = {key: value for key, value in payload.items() if key not in excluded}
    return hash_json(_strip_content_metadata(stripped), length=length)


def file_digest_id(prefix: str, path: Path, *, length: int = 12) -> str:
    return f"{prefix}_{sha256_file(path)[:length]}"


# ---------------------------------------------------------------------------
# JSON IO
# ---------------------------------------------------------------------------


def write_json(path: Path, payload: Any, *, indent: int = 2) -> Path:
    """Atomically write ``payload`` as UTF-8 JSON and return the path."""

    from rph_core.utils.json_io import write_json_atomic

    return write_json_atomic(Path(path), payload, indent=indent)


def read_json(path: Path) -> Any:
    """Read a UTF-8 JSON document, raising :class:`ContractError` on failure."""

    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ContractError(f"contract file not found: {path}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError(f"invalid JSON in {path}: {exc}") from exc


def read_json_mapping(path: Path) -> MutableMapping[str, Any]:
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ContractError(f"{path} must contain a JSON object")
    return payload


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(f"{label} must be a JSON object, got {type(value).__name__}")
    return value


def require_sequence(value: Any, label: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ContractError(f"{label} must be a JSON array, got {type(value).__name__}")
    return value


def require_keys(payload: Mapping[str, Any], keys: Iterable[str], *, label: str) -> None:
    missing = [key for key in keys if key not in payload]
    if missing:
        raise ContractError(f"{label} is missing required keys: {missing}")


def validate_schema_version(payload: Mapping[str, Any], expected: str, *, label: str) -> None:
    actual = payload.get("schema_version")
    if actual != expected:
        raise ContractError(f"{label} has schema_version={actual!r}, expected {expected!r}")


def ensure_relative_path(path_value: Any, *, label: str) -> str:
    """Validate that an asset file reference stays inside its run directory."""

    text = str(path_value or "").replace("\\", "/").strip()
    require(bool(text), f"{label} must be a non-empty relative path")
    # A Windows drive prefix ("C:/...") is absolute on Windows but plain text on
    # POSIX, where Path.is_absolute() would accept it as a relative path.
    require(
        not re.match(r"^[A-Za-z]:", text),
        f"{label} must be relative, got {text!r}",
    )
    pure = Path(text)
    require(not pure.is_absolute(), f"{label} must be relative, got {text!r}")
    require(".." not in pure.parts, f"{label} must not escape its run directory: {text!r}")
    return text


def validate_reaction_graph(payload: Mapping[str, Any], *, require_species: bool = True) -> None:
    """Validate the structural contract of ``reaction_graph.v1.json``."""

    require_mapping(payload, "reaction graph")
    validate_schema_version(payload, SCHEMA_REACTION_GRAPH, label="reaction graph")
    require_keys(
        payload,
        ("graph_id", "revision", "reaction_type", "species", "steps", "pathways"),
        label="reaction graph",
    )
    species = require_sequence(payload["species"], "reaction graph.species")
    steps = require_sequence(payload["steps"], "reaction graph.steps")
    pathways = require_sequence(payload["pathways"], "reaction graph.pathways")
    if require_species:
        require(bool(species), "reaction graph.species must not be empty")

    species_ids: set[str] = set()
    for index, item in enumerate(species):
        item = require_mapping(item, f"species[{index}]")
        require_keys(
            item,
            ("species_id", "role", "smiles", "formula", "charge", "multiplicity"),
            label=f"species[{index}]",
        )
        role = str(item["role"])
        require(role in SPECIES_ROLES, f"species[{index}] has unknown role {role!r}")
        require(str(item["species_id"]) not in species_ids, f"duplicate species_id {item['species_id']!r}")
        species_ids.add(str(item["species_id"]))
        require(int(item["multiplicity"]) >= 1, f"species[{index}] multiplicity must be >= 1")

    step_ids: set[str] = set()
    for index, item in enumerate(steps):
        item = require_mapping(item, f"step[{index}]")
        require_keys(
            item,
            ("step_id", "pathway_id", "reactants", "products", "bond_edits"),
            label=f"step[{index}]",
        )
        require(str(item["step_id"]) not in step_ids, f"duplicate step_id {item['step_id']!r}")
        step_ids.add(str(item["step_id"]))
        reactants = require_sequence(item["reactants"], f"step[{index}].reactants")
        products = require_sequence(item["products"], f"step[{index}].products")
        require(bool(reactants), f"step[{index}] must have reactants")
        require(bool(products), f"step[{index}] must have products")
        unknown = (set(map(str, reactants)) | set(map(str, products))) - species_ids
        require(not unknown, f"step[{index}] references unknown species: {sorted(unknown)}")
        edits = require_sequence(item["bond_edits"], f"step[{index}].bond_edits")
        require(len(edits) >= 1, f"step[{index}] must declare at least one bond edit")
        for edit_index, edit in enumerate(edits):
            edit = require_mapping(edit, f"step[{index}].bond_edits[{edit_index}]")
            require_keys(edit, ("op", "a", "b"), label=f"step[{index}].bond_edits[{edit_index}]")
            require(
                str(edit["op"]) in ("form", "break", "change_order"),
                f"step[{index}].bond_edits[{edit_index}] has unknown op {edit['op']!r}",
            )
            require(int(edit["a"]) != int(edit["b"]), "bond edit atoms must differ")

    pathway_ids: set[str] = set()
    for index, item in enumerate(pathways):
        item = require_mapping(item, f"pathway[{index}]")
        require_keys(
            item,
            ("pathway_id", "kind", "product_species_id", "step_ids", "review_status"),
            label=f"pathway[{index}]",
        )
        pathway_id = str(item["pathway_id"])
        require(pathway_id not in pathway_ids, f"duplicate pathway_id {pathway_id!r}")
        pathway_ids.add(pathway_id)
        require(
            str(item["kind"]) in PATHWAY_KINDS,
            f"pathway[{index}] has unknown kind {item['kind']!r}",
        )
        require(
            str(item["product_species_id"]) in species_ids,
            f"pathway[{index}] references unknown product species",
        )
        require(
            str(item["review_status"]) in REVIEW_STATUSES,
            f"pathway[{index}] has unknown review status {item['review_status']!r}",
        )
        for step_id in require_sequence(item["step_ids"], f"pathway[{index}].step_ids"):
            require(str(step_id) in step_ids, f"pathway[{index}] references unknown step {step_id!r}")

    if "content_hash" in payload:
        recomputed = content_hash(payload)
        require(
            str(payload["content_hash"]).replace("sha256:", "") == recomputed,
            "reaction graph content_hash does not match its canonical content",
        )


def validate_qc_asset(payload: Mapping[str, Any]) -> None:
    """Validate the structural contract of ``qc_asset.v1.json``."""

    require_mapping(payload, "qc asset file")
    validate_schema_version(payload, SCHEMA_QC_ASSET, label="qc asset file")
    require_keys(payload, ("run_id", "profile_id", "assets"), label="qc asset file")
    assets = require_sequence(payload["assets"], "qc asset file.assets")
    asset_ids: set[str] = set()
    for index, asset in enumerate(assets):
        asset = require_mapping(asset, f"asset[{index}]")
        require_keys(
            asset,
            (
                "asset_id",
                "level",
                "job_type",
                "role",
                "status",
                "geometry_sha256",
                "engine",
                "units",
                "files",
                "evidence",
            ),
            label=f"asset[{index}]",
        )
        asset_id = str(asset["asset_id"])
        require(asset_id not in asset_ids, f"duplicate asset_id {asset_id!r}")
        asset_ids.add(asset_id)
        require(str(asset["level"]) in LEVELS, f"asset[{index}] has unknown level {asset['level']!r}")
        require(
            str(asset["job_type"]) in JOB_TYPES,
            f"asset[{index}] has unknown job_type {asset['job_type']!r}",
        )
        require(str(asset["role"]) in SPECIES_ROLES, f"asset[{index}] has unknown role {asset['role']!r}")
        require(str(asset["status"]) in STATUSES, f"asset[{index}] has unknown status {asset['status']!r}")
        require(
            isinstance(asset["units"], Mapping),
            f"asset[{index}].units must be an object",
        )
        for file_index, file_entry in enumerate(require_sequence(asset["files"], f"asset[{index}].files")):
            file_entry = require_mapping(file_entry, f"asset[{index}].files[{file_index}]")
            require_keys(file_entry, ("kind", "path"), label=f"asset[{index}].files[{file_index}]")
            ensure_relative_path(file_entry["path"], label=f"asset[{index}].files[{file_index}].path")
        require_mapping(asset["evidence"], f"asset[{index}].evidence")
        # ``synthetic`` is optional for backward compatibility with assets
        # written before the marker existed, but when present it must be a bool:
        # downstream consumers rely on it to separate fabricated evidence from
        # values that a QC program actually computed.
        if "synthetic" in asset:
            require(
                isinstance(asset["synthetic"], bool),
                f"asset[{index}].synthetic must be a boolean",
            )


def validate_features_index(payload: Mapping[str, Any]) -> None:
    validate_schema_version(payload, SCHEMA_FEATURES_INDEX, label="features index")
    require_keys(
        payload,
        ("feature_version", "profile_id", "tables", "missing_summary"),
        label="features index",
    )
    tables = require_mapping(payload["tables"], "features index.tables")
    for name in ("species", "path", "pair"):
        require(name in tables, f"features index.tables is missing {name!r}")
    if "synthetic_assets" in payload:
        require(
            isinstance(payload["synthetic_assets"], int)
            and not isinstance(payload["synthetic_assets"], bool)
            and payload["synthetic_assets"] >= 0,
            "features index.synthetic_assets must be a non-negative integer",
        )


def validate_column_contract(columns: Iterable[str], required: Sequence[str], *, label: str) -> None:
    present = set(map(str, columns))
    missing = [column for column in required if column not in present]
    if missing:
        raise ContractError(f"{label} is missing required columns: {missing}")


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------


def new_run_id(prefix: str = "v5") -> str:
    """Return a short, unique run identifier."""

    return f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"


def levels_for_table(table: str) -> tuple[str, ...]:
    if table not in FEATURE_TABLE_COLUMNS:
        raise ContractError(f"unknown feature table {table!r}; expected one of {sorted(FEATURE_TABLE_COLUMNS)}")
    return LEVELS


__all__ = [
    "ContractError",
    "FEATURE_FAMILIES",
    "FEATURE_FAMILY_DESCRIPTIONS",
    "FEATURE_TABLE_COLUMNS",
    "FILE_COVERAGE",
    "FILE_EVALUATION",
    "FILE_FEATURES_INDEX",
    "FILE_FOLD_ASSIGNMENTS",
    "FILE_JOB_STORE",
    "FILE_OBSERVATIONS",
    "FILE_OOF_PREDICTIONS",
    "FILE_PAIR_FEATURES",
    "FILE_PATH_FEATURES",
    "FILE_QC_ASSET",
    "FILE_REACTION_GRAPH",
    "FILE_RUN_MANIFEST",
    "FILE_SPECIES_FEATURES",
    "FOLD_COLUMNS",
    "GRAPH_HASH_EXCLUDE_KEYS",
    "HASH_FLOAT_DECIMALS",
    "JOB_TYPES",
    "LEVELS",
    "LEVEL_DESCRIPTIONS",
    "LEVEL_REQUIRED_JOB_TYPES",
    "OBSERVATION_COLUMNS",
    "OOF_COLUMNS",
    "PATHWAY_KINDS",
    "REVIEW_STATUSES",
    "SCHEMA_COVERAGE",
    "SCHEMA_EVALUATION",
    "SCHEMA_FEATURES_INDEX",
    "SCHEMA_FOLDS",
    "SCHEMA_JOB_STATE",
    "SCHEMA_OBSERVATIONS",
    "SCHEMA_OOF",
    "SCHEMA_QC_ASSET",
    "SCHEMA_REACTION_GRAPH",
    "SPECIES_FEATURE_COLUMNS",
    "SPECIES_ROLES",
    "STATUSES",
    "UNITS",
    "V5_VERSION",
    "VALUE_KINDS",
    "canonical_json",
    "content_hash",
    "ensure_relative_path",
    "file_digest_id",
    "hash_json",
    "levels_for_table",
    "new_run_id",
    "normalize_payload",
    "read_json",
    "read_json_mapping",
    "require",
    "require_keys",
    "require_mapping",
    "require_sequence",
    "sanitize_id",
    "sha256_bytes",
    "sha256_file",
    "sha256_text",
    "stable_id",
    "utc_now_iso",
    "validate_column_contract",
    "validate_features_index",
    "validate_qc_asset",
    "validate_reaction_graph",
    "validate_schema_version",
    "write_json",
]
