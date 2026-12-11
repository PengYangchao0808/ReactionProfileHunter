"""Read-only reaction -> run artifact projections for the ACP second layer (R4-1d).

The ACP reaction workbench (section 10.3, second layer) asks the service for five
reaction-scoped read-only projections:

======================================  ==========================================
endpoint                                artifact / source
======================================  ==========================================
``GET /reactions/{rid}/mechanism``      ``reaction_graph.v1`` (+ optional
                                        ``projection_receipt.v1``)
``GET /reactions/{rid}/structures/{sid}``  reaction graph species identity +
                                        ``qc_asset.v1`` / ``geometry_index.json``
                                        geometry references
``GET /reactions/{rid}/fields``         ``field_asset_manifest.v1``
``GET /reactions/{rid}/descriptors``     ``descriptor_table.v1``
``GET /reactions/{rid}/attribution``     ML attribution output (when present)
``GET /reactions/{rid}/energy-profile``  ``energy_profile.v1``
``GET /projects/{pid}/chemical-space``   RPH-E chemical-space cache artifact
``GET /projects/{pid}/model``            ``models.v1`` / ``evaluation.v1`` (ML)
======================================  ==========================================

All of them are **pure reads**: the module opens no write transaction, appends no
operation/event row, launches no computation and imports no science package
(``rph_core``/``rph_e``/``rph_features``/``rph_ml``).  It only needs the service
run registry (:mod:`rph_service.store`) plus the artifacts a run directory
already carries; the scripted producers are ``rph-c``/``rph-f`` (design D-025:
these projections are generated on demand and are never a second authority).

Reaction -> run mapping
-----------------------
The service run registry (``runs.reaction_id``) is authoritative.  Every endpoint
walks the runs of the reaction newest-first and looks for the requested artifact
inside the validated run directory (``runs.run_directory``, always proven to stay
below the service data root).  A hit reports ``data_source`` with the run id, the
data-root-relative artifact path and its sha256.  A miss is a ``not_found`` error
with a stable ``reason_code`` (never fabricated data, negative case I-4).

Response DTO
------------
Every 200 response carries the shared projection envelope:

.. code-block:: json

    {
      "dto_version": "rph.projection.v1",
      "read_only": true,
      "schema": "energy_profile.v1",
      "data_source": {"kind": "run_artifact", "run_id": "...", "path": "...", "sha256": "..."},
      "deferred": [{"feature": "...", "reason_code": "...", "reason": "..."}],
      ...projection fields...
    }

Large files are never inlined into a JSON DTO: projection artifacts are reduced
to metadata / references (relative path + sha256 + size), and the geometry
endpoint returns an explicit, bounded ``content`` block only when the caller asks
for it (negative case I-4, design section 8.6).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_service.errors import CommandError, invalid_payload
from rph_service.runs import run_directory

__all__ = [
    "DTO_VERSION",
    "reaction_attribution",
    "reaction_descriptors",
    "project_chemical_space",
    "project_model",
    "reaction_energy_profile",
    "reaction_fields",
    "reaction_mechanism",
    "reaction_structure",
]

#: Wire version of the read-only projection DTO (additive; R4-1d).
DTO_VERSION = "rph.projection.v1"

#: Read-only marker every DTO and error detail carries.
READ_ONLY = True

#: Artifact schema identifiers this module projects.
SCHEMA_REACTION_GRAPH = "reaction_graph.v1"
SCHEMA_PROJECTION_RECEIPT = "projection_receipt.v1"
SCHEMA_ENERGY_PROFILE = "energy_profile.v1"
SCHEMA_FIELD_ASSET_MANIFEST = "field_asset_manifest.v1"
SCHEMA_DESCRIPTOR_TABLE = "descriptor_table.v1"
SCHEMA_ATTRIBUTION = "attribution.v1"

FILE_REACTION_GRAPH = "reaction_graph.v1.json"
#: The P producer writes ``reaction_graph.json`` (``minimal.models.FILE_REACTION_GRAPH``)
#: while the V5 contract constant names ``reaction_graph.v1.json``; accept both.
FILE_REACTION_GRAPH_ALIASES = ("reaction_graph.v1.json", "reaction_graph.json")
FILE_PROJECTION_RECEIPT = "projection_receipt.v1.json"
FILE_ENERGY_PROFILE = "energy_profile.v1.json"
FILE_FIELD_ASSET_MANIFEST = "field_asset_manifest.v1.json"
FILE_DESCRIPTOR_TABLE = "descriptor_table.v1.json"
FILE_QC_ASSET = "qc_asset.v1.json"
FILE_GEOMETRY_INDEX = "geometry_index.json"
FILE_ATTRIBUTION = ("attribution.v1.json", "attribution.json")

#: Upper bound for one JSON artifact read from a run directory (metadata only;
#: a pathological multi-megabyte graph is refused instead of smuggled through).
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
#: Upper bound for the (bounded) geometry text a structure endpoint may inline.
MAX_INLINE_GEOMETRY_BYTES = 512 * 1024
#: Response caps that keep a projection a "精简 DTO" (design section 8.6).
MAX_SPECIES = 2000
MAX_STEPS = 4000
MAX_PATHWAYS = 1000
MAX_POINTS = 2000
MAX_ENTRIES = 2000
MAX_GEOMETRY_ASSETS = 20
MAX_RUNS_EXAMINED = 20
MAX_TEXT = 4096

#: Directory names never scanned while looking for a projection artifact.
_SKIP_DIRS = frozenset(
    {"work", "assets", "service", "staging", ".git", "__pycache__", "node_modules", ".venv"}
)
#: Loose identifiers: reaction ids are URL-encoded (``%XX``) in the RPH-E
#: namespace and are only used as SQL parameters / response values, never as a
#: path component, so they are validated for size/control characters only.
_LOOSE_ID_RE = re.compile(r"^[^\x00-\x1f\x7f/\\]{1,512}$")


# --------------------------------------------------------------------------
# DTO envelope + error helpers
# --------------------------------------------------------------------------


def _clean(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values so a DTO only reports what it actually knows."""

    return {key: value for key, value in mapping.items() if value is not None}


def data_source(kind: str, **fields: Any) -> dict[str, Any]:
    """Describe where a projection came from (relative paths, never bytes)."""

    payload: dict[str, Any] = {"kind": str(kind)}
    payload.update(_clean(dict(fields)))
    return payload


def deferred(
    feature: str,
    reason_code: str,
    reason: str,
    **extra: Any,
) -> dict[str, Any]:
    """One explicit deferral marker (the front end renders it, never guesses)."""

    payload: dict[str, Any] = {
        "feature": str(feature),
        "reason_code": str(reason_code),
        "reason": str(reason),
    }
    payload.update(_clean(dict(extra)))
    return payload


