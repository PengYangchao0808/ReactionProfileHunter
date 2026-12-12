"""Workspace store: writer lock, journal append, projection replace, broadcast.

TASKBOOK 3.1 write discipline, implemented literally:

1. one process-wide ``threading.Lock`` serialises every mutation ("rather block
   than write concurrently" — a second writer waits, it never interleaves);
2. a transaction is appended to ``review_log.jsonl`` with ``flush`` + ``fsync``
   *first*, so the log is the only authority;
3. only then is the in-memory read model advanced and ``paper.json`` /
   ``reactions.json`` replaced atomically (temp file + ``os.replace``);
4. if ``os.replace`` fails (a Windows sharing violation is the real case), the
   committed log is kept, the projection is marked dirty, and the next replay
   rebuilds it. The transaction still succeeds — losing it would be worse;
5. subscribers are notified only after the journal line is durable.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from rph_e.workspace.hashing import utc_now
from rph_e.workspace.journal import JournalScan, append_line, build_line, scan_journal
from rph_e.workspace.paths import content_address, resolve_under, safe_segment
from rph_e.workspace.projection import (
    PaperState,
    apply_body,
    empty_state,
    serialize_projection,
    status_counts,
)

__all__ = [
    "TransactionDuplicate",
    "TransactionNoop",
    "TransactionOutcome",
    "Workspace",
    "append_guarded",
    "append_transaction",
    "append_transaction_ex",
    "archive_bytes",
    "atomic_write_bytes",
    "atomic_write_json",
    "live_event",
    "open_workspace",
    "replay_paper",
    "serialize_projection",
    "status_counts",
    "subscribe",
]

SCHEMA_VERSION = "2.0.0"
PROJECTS_DIR = "projects"
PAPERS_DIR = "papers"
PAPER_JSON = "paper.json"
REACTIONS_JSON = "reactions.json"
REVIEW_LOG = "review_log.jsonl"
SOURCE_DIR = "source"
CROPS_DIR = "crops"
BASELINE_DIR = "baseline"
INBOX_DIR = "inbox"

Listener = Callable[[dict[str, Any]], None]


@dataclass
class TransactionOutcome:
    """Result of one ``append_transaction_ex`` call."""

    line: dict[str, Any] | None
    created: bool
    state: PaperState
    warnings: list[str] = field(default_factory=list)
    #: extra value a builder attached (e.g. a ``PatchResult``); ``None`` normally
    result: Any = None


class TransactionDuplicate(Exception):
    """Raised by a builder that recognised an idempotent retry.

    The builder runs under the writer lock, so it can compare the incoming
    command with the committed log and abort the append without writing; the
    original line is returned as a non-created outcome.
    """

    def __init__(self, line: dict[str, Any]) -> None:
        super().__init__(f"transaction already committed at seq {line.get('seq')}")
        self.line = line


class TransactionNoop(Exception):
    """Raised by a builder that has nothing to commit (all events duplicate)."""

    def __init__(self, result: Any = None) -> None:
        super().__init__("transaction has no effect")
        self.result = result


@dataclass
class Workspace:
    """A workspace root plus its writer lock, caches and subscribers."""

    root: Path
    lock: threading.Lock = field(default_factory=threading.Lock)
    states: dict[tuple[str, str], PaperState] = field(default_factory=dict)
    listeners: dict[tuple[str, str], list[Listener]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    # -- paths -------------------------------------------------------------
    @property
    def projects_dir(self) -> Path:
        return self.root / PROJECTS_DIR

    def project_dir(self, project_id: str) -> Path:
        return resolve_under(self.root, PROJECTS_DIR, safe_segment(project_id, kind="project_id"))

    def paper_dir(self, project_id: str, paper_id: str) -> Path:
        return resolve_under(
            self.root,
            PROJECTS_DIR,
            safe_segment(project_id, kind="project_id"),
            PAPERS_DIR,
            safe_segment(paper_id, kind="paper_id"),
        )

    def paper_file(self, project_id: str, paper_id: str, name: str) -> Path:
        if name not in (PAPER_JSON, REACTIONS_JSON, REVIEW_LOG):
            raise ValueError(f"not a paper file: {name}")
        return self.paper_dir(project_id, paper_id) / name

    def journal_path(self, project_id: str, paper_id: str) -> Path:
        return self.paper_dir(project_id, paper_id) / REVIEW_LOG

    def content_path(self, project_id: str, paper_id: str, kind: str, digest: str) -> Path:
        """``source/<sha256>.pdf``-style path, validated by type."""
        directories = {SOURCE_DIR: ".pdf", CROPS_DIR: ".png", BASELINE_DIR: ".review-package.json"}
        if kind not in directories:
            raise ValueError(f"unknown content kind: {kind!r}")
        name = content_address(digest, directories[kind])
        return self.paper_dir(project_id, paper_id) / kind / name

    def inbox_dir(self, project_id: str, paper_id: str) -> Path:
        return self.paper_dir(project_id, paper_id) / INBOX_DIR

    # -- projects ----------------------------------------------------------
    def ensure_project(
        self,
        project_id: str,
        *,
        title: str | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        """Return ``project.json``, creating it atomically on first use."""
        directory = self.project_dir(project_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "project.json"
        with self.lock:
            if path.is_file():
                try:
                    existing = json.loads(path.read_text(encoding="utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    existing = None
                if isinstance(existing, dict):
                    return existing
            project = {
                "schema_version": SCHEMA_VERSION,
                "project_id": project_id,
                "title": title or project_id,
                "description": description,
                "created_at": utc_now(),
            }
            atomic_write_json(path, project)
            return project

    def read_project(self, project_id: str) -> dict[str, Any] | None:
        path = self.project_dir(project_id) / "project.json"
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def list_projects(self) -> list[dict[str, Any]]:
        if not self.projects_dir.is_dir():
            return []
        projects = []
        for child in sorted(self.projects_dir.iterdir()):
            if child.is_dir():
                project = self.read_project(child.name)
                if project is not None:
                    projects.append(project)
        return projects

    def list_papers(self, project_id: str) -> list[dict[str, Any]]:
        directory = self.project_dir(project_id) / PAPERS_DIR
        if not directory.is_dir():
            return []
        papers = []
        for child in sorted(directory.iterdir()):
            if not child.is_dir():
                continue
            state = self.paper_state({"project_id": project_id, "paper_id": child.name})
            if state.paper is not None:
                papers.append(state.paper)
        return papers

    # -- state -------------------------------------------------------------
    def paper_state(self, ref: dict[str, str]) -> PaperState:
        """Cached projection of one paper (loads/replays on first use)."""
        with self.lock:
            return self._state_locked(ref["project_id"], ref["paper_id"])

    def _state_locked(self, project_id: str, paper_id: str) -> PaperState:
        key = (project_id, paper_id)
        cached = self.states.get(key)
        if cached is not None:
            return cached
        scan: JournalScan = scan_journal(self.journal_path(project_id, paper_id), repair=True)
        state = empty_state(project_id, paper_id)
        for line in scan.lines:
            state.seq = line["seq"]
            state.previous_sha256 = line["line_sha256"]
            state.journal_lines.append(line)
            apply_body(state, line)
        state.warnings.extend(scan.warnings)
        self.warnings.extend(scan.warnings)
        state.replayed = True
        self.states[key] = state
        _refresh_projection_if_stale(self, state)
        return state

    def invalidate(self, project_id: str, paper_id: str) -> None:
        self.states.pop((project_id, paper_id), None)

    def subscribe(self, ref: dict[str, str], listener: Listener) -> Callable[[], None]:
        """Register a committed-change listener; returns an unsubscribe function."""
        return subscribe(self, ref, listener)


def open_workspace(root: str | os.PathLike[str]) -> Workspace:
    """Open (and create if needed) a workspace root."""
    path = Path(root).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    resolved = path.resolve()
    (resolved / PROJECTS_DIR).mkdir(parents=True, exist_ok=True)
    return Workspace(root=resolved)


def _temporary_path(path: Path) -> Path:
    """Short temp name in the destination directory.

    Windows without long-path support rejects paths over 260 characters, and a
    content-addressed name is already ``<sha256>.review-package.json`` (84 chars),
    so the temp name must stay tiny: ``.t<12 hex>``.
    """
    return path.parent / f".t{uuid.uuid4().hex[:12]}"


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Write bytes atomically via a short temp file + ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_path(path)
    try:
        with open(temporary, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, value: Any) -> None:
    """Write JSON UTF-8 (no BOM, ``\\n``) via temp file + ``os.replace``."""
    atomic_write_bytes(path, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")


def _write_projection(workspace: Workspace, state: PaperState) -> list[str]:
    """Atomically replace both projection files; return warnings on failure."""
    warnings: list[str] = []
    documents = serialize_projection(state)
    for name, document in documents.items():
        if document is None:
            continue
        path = workspace.paper_file(state.project_id, state.paper_id, name)
        try:
            atomic_write_json(path, document)
        except OSError as error:
            # Windows: another process may hold the file open. The journal line is
            # already durable, so keep the transaction and rebuild the projection
            # from the log on the next replay.
            state.projection_dirty = True
            warnings.append(
                f"projection replace failed for {path.name} ({error}); "
                "the committed journal line is kept and the projection will be rebuilt on replay"
            )
    if not warnings:
        state.projection_dirty = False
    return warnings


def _refresh_projection_if_stale(workspace: Workspace, state: PaperState) -> None:
    """Rewrite projections when the journal is ahead of ``reactions.json``.

    This is the recovery path promised by TASKBOOK 3.1: a failed ``os.replace``
    leaves the log committed and the projection stale, so the next open rebuilds
    it from the journal instead of losing or duplicating a transaction.
    """
    if not state.journal_lines:
        return
    path = workspace.paper_file(state.project_id, state.paper_id, REACTIONS_JSON)
    stale = True
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            existing = None
        stale = not isinstance(existing, dict) or existing.get("seq") != state.seq
    if stale:
        warnings = _write_projection(workspace, state)
        state.warnings.extend(warnings)
        workspace.warnings.extend(warnings)
        if not warnings:
            state.warnings.append(
                f"rebuilt projection for {state.project_id}/{state.paper_id} from the journal "
                f"at seq {state.seq}"
            )


def _live_event(line: dict[str, Any]) -> dict[str, Any]:
    body = line.get("body") or {}
    kind = body.get("kind")
    if kind == "ingest":
        payload = body.get("payload") or {}
        reaction_ids = [
            candidate.get("reaction_id")
            for candidate in payload.get("candidates") or []
            if isinstance(candidate, dict)
        ]
        return {
            "project_id": line["project_id"],
            "paper_id": line["paper_id"],
            "seq": line["seq"],
            "kind": "ingested",
            "reaction_ids": [rid for rid in reaction_ids if isinstance(rid, str)],
            "event_ids": [],
        }
    if kind == "review":
        event = body.get("payload") or {}
        return {
            "project_id": line["project_id"],
            "paper_id": line["paper_id"],
            "seq": line["seq"],
            "kind": "review_committed",
            "reaction_ids": [event.get("reaction_id")] if event.get("reaction_id") else [],
            "event_ids": [event.get("event_id")] if event.get("event_id") else [],
        }
    events = body.get("events") or []
    return {
        "project_id": line["project_id"],
        "paper_id": line["paper_id"],
        "seq": line["seq"],
        "kind": "patch_applied",
        "reaction_ids": sorted({event.get("reaction_id") for event in events if event.get("reaction_id")}),
        "event_ids": [event.get("event_id") for event in events if event.get("event_id")],
    }


def subscribe(
    workspace: Workspace,
    ref: dict[str, str],
    listener: Listener,
) -> Callable[[], None]:
    """Register a committed-change listener; returns an unsubscribe function."""
    key = (ref["project_id"], ref["paper_id"])
    with workspace.lock:
        workspace.listeners.setdefault(key, []).append(listener)

    def unsubscribe() -> None:
        with workspace.lock:
            listeners = workspace.listeners.get(key) or []
            if listener in listeners:
                listeners.remove(listener)

    return unsubscribe


def _broadcast(workspace: Workspace, state: PaperState, line: dict[str, Any]) -> None:
    listeners = list(workspace.listeners.get((state.project_id, state.paper_id)) or [])
    if not listeners:
        return
    event = _live_event(line)
    for listener in listeners:
        listener(event)


#: Public alias: the wire ``LiveEvent`` for a committed JournalLine.
live_event = _live_event


def append_guarded(
    workspace: Workspace,
    ref: dict[str, str],
    builder: Callable[[PaperState], dict[str, Any]],
    *,
    dedupe_key: str | None = None,
    created_at: str | None = None,
) -> TransactionOutcome:
    """Build and commit one transaction while holding the writer lock.

    ``builder(state)`` runs *inside* the lock, so claim validation, idempotency
    lookup and the ``expected_version`` CAS all observe the same committed state
    as the append that follows — that is what makes "concurrent submissions, one
    winner" true rather than merely likely. Raising from ``builder`` aborts the
    transaction without writing anything.
    """
    project_id = safe_segment(ref.get("project_id"), kind="project_id")
    paper_id = safe_segment(ref.get("paper_id"), kind="paper_id")
    with workspace.lock:
        state = workspace._state_locked(project_id, paper_id)
        if dedupe_key is not None:
            existing_seq = state.dedupe.get(dedupe_key)
            if existing_seq is not None:
                return TransactionOutcome(
                    line=state.journal_lines[existing_seq - 1],
                    created=False,
                    state=state,
                )
        if state.projection_dirty:
            # Retry a projection that failed to replace on the previous commit.
            state.warnings.extend(_write_projection(workspace, state))

        try:
            body = builder(state)
        except TransactionDuplicate as duplicate:
            return TransactionOutcome(line=duplicate.line, created=False, state=state)
        except TransactionNoop as noop:
            return TransactionOutcome(line=None, created=False, state=state, result=noop.result)
        if not isinstance(body, dict):
            raise TypeError("transaction builder must return an object")

        line = build_line(
            project_id=project_id,
            paper_id=paper_id,
            seq=state.next_seq(),
            previous_sha256=state.previous_sha256,
            body=body,
            created_at=created_at or utc_now(),
        )
        journal = workspace.journal_path(project_id, paper_id)
        append_line(journal, line)  # durable: flush + fsync

        state.seq = line["seq"]
        state.previous_sha256 = line["line_sha256"]
        state.journal_lines.append(line)
        apply_body(state, line)
        if dedupe_key is not None:
            state.dedupe[dedupe_key] = line["seq"]

        warnings = _write_projection(workspace, state)
        state.warnings.extend(warnings)
        workspace.warnings.extend(warnings)
        _broadcast(workspace, state, line)
        return TransactionOutcome(line=line, created=True, state=state, warnings=warnings)


def append_transaction_ex(
    workspace: Workspace,
    ref: dict[str, str],
    body: dict[str, Any],
    *,
    dedupe_key: str | None = None,
    created_at: str | None = None,
) -> TransactionOutcome:
    """Append one fixed body under the writer lock and return the full outcome.

    ``dedupe_key`` makes the append idempotent: when the key was already
    committed the original JournalLine is returned with ``created=False`` and the
    journal is not touched (TASKBOOK 3.1 "同一 ``import_id`` 重放幂等").
    """
    if not isinstance(body, dict):
        raise TypeError("transaction body must be an object")
    return append_guarded(
        workspace,
        ref,
        lambda _state: body,
        dedupe_key=dedupe_key,
        created_at=created_at,
    )


def append_transaction(
    workspace: Workspace,
    ref: dict[str, str],
    body: dict[str, Any],
    *,
    dedupe_key: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Public entry point required by TASKBOOK 3.1 — returns the JournalLine."""
    return append_transaction_ex(
        workspace, ref, body, dedupe_key=dedupe_key, created_at=created_at
    ).line


def replay_paper(workspace: Workspace, ref: dict[str, str]) -> dict[str, Any]:
    """Rebuild a paper's projection from its journal and return the ReactionFile."""
    project_id = safe_segment(ref.get("project_id"), kind="project_id")
    paper_id = safe_segment(ref.get("paper_id"), kind="paper_id")
    with workspace.lock:
        scan = scan_journal(workspace.journal_path(project_id, paper_id), repair=True)
        state = empty_state(project_id, paper_id)
        for line in scan.lines:
            state.seq = line["seq"]
            state.previous_sha256 = line["line_sha256"]
            state.journal_lines.append(line)
            apply_body(state, line)
        state.warnings.extend(scan.warnings)
        state.replayed = True
        workspace.states[(project_id, paper_id)] = state
        return serialize_projection(state)["reactions.json"]


def archive_bytes(
    workspace: Workspace,
    ref: dict[str, str],
    kind: str,
    digest: str,
    data: bytes,
) -> Path:
    """Write content-addressed bytes once; a repeat with the same digest is a no-op."""
    path = workspace.content_path(ref["project_id"], ref["paper_id"], kind, digest)
    if path.is_file() and path.stat().st_size == len(data):
        return path
    atomic_write_bytes(path, data)
    return path
