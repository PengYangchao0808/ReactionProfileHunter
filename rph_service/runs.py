"""Read-only run projections for the service API (R4-1b).

These helpers back the second-layer reaction workbench (section 10.3):

``GET /reactions/{rid}/runs``
    The run registry rows recorded by :mod:`rph_service.commands` for a
    reaction (metadata only).
``GET /runs/{run_id}``
    One run: registry row + whitelisted ``run_manifest.v1.json`` projection +
    the attempt-directory summary of ``work/jobs/<obligation_id>/attempt-<n>/``
    (R3-4 layout).  No artifact bytes are ever embedded.
``GET /runs/{run_id}/logs/{obligation_id}``
    The preserved log files of every attempt of one obligation.  Text files get
    a bounded preview (``preview_bytes``); binary files and oversized files only
    report metadata -- the API never streams a large file or a binary artifact
    (negative case I-4 groundwork, extended to run logs).

The reaction -> run artifact projections of R4-1d (``energy_profile.v1``,
``reaction_graph.v1``, ``field_asset_manifest.v1`` ...) live in
:mod:`rph_service.projections`; this module only exposes the run registry, the
validated run directory and the attempt/log views that those projections build
on.  Helpers:

* ``safe_component`` -- validate one URL-provided id (no path traversal);
* ``run_directory`` -- resolve a recorded run directory and prove it stays below
  the service data root (shared by every run-artifact projection).

Everything in this module reads: the service database, ``run_manifest.v1.json``
and the preserved attempt directories.  Nothing starts a computation, opens a
write transaction or imports a QC launcher.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rph_service.errors import CommandError, invalid_payload

if TYPE_CHECKING:  # pragma: no cover - typing only (keeps this module import-cycle free)
    from rph_service.application import ServiceRuntime

__all__ = [
    "list_reaction_runs",
    "run_detail",
    "run_directory",
    "run_logs",
    "safe_component",
]

#: R3-4 attempt-directory name (``work/jobs/<obligation_id>/attempt-<n>/``).
_ATTEMPT_DIR_RE = re.compile(r"^attempt-(\d+)$")
#: A whitelisted path component (run ids / obligation ids come from the URL).
_SAFE_COMPONENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
#: Files small enough to be previewed as text (everything else is metadata only).
_TEXT_SUFFIXES = frozenset(
    {
        ".out",
        ".log",
        ".err",
        ".inp",
        ".gjf",
        ".com",
        ".xyz",
        ".energies",
        ".trj",
        ".txt",
        ".json",
        ".csv",
        ".dat",
        ".md",
        ".yaml",
        ".yml",
    }
)
_BINARY_SNIFF_BYTES = 2048
_DEFAULT_PREVIEW_BYTES = 4096
_DEFAULT_MAX_FILES = 200
_DEFAULT_MAX_ATTEMPTS = 10
_MAX_MANIFEST_BYTES = 8 * 1024 * 1024

_MANIFEST_FIELDS = (
    "schema_version",
    "run_id",
    "graph_id",
    "level",
    "profile_id",
    "executor",
    "resources",
    "counts",
    "status",
    "created_utc",
)
_OBLIGATION_FIELDS = (
    "obligation_id",
    "job_type",
    "level",
    "profile_id",
    "species_id",
    "step_id",
    "pathway_id",
    "status",
    "asset_id",
    "reused",
    "reuse_reason",
    "reuse_rejected_reason",
    "attempts",
    "error",
    "reason",
)
_FAILURE_FIELDS = ("obligation_id", "job_key", "job_type", "status", "error", "reason")
_RUN_FIELDS = (
    "run_id",
    "project_id",
    "reaction_id",
    "command_id",
    "command_type",
    "execution_mode",
    "status",
    "created_at",
    "updated_at",
)


# --------------------------------------------------------------------------
# path / registry helpers
# --------------------------------------------------------------------------


def safe_component(value: str, *, kind: str = "id") -> str:
    """Validate one URL-provided identifier (never a path component)."""

    text = str(value)
    if not _SAFE_COMPONENT_RE.match(text):
        raise invalid_payload(f"{kind} must be a plain identifier")
    return text


#: Backwards-compatible private alias (R4-1b call sites).
_safe_component = safe_component


def _run_row(runtime: ServiceRuntime, run_id: str) -> dict[str, Any]:
    row = runtime.db.get_run(safe_component(run_id, kind="run_id"))
    if row is None:
        raise CommandError("not_found", f"run {run_id!r} does not exist")
    return row


def run_directory(runtime: ServiceRuntime, row: dict[str, Any]) -> Path:
    """Resolve a recorded run directory, refusing anything outside the data root."""

    root = runtime.config.data_root.resolve()
    path = Path(str(row["run_dir"])).expanduser()
    resolved = (path if path.is_absolute() else root / path).resolve()
    try:
        inside = resolved.is_relative_to(root)
    except AttributeError:  # pragma: no cover - Python < 3.9
        inside = resolved == root or root in resolved.parents
    if not inside:
        raise CommandError(
            "internal_error",
            "the recorded run directory escapes the service data root",
            details={"run_id": row.get("run_id")},
        )
    return resolved


def _public_run(row: dict[str, Any]) -> dict[str, Any]:
    return {name: row.get(name) for name in _RUN_FIELDS}


def _read_json_mapping(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_MANIFEST_BYTES:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _manifest_projection(manifest: dict[str, Any]) -> dict[str, Any]:
    value = {name: manifest.get(name) for name in _MANIFEST_FIELDS if name in manifest}
    obligations = manifest.get("obligations")
    if isinstance(obligations, list):
        projected = [
            {name: item.get(name) for name in _OBLIGATION_FIELDS if name in item}
            for item in obligations
            if isinstance(item, dict)
        ]
        value["obligation_count"] = len(projected)
        value["obligations"] = projected[:500]
    failures = manifest.get("failures")
    if isinstance(failures, list):
        value["failures"] = [
            {name: item.get(name) for name in _FAILURE_FIELDS if name in item}
            for item in failures[:100]
            if isinstance(item, dict)
        ]
    return value


def _manifest_path(run_dir: Path) -> Path:
    # ``rph_core.v5.contracts.FILE_RUN_MANIFEST`` is the stable filename; the
    # service treats it as a read-only artifact and never imports internal
    # planning modules for it.
    return run_dir / "run_manifest.v1.json"


def _artifact_metadata(run_dir: Path) -> list[dict[str, Any]]:
    """Top-level run artifacts: names and sizes only (never bytes)."""

    if not run_dir.is_dir():
        return []
    artifacts: list[dict[str, Any]] = []
    try:
        entries = sorted(run_dir.iterdir(), key=lambda item: item.name)
    except OSError:  # pragma: no cover - unreadable directory
        return []
    for entry in entries[:100]:
        if entry.is_dir():
            artifacts.append({"name": entry.name, "kind": "directory"})
            continue
        try:
            size = entry.stat().st_size
        except OSError:  # pragma: no cover - racing deletion
            size = None
        artifacts.append({"name": entry.name, "kind": "file", "size_bytes": size})
    return artifacts


def _job_root(run_dir: Path) -> Path:
    return run_dir / "work" / "jobs"


def _attempt_summary(run_dir: Path, *, max_items: int = 200) -> list[dict[str, Any]]:
    """Per-obligation attempt counts of the preserved job directories."""

    jobs_dir = _job_root(run_dir)
    if not jobs_dir.is_dir():
        return []
    summary: list[dict[str, Any]] = []
    try:
        children = sorted(jobs_dir.iterdir(), key=lambda item: item.name)
    except OSError:  # pragma: no cover - unreadable directory
        return []
    for child in children:
        if not child.is_dir():
            continue
        attempts = 0
        legacy = False
        try:
            for item in child.iterdir():
                match = _ATTEMPT_DIR_RE.match(item.name)
                if match and item.is_dir():
                    attempts = max(attempts, int(match.group(1)))
                elif item.is_file():
                    legacy = True
        except OSError:  # pragma: no cover - unreadable attempt directory
            continue
        summary.append(
            {
                "obligation_id": child.name,
                "attempts": attempts,
                "legacy_layout": legacy and attempts == 0,
            }
        )
        if len(summary) >= max_items:
            break
    return summary


# --------------------------------------------------------------------------
# read projections
# --------------------------------------------------------------------------


def list_reaction_runs(
    runtime: ServiceRuntime,
    reaction_id: str,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Run registry rows for one reaction, newest first."""

    rows = runtime.db.list_runs(reaction_id=str(reaction_id), limit=max(1, min(int(limit), 500)))
    runs: list[dict[str, Any]] = []
    for row in rows:
        value = _public_run(row)
        summary = row.get("summary_json")
        if summary:
            try:
                parsed = json.loads(summary)
            except json.JSONDecodeError:  # pragma: no cover - defensive
                parsed = None
            if isinstance(parsed, dict):
                value["summary"] = parsed
        runs.append(value)
    return runs


