"""SQLite job ledger for V5 planning/execution.

The ledger is the cache/idempotency authority for :func:`run_pending`:

* ``job_key`` is a primary key, so replanning the same chemistry can never
  enqueue the same job twice;
* a row owns a *single-writer lease* (``lease_owner`` + expiry).  A second
  runner that tries to acquire a live lease is refused and the caller isolates
  that job instead of corrupting outputs;
* attempts are recorded in ``job_attempts`` so retries and resumed runs are
  auditable;
* the schema is versioned through the ``meta`` table
  (``job_state.v1``, see :mod:`rph_core.v5.contracts`).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from rph_core.v5 import contracts

_SCHEMA_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS meta ("
    "  key TEXT PRIMARY KEY,"
    "  value TEXT NOT NULL"
    ")",
    "CREATE TABLE IF NOT EXISTS jobs ("
    "  job_key TEXT PRIMARY KEY,"
    "  obligation_id TEXT NOT NULL,"
    "  level TEXT NOT NULL,"
    "  profile_id TEXT NOT NULL,"
    "  job_type TEXT NOT NULL,"
    "  species_id TEXT,"
    "  role TEXT,"
    "  step_id TEXT,"
    "  pathway_id TEXT,"
    "  payload_hash TEXT NOT NULL,"
    "  status TEXT NOT NULL,"
    "  attempts INTEGER NOT NULL DEFAULT 0,"
    "  max_attempts INTEGER NOT NULL DEFAULT 1,"
    "  lease_owner TEXT,"
    "  lease_expires_utc TEXT,"
    "  asset_id TEXT,"
    "  last_error TEXT,"
    "  created_utc TEXT NOT NULL,"
    "  updated_utc TEXT NOT NULL"
    ")",
    "CREATE TABLE IF NOT EXISTS job_attempts ("
    "  attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "  job_key TEXT NOT NULL,"
    "  attempt_no INTEGER NOT NULL,"
    "  status TEXT NOT NULL,"
    "  asset_id TEXT,"
    "  error TEXT,"
    "  created_utc TEXT NOT NULL"
    ")",
    "CREATE INDEX IF NOT EXISTS idx_job_attempts_job_key"
    "  ON job_attempts(job_key)",
    "CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)",
)

_JOB_COLUMNS = (
    "job_key",
    "obligation_id",
    "level",
    "profile_id",
    "job_type",
    "species_id",
    "role",
    "step_id",
    "pathway_id",
    "payload_hash",
    "status",
    "attempts",
    "max_attempts",
    "lease_owner",
    "lease_expires_utc",
    "asset_id",
    "last_error",
    "created_utc",
    "updated_utc",
)


def _utc_now() -> str:
    return contracts.utc_now_iso()


def _utc_after(seconds: int) -> str:
    moment = datetime.now(timezone.utc) + timedelta(seconds=max(1, int(seconds)))
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


class JobStore:
    """Thin, dependency-free wrapper around the ``job_state.sqlite`` ledger."""

    def __init__(self, path: Path, *, journal_mode: str = "WAL"):
        self.path = Path(path)
        # WAL is fine on local disks but unreliable on NFS (shared-memory
        # locking); the NFS profile sets ``v5.resources.journal_mode: DELETE``.
        self.journal_mode = str(journal_mode or "WAL").strip().upper()
        if self.journal_mode not in {"WAL", "DELETE", "TRUNCATE", "PERSIST"}:
            raise ValueError(
                f"unsupported journal_mode {journal_mode!r}; expected WAL|DELETE|TRUNCATE|PERSIST"
            )
        self._connection: sqlite3.Connection | None = None

    # -- lifecycle ----------------------------------------------------------
    def connect(self) -> "JobStore":
        if self._connection is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA journal_mode={self.journal_mode}")
        connection.execute("PRAGMA synchronous=NORMAL")
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (contracts.SCHEMA_JOB_STATE,),
        )
        connection.commit()
        self._connection = connection
        return self

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """Read a value from the ledger's ``meta`` table."""

        row = self.connection.execute(
            "SELECT value FROM meta WHERE key = ?", (str(key),)
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        """Persist a value in the ledger's ``meta`` table (idempotent)."""

        self.connection.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(key), str(value)),
        )
        self.connection.commit()

    def mark_superseded(self, job_key: str, *, superseded_by: str | None = None) -> None:
        """Mark a job row superseded; the asset itself is handled by the runner."""

        reason = f"superseded_by:{superseded_by}" if superseded_by else "superseded"
        self.connection.execute(
            "UPDATE jobs SET status = 'superseded', last_error = ?,"
            " lease_owner = NULL, lease_expires_utc = NULL, updated_utc = ?"
            " WHERE job_key = ?",
            (reason, _utc_now(), str(job_key)),
        )
        self.connection.commit()

    def close(self) -> None:
        if self._connection is not None:
            try:
                self._connection.commit()
            finally:
                self._connection.close()
                self._connection = None

    def __enter__(self) -> "JobStore":
        return self.connect()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            self.connect()
        assert self._connection is not None
        return self._connection

    def schema_version(self) -> str:
        row = self.connection.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
        return str(row["value"]) if row is not None else ""

    # -- row helpers --------------------------------------------------------
    def get(self, job_key: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT * FROM jobs WHERE job_key = ?", (str(job_key),)
        ).fetchone()
        return _row_to_dict(row)

    def all_rows(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM jobs ORDER BY rowid"
        ).fetchall()
        return [_row_to_dict(row) or {} for row in rows]

    def row_count(self, status: str | None = None) -> int:
        if status is None:
            row = self.connection.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()
        else:
            row = self.connection.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE status = ?", (str(status),)
            ).fetchone()
        return int(row["n"]) if row is not None else 0

    def attempts(self, job_key: str) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM job_attempts WHERE job_key = ? ORDER BY attempt_id",
            (str(job_key),),
        ).fetchall()
        return [_row_to_dict(row) or {} for row in rows]

    # -- queue operations ---------------------------------------------------
    def ensure(self, obligation: Mapping[str, Any], *, max_attempts: int) -> dict[str, Any]:
        """Insert a pending row for ``obligation`` if it does not exist yet."""

        job_key = str(obligation["job_key"])
        existing = self.get(job_key)
        if existing is not None:
            return existing
        now = _utc_now()
        payload = (
            obligation.get("cache_key")
            or obligation.get("job_key")
            or obligation
        )
        self.connection.execute(
            "INSERT OR IGNORE INTO jobs ("
            + ", ".join(_JOB_COLUMNS)
            + ") VALUES ("
            + ", ".join("?" for _ in _JOB_COLUMNS)
            + ")",
            (
                job_key,
                str(obligation.get("obligation_id") or ""),
                str(obligation.get("level") or ""),
                str(obligation.get("profile_id") or ""),
                str(obligation.get("job_type") or ""),
                obligation.get("species_id"),
                obligation.get("role"),
                obligation.get("step_id"),
                obligation.get("pathway_id"),
                contracts.hash_json(payload),
                "pending",
                0,
                max(1, int(max_attempts)),
                None,
                None,
                None,
                None,
                now,
                now,
            ),
        )
        self.connection.commit()
        row = self.get(job_key)
        assert row is not None
        return row

    def acquire(self, job_key: str, *, owner: str, lease_seconds: int) -> bool:
        """Atomically take the single-writer lease; ``False`` when it is busy."""

        now = _utc_now()
        expires = _utc_after(lease_seconds)
        cursor = self.connection.execute(
            "UPDATE jobs SET"
            "  status = 'running',"
            "  attempts = attempts + 1,"
            "  lease_owner = ?,"
            "  lease_expires_utc = ?,"
            "  updated_utc = ?"
            " WHERE job_key = ?"
            "   AND ("
            "        status != 'running'"
            "        OR lease_owner IS NULL"
            "        OR lease_expires_utc IS NULL"
            "        OR lease_expires_utc < ?"
            "   )",
            (str(owner), expires, now, str(job_key), now),
        )
        self.connection.commit()
        return cursor.rowcount == 1

    def release(self, job_key: str, *, owner: str, status: str = "pending") -> None:
        self.connection.execute(
            "UPDATE jobs SET status = ?, lease_owner = NULL, lease_expires_utc = NULL,"
            " updated_utc = ? WHERE job_key = ? AND lease_owner = ?",
            (str(status), _utc_now(), str(job_key), str(owner)),
        )
        self.connection.commit()

    def record_attempt(
        self,
        job_key: str,
        *,
        status: str,
        asset_id: str | None = None,
        error: str | None = None,
    ) -> int:
        row = self.get(job_key)
        attempt_no = int(row["attempts"]) if row is not None else 1
        self.connection.execute(
            "INSERT INTO job_attempts (job_key, attempt_no, status, asset_id, error, created_utc)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (str(job_key), attempt_no, str(status), asset_id, error, _utc_now()),
        )
        self.connection.commit()
        return attempt_no

    def mark_done(
        self,
        job_key: str,
        *,
        asset_id: str | None,
        owner: str,
    ) -> None:
        self.connection.execute(
            "UPDATE jobs SET status = 'done', asset_id = ?, last_error = NULL,"
            " lease_owner = NULL, lease_expires_utc = NULL, updated_utc = ?"
            " WHERE job_key = ?",
            (asset_id, _utc_now(), str(job_key)),
        )
        self.connection.commit()
        del owner  # lease is cleared; kept in the signature for audit symmetry

    def mark_skipped(
        self,
        job_key: str,
        *,
        error: str,
        owner: str,
    ) -> None:
        self.connection.execute(
            "UPDATE jobs SET status = 'skipped', last_error = ?,"
            " lease_owner = NULL, lease_expires_utc = NULL, updated_utc = ?"
            " WHERE job_key = ?",
            (error, _utc_now(), str(job_key)),
        )
        self.connection.commit()
        del owner

    def mark_failed(
        self,
        job_key: str,
        *,
        error: str,
        owner: str,
        preserve_asset_id: str | None = None,
    ) -> None:
        """Mark a failed attempt.

        When ``preserve_asset_id`` is given a previously usable asset must not
        be overwritten by the failure: the canonical row stays ``done`` and its
        asset id is retained (the higher-level failure is recorded as an
        attempt only).  This is the V5 expression of "a failed S4 job must not
        replace usable S3 output".
        """

        if preserve_asset_id:
            self.connection.execute(
                "UPDATE jobs SET status = 'done', asset_id = ?, last_error = ?,"
                " lease_owner = NULL, lease_expires_utc = NULL, updated_utc = ?"
                " WHERE job_key = ?",
                (preserve_asset_id, error, _utc_now(), str(job_key)),
            )
        else:
            self.connection.execute(
                "UPDATE jobs SET status = 'failed', last_error = ?,"
                " lease_owner = NULL, lease_expires_utc = NULL, updated_utc = ?"
                " WHERE job_key = ?",
                (error, _utc_now(), str(job_key)),
            )
        self.connection.commit()
        del owner


__all__ = ["JobStore"]
