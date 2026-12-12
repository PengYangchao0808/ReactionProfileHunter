"""Service configuration and data-root ownership (rule C1 / C6).

Configuration comes from this repository's ``config/service.toml`` (or an
explicit ``--config PATH``); **environment variables are never consulted**
(rule C5: the switch lives in the integration checkout, not in a shared
environment).  There is intentionally no ``os.environ`` read in this package
(covered by ``tests/test_rph_service_static.py``).

Data root
---------
``<research>/research-data/rph`` by default, derived from the worktree layout
(§14.12) rather than hardcoded: the integration worktree lives at
``<research>/rph-integration`` so ``repo_root().parent / "research-data" / "rph"``
resolves to the path named by the plan.  Override with ``[service].data_root`` in
the config file or ``--data-root``.

Layout below the data root::

    <data_root>/service/state.sqlite     operation log, events, credentials
    <data_root>/service/service.lock     single-instance lock (PID + start time)
    <data_root>/workspace/               RPH-E workspace root (journal/projection)
    <data_root>/service/staging/         ingest staging (R4-1c)
    <data_root>/assets/                  content-addressed artifact store (generic ingest)
    <data_root>/runs/                    RPH-C run directories (dry-run outputs)

WSL (rule C6)
-------------
When the backend runs inside WSL, the SQLite database and the active run
directories must live on the WSL Linux filesystem; the Windows frontend reaches
them only through local HTTP.  :func:`validate_data_root_side` refuses a data
root that crosses the Windows/WSL boundary (``\\\\wsl$\\...`` on Windows,
``/mnt/<drive>/...`` on Linux) so the two sides can never operate on the same
database.
"""

from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# C1 lock primitives live in the runtime layer so the domain CLIs and the
# service share one implementation (dependency direction: service -> runtime).
# They are re-exported below; the historical import path stays valid.
from rph_core.utils.service_lock import DataRootBusy, InstanceLock, lock_is_held

__all__ = [
    "CONFIG_FILENAME",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DataRootBusy",
    "InstanceLock",
    "ServiceConfig",
    "ServiceConfigError",
    "default_data_root",
    "load_config",
    "lock_is_held",
    "repo_root",
    "validate_data_root_side",
]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8770
CONFIG_FILENAME = "service.toml"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
class ServiceConfigError(ValueError):
    """Invalid or unsafe service configuration."""


def repo_root() -> Path:
    """The checkout root of this worktree (``bin/``, ``config/`` live here)."""

    return Path(__file__).resolve().parents[1]


def default_data_root() -> Path:
    """``<research>/research-data/rph`` -- derived from the worktree layout (§14.12)."""

    return repo_root().parent / "research-data" / "rph"