def projection_dto(
    value: Mapping[str, Any],
    *,
    schema: str | None,
    source: Mapping[str, Any],
    deferrals: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Wrap projection fields in the shared read-only DTO envelope."""

    payload: dict[str, Any] = dict(value)
    payload["dto_version"] = DTO_VERSION
    payload["read_only"] = READ_ONLY
    if schema is not None:
        payload["schema"] = str(schema)
    payload["data_source"] = dict(source)
    payload["deferred"] = [dict(item) for item in deferrals]
    return payload


def _error_details(
    *,
    reason_code: str,
    source: Mapping[str, Any] | None = None,
    deferrals: Sequence[Mapping[str, Any]] = (),
    **extra: Any,
) -> dict[str, Any]:
    details: dict[str, Any] = {
        "reason_code": str(reason_code),
        "dto_version": DTO_VERSION,
        "read_only": READ_ONLY,
        "data_source": dict(source or {"kind": "absent"}),
        "deferred": [dict(item) for item in deferrals],
    }
    details.update(extra)
    return details


def _not_found(
    message: str,
    *,
    reason_code: str,
    source: Mapping[str, Any] | None = None,
    deferrals: Sequence[Mapping[str, Any]] = (),
    **extra: Any,
) -> "CommandError":
    return CommandError(
        "not_found",
        message,
        details=_error_details(
            reason_code=reason_code, source=source, deferrals=deferrals, **extra
        ),
    )


def _no_run_error(reaction_id: str, feature: str) -> "CommandError":
    """Stable ``not_found`` for a reaction that has no run registry row yet."""

    return _not_found(
        f"reaction {reaction_id!r} has no projected run",
        reason_code="no_projected_run",
        deferrals=[
            deferred(
                feature,
                "run_missing",
                "the reaction has no run registry row yet; run qc.plan/qc.run first",
            )
        ],
        reaction_id=reaction_id,
    )


def _invalid_artifact(
    label: str,
    *,
    path: Path | None = None,
    error: Exception | None = None,
) -> "CommandError":
    detail = f"{type(error).__name__}: {error}" if error is not None else None
    return CommandError(
        "internal_error",
        f"{label} is not a readable projection artifact"
        + (f" ({detail})" if detail else ""),
        details=_error_details(
            reason_code="invalid_artifact",
            artifact=label,
            path=None if path is None else path.name,
        ),
    )


# --------------------------------------------------------------------------
# small read helpers
# --------------------------------------------------------------------------


def _clean_id(value: str, *, kind: str) -> str:
    """Validate a URL-provided reaction/species id (never used as a path part)."""

    text = str(value or "")
    if not _LOOSE_ID_RE.match(text):
        raise invalid_payload(
            f"{kind} must be a non-empty identifier without control characters or path separators"
        )
    return text


# Deliberately local: the projection modules are kept science-free
# (tests/test_rph_service_projections.py::test_projection_modules_are_read_only_and_science_free
# forbids any rph_core import here), so these digest helpers are not borrowed from
# rph_core.v5.contracts even though they compute the same SHA-256 (ledger HSH-02: keep).
def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative_to_root(runtime: Any, path: Path) -> str | None:
    """Data-root-relative POSIX path (``None`` when the file is outside the root)."""

    try:
        resolved = path.resolve()
        return resolved.relative_to(runtime.config.data_root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, AttributeError):  # pragma: no cover - Python < 3.9 / races
        return False


def _read_json_artifact(
    runtime: Any,
    path: Path,
    *,
    label: str,
    max_bytes: int = MAX_ARTIFACT_BYTES,
) -> tuple[dict[str, Any], str, int]:
    """Read one bounded JSON object artifact and return ``(payload, sha256, size)``."""

    try:
        if not path.is_file():
            raise FileNotFoundError(str(path))
        size = path.stat().st_size
        if size > max_bytes:
            raise ValueError(f"artifact is {size} bytes (limit {max_bytes})")
        raw = path.read_bytes()
    except OSError as error:
        raise _invalid_artifact(label, path=path, error=error) from None
    except ValueError as error:
        raise _invalid_artifact(label, path=path, error=error) from None
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _invalid_artifact(label, path=path, error=error) from None
    if not isinstance(payload, dict):
        raise _invalid_artifact(label, path=path, error=ValueError("payload is not a JSON object"))
    return payload, _sha256_bytes(raw), int(size)


def _find_artifact(
    directory: Path,
    names: Sequence[str],
    *,
    max_depth: int = 3,
    max_directories: int = 200,
) -> Path | None:
    """Breadth-first, deterministic lookup of a named file below *directory*.

    The scanner is bounded (depth and directory count) and skips the paths that
    hold job attempts / large artifacts; a missing artifact is a clean ``None``.
    Nothing here writes, creates or caches.
    """

    if not directory.is_dir():
        return None
    wanted = set(names)
    queue: list[tuple[Path, int]] = [(directory, 0)]
    scanned = 0
    while queue and scanned < max_directories:
        current, depth = queue.pop(0)
        scanned += 1
        try:
            entries = sorted(current.iterdir(), key=lambda item: item.name)
        except OSError:  # pragma: no cover - unreadable directory
            continue
        for entry in entries:
            try:
                if entry.is_file():
                    if entry.name in wanted and _inside(entry, directory):
                        return entry
                elif entry.is_dir() and depth < max_depth and entry.name not in _SKIP_DIRS:
                    queue.append((entry, depth + 1))
            except OSError:  # pragma: no cover - racing deletion
                continue
    return None


def _graph_candidates(run_dir: Path, data_root: Path) -> list[Path]:
    """The run directory, its ``graph/`` subdirectory and its ancestors (V5 convention).

    ``planning.recheck.find_reaction_graph`` uses the same "run dir + ancestors +
    ``graph/``" convention for CLI runs; the service mirrors it read-only so a
    graph placed next to a run directory is still found.
    """

    candidates: list[Path] = []

    def _add(base: Path) -> None:
        for name in FILE_REACTION_GRAPH_ALIASES:
            candidates.append(base / name)
        for name in FILE_REACTION_GRAPH_ALIASES:
            candidates.append(base / "graph" / name)

    _add(run_dir)
    for parent in run_dir.resolve().parents:
        if parent == data_root.resolve():
            _add(parent)
            break
        if _inside(parent, data_root):
            _add(parent)
    return candidates


def _find_graph(run_dir: Path, data_root: Path) -> Path | None:
    for candidate in _graph_candidates(run_dir, data_root):
        try:
            if candidate.is_file() and _inside(candidate, data_root):
                return candidate
        except OSError:  # pragma: no cover - racing deletion
            continue
    return None


def _find_receipt(graph_path: Path, run_dir: Path) -> Path | None:
    for base in (graph_path.parent, run_dir, run_dir / "graph"):
        candidate = base / FILE_PROJECTION_RECEIPT
        try:
            if candidate.is_file():
                return candidate
        except OSError:  # pragma: no cover - racing deletion
            continue
    return None


def _clip(text: Any, limit: int = MAX_TEXT) -> str | None:
    """Clip one text field; ``None`` stays ``None`` (unknown is never a string)."""

    if text is None:
        return None
    value = str(text)
    if len(value) <= limit:
        return value
    return value[:limit]


# --------------------------------------------------------------------------
# run registry helpers
# --------------------------------------------------------------------------


def _runs_for_reaction(runtime: Any, reaction_id: str) -> list[dict[str, Any]]:
    from rph_service.preparation_compute import RUN_PREFIX

    # Preparation minimum runs hold a private one-species compute input. They
    # are visible in the run registry and ComputePort while the ACV mechanism
    # view reads the published Preparation artifact for this reaction.
    return [
        row for row in runtime.db.list_runs(reaction_id=reaction_id, limit=100)
        if not str(row["run_id"]).startswith(RUN_PREFIX)
    ]


def _run_examined(runtime: Any, row: Mapping[str, Any]) -> dict[str, Any]:
    """Metadata-only description of one examined run (no bytes, no secrets)."""

    entry: dict[str, Any] = {
        "run_id": str(row.get("run_id") or ""),
        "status": row.get("status"),
        "execution_mode": row.get("execution_mode"),
    }
    try:
        directory = run_directory(runtime, dict(row))
    except CommandError as error:
        entry["skipped"] = error.code
        return entry
    relative = _relative_to_root(runtime, directory)
    if relative is not None:
        entry["run_dir"] = relative
    else:  # pragma: no cover - run_directory already proves containment
        entry["skipped"] = "outside_data_root"
    return entry


def _examined_runs(runtime: Any, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [_run_examined(runtime, row) for row in rows[:MAX_RUNS_EXAMINED]]


def _pick_artifact(
    runtime: Any,
    rows: Sequence[Mapping[str, Any]],
    names: Sequence[str],
    *,
    label: str,
    max_bytes: int = MAX_ARTIFACT_BYTES,
) -> tuple[dict[str, Any], Path, Path, dict[str, Any], str, int] | None:
    """Find the artifact in the newest run directory that carries it.

    Returns ``(run_row, run_dir, artifact_path, payload, sha256, size)`` or
    ``None``.  Unreadable JSON in a run that does carry the artifact is a hard
    ``invalid_artifact`` error (never silently skipped) because hiding a corrupt
    artifact would misreport the system state.
    """

    for row in rows:
        try:
            directory = run_directory(runtime, dict(row))
        except CommandError:
            continue
        path = _find_artifact(directory, names)
        if path is None:
            continue
        payload, sha256, size = _read_json_artifact(
            runtime, path, label=label, max_bytes=max_bytes
        )
        return dict(row), directory, path, payload, sha256, size
    return None


def _run_source(
    runtime: Any,
    *,
    run_row: Mapping[str, Any],
    run_dir: Path,
    artifact_path: Path,
    sha256: str | None,
    schema: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "run_id": str(run_row.get("run_id") or ""),
        "reaction_id": run_row.get("reaction_id"),
        "execution_mode": run_row.get("execution_mode"),
        "run_status": run_row.get("status"),
        "path": _relative_to_root(runtime, artifact_path),
        "sha256": sha256,
        "schema": schema,
    }
    fields.update(extra)
    return data_source("run_artifact", **fields)


# --------------------------------------------------------------------------
# projection: mechanism (reaction_graph.v1 + projection_receipt.v1)
# --------------------------------------------------------------------------

_SPECIES_FIELDS = (
    "species_id",
    "role",
    "smiles",
    "canonical_smiles",
    "mapped_smiles",
    "formula",
    "charge",
    "multiplicity",
    "stereo_defined",
    "identity_hash",
    "origin",
)

_STEP_FIELDS = (
    "step_id",
    "pathway_id",
    "reaction_type",
    "reactants",
    "products",
    "bond_edits",
    "atom_map_pairs",
    "stoichiometry",
    "standard_state",
    "transition_state_id",
    "template_rule",
    "review_status",
    "notes",
)

_PATHWAY_FIELDS = (
    "pathway_id",
    "kind",
    "product_species_id",
    "step_ids",
    "source_rows",
    "endpoint_basis",
    "site_id",
    "regio_id",
    "stereo_id",
    "review_status",
    "notes",
)

_RECEIPT_FIELDS = (
    "schema_version",
    "record_id",
    "research_mode",
    "input_digest",
    "reaction_graph_id",
    "reaction_graph_content_hash",
    "reaction_graph_file",
    "completed_graph_id",
    "completed_graph_hash",
    "validation_report_id",
    "validation_graph_id",
    "validation_graph_hash",
    "mechanism_review_status",
    "projector",
    "rule_set_version",
)


def _project_species(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    value = {key: raw.get(key) for key in _SPECIES_FIELDS if key in raw}
    if isinstance(value.get("smiles"), str):
        value["smiles"] = _clip(value["smiles"])
    return value


def _project_steps(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    projected: list[dict[str, Any]] = []
    for item in raw[:MAX_STEPS]:
        if isinstance(item, Mapping):
            projected.append({key: item.get(key) for key in _STEP_FIELDS if key in item})
    return projected


def _project_pathways(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    projected: list[dict[str, Any]] = []
    for item in raw[:MAX_PATHWAYS]:
        if isinstance(item, Mapping):
            projected.append({key: item.get(key) for key in _PATHWAY_FIELDS if key in item})
    return projected


def _graph_schema_ok(graph: Mapping[str, Any]) -> bool:
    declared = graph.get("schema_version")
    return declared is None or str(declared) == SCHEMA_REACTION_GRAPH


def _receipt_projection(receipt: Mapping[str, Any]) -> dict[str, Any]:
    return {key: receipt.get(key) for key in _RECEIPT_FIELDS if key in receipt}


def reaction_mechanism(runtime: Any, reaction_id: str) -> dict[str, Any]:
    """Projected mechanism graph + review status of one reaction (read-only)."""

    rid = _clean_id(reaction_id, kind="reaction_id")
    rows = _runs_for_reaction(runtime, rid)
    if not rows:
        raise _not_found(
            f"reaction {rid!r} has no projected run",
            reason_code="no_projected_run",
            deferrals=[
                deferred(
                    "mechanism",
                    "run_missing",
                    "the reaction has no run registry row yet; run qc.plan/qc.run first",
                )
            ],
            reaction_id=rid,
        )
    found = _pick_artifact(
        runtime,
        rows,
        FILE_REACTION_GRAPH_ALIASES,
        label=FILE_REACTION_GRAPH,
    )
    if found is None:
        raise _not_found(
            f"none of the {len(rows)} run(s) of reaction {rid!r} carries "
            f"{FILE_REACTION_GRAPH!r}",
            reason_code="mechanism_graph_missing",
            source=data_source("service_run_registry", reaction_id=rid),
            deferrals=[
                deferred(
                    "mechanism",
                    "graph_artifact_missing",
                    "the run directory does not contain the projected reaction_graph.v1 "
                    "artifact; qc.run persists a copy of the input graph, older runs may not",
                    deferred_to="R4-6",
                )
            ],
            reaction_id=rid,
            runs=_examined_runs(runtime, rows),
        )
    run_row, run_dir, graph_path, graph, sha256, size = found
    if not _graph_schema_ok(graph):
        raise _invalid_artifact(
            FILE_REACTION_GRAPH,
            path=graph_path,
            error=ValueError(f"schema_version must be {SCHEMA_REACTION_GRAPH!r}"),
        )

    receipt_payload: dict[str, Any] | None = None
    receipt_path = _find_receipt(graph_path, run_dir)
    if receipt_path is not None:
        receipt_payload, _receipt_sha, _receipt_size = _read_json_artifact(
            runtime, receipt_path, label=FILE_PROJECTION_RECEIPT
        )

    species = graph.get("species")
    species_list = species if isinstance(species, Sequence) and not isinstance(species, (str, bytes)) else []
    projected_species = [item for item in (_project_species(raw) for raw in species_list[:MAX_SPECIES]) if item is not None]
    steps = _project_steps(graph.get("steps"))
    pathways = _project_pathways(graph.get("pathways"))
    mechanism_review_status = graph.get("mechanism_review_status")
    if mechanism_review_status is None and receipt_payload is not None:
        mechanism_review_status = receipt_payload.get("mechanism_review_status")

    deferrals: list[dict[str, Any]] = []
    if mechanism_review_status is None:
        deferrals.append(
            deferred(
                "mechanism_review_status",
                "review_status_undeclared",
                "the projected graph carries no mechanism_review_status; the review command "
                "that produces human_approved is not implemented yet (D-013)",
                deferred_to="R4-4",
            )
        )
    if len(species_list) > MAX_SPECIES:
        deferrals.append(
            deferred("species", "truncated", f"projection shows the first {MAX_SPECIES} species", count=len(species_list))
        )
    if isinstance(graph.get("steps"), Sequence) and len(graph.get("steps") or []) > MAX_STEPS:
        deferrals.append(
            deferred("steps", "truncated", f"projection shows the first {MAX_STEPS} steps")
        )
    if receipt_payload is None:
        deferrals.append(
            deferred(
                "projection_receipt",
                "receipt_missing",
                "no projection_receipt.v1.json next to the graph; the auto-projection receipt "
                "is written by rph-p run (section 6.6)",
                deferred_to="RPH-P",
            )
        )

    value: dict[str, Any] = {
        "reaction_id": rid,
        "graph_id": graph.get("graph_id"),
        "revision": graph.get("revision"),
        "reaction_type": graph.get("reaction_type"),
        "template": graph.get("template"),
        "derivation": graph.get("derivation"),
        "mechanism_review_status": mechanism_review_status,
        "review": graph.get("review"),
        "species": projected_species,
        "steps": steps,
        "pathways": pathways,
        "counts": {
            "species": len(species_list),
            "steps": len(graph.get("steps") or []) if isinstance(graph.get("steps"), Sequence) else 0,
            "pathways": len(graph.get("pathways") or []) if isinstance(graph.get("pathways"), Sequence) else 0,
        },
        "projection_receipt": None if receipt_payload is None else _receipt_projection(receipt_payload),
        "run": {
            "run_id": str(run_row.get("run_id") or ""),
            "status": run_row.get("status"),
            "execution_mode": run_row.get("execution_mode"),
        },
        "artifact": {"path": _relative_to_root(runtime, graph_path), "sha256": sha256, "size_bytes": size},
    }
    source = _run_source(
        runtime,
        run_row=run_row,
        run_dir=run_dir,
        artifact_path=graph_path,
        sha256=sha256,
        schema=SCHEMA_REACTION_GRAPH,
    )
    return projection_dto(value, schema=SCHEMA_REACTION_GRAPH, source=source, deferrals=deferrals)


# --------------------------------------------------------------------------
# projection: structure (identity + geometry reference / bounded content)
# --------------------------------------------------------------------------


def _asset_entries(payload: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not payload:
        return []
    raw = payload.get("assets")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [dict(item) for item in raw if isinstance(item, Mapping)]


def _load_assets(runtime: Any, run_dir: Path) -> tuple[list[dict[str, Any]], Path | None]:
    path = _find_artifact(run_dir, (FILE_QC_ASSET,))
    if path is None:
        return [], None
    payload, _sha, _size = _read_json_artifact(runtime, path, label=FILE_QC_ASSET)
    return _asset_entries(payload), path


def _load_geometry_index(runtime: Any, run_dir: Path) -> dict[tuple[str, str], Path]:
    path = _find_artifact(run_dir, (FILE_GEOMETRY_INDEX,), max_depth=1)
    if path is None:
        return {}
    payload, _sha, _size = _read_json_artifact(runtime, path, label=FILE_GEOMETRY_INDEX)
    entries = payload.get("entries")
    found: dict[tuple[str, str], Path] = {}
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return found
    for item in entries:
        if not isinstance(item, Mapping):
            continue
        key_type = str(item.get("key_type") or "")
        key_id = str(item.get("key_id") or "")
        raw_path = item.get("path")
        if not key_type or not key_id or not isinstance(raw_path, str):
            continue
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = path.parent / candidate
        if candidate.is_file() and _inside(candidate, runtime.config.data_root):
            found[(key_type, key_id)] = candidate
        if len(found) >= MAX_STEPS:
            break
    return found


def _assets_for_species(assets: Sequence[Mapping[str, Any]], species_id: str) -> list[dict[str, Any]]:
    matches = [dict(asset) for asset in assets if str(asset.get("species_id") or "") == species_id]
    return matches[-MAX_GEOMETRY_ASSETS:]


def _xyz_path_for_asset(run_dir: Path, asset: Mapping[str, Any]) -> Path | None:
    files = asset.get("files")
    if not isinstance(files, Sequence) or isinstance(files, (str, bytes)):
        return None
    ordered: list[tuple[int, Path]] = []
    for item in files:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("kind") or "")
        relative = item.get("path") or item.get("relative_path")
        if not isinstance(relative, str) or not relative:
            continue
        priority = {"opt_xyz": 0, "input_xyz": 1, "geometry": 2}.get(kind)
        if priority is None and not relative.lower().endswith(".xyz"):
            continue
        candidate = Path(relative)
        if not candidate.is_absolute():
            candidate = run_dir / candidate
        try:
            if candidate.is_file() and _inside(candidate, run_dir):
                ordered.append((priority if priority is not None else 3, candidate))
        except OSError:  # pragma: no cover - racing deletion
            continue
    ordered.sort(key=lambda pair: (pair[0], pair[1].name))
    return ordered[0][1] if ordered else None


def _geometry_candidate(
    runtime: Any,
    run_dir: Path,
    *,
    species_id: str,
    asset: Mapping[str, Any] | None,
    geometry_index: Mapping[tuple[str, str], Path],
) -> tuple[Path | None, str, str | None]:
    """Return ``(xyz_path, source, asset_id)`` for one species' best geometry."""

    if asset is not None:
        path = _xyz_path_for_asset(run_dir, asset)
        if path is not None:
            return path, "asset_file", str(asset.get("asset_id") or "") or None
    indexed = geometry_index.get(("species", species_id))
    if indexed is not None:
        return indexed, "geometry_index", None
    conventional = run_dir / "work" / "geometry" / "species" / species_id / "start.xyz"
    try:
        if conventional.is_file() and _inside(conventional, run_dir):
            return conventional, "conventional_run_layout", None
    except OSError:  # pragma: no cover - racing deletion
        pass
    return None, "declaration_only", (str(asset.get("asset_id") or "") if asset else None) or None


def _xyz_atom_count(text: str) -> int | None:
    first = text.splitlines()[0].strip() if text.splitlines() else ""
    try:
        value = int(first)
    except ValueError:
        return None
    return value if value > 0 else None


def _structure_species(graph: Mapping[str, Any] | None, species_id: str) -> dict[str, Any] | None:
    if graph is None:
        return None
    raw = graph.get("species")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return None
    for item in raw:
        if isinstance(item, Mapping) and str(item.get("species_id") or "") == species_id:
            return dict(item)
    return None


def _species_ids(graph: Mapping[str, Any] | None) -> list[str]:
    if graph is None:
        return []
    raw = graph.get("species")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    ids = [str(item.get("species_id")) for item in raw if isinstance(item, Mapping) and item.get("species_id")]
    return ids[:MAX_SPECIES]


def reaction_structure(
    runtime: Any,
    reaction_id: str,
    species_id: str,
    *,
    meta: bool = False,
) -> dict[str, Any]:
    """Structure metadata / reference of one species of a projected reaction."""

    rid = _clean_id(reaction_id, kind="reaction_id")
    sid = _clean_id(species_id, kind="species_id")
    rows = _runs_for_reaction(runtime, rid)
    if not rows:
        raise _no_run_error(rid, "structure")

    graph: dict[str, Any] | None = None
    graph_path: Path | None = None
    graph_run: dict[str, Any] | None = None
    graph_run_dir: Path | None = None
    assets: list[dict[str, Any]] = []
    asset_path: Path | None = None
    asset_run: dict[str, Any] | None = None
    asset_run_dir: Path | None = None
    geometry_index: dict[tuple[str, str], Path] = {}

    for row in rows:
        try:
            directory = run_directory(runtime, dict(row))
        except CommandError:
            continue
        if graph_path is None:
            candidate = _find_graph(directory, runtime.config.data_root)
            if candidate is not None:
                graph_payload, _sha, _size = _read_json_artifact(
                    runtime, candidate, label=FILE_REACTION_GRAPH
                )
                if _graph_schema_ok(graph_payload):
                    graph = graph_payload
                    graph_path = candidate
                    graph_run = dict(row)
                    graph_run_dir = directory
        if asset_run is None:
            found_assets, found_asset_path = _load_assets(runtime, directory)
            if found_assets:
                assets = found_assets
                asset_path = found_asset_path
                asset_run = dict(row)
                asset_run_dir = directory
                geometry_index = _load_geometry_index(runtime, directory)
        if graph is not None and asset_run is not None:
            break

    species = _structure_species(graph, sid)
    matching_assets = _assets_for_species(assets, sid)
    chosen_asset = matching_assets[-1] if matching_assets else None
    if species is None and chosen_asset is None:
        available = _species_ids(graph)
        raise _not_found(
            f"species {sid!r} is not part of reaction {rid!r}'s projected mechanism "
            "and has no asset in its runs",
            reason_code="species_not_found",
            source=data_source(
                "run_artifact",
                reaction_id=rid,
                path=None if graph_path is None else _relative_to_root(runtime, graph_path),
            ),
            reaction_id=rid,
            species_id=sid,
            available_species=available,
            runs=_examined_runs(runtime, rows),
        )

    run_row = graph_run or asset_run
    run_dir = graph_run_dir or asset_run_dir
    assert run_row is not None and run_dir is not None  # species/assets imply a run
    # A graph and the assets may come from different runs (e.g. a re-plan that
    # kept the old graph); resolve geometry relative to the asset run.
    geometry_dir = asset_run_dir if (chosen_asset is not None and asset_run_dir is not None) else run_dir

    xyz_path, geometry_source, geometry_asset_id = _geometry_candidate(
        runtime,
        geometry_dir,
        species_id=sid,
        asset=chosen_asset,
        geometry_index=geometry_index,
    )
    deferrals: list[dict[str, Any]] = []
    identity: dict[str, Any] = {
        "species_id": sid,
        "role": None if species is None else species.get("role"),
        "smiles": None if species is None else species.get("smiles"),
        "canonical_smiles": None if species is None else species.get("canonical_smiles"),
        "mapped_smiles": None if species is None else species.get("mapped_smiles"),
        "formula": None if species is None else species.get("formula"),
        "charge": None if species is None else species.get("charge"),
        "multiplicity": None if species is None else species.get("multiplicity"),
        "stereo_defined": None if species is None else species.get("stereo_defined"),
        "identity_hash": None if species is None else species.get("identity_hash"),
    }
    if identity["charge"] is None or identity["multiplicity"] is None:
        deferrals.append(
            deferred(
                "electronic_state",
                "electronic_state_undeclared",
                "charge/multiplicity are unresolved; a real dispatch would refuse this species "
                "until a human declares the electronic state (rule A4 / D-040)",
                deferred_to="R4-4",
            )
        )
    if species is None:
        deferrals.append(
            deferred(
                "identity",
                "graph_missing",
                "no reaction graph in this reaction's runs; identity is limited to the asset "
                "declaration (no SMILES is invented)",
            )
        )

    geometry: dict[str, Any] = {
        "available": xyz_path is not None,
        "format": "xyz" if xyz_path is not None else None,
        "source": geometry_source,
        "asset_id": geometry_asset_id,
        "sha256": None if chosen_asset is None else chosen_asset.get("geometry_sha256"),
        "execution_mode": None if chosen_asset is None else chosen_asset.get("execution_mode"),
        "synthetic": None if chosen_asset is None else chosen_asset.get("synthetic"),
        "path": None if xyz_path is None else _relative_to_root(runtime, xyz_path),
        "size_bytes": None,
        "atom_count": None,
        "content_ref": None,
    }
    content: dict[str, Any] | None = None
    if xyz_path is not None:
        try:
            size = xyz_path.stat().st_size
        except OSError:  # pragma: no cover - racing deletion
            size = None
        geometry["size_bytes"] = size
        if size is not None and 0 < size <= MAX_INLINE_GEOMETRY_BYTES:
            try:
                geometry["sha256"] = _sha256_file(xyz_path)
                text = xyz_path.read_text(encoding="utf-8", errors="replace")
            except OSError:  # pragma: no cover - racing deletion
                text = None
            if text is not None:
                geometry["atom_count"] = _xyz_atom_count(text)
                if not meta:
                    content = {
                        "format": "xyz",
                        "text": text,
                        "size_bytes": size,
                        "sha256": geometry["sha256"],
                        "truncated": False,
                    }
                geometry["content_ref"] = {
                    "kind": "xyz",
                    "path": geometry["path"],
                    "sha256": geometry["sha256"],
                }
        else:
            if not meta:
                content = {
                    "format": "xyz",
                    "text": None,
                    "size_bytes": size,
                    "reason_code": "content_not_inlined",
                    "reason": "geometry file is larger than the bounded inline limit (I-4)",
                }
            deferrals.append(
                deferred(
                    "geometry_content",
                    "content_not_inlined",
                    "the geometry file exceeds the bounded inline limit; only its reference is returned (I-4)",
                )
            )
    elif not meta:
        content = {
            "format": None,
            "text": None,
            "reason_code": "geometry_not_preserved",
            "reason": "no geometry file is preserved for this species in the run directory",
        }
    if xyz_path is None:
        deferrals.append(
            deferred(
                "geometry",
                "geometry_not_preserved",
                "the run declares no readable geometry file for this species; "
                "dry-run assets carry a synthetic geometry hash only",
            )
        )

    asset_summaries = [
        {
            "asset_id": asset.get("asset_id"),
            "job_type": asset.get("job_type"),
            "level": asset.get("level"),
            "profile_id": asset.get("profile_id"),
            "role": asset.get("role"),
            "status": asset.get("status"),
            "execution_mode": asset.get("execution_mode"),
            "synthetic": asset.get("synthetic"),
            "geometry_sha256": asset.get("geometry_sha256"),
            "step_id": asset.get("step_id"),
        }
        for asset in matching_assets
    ]

    value: dict[str, Any] = {
        "reaction_id": rid,
        "identity": identity,
        "geometry": geometry,
        "content": content,
        "assets": asset_summaries,
        "run": {
            "run_id": str(run_row.get("run_id") or ""),
            "status": run_row.get("status"),
            "execution_mode": run_row.get("execution_mode"),
        },
        "asset_run_id": (
            None
            if asset_run is None or str(asset_run.get("run_id") or "") == str(run_row.get("run_id") or "")
            else str(asset_run.get("run_id") or "")
        ),
        "graph_available": graph is not None,
        "meta_only": bool(meta),
    }
    source = _run_source(
        runtime,
        run_row=run_row,
        run_dir=run_dir,
        artifact_path=graph_path or asset_path or run_dir,
        sha256=None,
        schema=SCHEMA_REACTION_GRAPH if graph is not None else None,
        geometry_source=geometry_source,
    )
    return projection_dto(
        value,
        schema=SCHEMA_REACTION_GRAPH,
        source=source,
        deferrals=deferrals,
    )


# --------------------------------------------------------------------------
# projection: fields (field_asset_manifest.v1)
# --------------------------------------------------------------------------

_FIELD_ENTRY_FIELDS = (
    "artifact_ref",
    "source_asset_id",
    "species_id",
    "step_id",
    "kind",
    "relative_path",
    "sha256",
    "size_bytes",
    "mime_type",
    "status",
    "reason",
    "detail_level",
    "size_limit_bytes",
    "source_execution_mode",
    "source_integrity_status",
    "integrity_ok",
    "permit_kind",
    "generator",
)


def _project_field_entries(entries: Any) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return [], 0
    projected: list[dict[str, Any]] = []
    for item in entries[:MAX_ENTRIES]:
        if isinstance(item, Mapping):
            entry = {key: item.get(key) for key in _FIELD_ENTRY_FIELDS if key in item}
            if isinstance(entry.get("generator"), Mapping):
                entry["generator"] = dict(entry["generator"])
            # Large artifacts are references only: never a content/payload field.
            entry.pop("content", None)
            entry.pop("bytes", None)
            projected.append(entry)
    return projected, len(entries)


def reaction_fields(runtime: Any, reaction_id: str) -> dict[str, Any]:
    """Read-only ``field_asset_manifest.v1`` projection of one reaction."""

    rid = _clean_id(reaction_id, kind="reaction_id")
    rows = _runs_for_reaction(runtime, rid)
    if not rows:
        raise _no_run_error(rid, "fields")
    found = _pick_artifact(
        runtime, rows, (FILE_FIELD_ASSET_MANIFEST,), label=FILE_FIELD_ASSET_MANIFEST
    )
    if found is None:
        raise _not_found(
            f"no field_asset_manifest.v1 artifact in the runs of reaction {rid!r}",
            reason_code="fields_manifest_missing",
            source=data_source("service_run_registry", reaction_id=rid),
            deferrals=[
                deferred(
                    "fields",
                    "manifest_missing",
                    "produce the read-only projection with "
                    "`rph-f fields --assets <qc_asset.v1.json> --out <run_dir>` (R3-5); the "
                    "service never generates field artifacts (postprocess permit owner)",
                    deferred_to="R4-5",
                )
            ],
            reaction_id=rid,
            runs=_examined_runs(runtime, rows),
        )
    run_row, run_dir, manifest_path, manifest, sha256, size = found
    declared_schema = manifest.get("schema_version")
    if declared_schema is not None and str(declared_schema) != SCHEMA_FIELD_ASSET_MANIFEST:
        raise _invalid_artifact(
            FILE_FIELD_ASSET_MANIFEST,
            path=manifest_path,
            error=ValueError(f"schema_version must be {SCHEMA_FIELD_ASSET_MANIFEST!r}"),
        )
    entries, total = _project_field_entries(manifest.get("entries"))
    deferrals: list[dict[str, Any]] = []
    if total > len(entries):
        deferrals.append(
            deferred("fields", "truncated", f"projection shows the first {MAX_ENTRIES} of {total} entries")
        )
    value: dict[str, Any] = {
        "reaction_id": rid,
        "generated_by": manifest.get("generated_by"),
        "summary": manifest.get("summary"),
        "entries": entries,
        "entry_count": total,
        "run": {
            "run_id": str(run_row.get("run_id") or ""),
            "status": run_row.get("status"),
            "execution_mode": run_row.get("execution_mode"),
        },
        "artifact": {"path": _relative_to_root(runtime, manifest_path), "sha256": sha256, "size_bytes": size},
        "note": "large field artifacts are referenced (relative_path/sha256/size_bytes) and never inlined (I-4)",
    }
    source = _run_source(
        runtime,
        run_row=run_row,
        run_dir=run_dir,
        artifact_path=manifest_path,
        sha256=sha256,
        schema=SCHEMA_FIELD_ASSET_MANIFEST,
    )
    return projection_dto(
        value, schema=SCHEMA_FIELD_ASSET_MANIFEST, source=source, deferrals=deferrals
    )


# --------------------------------------------------------------------------
# projection: descriptors (descriptor_table.v1)
# --------------------------------------------------------------------------

_DESCRIPTOR_FIELDS = (
    "table",
    "entity_id",
    "feature_family",
    "feature_id",
    "value",
    "unit",
    "status",
    "reason",
    "execution_mode",
    "derivation",
    "pathway_id",
    "step_id",
    "pathway_a",
    "pathway_b",
)


def _project_descriptor_entries(entries: Any) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        return [], 0
    projected = [
        {key: item.get(key) for key in _DESCRIPTOR_FIELDS if key in item}
        for item in entries[:MAX_ENTRIES]
        if isinstance(item, Mapping)
    ]
    return projected, len(entries)


def reaction_descriptors(runtime: Any, reaction_id: str) -> dict[str, Any]:
    """Read-only ``descriptor_table.v1`` projection of one reaction (D-025)."""

    rid = _clean_id(reaction_id, kind="reaction_id")
    rows = _runs_for_reaction(runtime, rid)
    if not rows:
        raise _no_run_error(rid, "descriptors")
    found = _pick_artifact(runtime, rows, (FILE_DESCRIPTOR_TABLE,), label=FILE_DESCRIPTOR_TABLE)
    if found is None:
        raise _not_found(
            f"no descriptor_table.v1 artifact in the runs of reaction {rid!r}",
            reason_code="descriptor_table_missing",
            source=data_source("service_run_registry", reaction_id=rid),
            deferrals=[
                deferred(
                    "descriptors",
                    "table_missing",
                    "descriptor_table.v1 is generated on demand from the feature bundle "
                    "(D-025: it is never a stored second authority); produce it with "
                    "`rph-f descriptor --features <bundle dir> --out <run_dir>/descriptor_table.v1.json`",
                    deferred_to="R4-5",
                )
            ],
            reaction_id=rid,
            runs=_examined_runs(runtime, rows),
        )
    run_row, run_dir, table_path, table, sha256, size = found
    declared_schema = table.get("schema_version")
    if declared_schema is not None and str(declared_schema) != SCHEMA_DESCRIPTOR_TABLE:
        raise _invalid_artifact(
            FILE_DESCRIPTOR_TABLE,
            path=table_path,
            error=ValueError(f"schema_version must be {SCHEMA_DESCRIPTOR_TABLE!r}"),
        )
    entries, total = _project_descriptor_entries(table.get("entries"))
    deferrals: list[dict[str, Any]] = []
    if total > len(entries):
        deferrals.append(
            deferred("descriptors", "truncated", f"projection shows the first {MAX_ENTRIES} of {total} rows")
        )
    value: dict[str, Any] = {
        "reaction_id": rid,
        "feature_version": table.get("feature_version"),
        "profile_id": table.get("profile_id"),
        "authority": table.get("authority"),
        "columns": table.get("columns"),
        "entities": table.get("entities"),
        "entries": entries,
        "entry_count": total,
        "run": {
            "run_id": str(run_row.get("run_id") or ""),
            "status": run_row.get("status"),
            "execution_mode": run_row.get("execution_mode"),
        },
        "artifact": {"path": _relative_to_root(runtime, table_path), "sha256": sha256, "size_bytes": size},
    }
    source = _run_source(
        runtime,
        run_row=run_row,
        run_dir=run_dir,
        artifact_path=table_path,
        sha256=sha256,
        schema=SCHEMA_DESCRIPTOR_TABLE,
    )
    return projection_dto(
        value, schema=SCHEMA_DESCRIPTOR_TABLE, source=source, deferrals=deferrals
    )


# --------------------------------------------------------------------------
# projection: attribution (ML output; no producer in R3-5 yet)
# --------------------------------------------------------------------------

_MAX_ATTRIBUTION_DEPTH = 6
_MAX_ATTRIBUTION_ITEMS = 200


def _sanitize_json(value: Any, *, depth: int = 0) -> Any:
    """Bound an unknown ML payload: no huge strings/lists/objects leak (I-4)."""

    if depth > _MAX_ATTRIBUTION_DEPTH:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _clip(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_sanitize_json(item, depth=depth + 1) for item in list(value)[:_MAX_ATTRIBUTION_ITEMS]]
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_ATTRIBUTION_ITEMS:
                break
            cleaned[str(key)] = _sanitize_json(item, depth=depth + 1)
        return cleaned
    return None


def _attribution_for_reaction(payload: Mapping[str, Any], reaction_id: str) -> dict[str, Any] | None:
    """Extract one reaction's attribution block from a supported ML artifact."""

    if str(payload.get("reaction_id") or "") == reaction_id:
        return dict(payload)
    reactions = payload.get("reactions")
    if isinstance(reactions, Mapping) and isinstance(reactions.get(reaction_id), Mapping):
        entry = dict(reactions[reaction_id])
        entry.setdefault("schema_version", payload.get("schema_version"))
        entry["reaction_id"] = reaction_id
        return entry
    if isinstance(payload.get(reaction_id), Mapping):  # {reaction_id: {...}} mapping
        entry = dict(payload[reaction_id])
        entry.setdefault("schema_version", payload.get("schema_version"))
        entry["reaction_id"] = reaction_id
        return entry
    return None


def _attribution_candidates(
    runtime: Any, rid: str, rows: Sequence[Mapping[str, Any]]
) -> list[tuple[dict[str, Any], Path, Path]]:
    """Candidate ``(run_row, run_dir, artifact)`` tuples (newest first)."""

    candidates: list[tuple[dict[str, Any], Path, Path]] = []
    for row in rows:
        try:
            directory = run_directory(runtime, dict(row))
        except CommandError:
            continue
        path = _find_artifact(directory, FILE_ATTRIBUTION, max_depth=2)
        if path is not None:
            candidates.append((dict(row), directory, path))
    return candidates


def _ml_attribution_candidates(
    runtime: Any, rid: str
) -> list[tuple[dict[str, Any], Path, Path]]:
    """Look for attribution next to the ML command outputs registered in the log.

    The ML commands (``ml.fit``/``ml.evaluate``) record their ``out_dir`` in the
    operation result; the service reads that log read-only and never re-runs a
    command.  Only paths below the data root are consulted.
    """

    try:
        rows = runtime.db.query_all(
            "SELECT result_json FROM operations"
            " WHERE command_type IN ('ml.fit', 'ml.evaluate') AND status = 'succeeded'"
            " ORDER BY updated_at DESC LIMIT 20"
        )
    except Exception:  # pragma: no cover - a corrupt/older service database
        return []
    root = runtime.config.data_root.resolve()
    candidates: list[tuple[dict[str, Any], Path, Path]] = []
    for row in rows:
        try:
            result = json.loads(row.get("result_json") or "{}")
        except json.JSONDecodeError:  # pragma: no cover - defensive
            continue
        out_dir = result.get("out_dir") if isinstance(result, dict) else None
        if not isinstance(out_dir, str) or not out_dir:
            continue
        directory = Path(out_dir)
        if not directory.is_absolute():
            directory = root / directory
        try:
            directory = directory.resolve()
        except OSError:  # pragma: no cover - defensive
            continue
        if not _inside(directory, root) or not directory.is_dir():
            continue
        # ``<out_dir>/attribution/<rid>.json`` then a bounded lookup.
        named = directory / "attribution" / f"{safe_filename(rid)}.json"
        if named.is_file() and _inside(named, root):
            candidates.append(({}, directory, named))
            continue
        path = _find_artifact(directory, FILE_ATTRIBUTION, max_depth=2)
        if path is not None:
            candidates.append(({}, directory, path))
    return candidates


def safe_filename(value: str, *, limit: int = 128) -> str:
    """A conservative file-name form of an id (only for probing a known layout)."""

    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))[:limit].strip("._") or "unknown"
    return text


