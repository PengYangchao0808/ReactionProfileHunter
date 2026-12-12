"""Read-only projections for the service API.

Every function here only reads:

* RPH-E workspace projections (``project.json`` / ``papers/`` / paper state);
* the service operation log and event log.

Nothing in this module opens a write transaction, starts a computation or calls a
command handler (rule C1: reads do not need the write entry; recon section 4
"queries 只读").  Responses are whitelisted - no PDF/parquet/cube bytes and no
credential digests ever leave the service (negative case I-4 groundwork).
"""

from __future__ import annotations

import json
from typing import Any

from rph_service.application import ServiceRuntime
from rph_service.errors import CommandError

__all__ = [
    "command_status",
    "list_operations",
    "list_papers",
    "list_projects",
    "list_reactions",
    "project_detail",
    "service_info",
]

_PROJECT_FIELDS = ("schema_version", "project_id", "title", "description", "created_at")
_PAPER_FIELDS = (
    "schema_version",
    "project_id",
    "paper_id",
    "title",
    "source_sha256",
    "annotations",
    "created_at",
    "updated_at",
)
_REACTION_FIELDS = ("reaction_id", "paper_id", "version", "review_status", "created_at", "updated_at")


def service_info(runtime: ServiceRuntime) -> dict[str, Any]:
    """Health payload: configuration summary + event-log head (no secrets)."""

    from rph_service.events import head_seq

    return {
        "status": "ok",
        "service": "rph-service",
        "data_root": str(runtime.config.data_root),
        "compute_enabled": runtime.config.compute_enabled,
        "limits": runtime.config.limits(),
        "head_seq": head_seq(runtime.db),
        "instance_locked": runtime._lock is not None and runtime._lock.held,  # noqa: SLF001 - introspection only
        "active_jobs": runtime.jobs.active_count(),
        "recovered_commands": len((runtime.recovery or {}).get("interrupted_commands") or []),
        "open_uploads": runtime.db.count_ingests(states=("prepared", "verified", "publishing")),
        "recovered_ingests": len(
            ((runtime.recovery or {}).get("ingest") or {}).get("recovered_ingests") or []
        ),
    }


def _public_project(runtime: ServiceRuntime, project: dict[str, Any]) -> dict[str, Any]:
    value = {name: project.get(name) for name in _PROJECT_FIELDS if name in project}
    value["config"] = runtime.project_config(project.get("project_id", ""))
    return value


def list_projects(runtime: ServiceRuntime) -> list[dict[str, Any]]:
    """Projects known to the RPH-E workspace, with service-local configuration."""

    projects = runtime.workspace.list_projects()
    return [_public_project(runtime, project) for project in projects]


def project_detail(runtime: ServiceRuntime, project_id: str) -> dict[str, Any]:
    project = runtime.workspace.read_project(project_id)
    if project is None:
        raise CommandError("not_found", f"project {project_id!r} does not exist")
    value = _public_project(runtime, project)
    value["paper_count"] = len(runtime.workspace.list_papers(project_id))
    return value


def list_papers(runtime: ServiceRuntime, project_id: str) -> list[dict[str, Any]]:
    if runtime.workspace.read_project(project_id) is None:
        raise CommandError("not_found", f"project {project_id!r} does not exist")
    papers = runtime.workspace.list_papers(project_id)
    return [{name: paper.get(name) for name in _PAPER_FIELDS if name in paper} for paper in papers]


def list_reactions(runtime: ServiceRuntime, project_id: str) -> list[dict[str, Any]]:
    """Flattened, whitelisted reactions of every paper in the project."""

    if runtime.workspace.read_project(project_id) is None:
        raise CommandError("not_found", f"project {project_id!r} does not exist")
    reactions: list[dict[str, Any]] = []
    for paper in runtime.workspace.list_papers(project_id):
        paper_id = paper.get("paper_id")
        if not isinstance(paper_id, str):
            continue
        try:
            state = runtime.workspace.paper_state({"project_id": project_id, "paper_id": paper_id})
        except Exception:  # pragma: no cover - a corrupt paper is surfaced elsewhere
            continue
        for reaction in state.reactions.values():
            view = {name: reaction.get(name) for name in _REACTION_FIELDS if name in reaction}
            view.setdefault("paper_id", paper_id)
            reactions.append(view)
    reactions.sort(key=lambda item: (str(item.get("paper_id")), str(item.get("reaction_id"))))
    return reactions


def command_status(runtime: ServiceRuntime, command_id: str) -> dict[str, Any]:
    """The operation-log view of one command (poll target for accepted commands)."""

    row = runtime.db.get_operation(command_id)
    if row is None:
        raise CommandError("not_found", f"command {command_id!r} does not exist")
    result = None
    error = None
    if row["result_json"]:
        try:
            result = json.loads(row["result_json"])
        except json.JSONDecodeError:  # pragma: no cover - defensive
            result = None
    if row["error_json"]:
        try:
            error = json.loads(row["error_json"])
        except json.JSONDecodeError:  # pragma: no cover - defensive
            error = None
    return {
        "command_id": row["command_id"],
        "command_type": row["command_type"],
        "aggregate_type": row["aggregate_type"],
        "aggregate_id": row["aggregate_id"],
        "expected_revision": row["expected_revision"],
        "revision": row["revision_after"],
        "status": row["status"],
        "idempotency_key": row["idempotency_key"],
        "payload_digest": row["payload_digest"],
        "execution_mode": row["execution_mode"],
        "actor": {"actor_id": row["actor_id"], "kind": row["actor_kind"]},
        "event_seq": row["event_seq"],
        "result": result,
        "error": error,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_operations(runtime: ServiceRuntime, *, limit: int = 100, aggregate_id: str | None = None) -> list[dict[str, Any]]:
    rows = runtime.db.list_operations(limit=limit, aggregate_id=aggregate_id)
    return [
        {
            "command_id": row["command_id"],
            "command_type": row["command_type"],
            "aggregate_type": row["aggregate_type"],
            "aggregate_id": row["aggregate_id"],
            "status": row["status"],
            "revision": row["revision_after"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]