def run_detail(runtime: ServiceRuntime, run_id: str) -> dict[str, Any]:
    """One run: registry row + manifest projection + attempt summary."""

    row = _run_row(runtime, run_id)
    run_dir = run_directory(runtime, row)
    value = _public_run(row)
    value["run_dir"] = str(run_dir)
    summary = row.get("summary_json")
    if summary:
        try:
            parsed = json.loads(summary)
        except json.JSONDecodeError:  # pragma: no cover - defensive
            parsed = None
        if isinstance(parsed, dict):
            value["summary"] = parsed
    manifest = _read_json_mapping(_manifest_path(run_dir))
    value["manifest"] = _manifest_projection(manifest) if manifest is not None else None
    value["artifacts"] = _artifact_metadata(run_dir)
    value["attempts"] = _attempt_summary(run_dir)
    operation = runtime.db.get_operation(str(row["command_id"]))
    if operation is not None:
        value["command"] = {
            "command_id": operation["command_id"],
            "command_type": operation["command_type"],
            "status": operation["status"],
            "execution_mode": operation["execution_mode"],
            "event_seq": operation["event_seq"],
            "updated_at": operation["updated_at"],
        }
    return value


# --------------------------------------------------------------------------
# attempt-directory log projection
# --------------------------------------------------------------------------


