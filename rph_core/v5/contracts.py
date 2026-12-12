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
SCHEMA_INTEGRITY_REPORT = "integrity_report.v1"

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


class IdentityConflict(ContractError):
    """Raised when one alias/label names two different structures (rule H-2).

    Part of the identity-null work (design section 6.5): a record compound label
    or alias must never silently point at two different chemical identities.
    """

    code = "identity_conflict"

    def __init__(self, message: str, *, alias: Any = None, members: Any = None) -> None:
        super().__init__(message)
        self.alias = alias
        self.members = members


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

#: Execution modes of a ``qc_asset.v1`` entry (design section 8.4; decision
#: D-015 makes this the authoritative field).  ``real`` means a QC program
#: actually computed the entry; ``dry_run`` is the deterministic synthetic
#: executor and ``skeleton`` only validated an executable.  Historical assets
#: written before the field existed are adapted as ``unknown`` (D-016) and can
#: never be admitted as real training data (A8).
EXECUTION_MODES = ("real", "dry_run", "skeleton")
#: Adapted execution mode for assets written before ``execution_mode`` existed.
LEGACY_EXECUTION_MODE = "unknown"

#: Roles a declared asset file may carry (rule A2; the input deck is a
#: first-class artifact so the exact rendered input is never lost).
FILE_ROLES = (
    "input",
    "deck",
    "optimized",
    "log",
    "output",
    "endpoint",
    "ensemble",
    "ensemble_energies",
    "evidence",
    "manifest",
    "diagnostics",
    # V5.1 L4/path-search artifact roles.  The two-job L4 plan keeps a raw seed
    # bank, its stereo/accepted derivatives and a path-search candidate, and
    # each has to be declared with an honest role instead of being forced into
    # "optimized" (a raw GPU ensemble is not an optimized stationary point).
    "raw",
    "accepted",
    "stereo",
    "ts_seed",
    "path",
)

#: Job types whose result is a structure record, not an electronic energy.
#: A ``conformer_generate`` asset is done with ``energy: null`` on purpose -- a
#: GPU/ETKDG seed bank has no single-point energy, and fabricating one would be
#: a provenance lie (see ``build_real_asset``).
ENERGY_FREE_JOB_TYPES = ("conformer_generate", "conformer_search")

#: Deterministic mime types recorded on every real asset file entry.
FILE_MIME_TYPES = {
    ".xyz": "chemical/x-xyz",
    ".inp": "text/plain",
    ".in": "text/plain",
    ".gjf": "text/plain",
    ".com": "text/plain",
    ".out": "text/plain",
    ".log": "text/plain",
    ".hess": "application/octet-stream",
    ".energies": "text/plain",
    ".json": "application/json",
    ".dat": "text/plain",
}

#: Energy kinds a real asset may declare (rule A2 / rule A4 separation: the
#: ``kind``/``reference``/``ensemble_scope`` triple tells the consumers what the
#: number actually is; whether it may be used is a downstream admission rule).
ENERGY_KINDS = ("electronic_energy", "relative_energy", "barrier", "reference_energy")

#: Ensemble scope of a real asset's energy value (rule A2).
ENSEMBLE_SCOPES = ("single_conformer", "conformer_ensemble", "not_applicable")

#: Error codes of the structured ``integrity_report.v1`` (contract C10, rule A7).
INTEGRITY_ERROR_CODES = (
    "missing_file",
    "hash_mismatch",
    "missing_hash",
    "version_unobserved",
    "not_terminated",
    "integrity_error",
)

#: Measurement value kinds (see plan section 7, "鏍囩涓庣矑搴?).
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


#: Allowed keys of an optional per-step ``standard_state`` declaration (D-022).
STANDARD_STATE_KEYS = ("state", "concentration_molar", "declared_by")

#: Allowed keys of one optional per-step ``stoichiometry`` entry (D-023).
STOICHIOMETRY_ENTRY_KEYS = ("species_id", "nu")


