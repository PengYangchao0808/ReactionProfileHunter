"""Safe relative-path resolution for the ChemEx workspace.

Decision D5 / TASKBOOK 3.1: ``project_id``, ``paper_id`` and every id used as a
path segment must be portable and must never escape the workspace root. This
module is the single place that turns an id into a path segment, so the whole
service shares one rule set:

* ids are already canonical (``reaction_id`` encodes non-safe characters as
  ``%XX``); a segment that still needs quoting here is rejected, not silently
  normalised;
* absolute paths, drive letters, ``.``/``..``, separators, control characters,
  Windows reserved device names and trailing dots/spaces are refused;
* content-addressed names are validated by *type*: ``<sha256>`` segments must be
  64 lowercase hex characters.
"""

from __future__ import annotations

import re
from pathlib import Path

__all__ = [
    "PathEscapeError",
    "RESERVED_NAMES",
    "content_address",
    "is_safe_segment",
    "resolve_under",
    "safe_segment",
]

#: Windows device names that are illegal as a file or directory name (with or
#: without an extension, and case-insensitively).
RESERVED_NAMES = frozenset(
    ["con", "prn", "aux", "nul"]
    + [f"com{i}" for i in range(1, 10)]
    + [f"lpt{i}" for i in range(1, 10)]
    + [f"com{i}" for i in "¹²³"]
    + [f"lpt{i}" for i in "¹²³"]
)

_ILLEGAL_CHARS = frozenset('<>:"/\\|?*')
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%-]*$")

#: Allowed suffixes for content-addressed attachments (``<sha256><suffix>``).
CONTENT_SUFFIXES = frozenset([".pdf", ".png", ".json", ".review-package.json", ".xlsx", ".mol"])


class PathEscapeError(ValueError):
    """A path component or resolved path would leave the workspace root."""

    code = "unsafe_path"

    def __init__(self, message: str, segment: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.segment = segment


def is_safe_segment(segment: object) -> bool:
    """True when *segment* may be used verbatim as a single path component."""
    if not isinstance(segment, str) or not segment:
        return False
    if segment in (".", ".."):
        return False
    if segment != segment.strip() or segment.endswith("."):
        return False
    if any(character in _ILLEGAL_CHARS for character in segment):
        return False
    if any(ord(character) < 0x20 for character in segment):
        return False
    if not _SEGMENT_RE.match(segment):
        return False
    if segment.split(".")[0].lower() in RESERVED_NAMES:
        return False
    return True


def safe_segment(segment: object, *, kind: str = "id") -> str:
    """Validate one path segment, raising :class:`PathEscapeError` otherwise."""
    if isinstance(segment, Path):  # a Path object is never a valid segment
        raise PathEscapeError(f"{kind} must be a plain string, not a Path", str(segment))
    if not isinstance(segment, str):
        raise PathEscapeError(f"{kind} must be a string, got {type(segment).__name__}", str(segment))
    if not segment:
        raise PathEscapeError(f"{kind} must not be empty", segment)
    if "/" in segment or "\\" in segment:
        raise PathEscapeError(f"{kind} must not contain a path separator", segment)
    if Path(segment).is_absolute() or (len(segment) > 1 and segment[1] == ":"):
        raise PathEscapeError(f"{kind} must not be an absolute path or drive letter", segment)
    if segment in (".", ".."):
        raise PathEscapeError(f"{kind} must not be '.' or '..'", segment)
    if not is_safe_segment(segment):
        raise PathEscapeError(
            f"{kind} {segment!r} is not a portable path segment "
            "(allowed: [A-Za-z0-9] then [A-Za-z0-9._%-]; no reserved device names, "
            "no trailing dot/space, no control characters)",
            segment,
        )
    return segment


def content_address(digest: object, suffix: str = "") -> str:
    """Validate a content-addressed file name: ``<sha256><suffix>``.

    ``suffix`` must be one of :data:`CONTENT_SUFFIXES`; the digest must be 64
    lowercase hex characters (TASKBOOK 3.2 ``Sha256``).
    """
    if not isinstance(digest, str) or not _SHA256_RE.match(digest):
        raise PathEscapeError(
            f"sha256 segment must be 64 lowercase hex characters, got {digest!r}", str(digest)
        )
    if suffix and suffix not in CONTENT_SUFFIXES:
        raise PathEscapeError(f"unsupported content suffix {suffix!r}", suffix)
    return digest + suffix


def resolve_under(root: Path, *parts: str) -> Path:
    """Join validated *parts* under *root* and prove the result stays inside it.

    Every part is validated as a segment first, then the joined path is resolved
    (symlinks included) and compared against the resolved root. This is the only
    way callers should build workspace paths.
    """
    if not parts:
        raise PathEscapeError("resolve_under requires at least one path segment")
    for part in parts:
        safe_segment(part)
    root_resolved = Path(root).expanduser().resolve()
    candidate = root_resolved.joinpath(*parts)
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError:
        raise PathEscapeError(
            f"resolved path {resolved} escapes workspace root {root_resolved}", str(candidate)
        ) from None
    return resolved