def reaction_attribution(runtime: Any, reaction_id: str) -> dict[str, Any]:
    """Read-only single-reaction attribution (ML output; 404 when absent)."""

    rid = _clean_id(reaction_id, kind="reaction_id")
    rows = _runs_for_reaction(runtime, rid)
    examined = _examined_runs(runtime, rows)
    candidates = _attribution_candidates(runtime, rid, rows)
    source_kind = "run_artifact"
    if not candidates:
        candidates = _ml_attribution_candidates(runtime, rid)
        source_kind = "ml_artifact"
    for run_row, directory, path in candidates:
        payload, sha256, size = _read_json_artifact(runtime, path, label="attribution")
        attribution = _attribution_for_reaction(payload, rid)
        if attribution is None:
            continue
        declared_schema = attribution.get("schema_version")
        if declared_schema is not None and str(declared_schema) != SCHEMA_ATTRIBUTION:
            # Business schemas may exist; report the declared schema instead of
            # forcing our name, but never fabricate a different one.
            declared_schema = str(declared_schema)
        deferrals: list[dict[str, Any]] = [
            deferred(
                "attribution_semantics",
                "schema_unversioned" if declared_schema is None else "schema_passthrough",
                "the ML attribution payload is passed through field-for-field; the service "
                "performs no scientific interpretation (K-2)",
            )
        ]
        sanitized = {
            key: _sanitize_json(value)
            for key, value in attribution.items()
            if key not in ("schema_version", "reaction_id")
        }
        value: dict[str, Any] = {
            "reaction_id": rid,
            "attribution_schema": declared_schema,
            "artifact": {
                "path": _relative_to_root(runtime, path),
                "sha256": sha256,
                "size_bytes": size,
            },
            **sanitized,
        }
        source = data_source(
            source_kind,
            run_id=str(run_row.get("run_id") or "") or None,
            reaction_id=rid,
            path=_relative_to_root(runtime, path),
            sha256=sha256,
            schema=declared_schema,
        )
        return projection_dto(
            value,
            schema=SCHEMA_ATTRIBUTION if declared_schema == SCHEMA_ATTRIBUTION else declared_schema,
            source=source,
            deferrals=deferrals,
        )
    raise _not_found(
        f"no attribution output for reaction {rid!r}",
        reason_code="attribution_missing",
        source=data_source("service_run_registry", reaction_id=rid),
        deferrals=[
            deferred(
                "attribution",
                "producer_missing",
                "RPH-ML does not write a per-reaction attribution artifact yet; the endpoint "
                "serves one when a producer (evaluation/outlier explanation) writes it",
                deferred_to="R3-5/R4-6",
            )
        ],
        reaction_id=rid,
        runs=examined,
    )