def validate_standard_state_declaration(value: Any, *, label: str) -> None:
    """Validate an optional per-step ``standard_state`` declaration (D-022).

    The declaration is a *declared* convention (for example ``state: "solution"``
    with a concentration); it is never inferred.  ``state`` is an open,
    non-empty vocabulary (``gas``/``solution``/...), ``concentration_molar`` is a
    finite number when present and ``declared_by`` names the declaring source.
    """

    declaration = require_mapping(value, label)
    require_keys(declaration, ("state",), label=label)
    state = declaration["state"]
    require(
        isinstance(state, str) and bool(state.strip()),
        f"{label}.state must be a non-empty string",
    )
    concentration = declaration.get("concentration_molar")
    if concentration is not None:
        require(
            not isinstance(concentration, bool)
            and isinstance(concentration, (int, float))
            and math.isfinite(float(concentration)),
            f"{label}.concentration_molar must be a finite number or null",
        )
    declared_by = declaration.get("declared_by")
    if declared_by is not None:
        require(
            isinstance(declared_by, str) and bool(declared_by.strip()),
            f"{label}.declared_by must be a non-empty string or null",
        )
    unknown = sorted(set(declaration) - set(STANDARD_STATE_KEYS))
    require(not unknown, f"{label} has unknown fields {unknown}")


def validate_step_stoichiometry(
    value: Any, species_ids: Iterable[str], *, label: str
) -> None:
    """Validate an optional per-step ``stoichiometry`` list (D-023).

    Each entry is ``{"species_id", "nu"}`` with a non-zero integer ``nu``: the
    compatibility projection writes the positive stoichiometric coefficient and
    the side is implied by the step's ``reactants``/``products`` lists; the
    contract itself accepts any non-zero integer so older/other producers cannot
    silently be relabelled.  Exactly one entry per species.
    """

    known = {str(item) for item in species_ids}
    items = require_sequence(value, label)
    require(bool(items), f"{label} must not be empty")
    seen: set[str] = set()
    for index, item in enumerate(items):
        entry_label = f"{label}[{index}]"
        entry = require_mapping(item, entry_label)
        require_keys(entry, STOICHIOMETRY_ENTRY_KEYS, label=entry_label)
        species_id = str(entry["species_id"] or "").strip()
        require(bool(species_id), f"{entry_label}.species_id must be a non-empty string")
        require(
            species_id in known,
            f"{entry_label} references unknown species {species_id!r}",
        )
        nu = entry["nu"]
        require(
            not isinstance(nu, bool) and isinstance(nu, int),
            f"{entry_label}.nu must be an integer",
        )
        require(int(nu) != 0, f"{entry_label}.nu must be non-zero")
        require(
            species_id not in seen,
            f"{label} has duplicate species_id {species_id!r}",
        )
        seen.add(species_id)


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


_SHA256_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")


def is_sha256(value: Any) -> bool:
    """Return True when *value* looks like a SHA-256 digest."""

    return isinstance(value, str) and bool(_SHA256_RE.match(value))


def execution_mode_of(asset: Mapping[str, Any]) -> str:
    """Return the asset's execution mode, adapting historical assets (D-015/16).

    An explicit, valid ``execution_mode`` wins.  An asset written before the
    field existed is *not* rejected (D-016): it is adapted to ``unknown`` and
    must never be treated as real training data (A8).
    """

    mode = asset.get("execution_mode")
    if mode in EXECUTION_MODES:
        return str(mode)
    return LEGACY_EXECUTION_MODE


def synthetic_flag(asset: Mapping[str, Any]) -> bool:
    """Return the derived ``synthetic`` flag for an asset.

    ``execution_mode`` is authoritative (D-015): ``real`` is never synthetic,
    every other mode is.  Only when the authoritative field is missing does the
    legacy ``synthetic`` marker apply, and an asset without any marker is
    conservatively treated as synthetic.
    """

    mode = execution_mode_of(asset)
    if mode == "real":
        return False
    if mode in ("dry_run", "skeleton"):
        return True
    legacy = asset.get("synthetic")
    return bool(legacy) if isinstance(legacy, bool) else True


def adapt_legacy_asset(asset: Mapping[str, Any]) -> dict[str, Any]:
    """Return *asset* with the D-016 legacy adapter fields filled in.

    The adapter never upgrades a historical asset to ``real``: it only makes the
    inferred ``execution_mode``/``synthetic`` explicit so downstream code can
    branch without guessing.  ``legacy_unverified`` is the integrity status
    (see :mod:`rph_core.v5.planning.integrity`).
    """

    adapted = dict(asset)
    adapted["execution_mode"] = execution_mode_of(asset)
    adapted["synthetic"] = synthetic_flag(asset)
    return adapted


def require_sha256(value: Any, *, label: str) -> str:
    """Require *value* to be a SHA-256 digest and return it as a plain string."""

    require(is_sha256(value), f"{label} must be a SHA-256 digest, got {value!r}")
    return str(value)


