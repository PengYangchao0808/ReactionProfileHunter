"""C-3: domain CLIs must not write a data root owned by the running service.

Rule C1 (plan section 4) makes rph-serve the only writer of research data:
rph-p / rph-c / rph-f / rph-t may write **temporary development directories**,
but a root that a live rph-serve process owns is off limits (negative case
C-3).  Those CLIs are independent processes, so they cannot see the service's
in-process locks; this module gives them one shared, read-only check:

1. an output path is resolved to an absolute path;
2. every ancestor directory is inspected for a service/service.lock file --
   that file is the C1 marker that the directory is a service data root;
3. rph_core.utils.service_lock.lock_is_held probes the OS advisory lock without
   rewriting anything.  If a live process holds it, the write is refused with
   the forbidden_writer error.

A stale lock file whose owner died is **not** held, so the same CLI can still
write its own temporary directories after a crash.  Refusing is conservative: a
lock file that exists but cannot be probed counts as held.

Layering (the reason this module lives in rph_core.utils and not in
rph_service): the four domain CLIs and rph_service are peers that both need the
check, and the domain packages must never import the service package.  The
implementation is stdlib-only here; rph_service.write_guard is a compatibility
forwarder and rph_service.config re-exports the lock primitives.  The guard only
*adds* a check to the four CLIs' write entry points -- it never modifies their
business logic, and it has no state of its own.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterator, Mapping

from rph_core.utils.service_lock import InstanceLock, lock_is_held

__all__ = [
    "FORBIDDEN_WRITER",
    "OUTPUT_ARGUMENTS",
    "WriteForbidden",
    "find_service_owner",
    "guard_cli_writes",
    "guard_write_path",
    "iter_output_paths",
]

#: Stable error code surfaced to the operator (rule C-3).
FORBIDDEN_WRITER = "forbidden_writer"

#: argparse destination names that select *write* destinations.  A path in one
#: of these arguments is checked before the CLI does any work.
OUTPUT_ARGUMENTS = frozenset(
    {
        "out",
        "output",
        "out_dir",
        "outdir",
        "output_dir",
        "work_dir",
        "admission_report",
    }
)


class WriteForbidden(RuntimeError):
    """A domain CLI tried to write a data root owned by the running service."""

    code = FORBIDDEN_WRITER

    def __init__(self, path: Path, root: Path, *, tool: str, holder: Mapping[str, Any] | None = None) -> None:
        self.path = Path(path)
        self.root = Path(root)
        self.tool = str(tool)
        self.holder = dict(holder or {})
        pid = self.holder.get("pid")
        who = f" (rph-serve pid={pid})" if pid is not None else ""
        super().__init__(
            f"{FORBIDDEN_WRITER}: {self.tool} must not write {self.path} while a service owns "
            f"the data root {self.root}{who}; submit the work through rph-serve "
            "(POST /api/rph/v1/commands, rule C-3)"
        )


def _absolute(path: str | os.PathLike[str]) -> Path:
    """Absolute path for a possibly not-yet-created output (no strict resolve)."""

    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    return Path(os.path.abspath(candidate))


def _ancestors(path: Path) -> Iterator[Path]:
    yield path
    yield from path.parents


def find_service_owner(path: str | os.PathLike[str]) -> tuple[Path, Mapping[str, Any] | None] | None:
    """Return (data_root, lock_holder) when *path* is inside an owned root."""

    target = _absolute(path)
    for ancestor in _ancestors(target):
        lock_path = ancestor / "service" / "service.lock"
        try:
            exists = lock_path.is_file()
        except OSError:  # pragma: no cover - unreadable ancestor
            continue
        if not exists:
            continue
        if not lock_is_held(lock_path):
            # Stale lock file: the service is not running, the root is free.
            continue
        return ancestor, InstanceLock(lock_path).read_holder()
    return None


def guard_write_path(
    path: str | os.PathLike[str] | None,
    *,
    tool: str,
    what: str = "output",
) -> None:
    """Raise WriteForbidden when *path* belongs to a live service root."""

    if path is None:
        return
    owner = find_service_owner(path)
    if owner is None:
        return
    root, holder = owner
    raise WriteForbidden(path, root, tool=tool, holder=holder)


def iter_output_paths(args: Any) -> Iterator[tuple[str, Path]]:
    """Yield (argument, path) for every write destination of a parsed namespace."""

    values = vars(args) if hasattr(args, "__dict__") else dict(args)
    for name, value in values.items():
        if name not in OUTPUT_ARGUMENTS or value is None:
            continue
        items = value if isinstance(value, (list, tuple)) else [value]
        for item in items:
            if isinstance(item, (str, os.PathLike)):
                yield name, Path(item)


def guard_cli_writes(args: Any, *, tool: str) -> None:
    """Guard every explicit output path of one parsed CLI invocation (C-3)."""

    for argument, path in iter_output_paths(args):
        guard_write_path(path, tool=tool, what="--" + argument.replace("_", "-"))