def _attempt_directories(job_dir: Path) -> list[tuple[int, Path]]:
    """``(attempt_number, path)`` newest first; ``attempt_number == 0`` = legacy."""

    found: list[tuple[int, Path]] = []
    try:
        for item in job_dir.iterdir():
            match = _ATTEMPT_DIR_RE.match(item.name)
            if match and item.is_dir():
                found.append((int(match.group(1)), item))
    except OSError:  # pragma: no cover - unreadable job directory
        return []
    found.sort(key=lambda pair: pair[0], reverse=True)
    if not found:
        # R3-4 keeps the historical ``work/jobs/<obligation_id>/`` layout
        # readable: expose it as attempt 0 instead of pretending it is attempt 1.
        found.append((0, job_dir))
    return found


def _preview_file(path: Path, *, preview_bytes: int) -> dict[str, Any]:
    """Metadata for one log file plus a bounded text preview (never raw bytes)."""

    try:
        size = path.stat().st_size
    except OSError:  # pragma: no cover - racing deletion
        return {"name": path.name, "size_bytes": None, "binary": False, "content": None}
    entry: dict[str, Any] = {
        "name": path.name,
        "size_bytes": int(size),
        "binary": False,
        "content": None,
        "content_truncated": False,
    }
    if size == 0:
        entry["content"] = ""
        return entry
    try:
        with path.open("rb") as handle:
            head = handle.read(_BINARY_SNIFF_BYTES)
    except OSError:  # pragma: no cover - unreadable file
        return entry
    if b"\x00" in head:
        entry["binary"] = True
        return entry
    if path.suffix.lower() not in _TEXT_SUFFIXES:
        # Unknown extension: report the metadata only instead of guessing bytes.
        return entry
    try:
        with path.open("rb") as handle:
            raw = handle.read(preview_bytes + 1)
    except OSError:  # pragma: no cover - unreadable file
        return entry
    truncated = len(raw) > preview_bytes
    entry["content"] = raw[:preview_bytes].decode("utf-8", errors="replace")
    entry["content_truncated"] = bool(truncated)
    return entry


def run_logs(
    runtime: ServiceRuntime,
    run_id: str,
    obligation_id: str,
    *,
    preview_bytes: int = _DEFAULT_PREVIEW_BYTES,
    max_files: int = _DEFAULT_MAX_FILES,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """Preserved logs of every attempt of one obligation (newest attempt first).

    The response contains bounded text previews only.  Binary files and files
    larger than the configured preview never carry their bytes out of the
    service -- the API reports name/size/binary metadata and nothing else.
    """

    row = _run_row(runtime, run_id)
    run_dir = run_directory(runtime, row)
    component = safe_component(obligation_id, kind="obligation_id")
    job_dir = _job_root(run_dir) / component
    if not job_dir.is_dir():
        raise CommandError(
            "not_found",
            f"no preserved job directory for obligation {obligation_id!r} in run {run_id!r}",
            details={"run_id": row["run_id"], "obligation_id": component},
        )
    bounded_preview = max(0, min(int(preview_bytes), 65536))
    bounded_files = max(1, min(int(max_files), 500))
    bounded_attempts = max(1, min(int(max_attempts), 50))
    attempts: list[dict[str, Any]] = []
    for attempt_no, directory in _attempt_directories(job_dir)[:bounded_attempts]:
        try:
            files = sorted(
                (item for item in directory.iterdir() if item.is_file()),
                key=lambda item: item.name,
            )
        except OSError:  # pragma: no cover - unreadable attempt directory
            files = []
        projected = [
            _preview_file(item, preview_bytes=bounded_preview) for item in files[:bounded_files]
        ]
        attempts.append(
            {
                "attempt": attempt_no,
                "layout": "attempt" if attempt_no > 0 else "legacy",
                "directory": str(directory.relative_to(run_dir).as_posix()),
                "file_count": len(files),
                "files": projected,
            }
        )
    return {
        "run_id": row["run_id"],
        "obligation_id": component,
        "run_dir": str(run_dir),
        "latest_attempt": attempts[0]["attempt"] if attempts else None,
        "attempts": attempts,
        "preview_bytes": bounded_preview,
        "note": (
            "text files are previewed up to preview_bytes; binary and oversized artifacts "
            "report metadata only (no artifact bytes are returned by this endpoint)"
        ),
    }