def mime_type_for(path: Any) -> str:
    """Return the deterministic mime type recorded for an asset file path."""

    text = str(path or "").strip()
    suffix = Path(text).suffix.lower() if text else ""
    return FILE_MIME_TYPES.get(suffix, "application/octet-stream")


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
        # Identity null semantics (design section 6.5): the keys must exist and
        # an explicit ``null`` is legal (charge/spin not resolved yet), but a
        # non-null value must be an integer and a multiplicity must be >= 1.
        charge = item["charge"]
        if charge is not None:
            require(
                isinstance(charge, int) and not isinstance(charge, bool),
                f"species[{index}] charge must be an integer or null, got {charge!r}",
            )
        multiplicity = item["multiplicity"]
        if multiplicity is not None:
            require(
                isinstance(multiplicity, int) and not isinstance(multiplicity, bool),
                f"species[{index}] multiplicity must be an integer or null, got {multiplicity!r}",
            )
            require(int(multiplicity) >= 1, f"species[{index}] multiplicity must be >= 1")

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
        # Optional per-step fields of decisions D-023/D-022.  Old graphs (and
        # graphs whose upstream declares nothing) simply omit them and stay
        # valid; when present they must be well-typed so consumers (RPH-F
        # energy profile, rule A-5 checks) never see a half-declared convention.
        if "stoichiometry" in item:
            validate_step_stoichiometry(
                item["stoichiometry"], species_ids, label=f"step[{index}].stoichiometry"
            )
        if "standard_state" in item:
            validate_standard_state_declaration(
                item["standard_state"], label=f"step[{index}].standard_state"
            )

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