# --------------------------------------------------------------------------
# projection: energy profile (energy_profile.v1, reaction -> run mapping)
# --------------------------------------------------------------------------

_PROFILE_FIELDS = (
    "schema_version",
    "graph_id",
    "feature_version",
    "reference",
    "references_seen",
    "derivation",
    "execution_modes",
    "deterministic",
)

_POINT_FIELDS = (
    "pathway_id",
    "step_id",
    "step_index",
    "reactants",
    "products",
    "stoichiometry",
    "standard_state",
    "delta_e_kcal",
    "reactant_energy_hartree",
    "product_energy_hartree",
    "status",
    "reason",
    "method",
    "level",
    "energy_kind",
    "reference",
    "execution_mode",
    "derivation",
    "source_asset_ids",
)

_PROFILE_PATHWAY_FIELDS = (
    "pathway_id",
    "kind",
    "step_ids",
    "status",
    "reason",
    "reference",
    "relative_energies_kcal",
    "cumulative_energies_kcal",
    "delta_e_kcal",
    "standard_state",
    "execution_mode",
    "method",
    "level",
    "energy_kind",
)

_COMPARISON_FIELDS = (
    "pathway_a",
    "pathway_b",
    "molecularity_a",
    "molecularity_b",
    "standard_state_a",
    "standard_state_b",
    "delta_delta_e_kcal",
    "status",
    "reason",
)


