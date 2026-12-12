"""SQLite state for the RPH local service.

This module owns the service database and is the **only** place that opens it.
It implements the C2 storage discipline literally:

* WAL journal mode + ``busy_timeout`` (30 s) + short explicit transactions;
* the command handler runs *between* transactions, never inside one, so a
  ten-hour optimisation cannot hold a write transaction (negative case C-4);
* files are written and verified first, then one short transaction records the
  published state (ingest saga, R4-1c).

Tables
------

``operations``
    The command operation log (rule C1): command identity, idempotency key +
    payload digest, expected/actual revision, status and result.  ``status`` is
    one of ``accepted``/``succeeded``/``failed``; a row is inserted in the same
    transaction that passes the revision CAS.
``aggregates``
    Service-owned aggregate revisions (currently ``project``).  ``expected_revision``
    must equal the stored revision for a ``service`` policy command.
``events``
    Versioned event log (section 10.2: event_id/seq/stream/aggregate/event_type/
    command_id/actor/payload/created_at).  ``seq`` is ``AUTOINCREMENT`` so a
    committed sequence is contiguous; there is no hash chain and no outbox.
``credentials`` / ``sessions`` / ``login_links``
    Identity storage (rule C3): only sha256 digests of tokens/nonces are kept.
``project_config``
    Service-local project configuration (trusted reviewers, default reaction
    type).  It deliberately does not extend the frozen V2 ``project.json``
    contract (decision D-020 "increment + report"); this slice keeps it in the
    service database instead.
``runs``
    The run registry behind ``GET /reactions/{rid}/runs`` and ``GET /runs/{id}``
    (R4-1b).  It only stores metadata (run id, owning command, run directory,
    execution mode, status and a small JSON summary) - never artifact bytes.
``job_cancellations``
    Persisted cooperative cancellation requests (R4-1b): ``qc.cancel`` writes a
    row for the running command; the worker thread checks it between
    obligations and clears it when the job ends.  A request never kills a
    process -- the runner/lease semantics decide when it takes effect.
``ingests``
    The ingest saga state machine (R4-1c, section 10.6): one row per
    ``upload_id`` with the declared part manifest, the state
    (``prepared``/``verified``/``publishing``/``published``/``compensated``) and
    the content-addressed target.  Bytes never live in this table -- only the
    digest and (after publication) the path relative to the data root.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from rph_service.util import to_iso, utc_now

__all__ = ["SCHEMA_VERSION", "ServiceDB", "execute", "query_all", "query_one"]

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 3
BUSY_TIMEOUT_SECONDS = 30

_SCHEMA: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS operations (
        command_id        TEXT PRIMARY KEY,
        command_type      TEXT NOT NULL,
        aggregate_type    TEXT NOT NULL,
        aggregate_id      TEXT NOT NULL,
        expected_revision INTEGER NOT NULL,
        idempotency_key   TEXT NOT NULL UNIQUE,
        payload_schema    TEXT NOT NULL,
        payload_digest    TEXT NOT NULL,
        execution_mode    TEXT NOT NULL,
        actor_id          TEXT NOT NULL,
        actor_kind        TEXT NOT NULL,
        status            TEXT NOT NULL,
        revision_after    INTEGER NOT NULL,
        result_json       TEXT,
        error_json        TEXT,
        event_seq         INTEGER,
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS aggregates (
        aggregate_type  TEXT NOT NULL,
        aggregate_id    TEXT NOT NULL,
        revision        INTEGER NOT NULL,
        last_command_id TEXT,
        updated_at      TEXT NOT NULL,
        PRIMARY KEY (aggregate_type, aggregate_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        seq            INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id       TEXT NOT NULL UNIQUE,
        stream         TEXT NOT NULL,
        aggregate_type TEXT NOT NULL,
        aggregate_id   TEXT NOT NULL,
        event_type     TEXT NOT NULL,
        command_id     TEXT,
        actor_id       TEXT,
        actor_kind     TEXT,
        payload_json   TEXT NOT NULL,
        created_at     TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS events_stream_seq ON events (stream, seq)",
    """
    CREATE TABLE IF NOT EXISTS credentials (
        credential_id TEXT PRIMARY KEY,
        kind          TEXT NOT NULL CHECK (kind IN ('human', 'agent')),
        actor_id      TEXT NOT NULL,
        display_name  TEXT NOT NULL,
        token_sha256  TEXT NOT NULL UNIQUE,
        issued_at     TEXT NOT NULL,
        expires_at    TEXT,
        used_at       TEXT,
        revoked_at    TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id    TEXT PRIMARY KEY,
        token_sha256  TEXT NOT NULL UNIQUE,
        credential_id TEXT NOT NULL,
        actor_id      TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        expires_at    TEXT NOT NULL,
        revoked_at    TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS login_links (
        nonce_sha256  TEXT PRIMARY KEY,
        credential_id TEXT NOT NULL,
        actor_id      TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        expires_at    TEXT NOT NULL,
        used_at       TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS project_config (
        project_id  TEXT PRIMARY KEY,
        config_json TEXT NOT NULL,
        updated_at  TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id         TEXT PRIMARY KEY,
        project_id     TEXT,
        reaction_id    TEXT,
        command_id     TEXT NOT NULL,
        command_type   TEXT NOT NULL,
        execution_mode TEXT NOT NULL,
        run_dir        TEXT NOT NULL,
        status         TEXT NOT NULL,
        summary_json   TEXT,
        created_at     TEXT NOT NULL,
        updated_at     TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS runs_reaction ON runs (reaction_id, updated_at)",
    "CREATE INDEX IF NOT EXISTS runs_project ON runs (project_id, updated_at)",
    """
    CREATE TABLE IF NOT EXISTS job_cancellations (
        command_id   TEXT PRIMARY KEY,
        run_id       TEXT NOT NULL,
        actor_id     TEXT NOT NULL,
        requested_at TEXT NOT NULL
    )
    """,
    # -- R4-1c ingest saga (section 10.6): one row per upload_id -------------
    """
    CREATE TABLE IF NOT EXISTS ingests (
        upload_id       TEXT PRIMARY KEY,
        project_id      TEXT NOT NULL,
        paper_id        TEXT,
        kind            TEXT NOT NULL,
        mime_type       TEXT NOT NULL,
        filename        TEXT NOT NULL,
        total_bytes     INTEGER NOT NULL,
        declared_sha256 TEXT NOT NULL,
        part_count      INTEGER NOT NULL,
        parts_json      TEXT NOT NULL,
        state           TEXT NOT NULL,
        staging_dir     TEXT NOT NULL,
        target_digest   TEXT,
        content_path    TEXT,
        error_json      TEXT,
        created_at      TEXT NOT NULL,
        expires_at      TEXT NOT NULL,
        updated_at      TEXT NOT NULL,
        published_at    TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS ingests_state ON ingests (state)",
    "CREATE INDEX IF NOT EXISTS ingests_paper ON ingests (project_id, paper_id)",
)


# -- row helpers (single place where SQL parameter binding happens) ---------


def execute(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
    return conn.execute(sql, params)


def query_one(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    cursor = conn.execute(sql, params)
    row = cursor.fetchone()
    return dict(row) if row is not None else None


def query_all(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    cursor = conn.execute(sql, params)
    return [dict(row) for row in cursor.fetchall()]


class ServiceDB:
    """The service SQLite database (WAL, short transactions, one connection).

    ``in_transaction`` is public because negative case C-4 asserts that a
    long-running handler never runs while a transaction is open.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = self._connect()
        self._migrate()

    # -- lifecycle ---------------------------------------------------------
    @classmethod
    def open(cls, path: Path | str) -> "ServiceDB":
        return cls(path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(self.path),
            timeout=BUSY_TIMEOUT_SECONDS,
            isolation_level=None,  # explicit BEGIN/COMMIT; no implicit transactions
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_SECONDS * 1000}")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _migrate(self) -> None:
        with self._lock:
            version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise RuntimeError(
                    f"service database {self.path} has schema version {version}; "
                    f"this build only understands {SCHEMA_VERSION}"
                )
            for statement in _SCHEMA:
                self._conn.execute(statement)
            if version < SCHEMA_VERSION:
                self._conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            connection = self._conn
            try:
                connection.close()
            except sqlite3.Error:  # pragma: no cover - defensive on shutdown
                logger.warning("failed to close the service database cleanly", exc_info=True)

    # -- transaction discipline -------------------------------------------
    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    @property
    def in_transaction(self) -> bool:
        """True while a transaction is open on the service connection (C-4)."""

        return self._conn.in_transaction

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One short ``BEGIN IMMEDIATE`` transaction.

        The lock is held for the duration of the ``with`` block, so **never**
        execute a command handler inside it (rule C2/C4): the handler runs after
        the accept-commit and before the result-commit.
        """

        with self._lock:
            connection = self._conn
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            else:
                connection.execute("COMMIT")

    # -- autocommit helpers ------------------------------------------------
    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self._lock:
            return query_one(self._conn, sql, params)

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return query_all(self._conn, sql, params)

    # -- operations --------------------------------------------------------
    def get_operation(self, command_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM operations WHERE command_id = ?", (command_id,))

    def get_operation_by_idempotency(self, idempotency_key: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM operations WHERE idempotency_key = ?", (idempotency_key,))

    def insert_operation(
        self,
        conn: sqlite3.Connection,
        *,
        command: Any,
        actor: Any,
        status: str,
        revision_after: int,
        created_at: str | None = None,
    ) -> None:
        moment = created_at or to_iso(utc_now())
        execute(
            conn,
            """
            INSERT INTO operations (
                command_id, command_type, aggregate_type, aggregate_id,
                expected_revision, idempotency_key, payload_schema, payload_digest,
                execution_mode, actor_id, actor_kind, status, revision_after,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                command.command_id,
                command.command_type,
                command.aggregate_type,
                command.aggregate_id,
                command.expected_revision,
                command.idempotency_key,
                command.payload_schema,
                command.payload_digest,
                command.execution_mode,
                actor.actor_id,
                actor.kind,
                status,
                revision_after,
                moment,
                moment,
            ),
        )

    def finish_operation(
        self,
        conn: sqlite3.Connection,
        command_id: str,
        *,
        status: str,
        result_json: str | None = None,
        error_json: str | None = None,
        event_seq: int | None = None,
    ) -> None:
        execute(
            conn,
            """
            UPDATE operations
               SET status = ?, result_json = ?, error_json = ?, event_seq = ?, updated_at = ?
             WHERE command_id = ?
            """,
            (status, result_json, error_json, event_seq, to_iso(utc_now()), command_id),
        )

    def set_operation_event_seq(self, conn: sqlite3.Connection, command_id: str, seq: int) -> None:
        execute(conn, "UPDATE operations SET event_seq = ? WHERE command_id = ?", (seq, command_id))

    def list_operations(self, *, limit: int = 100, aggregate_id: str | None = None) -> list[dict[str, Any]]:
        if aggregate_id is None:
            return self.query_all(
                "SELECT * FROM operations ORDER BY created_at DESC, command_id DESC LIMIT ?",
                (int(limit),),
            )
        return self.query_all(
            "SELECT * FROM operations WHERE aggregate_id = ? ORDER BY created_at DESC, command_id DESC LIMIT ?",
            (aggregate_id, int(limit)),
        )

    # -- aggregate revisions (C2: expected_revision CAS) -------------------
    def get_revision(self, conn: sqlite3.Connection, aggregate_type: str, aggregate_id: str) -> int:
        row = query_one(
            conn,
            "SELECT revision FROM aggregates WHERE aggregate_type = ? AND aggregate_id = ?",
            (aggregate_type, aggregate_id),
        )
        return int(row["revision"]) if row is not None else 0

    def set_revision(
        self,
        conn: sqlite3.Connection,
        aggregate_type: str,
        aggregate_id: str,
        revision: int,
        command_id: str | None,
    ) -> None:
        execute(
            conn,
            """
            INSERT INTO aggregates (aggregate_type, aggregate_id, revision, last_command_id, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (aggregate_type, aggregate_id)
            DO UPDATE SET revision = excluded.revision,
                          last_command_id = excluded.last_command_id,
                          updated_at = excluded.updated_at
            """,
            (aggregate_type, aggregate_id, int(revision), command_id, to_iso(utc_now())),
        )

    # -- project configuration (service-local, not the frozen V2 contract) --
    def get_project_config(self, project_id: str) -> dict[str, Any]:
        row = self.query_one("SELECT config_json FROM project_config WHERE project_id = ?", (project_id,))
        if row is None:
            return {}
        try:
            value = json.loads(row["config_json"])
        except json.JSONDecodeError:
            logger.warning("project_config for %s is not valid JSON; treating it as empty", project_id)
            return {}
        return value if isinstance(value, dict) else {}

    def put_project_config(self, project_id: str, config: dict[str, Any]) -> None:
        payload = json.dumps(config, ensure_ascii=False, sort_keys=True)
        with self.transaction() as conn:
            execute(
                conn,
                """
                INSERT INTO project_config (project_id, config_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (project_id)
                DO UPDATE SET config_json = excluded.config_json, updated_at = excluded.updated_at
                """,
                (project_id, payload, to_iso(utc_now())),
            )

    # -- asynchronous operation lifecycle (R4-1b, rule C2/C4/C5) -----------
    def mark_operation_running(self, conn: sqlite3.Connection, command_id: str) -> None:
        """Flip an accepted command to ``running`` (short transaction only)."""

        execute(
            conn,
            "UPDATE operations SET status = 'running', updated_at = ? WHERE command_id = ?",
            (to_iso(utc_now()), str(command_id)),
        )

    def list_unfinished_operations(self) -> list[dict[str, Any]]:
        """Commands that were accepted/running when the previous process died (C-5)."""

        return self.query_all(
            "SELECT * FROM operations WHERE status IN ('accepted', 'running')"
            " ORDER BY created_at, command_id"
        )

    # -- run registry (R4-1b read model) -----------------------------------
    def upsert_run(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        command_id: str,
        command_type: str,
        execution_mode: str,
        run_dir: str,
        status: str,
        project_id: str | None = None,
        reaction_id: str | None = None,
        summary_json: str | None = None,
    ) -> None:
        moment = to_iso(utc_now())
        execute(
            conn,
            """
            INSERT INTO runs (
                run_id, project_id, reaction_id, command_id, command_type,
                execution_mode, run_dir, status, summary_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (run_id)
            DO UPDATE SET command_id = excluded.command_id,
                          command_type = excluded.command_type,
                          execution_mode = excluded.execution_mode,
                          run_dir = excluded.run_dir,
                          status = excluded.status,
                          summary_json = COALESCE(excluded.summary_json, runs.summary_json),
                          project_id = COALESCE(excluded.project_id, runs.project_id),
                          reaction_id = COALESCE(excluded.reaction_id, runs.reaction_id),
                          updated_at = excluded.updated_at
            """,
            (
                str(run_id),
                project_id,
                reaction_id,
                str(command_id),
                str(command_type),
                str(execution_mode),
                str(run_dir),
                str(status),
                summary_json,
                moment,
                moment,
            ),
        )

    def update_run(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        *,
        status: str,
        summary_json: str | None = None,
    ) -> None:
        execute(
            conn,
            "UPDATE runs SET status = ?, summary_json = COALESCE(?, summary_json),"
            " updated_at = ? WHERE run_id = ?",
            (str(status), summary_json, to_iso(utc_now()), str(run_id)),
        )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM runs WHERE run_id = ?", (str(run_id),))

    def list_runs(
        self,
        *,
        reaction_id: str | None = None,
        project_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if reaction_id is not None:
            clauses.append("reaction_id = ?")
            params.append(str(reaction_id))
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(str(project_id))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(bounded)
        return self.query_all(
            f"SELECT * FROM runs{where} ORDER BY updated_at DESC, run_id DESC LIMIT ?",
            tuple(params),
        )

    def interrupt_runs(self, conn: sqlite3.Connection) -> int:
        """Mark runs of the previous process as interrupted (C-5 restart recovery)."""

        cursor = execute(
            conn,
            "UPDATE runs SET status = 'interrupted', updated_at = ?"
            " WHERE status IN ('accepted', 'running')",
            (to_iso(utc_now()),),
        )
        return int(cursor.rowcount or 0)

    # -- cooperative cancellation requests (R4-1b) -------------------------
    def put_cancellation(
        self,
        conn: sqlite3.Connection,
        *,
        command_id: str,
        run_id: str,
        actor_id: str,
    ) -> None:
        execute(
            conn,
            "INSERT INTO job_cancellations (command_id, run_id, actor_id, requested_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (command_id) DO NOTHING",
            (str(command_id), str(run_id), str(actor_id), to_iso(utc_now())),
        )

    def get_cancellation(self, command_id: str) -> dict[str, Any] | None:
        return self.query_one(
            "SELECT * FROM job_cancellations WHERE command_id = ?", (str(command_id),)
        )

    def delete_cancellation(self, conn: sqlite3.Connection, command_id: str) -> None:
        execute(conn, "DELETE FROM job_cancellations WHERE command_id = ?", (str(command_id),))

    def clear_cancellations(self, conn: sqlite3.Connection) -> int:
        cursor = execute(conn, "DELETE FROM job_cancellations")
        return int(cursor.rowcount or 0)

    # -- ingest saga state machine (R4-1c, section 10.6) -------------------
    #: Columns an ingest transition may change; everything else is immutable.
    _INGEST_MUTABLE = frozenset(
        {
            "state",
            "parts_json",
            "target_digest",
            "content_path",
            "error_json",
            "expires_at",
            "updated_at",
            "published_at",
        }
    )

    def get_ingest(self, upload_id: str) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM ingests WHERE upload_id = ?", (str(upload_id),))

    def list_ingests(
        self,
        *,
        state: str | None = None,
        project_id: str | None = None,
        paper_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if state is not None:
            clauses.append("state = ?")
            params.append(str(state))
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(str(project_id))
        if paper_id is not None:
            clauses.append("paper_id = ?")
            params.append(str(paper_id))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(bounded)
        return self.query_all(
            f"SELECT * FROM ingests{where} ORDER BY created_at DESC, upload_id DESC LIMIT ?",
            tuple(params),
        )

    def insert_ingest(self, conn: sqlite3.Connection, record: Mapping[str, Any]) -> None:
        """Insert the ``prepared`` row of a new upload (inside the caller's transaction)."""

        execute(
            conn,
            """
            INSERT INTO ingests (
                upload_id, project_id, paper_id, kind, mime_type, filename,
                total_bytes, declared_sha256, part_count, parts_json, state,
                staging_dir, target_digest, content_path, error_json,
                created_at, expires_at, updated_at, published_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record["upload_id"]),
                str(record["project_id"]),
                None if record.get("paper_id") is None else str(record["paper_id"]),
                str(record["kind"]),
                str(record["mime_type"]),
                str(record["filename"]),
                int(record["total_bytes"]),
                str(record["declared_sha256"]),
                int(record["part_count"]),
                str(record["parts_json"]),
                str(record["state"]),
                str(record["staging_dir"]),
                record.get("target_digest"),
                record.get("content_path"),
                record.get("error_json"),
                str(record["created_at"]),
                str(record["expires_at"]),
                str(record["updated_at"]),
                record.get("published_at"),
            ),
        )

    def update_ingest(self, conn: sqlite3.Connection, upload_id: str, **fields: Any) -> None:
        """Patch mutable ingest columns (state, parts, digests, timestamps)."""

        unknown = set(fields) - self._INGEST_MUTABLE
        if unknown:
            raise ValueError(f"immutable ingest columns: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        execute(
            conn,
            f"UPDATE ingests SET {assignments} WHERE upload_id = ?",
            (*fields.values(), str(upload_id)),
        )

    def count_ingests(self, *, states: Sequence[str] | None = None) -> int:
        if states is None:
            row = self.query_one("SELECT COUNT(*) AS n FROM ingests")
        else:
            placeholders = ", ".join("?" for _ in states)
            row = self.query_one(
                f"SELECT COUNT(*) AS n FROM ingests WHERE state IN ({placeholders})",
                tuple(str(state) for state in states),
            )
        return int(row["n"]) if row else 0

    def current_revision(self, aggregate_type: str, aggregate_id: str) -> int:
        row = self.query_one(
            "SELECT revision FROM aggregates WHERE aggregate_type = ? AND aggregate_id = ?",
            (str(aggregate_type), str(aggregate_id)),
        )
        return int(row["revision"]) if row else 0