def _validate_real_asset_fields(asset: Mapping[str, Any], *, label: str) -> None:
    """Validate the rule-A2 strong fields of a *real* ``qc_asset.v1`` entry.

    Historical assets never reach this function: rule A2 applies to newly
    written real assets, while old assets are read through the legacy adapter
    (D-016).  Nullable fields (``observed_engine_version``, a failed attempt's
    ``output_digest``) must still be present as keys so the consumers can tell
    "not observed" from "field forgotten".
    """

    require_keys(
        asset,
        (
            "execution_mode",
            "input_digest",
            "output_digest",
            "input_fingerprint",
            "observed_engine_version",
            "electronic_state",
            "engine_reported",
            "energy",
            "geometry_ref",
            "atom_order_ref",
        ),
        label=label,
    )
    status = str(asset.get("status"))
    for key in ("input_digest", "input_fingerprint"):
        value = asset.get(key)
        if status == "done":
            require_sha256(value, label=f"{label}.{key}")
        else:
            require(
                value is None or is_sha256(value),
                f"{label}.{key} must be null or a SHA-256 digest for a failed attempt",
            )
    if status == "done":
        require_sha256(asset["output_digest"], label=f"{label}.output_digest")
    else:
        require(
            asset["output_digest"] is None or is_sha256(asset["output_digest"]),
            f"{label}.output_digest must be null or a SHA-256 digest",
        )
    observed = asset["observed_engine_version"]
    require(
        observed is None or bool(str(observed).strip()),
        f"{label}.observed_engine_version must be null or a non-empty string",
    )
    state = require_mapping(asset["electronic_state"], f"{label}.electronic_state")
    require_keys(state, ("charge", "multiplicity"), label=f"{label}.electronic_state")
    charge = state["charge"]
    require(
        isinstance(charge, int) and not isinstance(charge, bool),
        f"{label}.electronic_state.charge must be an integer (rule A4)",
    )
    multiplicity = state["multiplicity"]
    require(
        isinstance(multiplicity, int) and not isinstance(multiplicity, bool),
        f"{label}.electronic_state.multiplicity must be an integer (rule A4)",
    )
    require(multiplicity >= 1, f"{label}.electronic_state.multiplicity must be >= 1")
    reported = require_mapping(asset["engine_reported"], f"{label}.engine_reported")
    require_keys(
        reported,
        ("terminated_normally", "optimization_converged", "n_imaginary"),
        label=f"{label}.engine_reported",
    )
    require(
        isinstance(reported["terminated_normally"], bool),
        f"{label}.engine_reported.terminated_normally must be a boolean",
    )
    converged = reported["optimization_converged"]
    require(
        converged is None or isinstance(converged, bool),
        f"{label}.engine_reported.optimization_converged must be a boolean or null",
    )
    n_imaginary = reported["n_imaginary"]
    require(
        isinstance(n_imaginary, int)
        and not isinstance(n_imaginary, bool)
        and n_imaginary >= 0,
        f"{label}.engine_reported.n_imaginary must be a non-negative integer",
    )
    if status == "done" and str(asset.get("job_type") or "") not in ENERGY_FREE_JOB_TYPES:
        energy = require_mapping(asset["energy"], f"{label}.energy")
        require_keys(
            energy,
            ("value", "unit", "kind", "model_profile_ref", "reference", "ensemble_scope"),
            label=f"{label}.energy",
        )
        value = energy["value"]
        require(
            value is None
            or (isinstance(value, (int, float)) and not isinstance(value, bool)),
            f"{label}.energy.value must be a number or null",
        )
        require(
            str(energy["kind"]) in ENERGY_KINDS,
            f"{label}.energy.kind must be one of {list(ENERGY_KINDS)}, got {energy['kind']!r}",
        )
        require(
            str(energy["ensemble_scope"]) in ENSEMBLE_SCOPES,
            f"{label}.energy.ensemble_scope must be one of {list(ENSEMBLE_SCOPES)}, "
            f"got {energy['ensemble_scope']!r}",
        )
        require(
            bool(str(energy["model_profile_ref"] or "").strip()),
            f"{label}.energy.model_profile_ref must be a non-empty string",
        )
        require(
            bool(str(energy["reference"] or "").strip()),
            f"{label}.energy.reference must be a non-empty string",
        )
        if value is not None:
            require(
                str(energy["unit"]) == UNITS["energy_hartree"],
                f"{label}.energy.unit must be {UNITS['energy_hartree']!r} for a real asset",
            )
    else:
        energy = asset["energy"]
        require(
            energy is None or isinstance(energy, Mapping),
            f"{label}.energy must be an object or null",
        )
    if isinstance(energy, Mapping):
        # A declared energy record is never allowed to name an unknown kind or
        # scope, even for a job type whose own result carries no energy (the L4
        # search asset keeps ``energy: null``; its ranking energy belongs to the
        # following single point).  Omitting the field is different from lying
        # about what the number is.
        require(
            str(energy.get("kind")) in ENERGY_KINDS,
            f"{label}.energy.kind must be one of {list(ENERGY_KINDS)}, got {energy.get('kind')!r}",
        )
        require(
            str(energy.get("ensemble_scope")) in ENSEMBLE_SCOPES,
            f"{label}.energy.ensemble_scope must be one of {list(ENSEMBLE_SCOPES)}, "
            f"got {energy.get('ensemble_scope')!r}",
        )
    geometry_ref = asset["geometry_ref"]
    if status == "done":
        require(
            bool(str(geometry_ref or "").strip()),
            f"{label}.geometry_ref must be a non-empty string",
        )
    else:
        require(
            geometry_ref is None or bool(str(geometry_ref).strip()),
            f"{label}.geometry_ref must be a non-empty string or null for a failed attempt",
        )
    atom_order_ref = asset["atom_order_ref"]
    require(
        bool(str(atom_order_ref or "").strip()),
        f"{label}.atom_order_ref must be a non-empty string",
    )