def _project_typed_list(raw: Any, fields: Sequence[str], limit: int) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return [], 0
    projected = [
        {key: item.get(key) for key in fields if key in item}
        for item in list(raw)[:limit]
        if isinstance(item, Mapping)
    ]
    return projected, len(raw)


def reaction_energy_profile(runtime: Any, reaction_id: str) -> dict[str, Any]:
    """Read-only ``energy_profile.v1`` projection with the reaction -> run mapping.

    Replaces the R4-1b 501 placeholder: the artifact is read from the newest run
    directory of the reaction that carries it.  Missing data is a ``not_found``
    (``energy_profile_missing``), never a fabricated profile.
    """

    rid = _clean_id(reaction_id, kind="reaction_id")
    rows = _runs_for_reaction(runtime, rid)
    if not rows:
        raise _no_run_error(rid, "energy_profile")
    found = _pick_artifact(runtime, rows, (FILE_ENERGY_PROFILE,), label=FILE_ENERGY_PROFILE)
    if found is None:
        raise _not_found(
            f"no energy_profile.v1 artifact in the runs of reaction {rid!r}",
            reason_code="energy_profile_missing",
            source=data_source("service_run_registry", reaction_id=rid),
            deferrals=[
                deferred(
                    "energy_profile",
                    "profile_missing",
                    "produce the read-only projection with "
                    "`rph-f profile --graph <reaction_graph.v1.json> --assets <qc_asset.v1.json> --out <run_dir>` "
                    "(D-025); the service never computes relative energies",
                    deferred_to="R4-5",
                )
            ],
            reaction_id=rid,
            runs=_examined_runs(runtime, rows),
        )
    run_row, run_dir, profile_path, profile, sha256, size = found
    declared_schema = profile.get("schema_version")
    if declared_schema is not None and str(declared_schema) != SCHEMA_ENERGY_PROFILE:
        raise _invalid_artifact(
            FILE_ENERGY_PROFILE,
            path=profile_path,
            error=ValueError(f"schema_version must be {SCHEMA_ENERGY_PROFILE!r}"),
        )
    points, point_total = _project_typed_list(profile.get("points"), _POINT_FIELDS, MAX_POINTS)
    pathways, pathway_total = _project_typed_list(
        profile.get("pathways"), _PROFILE_PATHWAY_FIELDS, MAX_PATHWAYS
    )
    comparisons, comparison_total = _project_typed_list(
        profile.get("comparisons"), _COMPARISON_FIELDS, MAX_PATHWAYS
    )
    deferrals: list[dict[str, Any]] = []
    for feature, projected, total in (
        ("points", points, point_total),
        ("pathways", pathways, pathway_total),
        ("comparisons", comparisons, comparison_total),
    ):
        if total > len(projected):
            deferrals.append(
                deferred(feature, "truncated", f"projection shows the first {len(projected)} of {total}")
            )
    value: dict[str, Any] = {
        key: profile.get(key) for key in _PROFILE_FIELDS if key in profile
    }
    value.update(
        {
            "reaction_id": rid,
            "points": points,
            "pathways": pathways,
            "comparisons": comparisons,
            "counts": {
                "points": point_total,
                "ok_points": sum(1 for point in points if point.get("status") == "ok"),
                "pathways": pathway_total,
                "comparisons": comparison_total,
            },
            "run": {
                "run_id": str(run_row.get("run_id") or ""),
                "status": run_row.get("status"),
                "execution_mode": run_row.get("execution_mode"),
            },
            "artifact": {
                "path": _relative_to_root(runtime, profile_path),
                "sha256": sha256,
                "size_bytes": size,
            },
        }
    )
    source = _run_source(
        runtime,
        run_row=run_row,
        run_dir=run_dir,
        artifact_path=profile_path,
        sha256=sha256,
        schema=SCHEMA_ENERGY_PROFILE,
        reaction_to_run={
            "reaction_id": rid,
            "run_id": str(run_row.get("run_id") or ""),
            "execution_mode": run_row.get("execution_mode"),
        },
    )
    return projection_dto(
        value, schema=SCHEMA_ENERGY_PROFILE, source=source, deferrals=deferrals
    )