@dataclass(frozen=True)
class ServiceConfig:
    """Immutable service configuration.

    ``compute_enabled`` is the only compute switch (rule C5, negative case C-8):
    it defaults to ``False`` and can only be flipped by a repository config file.

    The three resource bounds of plan section 10.2 are ``max_workers``
    (concurrent asynchronous jobs), ``max_cores`` (sum of the QC cores requested
    by the running jobs; the V5 default resource plan asks for 20) and
    ``max_runtime_seconds`` (cooperative wall-clock budget of one asynchronous
    job, checked between obligations).  Exceeding any of them refuses the
    submission with the ``resource_limit`` error code; there is no approval
    system (R4-1b).
    """

    data_root: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    compute_enabled: bool = False
    legacy_roots: tuple[Path, ...] = ()
    max_workers: int = 1
    max_cores: int = 32
    max_runtime_seconds: int = 3600
    session_ttl_seconds: int = 12 * 3600
    link_ttl_seconds: int = 10 * 60
    credential_ttl_seconds: int | None = None
    #: Optional static build directory mounted at ``/`` (ACP frontend).  Default
    #: ``None`` = no mount: the API keeps its ``/api/rph/v1`` prefix and ``GET /``
    #: is not registered (R4-1c: "可配置静态挂载，默认关闭").
    static_root: Path | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_root", Path(self.data_root).expanduser())
        if self.host not in _LOOPBACK_HOSTS:
            raise ServiceConfigError(
                f"the service only listens on a loopback interface (got host={self.host!r}); "
                "the design deploys a local-only backend (plan section 10.1)"
            )
        if not isinstance(self.port, int) or isinstance(self.port, bool) or not (1 <= self.port <= 65535):
            raise ServiceConfigError(f"port must be an integer in 1..65535 (got {self.port!r})")
        if not (1 <= self.max_workers <= 64):
            raise ServiceConfigError("limits.max_workers must be in 1..64")
        if not (1 <= self.max_cores <= 1024):
            raise ServiceConfigError("limits.max_cores must be in 1..1024")
        if not (1 <= self.max_runtime_seconds <= 7 * 24 * 3600):
            raise ServiceConfigError("limits.max_runtime_seconds must be in 1..604800")
        if not (30 <= self.session_ttl_seconds <= 30 * 24 * 3600):
            raise ServiceConfigError("session_ttl_seconds must be in 30..2592000")
        if not (30 <= self.link_ttl_seconds <= 24 * 3600):
            raise ServiceConfigError("link_ttl_seconds must be in 30..86400")
        object.__setattr__(self, "legacy_roots", tuple(Path(root).expanduser() for root in self.legacy_roots))
        if self.static_root is not None:
            object.__setattr__(self, "static_root", Path(self.static_root).expanduser())

    # -- derived locations -------------------------------------------------
    @property
    def service_dir(self) -> Path:
        return self.data_root / "service"

    @property
    def db_path(self) -> Path:
        return self.service_dir / "state.sqlite"

    @property
    def lock_path(self) -> Path:
        return self.service_dir / "service.lock"

    @property
    def staging_dir(self) -> Path:
        return self.service_dir / "staging"

    @property
    def workspace_root(self) -> Path:
        return self.data_root / "workspace"

    @property
    def runs_dir(self) -> Path:
        return self.data_root / "runs"

    def ensure_directories(self) -> None:
        """Create the service-owned directories (never touches a workspace)."""

        for directory in (self.data_root, self.service_dir, self.staging_dir, self.runs_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def limits(self) -> dict[str, int]:
        """The three simple upper bounds of section 10.2 (no approval system)."""

        return {
            "max_workers": self.max_workers,
            "max_cores": self.max_cores,
            "max_runtime_seconds": self.max_runtime_seconds,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "data_root": str(self.data_root),
            "host": self.host,
            "port": self.port,
            "compute_enabled": self.compute_enabled,
            "legacy_roots": [str(root) for root in self.legacy_roots],
            "limits": self.limits(),
            "session_ttl_seconds": self.session_ttl_seconds,
            "link_ttl_seconds": self.link_ttl_seconds,
            "credential_ttl_seconds": self.credential_ttl_seconds,
            "static_root": None if self.static_root is None else str(self.static_root),
        }


#: Config-file keys accepted under ``[service]``; anything else fails loudly.
_KNOWN_KEYS = frozenset(
    {
        "data_root",
        "host",
        "port",
        "compute_enabled",
        "legacy_roots",
        "max_workers",
        "max_cores",
        "max_runtime_seconds",
        "session_ttl_seconds",
        "link_ttl_seconds",
        "credential_ttl_seconds",
        "static_root",
    }
)
_KNOWN_LIMIT_KEYS = frozenset({"max_workers", "max_cores", "max_runtime_seconds"})


def _read_config_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ServiceConfigError(f"service config file does not exist: {path}")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise ServiceConfigError(f"invalid TOML in {path}: {error}") from None
    unknown_tables = set(raw) - {"service"}
    if unknown_tables:
        raise ServiceConfigError(f"unknown config tables {sorted(unknown_tables)} in {path}")
    section = raw.get("service", {})
    if not isinstance(section, dict):
        raise ServiceConfigError(f"[service] must be a table in {path}")
    unknown = set(section) - _KNOWN_KEYS
    if unknown:
        raise ServiceConfigError(f"unknown [service] keys {sorted(unknown)} in {path}")
    values: dict[str, Any] = {}
    for key, value in section.items():
        if key == "data_root":
            if not isinstance(value, str) or not value:
                raise ServiceConfigError("[service].data_root must be a non-empty string")
            candidate = Path(value).expanduser()
            # Relative paths in the config file resolve against the file itself,
            # never against the process working directory.
            values["data_root"] = candidate if candidate.is_absolute() else (path.parent / candidate)
        elif key in ("host", "port", "compute_enabled"):
            values[key] = value
        elif key == "legacy_roots":
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ServiceConfigError("[service].legacy_roots must be a list of strings")
            values["legacy_roots"] = tuple(Path(item).expanduser() for item in value)
        elif key in ("session_ttl_seconds", "link_ttl_seconds", "credential_ttl_seconds"):
            values[key] = None if value is None else value
        elif key == "static_root":
            if value is not None and (not isinstance(value, str) or not value):
                raise ServiceConfigError("[service].static_root must be a non-empty string or null")
            if value is not None:
                candidate = Path(value).expanduser()
                values["static_root"] = (
                    candidate if candidate.is_absolute() else (path.parent / candidate)
                )
        elif key in _KNOWN_LIMIT_KEYS:
            values[key] = value
    return values


def load_config(
    *,
    config_path: Path | str | None = None,
    data_root: Path | str | None = None,
    host: str | None = None,
    port: int | None = None,
    compute_enabled: bool | None = None,
    max_workers: int | None = None,
    max_cores: int | None = None,
    max_runtime_seconds: int | None = None,
    static_root: Path | str | None = None,
) -> ServiceConfig:
    """Build a :class:`ServiceConfig`.

    Order: built-in defaults -> repository ``config/service.toml`` (only if it
    exists) -> explicit arguments.  ``config_path`` names an alternative file and
    is an error when missing.  No environment variable participates.
    """

    values: dict[str, Any] = {}
    if config_path is not None:
        path = Path(config_path).expanduser()
        values.update(_read_config_file(path))
    else:
        default_file = repo_root() / "config" / CONFIG_FILENAME
        if default_file.is_file():
            values.update(_read_config_file(default_file))
    if data_root is not None:
        values["data_root"] = Path(data_root).expanduser()
    if host is not None:
        values["host"] = host
    if port is not None:
        values["port"] = port
    if compute_enabled is not None:
        values["compute_enabled"] = compute_enabled
    if max_workers is not None:
        values["max_workers"] = max_workers
    if max_cores is not None:
        values["max_cores"] = max_cores
    if max_runtime_seconds is not None:
        values["max_runtime_seconds"] = max_runtime_seconds
    if static_root is not None:
        values["static_root"] = Path(static_root).expanduser()
    values.setdefault("data_root", default_data_root())
    config = ServiceConfig(**values)
    validate_data_root_side(config.data_root)
    return config


# -- C1: one service instance owns the data root -----------------------------
#
# The lock-file protocol (InstanceLock / lock_is_held / DataRootBusy) lives in
# rph_core.utils.service_lock so the service and the domain CLIs share one
# implementation; the names are imported above and re-exported for the
# historical rph_service.config import path.

# -- C6: never straddle the Windows/WSL boundary -----------------------------


def validate_data_root_side(path: Path | str, *, platform: str | None = None) -> None:
    """Refuse a data root that crosses the Windows/WSL database boundary (C6).

    Windows must not open a SQLite file on a ``\\\\wsl$\\`` share, and Linux must
    not open one through the ``/mnt/<drive>`` drvfs mount.  The backend and its
    database stay on one side; the other side talks HTTP only.
    """

    target = Path(path)
    system = (platform or sys.platform).lower()
    if system.startswith("win"):
        text = str(target).replace("/", "\\").lower()
        if text.startswith("\\\\wsl$\\") or text.startswith("\\\\wsl.localhost\\"):
            raise ServiceConfigError(
                f"data root {target} is on a WSL share; run the service inside WSL with its "
                "data root on the Linux filesystem (rule C6)"
            )
    elif system.startswith("linux"):
        # Interpret the path as POSIX regardless of the host running this check.
        from pathlib import PurePosixPath

        parts = PurePosixPath(str(target).replace("\\", "/")).parts
        if len(parts) >= 3 and parts[0] == "/" and parts[1] == "mnt" and len(parts[2]) == 1:
            raise ServiceConfigError(
                f"data root {target} is on a Windows drvfs mount; keep SQLite on the WSL "
                "Linux filesystem and let Windows talk HTTP (rule C6)"
            )