def validate_qc_asset(payload: Mapping[str, Any]) -> None:
    """Validate the structural contract of ``qc_asset.v1.json``.

    Incremental rule-A2 validation (decision D-020): assets that declare
    ``execution_mode: real`` must carry every A2 strong field, while historical
    assets without the field stay readable through the legacy adapter (D-016).
    Newly written assets (any explicit ``execution_mode``) must declare a
    SHA-256 for every file entry; real assets additionally declare
    ``artifact_ref``/``size_bytes``/``mime_type``/``role``.
    """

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
        new_written = "execution_mode" in asset
        real = False
        if new_written:
            mode = asset["execution_mode"]
            require(
                mode in EXECUTION_MODES,
                f"asset[{index}].execution_mode must be one of {list(EXECUTION_MODES)}, got {mode!r}",
            )
            real = mode == "real"
            if "synthetic" in asset:
                require(
                    isinstance(asset["synthetic"], bool)
                    and asset["synthetic"] == (mode != "real"),
                    f"asset[{index}].synthetic is derived from execution_mode "
                    f"({mode!r} -> {mode != 'real'}) and must not disagree",
                )
        # ``synthetic`` is optional for backward compatibility with assets
        # written before the marker / execution_mode existed, but when present
        # it must be a bool: downstream consumers rely on it to separate
        # fabricated evidence from values that a QC program actually computed.
        if "synthetic" in asset:
            require(
                isinstance(asset["synthetic"], bool),
                f"asset[{index}].synthetic must be a boolean",
            )
        artifact_refs: set[str] = set()
        for file_index, file_entry in enumerate(require_sequence(asset["files"], f"asset[{index}].files")):
            file_entry = require_mapping(file_entry, f"asset[{index}].files[{file_index}]")
            file_label = f"asset[{index}].files[{file_index}]"
            require_keys(file_entry, ("kind", "path"), label=file_label)
            ensure_relative_path(file_entry["path"], label=f"{file_label}.path")
            require(
                bool(str(file_entry["kind"] or "").strip()),
                f"{file_label}.kind must be a non-empty string",
            )
            if new_written:
                require_sha256(file_entry.get("sha256"), label=f"{file_label}.sha256")
            if real:
                require_keys(
                    file_entry,
                    ("artifact_ref", "sha256", "size_bytes", "mime_type", "role"),
                    label=file_label,
                )
                artifact_ref = str(file_entry["artifact_ref"] or "").strip()
                require(bool(artifact_ref), f"{file_label}.artifact_ref must be a non-empty string")
                require(
                    artifact_ref not in artifact_refs,
                    f"{file_label}.artifact_ref {artifact_ref!r} is duplicated inside the asset",
                )
                artifact_refs.add(artifact_ref)
                require_sha256(file_entry["sha256"], label=f"{file_label}.sha256")
                size_bytes = file_entry["size_bytes"]
                require(
                    isinstance(size_bytes, int)
                    and not isinstance(size_bytes, bool)
                    and size_bytes >= 0,
                    f"{file_label}.size_bytes must be a non-negative integer",
                )
                require(
                    bool(str(file_entry["mime_type"] or "").strip()),
                    f"{file_label}.mime_type must be a non-empty string",
                )
                require(
                    str(file_entry["role"]) in FILE_ROLES,
                    f"{file_label} has unknown role {file_entry['role']!r}; "
                    f"expected one of {list(FILE_ROLES)}",
                )
        require_mapping(asset["evidence"], f"asset[{index}].evidence")
        if real:
            _validate_real_asset_fields(asset, label=f"asset[{index}]")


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
    "IdentityConflict",
    "STANDARD_STATE_KEYS",
    "STOICHIOMETRY_ENTRY_KEYS",
    "ENSEMBLE_SCOPES",
    "ENERGY_KINDS",
    "EXECUTION_MODES",
    "FEATURE_FAMILIES",
    "FEATURE_FAMILY_DESCRIPTIONS",
    "FEATURE_TABLE_COLUMNS",
    "FILE_COVERAGE",
    "FILE_EVALUATION",
    "FILE_FEATURES_INDEX",
    "FILE_FOLD_ASSIGNMENTS",
    "FILE_JOB_STORE",
    "FILE_MIME_TYPES",
    "FILE_OBSERVATIONS",
    "FILE_OOF_PREDICTIONS",
    "FILE_PAIR_FEATURES",
    "FILE_PATH_FEATURES",
    "FILE_QC_ASSET",
    "FILE_REACTION_GRAPH",
    "FILE_ROLES",
    "FILE_RUN_MANIFEST",
    "FILE_SPECIES_FEATURES",
    "FOLD_COLUMNS",
    "GRAPH_HASH_EXCLUDE_KEYS",
    "HASH_FLOAT_DECIMALS",
    "INTEGRITY_ERROR_CODES",
    "JOB_TYPES",
    "LEGACY_EXECUTION_MODE",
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
    "SCHEMA_INTEGRITY_REPORT",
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
    "adapt_legacy_asset",
    "canonical_json",
    "content_hash",
    "ensure_relative_path",
    "execution_mode_of",
    "file_digest_id",
    "hash_json",
    "is_sha256",
    "levels_for_table",
    "mime_type_for",
    "new_run_id",
    "normalize_payload",
    "read_json",
    "read_json_mapping",
    "require",
    "require_keys",
    "require_mapping",
    "require_sequence",
    "require_sha256",
    "sanitize_id",
    "sha256_bytes",
    "sha256_file",
    "sha256_text",
    "stable_id",
    "synthetic_flag",
    "utc_now_iso",
    "validate_column_contract",
    "validate_features_index",
    "validate_qc_asset",
    "validate_reaction_graph",
    "validate_standard_state_declaration",
    "validate_step_stoichiometry",
    "validate_schema_version",
    "write_json",
]