# --------------------------------------------------------------------------
# projection: project chemical space (RPH-E cache artifact, plan section 8.7)
# --------------------------------------------------------------------------

SCHEMA_CHEMICAL_SPACE = "chemical_space.v1"
#: Candidate cache filenames below ``<workspace>/projects/<pid>/``.  Section 8.7
#: makes the 2-D chemical-space clustering an RPH-E responsibility, so the RPH-E
#: project directory is the natural owner of the cache; the service only reads it.
FILE_CHEMICAL_SPACE = ("chemical_space.v1.json", "chemical-space.v1.json", "chemical_space.json")
SCHEMA_MODELS = "models.v1"
SCHEMA_EVALUATION = "evaluation.v1"
FILE_MODELS_SUMMARY = "models.v1.json"
FILE_EVALUATION = "evaluation.v1.json"

MAX_CLUSTERS = 200
MAX_CLUSTER_MEMBERS = 200
MAX_SPACE_NODES = 1000
MAX_SPACE_EDGES = 2000
MAX_MODELS = 20
MAX_GROUP_ROWS = 500
MAX_OUTLIERS = 50
MAX_FOLDS = 50

#: Keys whose list values are projected as bounded id lists (never arbitrary data).
_CHEMICAL_SPACE_ID_LISTS = ("members", "member_ids", "reaction_ids", "observation_ids")


def _project_not_found(project_id: str) -> "CommandError":
    """Stable ``not_found`` for a project the RPH-E workspace does not know."""

    return _not_found(
        f"project {project_id!r} does not exist",
        reason_code="project_not_found",
        project_id=str(project_id),
    )


def _project_context(runtime: Any, project_id: str) -> tuple[str, Path, dict[str, Any]]:
    """Validate one project id and load its RPH-E projection (read-only)."""

    text = str(project_id or "").strip()
    if not text:
        raise invalid_payload("project_id must be a non-empty string")
    from rph_e.workspace.paths import PathEscapeError, safe_segment

    try:
        segment = safe_segment(text, kind="project_id")
    except (PathEscapeError, ValueError) as error:
        raise invalid_payload(f"project_id is not a portable path segment: {error}") from None
    workspace = runtime.workspace
    try:
        project = workspace.read_project(segment)
        directory = workspace.project_dir(segment)
    except (OSError, ValueError):  # pragma: no cover - defensive
        raise _project_not_found(segment) from None
    if project is None:
        raise _project_not_found(segment)
    return segment, directory, dict(project)


