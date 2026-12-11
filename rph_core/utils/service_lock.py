"""OS-level service.lock primitives shared by the service and the CLIs.

The C-3 write guard lives in rph_core.utils.write_guard, but both that guard
(run by rph-p / rph-c / rph-f / rph-t / bin/rph-flow) and rph-serve (through
rph_service.config) need the same lock-file protocol.  This module is that
protocol and nothing else:

* InstanceLock -- the writable owner side: an exclusive OS advisory byte-range
  lock placed past a fixed JSON diagnostic header (PID, start time, host,
  platform);
* lock_is_held -- the read-only probe used by the guard before a CLI writes
  into a data root; it never rewrites the header and treats an unreadable lock
  file conservatively as *held*;
* DataRootBusy -- raised when a second service instance tries to own the same
  root.

Design constraints (rule C1 / case C-3):

* **stdlib only.**  This module must stay importable from every CLI
  environment, including one where the Web/ML extras are not installed.
* **no import-time side effects.**  Opening the lock file is the caller's
  explicit action; importing this module touches no file, process or thread.
* **the probe never creates state.**  lock_is_held opens an existing file
  read/write without truncating it and never creates the file or its parent
  directories.
* **a stale lock is not held.**  The OS advisory lock is released when the
  owning process dies, so a crashed service never permanently blocks temporary
  development directories.

The historical import path rph_service.config.InstanceLock /
rph_service.config.lock_is_held / rph_service.write_guard is preserved as a
re-export (see those modules); the implementation exists only here.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "DataRootBusy",
    "InstanceLock",
    "lock_is_held",
]

#: Byte offset of the advisory lock inside service.lock (metadata starts at 0).
_LOCK_OFFSET = 4096
#: Size of the JSON diagnostic header at the start of service.lock.
_HEADER_SIZE = 1024


def _utc_now() -> datetime:
    """Time-zone aware UTC clock (second resolution, matching the E journal)."""

    return datetime.now(timezone.utc).replace(microsecond=0)


def _to_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class DataRootBusy(RuntimeError):
    """Another live service instance already owns this data root (rule C1)."""

    def __init__(self, path: Path, holder: dict[str, Any] | None) -> None:
        self.path = Path(path)
        self.holder = dict(holder or {})
        pid = self.holder.get("pid")
        detail = f"pid={pid}" if pid is not None else "an unknown process"
        super().__init__(
            f"data root is already owned by another rph-serve instance ({detail}); "
            f"refusing to become a second writer ({self.path})"
        )


def _lock_handle(handle: Any) -> bool:
    """Try a non-blocking exclusive OS lock on an open file handle.

    The locked byte lives at _LOCK_OFFSET, past the JSON holder record, so
    another process can still read *who* owns the root (Windows byte-range locks
    would otherwise block reads of the locked range).
    """

    try:
        if sys.platform == "win32":  # pragma: no cover - exercised on Windows
            import msvcrt

            handle.seek(_LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_handle(handle: Any) -> None:
    try:
        if sys.platform == "win32":  # pragma: no cover - exercised on Windows
            import msvcrt

            handle.seek(_LOCK_OFFSET)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        # The OS releases the lock on close anyway; never fail a shutdown.
        pass


class InstanceLock:
    """Exclusive service.lock owner carrying the PID and start time (C1).

    The lock is an OS advisory lock, so it is released automatically if the
    process dies; the JSON body is only diagnostic ("who owns this root").  A
    second rph-serve on the same data root fails with DataRootBusy instead of
    becoming a second writer.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._handle: Any | None = None
        self.info: dict[str, Any] | None = None

    # -- lifecycle ---------------------------------------------------------
    def acquire(self) -> "InstanceLock":
        if self._handle is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Not append mode: the diagnostic header is rewritten at offset 0.
        handle = open(self.path, "r+b" if self.path.exists() else "w+b")
        try:
            if not _lock_handle(handle):
                handle.close()
                raise DataRootBusy(self.path, self.read_holder())
            info = {
                "pid": os.getpid(),
                "started_at": _to_iso(_utc_now()),
                "host": _hostname(),
                "platform": sys.platform,
                "service": "rph-serve",
            }
            # Fixed-size header (padded with spaces) so another process can read
            # *who* owns the root while the advisory lock sits at _LOCK_OFFSET;
            # no truncate is needed (and none happens while locked).
            body = json.dumps(info, ensure_ascii=False).encode("utf-8")
            if len(body) > _HEADER_SIZE:  # pragma: no cover - defensive
                raise RuntimeError("instance-lock metadata no longer fits the reserved header")
            header = body + b" " * (_HEADER_SIZE - len(body))
            header += b" " * (_LOCK_OFFSET - len(header))
            handle.seek(0)
            handle.write(header)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            try:
                handle.close()
            finally:
                self._handle = None
            raise
        self._handle = handle
        self.info = info
        return self

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            _unlock_handle(handle)
        finally:
            handle.close()

    # -- inspection --------------------------------------------------------
    def read_holder(self) -> dict[str, Any] | None:
        """Read the diagnostic header without touching the locked byte.

        The read must be **unbuffered**: a buffered reader requests a large chunk
        that would overlap the locked byte and Windows answers the whole request
        with PermissionError.  A raw read of _LOCK_OFFSET bytes covers the
        reserved header and never crosses the lock.
        """

        try:
            with open(self.path, "rb", buffering=0) as handle:
                raw = handle.read(_HEADER_SIZE)
        except OSError:
            return None
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None

    @property
    def held(self) -> bool:
        return self._handle is not None

    def __enter__(self) -> "InstanceLock":
        return self.acquire()

    def __exit__(self, *exc_info: object) -> None:
        self.release()


def lock_is_held(path: Path | str) -> bool:
    """Return True when a live process holds the advisory service.lock (C1).

    This is the **read-only probe** used by the C-3 domain-CLI write guard: it
    opens the lock file, tries to take the exclusive byte-range lock without
    blocking and releases it again.  It never rewrites the diagnostic header, so
    probing is safe both while the service runs and after a crash (a stale lock
    file with no live holder answers False and the domain CLI is allowed to
    write its own temporary directory again).

    A file that exists but cannot be opened for locking is treated conservatively
    as *held* -- the guard refuses the write instead of risking a second writer.
    """

    target = Path(path)
    try:
        if not target.is_file():
            return False
    except OSError:  # pragma: no cover - defensive
        return False
    try:
        handle = open(target, "r+b")
    except OSError:
        # Cannot even open it exclusively: someone owns the root.
        return True
    try:
        if _lock_handle(handle):
            _unlock_handle(handle)
            return False
        return True
    finally:
        try:
            handle.close()
        except OSError:  # pragma: no cover - defensive
            pass


def _hostname() -> str:
    import socket

    try:
        return socket.gethostname()
    except OSError:  # pragma: no cover - defensive
        return "unknown"