def _clip_scalar(value: Any) -> Any:
    """One JSON-safe scalar: strings clipped, non-finite floats become null."""

    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _clip(value, MAX_TEXT)
    if isinstance(value, (int, float)):
        return value if (isinstance(value, int) or math.isfinite(value)) else None
    return None


def _bounded_scalars(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Project every scalar field of an unknown object (lists/dicts are dropped)."""

    projected: dict[str, Any] = {}
    for key, value in list(mapping.items())[:200]:
        if isinstance(value, (str, bool, int, float)) or value is None:
            projected[str(key)] = _clip_scalar(value)
    return projected


def _bounded_id_list(value: Any, *, limit: int = MAX_CLUSTER_MEMBERS) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [str(item)[:512] for item in list(value)[:limit] if item is not None]


def _project_cluster(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Slim read-only cluster card: scalars + bounded member id lists."""

    projected = _bounded_scalars(raw)
    for key in _CHEMICAL_SPACE_ID_LISTS:
        if key in raw:
            projected[key] = _bounded_id_list(raw.get(key))
    if "member_count" not in projected and "n_members" not in projected:
        members = raw.get("members") or raw.get("member_ids") or raw.get("reaction_ids")
        if isinstance(members, Sequence) and not isinstance(members, (str, bytes)):
            projected["member_count"] = len(members)
    return projected


def _project_space_node(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    sanitized = _sanitize_json(raw, depth=2)
    return sanitized if isinstance(sanitized, dict) else {}


def _relative_optional(runtime: Any, path: Path | None) -> str | None:
    return None if path is None else _relative_to_root(runtime, path)


def project_chemical_space(runtime: Any, project_id: str) -> dict[str, Any]:
    """Read-only chemical-space clustering projection of one RPH-E project.

    Plan section 8.7 assigns the 2-D clustering and its cache to RPH-E; this
    endpoint never clusters, never caches and never invents a cluster.  It serves
    a cached ``chemical_space.v1`` artifact when the RPH-E producer has written
    one below the project directory and answers ``not_found`` with a stable
    reason code otherwise.
    """

    pid, project_dir, _project = _project_context(runtime, project_id)
    artifact_path: Path | None = None
    for name in FILE_CHEMICAL_SPACE:
        candidate = project_dir / name
        try:
            if candidate.is_file() and _inside(candidate, runtime.config.workspace_root):
                artifact_path = candidate
                break
        except OSError:  # pragma: no cover - racing deletion
            continue
    if artifact_path is None:
        raise _not_found(
            f"project {pid!r} has no chemical-space cache artifact",
            reason_code="chemical_space_missing",
            source=data_source("workspace_projection", project_id=pid),
            deferrals=[
                deferred(
                    "chemical_space",
                    "producer_missing",
                    "plan section 8.7 assigns the 2-D chemical-space clustering (and its cache) "
                    "to RPH-E; no producer has written chemical_space.v1.json below the project "
                    "directory yet, so no clusters are fabricated",
                    deferred_to="RPH-E (rph_e.chemical_space) / R4-6",
                )
            ],
            project_id=pid,
            expected_paths=[f"workspace/projects/{pid}/{name}" for name in FILE_CHEMICAL_SPACE],
        )
    payload, sha256, size = _read_json_artifact(
        runtime, artifact_path, label=artifact_path.name
    )
    declared_schema = payload.get("schema_version")
    deferrals: list[dict[str, Any]] = []
    value: dict[str, Any] = {
        "project_id": pid,
        "schema_version": declared_schema,
        "algorithm": _clip_scalar(payload.get("algorithm")),
        "cache_key": _clip_scalar(payload.get("cache_key")),
        "source": _sanitize_json(payload.get("source"), depth=3),
        "artifact": {
            "path": _relative_to_root(runtime, artifact_path),
            "sha256": sha256,
            "size_bytes": size,
        },
    }
    clusters = payload.get("clusters")
    nodes = payload.get("nodes")
    edges = payload.get("edges")
    if isinstance(clusters, Sequence) and not isinstance(clusters, (str, bytes)):
        projected = [
            _project_cluster(item) for item in list(clusters)[:MAX_CLUSTERS] if isinstance(item, Mapping)
        ]
        value["shape"] = "clusters"
        value["clusters"] = projected
        value["counts"] = {"clusters": len(clusters), "returned_clusters": len(projected)}
        if len(clusters) > len(projected):
            deferrals.append(
                deferred("clusters", "truncated", f"projection shows the first {len(projected)} of {len(clusters)} clusters")
            )
    elif (
        isinstance(nodes, Sequence)
        and not isinstance(nodes, (str, bytes))
        and isinstance(edges, Sequence)
        and not isinstance(edges, (str, bytes))
    ):
        projected_nodes = [_project_space_node(item) for item in list(nodes)[:MAX_SPACE_NODES]]
        projected_edges = [_project_space_node(item) for item in list(edges)[:MAX_SPACE_EDGES]]
        value["shape"] = "network"
        value["nodes"] = [item for item in projected_nodes if item]
        value["edges"] = [item for item in projected_edges if item]
        value["counts"] = {
            "nodes": len(nodes),
            "edges": len(edges),
            "returned_nodes": len(value["nodes"]),
            "returned_edges": len(value["edges"]),
        }
        if len(nodes) > len(value["nodes"]) or len(edges) > len(value["edges"]):
            deferrals.append(deferred("network", "truncated", "network arrays are capped in this projection"))
    else:
        value["shape"] = "unrecognized"
        value["fields"] = _bounded_scalars(payload)
        value["counts"] = {}
        deferrals.append(
            deferred(
                "chemical_space",
                "shape_unknown",
                "the cached artifact carries neither a clusters array nor a nodes/edges network; "
                "only its top-level scalars are projected",
            )
        )
    if declared_schema is None:
        deferrals.append(
            deferred("chemical_space", "schema_unversioned", "the cached artifact declares no schema_version")
        )
    source = data_source(
        "workspace_projection",
        project_id=pid,
        path=_relative_to_root(runtime, artifact_path),
        sha256=sha256,
        schema=None if declared_schema is None else str(declared_schema),
    )
    return projection_dto(
        value,
        schema=None if declared_schema is None else str(declared_schema),
        source=source,
        deferrals=deferrals,
    )


# --------------------------------------------------------------------------
# projection: project model (ML ``models.v1`` / ``evaluation.v1``)
# --------------------------------------------------------------------------


def _ml_out_dirs(runtime: Any, project_id: str) -> list[dict[str, Any]]:
    """Candidate ML output directories, newest first (operation log + fallback scan).

    The command log is the authoritative producer record: a succeeded
    ``ml.fit``/``ml.evaluate`` operation carries its ``out_dir`` in the result.
    A fallback scan of ``<data_root>/ml/<pid>/`` keeps manually produced outputs
    readable without inventing one (both are read-only).
    """

    root = runtime.config.data_root.resolve()
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        rows = runtime.db.query_all(
            "SELECT command_id, command_type, result_json, updated_at FROM operations"
            " WHERE aggregate_type = 'project' AND aggregate_id = ?"
            "   AND command_type IN ('ml.fit', 'ml.evaluate') AND status = 'succeeded'"
            " ORDER BY updated_at DESC, command_id DESC LIMIT 20",
            (str(project_id),),
        )
    except Exception:  # pragma: no cover - a corrupt/older service database
        rows = []
    for row in rows:
        try:
            result = json.loads(row.get("result_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        out_dir = result.get("out_dir") if isinstance(result, Mapping) else None
        if not isinstance(out_dir, str) or not out_dir:
            continue
        path = Path(out_dir)
        if not path.is_absolute():
            path = root / path
        try:
            path = path.resolve()
        except OSError:  # pragma: no cover - defensive
            continue
        if not _inside(path, root) or not path.is_dir():
            continue
        if str(path) in seen:
            continue
        seen.add(str(path))
        found.append(
            {
                "path": path,
                "origin": "operation_log",
                "command_id": row.get("command_id"),
                "command_type": row.get("command_type"),
                "updated_at": row.get("updated_at"),
            }
        )
    base = runtime.config.data_root / "ml" / project_id
    try:
        children = sorted(
            (child for child in base.iterdir() if child.is_dir()),
            key=lambda child: child.name,
            reverse=True,
        )[:20]
    except OSError:
        children = []
    for child in children:
        try:
            path = child.resolve()
        except OSError:  # pragma: no cover - defensive
            continue
        if str(path) in seen or not _inside(path, root):
            continue
        seen.add(str(path))
        found.append(
            {
                "path": path,
                "origin": "ml_directory_scan",
                "command_id": None,
                "command_type": None,
                "updated_at": None,
            }
        )
    return found


def _finite_number(value: Any) -> Any:
    return _clip_scalar(value)


def _project_model_metrics(raw_models: Any) -> dict[str, dict[str, Any]]:
    """Per-model OOF metrics (errors are percentage points, section 8.4)."""

    if not isinstance(raw_models, Mapping):
        return {}
    projected: dict[str, dict[str, Any]] = {}
    for model_id, entry in sorted(raw_models.items())[:MAX_MODELS]:
        if not isinstance(entry, Mapping):
            continue
        model: dict[str, Any] = {
            key: _finite_number(entry.get(key))
            for key in ("n", "status", "mae_pp", "rmse_pp", "bias_pp", "max_abs_error_pp", "macro_mae_pp", "n_groups")
            if key in entry
        }
        per_fold = entry.get("per_fold")
        if isinstance(per_fold, Mapping):
            model["per_fold"] = {
                str(fold)[:64]: {
                    key: _finite_number(value.get(key))
                    for key in ("n", "mae_pp")
                    if key in value
                }
                for fold, value in list(per_fold.items())[:MAX_FOLDS]
                if isinstance(value, Mapping)
            }
        per_group = entry.get("per_group")
        if isinstance(per_group, Sequence) and not isinstance(per_group, (str, bytes)):
            model["per_group"] = [
                {
                    key: _finite_number(row.get(key))
                    for key in ("group_id", "n", "mae_pp", "bias_pp", "max_abs_error_pp")
                    if key in row
                }
                for row in list(per_group)[:MAX_CLUSTER_MEMBERS]
                if isinstance(row, Mapping)
            ]
        projected[str(model_id)] = model
    return projected


def _project_group_rows(
    evaluation: Mapping[str, Any] | None,
    models: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Flatten per-group residuals into R4-5's outlier rows (group level)."""

    raw: Any = None
    if evaluation is not None:
        raw = evaluation.get("per_group_residuals")
    if not isinstance(raw, Mapping) and models is not None:
        metrics = models.get("metrics")
        if isinstance(metrics, Mapping):
            raw = metrics.get("per_group_residuals")
    if not isinstance(raw, Mapping):
        return []
    rows: list[dict[str, Any]] = []
    for model_id, group_rows in sorted(raw.items())[:MAX_MODELS]:
        if not isinstance(group_rows, Sequence) or isinstance(group_rows, (str, bytes)):
            continue
        for item in list(group_rows)[:MAX_CLUSTER_MEMBERS]:
            if not isinstance(item, Mapping):
                continue
            group = item.get("group_id") if item.get("group_id") is not None else item.get("group")
            rows.append(
                {
                    "model_id": str(model_id),
                    "group": group,
                    "group_id": group,
                    "n": _finite_number(item.get("n")),
                    "mae_pp": _finite_number(item.get("mae_pp")),
                    "bias_pp": _finite_number(item.get("bias_pp")),
                    "max_abs_error_pp": _finite_number(item.get("max_abs_error_pp")),
                }
            )
            if len(rows) >= MAX_GROUP_ROWS:
                return rows
    return rows


def _metric_sort_key(row: Mapping[str, Any]) -> float:
    value = row.get("mae_pp")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return abs(float(value))
    return -1.0


def project_model(runtime: Any, project_id: str) -> dict[str, Any]:
    """Read-only ML model/evaluation projection of one RPH-E project.

    ``ml.fit`` writes ``models.v1.json`` and ``ml.evaluate`` writes
    ``evaluation.v1.json`` (R3-5/T line); the endpoint projects both from the
    newest output directory recorded in the service command log (fallback: the
    ``<data_root>/ml/<pid>/`` directories).  Nothing is trained, re-evaluated or
    written; missing artifacts are a clean ``not_found`` with a reason code.
    """

    pid, _project_dir, _project = _project_context(runtime, project_id)
    candidates = _ml_out_dirs(runtime, pid)
    examined: list[dict[str, Any]] = []
    selected: dict[str, Any] | None = None
    evaluation: dict[str, Any] | None = None
    models_payload: dict[str, Any] | None = None
    evaluation_path: Path | None = None
    models_path: Path | None = None
    evaluation_sha: str | None = None
    models_sha: str | None = None
    for candidate in candidates:
        directory: Path = candidate["path"]
        candidate_eval = directory / FILE_EVALUATION
        candidate_models = directory / FILE_MODELS_SUMMARY
        entry = {
            "out_dir": _relative_to_root(runtime, directory),
            "origin": candidate.get("origin"),
            "command_id": candidate.get("command_id"),
            "command_type": candidate.get("command_type"),
            "models": candidate_models.is_file(),
            "evaluation": candidate_eval.is_file(),
        }
        examined.append(entry)
        if not entry["models"] and not entry["evaluation"]:
            continue
        selected = candidate
        if entry["evaluation"]:
            evaluation, evaluation_sha, _size = _read_json_artifact(
                runtime, candidate_eval, label=FILE_EVALUATION
            )
            evaluation_path = candidate_eval
        if entry["models"]:
            models_payload, models_sha, _size = _read_json_artifact(
                runtime, candidate_models, label=FILE_MODELS_SUMMARY
            )
            models_path = candidate_models
        break
    if selected is None or (evaluation is None and models_payload is None):
        raise _not_found(
            f"project {pid!r} has no models.v1/evaluation.v1 projection",
            reason_code="model_projection_missing",
            source=data_source("service_operation_log", project_id=pid),
            deferrals=[
                deferred(
                    "model",
                    "producer_missing",
                    "no succeeded ml.fit/ml.evaluate output directory carries models.v1.json or "
                    "evaluation.v1.json yet; run the ML commands (R4-5 view 3) first",
                    deferred_to="R4-5",
                )
            ],
            project_id=pid,
            examined=examined,
        )

    if evaluation is not None:
        declared_schema = evaluation.get("schema_version")
    else:
        declared_schema = None if models_payload is None else models_payload.get("schema_version")
    deferrals: list[dict[str, Any]] = []
    if evaluation is None:
        deferrals.append(
            deferred(
                "evaluation",
                "evaluation_missing",
                "only models.v1.json is present; run ml.evaluate to produce evaluation.v1.json",
            )
        )
    if models_payload is None:
        deferrals.append(
            deferred(
                "models",
                "models_missing",
                "only evaluation.v1.json is present; the model summary is not available in this run",
            )
        )

    metric_source: Any = None
    if evaluation is not None:
        metric_source = evaluation.get("models")
    if not isinstance(metric_source, Mapping) and models_payload is not None:
        metrics = models_payload.get("metrics")
        if isinstance(metrics, Mapping):
            metric_source = metrics.get("models")
    models_metrics = _project_model_metrics(metric_source)
    group_rows = _project_group_rows(evaluation, models_payload)
    outliers = sorted(group_rows, key=_metric_sort_key, reverse=True)[:MAX_OUTLIERS]
    for rank, row in enumerate(outliers, start=1):
        row["rank"] = rank

    models_block: Mapping[str, Any] = models_payload or {}
    evaluation_block: Mapping[str, Any] = evaluation or {}
    value: dict[str, Any] = {
        "project_id": pid,
        "schema_version": (
            None if declared_schema is None else str(declared_schema)
        ),
        "status": evaluation_block.get("status") or models_block.get("status"),
        "target": evaluation_block.get("target") or models_block.get("target"),
        "training_mode": evaluation_block.get("training_mode") or models_block.get("training_mode"),
        "generated_utc": evaluation_block.get("generated_utc") or models_block.get("generated_utc"),
        "n_observations": _finite_number(
            evaluation_block.get("n_observations") or models_block.get("n_observations")
        ),
        "n_trainable": _finite_number(
            evaluation_block.get("n_trainable") or models_block.get("n_trainable")
        ),
        "fold_fingerprint": evaluation_block.get("fold_fingerprint") or models_block.get("fold_fingerprint"),
        "admission": _sanitize_json(
            evaluation_block.get("admission") or models_block.get("admission"), depth=3
        ),
        "models": models_metrics,
        "metrics": {
            "models": models_metrics,
            "n_oof_rows": _finite_number(
                evaluation_block.get("oof_rows")
                if evaluation_block.get("oof_rows") is not None
                else models_block.get("n_oof_rows")
            ),
        },
        "residuals": group_rows,
        "outliers": outliers,
        "labels": {
            "restricted_labels": _sanitize_json(evaluation_block.get("restricted_labels"), depth=2),
            "value_kind_counts": _sanitize_json(evaluation_block.get("value_kind_counts"), depth=2),
        },
        "ablation": _sanitize_json(evaluation_block.get("ablation"), depth=3),
        "selectivity": _sanitize_json(
            evaluation_block.get("selectivity") or models_block.get("selectivity"), depth=3
        ),
        "model_configs": _sanitize_json(models_block.get("model_configs"), depth=3),
        "feature_report": _sanitize_json(models_block.get("feature_report"), depth=3),
        "inputs": _sanitize_json(evaluation_block.get("inputs") or models_block.get("input_provenance"), depth=3),
        "notes": [
            _clip(item, MAX_TEXT)
            for item in (evaluation_block.get("notes") or models_block.get("notes") or [])[:MAX_GROUP_ROWS]
            if item is not None
        ],
        "available": {
            "models": models_payload is not None,
            "evaluation": evaluation is not None,
        },
        "artifacts": {
            "models": _relative_optional(runtime, models_path),
            "models_sha256": models_sha,
            "evaluation": _relative_optional(runtime, evaluation_path),
            "evaluation_sha256": evaluation_sha,
        },
        "execution": {
            "origin": selected.get("origin"),
            "command_id": selected.get("command_id"),
            "command_type": selected.get("command_type"),
            "updated_at": selected.get("updated_at"),
            "out_dir": _relative_to_root(runtime, selected["path"]),
        },
        "note": (
            "errors and residuals are in percentage points (pp); residuals/outliers are "
            "group-level (evaluation.v1 per_group_residuals). Observation-level residuals live "
            "in residuals_by_group.parquet and are not projected by this JSON endpoint"
        ),
    }
    artifact_path = evaluation_path or models_path
    artifact_sha = evaluation_sha or models_sha
    source = data_source(
        "ml_artifact",
        project_id=pid,
        path=_relative_optional(runtime, artifact_path),
        sha256=artifact_sha,
        schema=None if declared_schema is None else str(declared_schema),
        out_dir=_relative_to_root(runtime, selected["path"]),
        models_path=_relative_optional(runtime, models_path),
        evaluation_path=_relative_optional(runtime, evaluation_path),
        command_id=selected.get("command_id"),
    )
    return projection_dto(
        value,
        schema=None if declared_schema is None else str(declared_schema),
        source=source,
        deferrals=deferrals,
    )
