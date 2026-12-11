"""The per-paper append-only review journal.

One transaction is one JSONL line. A line is

```json
{"project_id":..., "paper_id":..., "schema_version":"2.0.0", "seq":N,
 "previous_sha256":<sha|null>, "line_sha256":<sha>, "created_at":<ISO>,
 "body": {"kind": "ingest"|"review"|"apply_patch", ...}}
```

``line_sha256`` is ``sha256(canonical_json({...body, previous_sha256}))`` (D5).
A crash can leave a torn last line; it is detected by *both* length (a missing
trailing newline) and the hash, then truncated away with a recorded warning —
never raised, because the committed prefix is still authoritative.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rph_e.workspace.hashing import canonical_json, journal_line_hash, sha256_hex

__all__ = [
    "JournalCorrupt",
    "JournalScan",
    "append_line",
    "build_line",
    "scan_journal",
]

SCHEMA_VERSION = "2.0.0"


class JournalCorrupt(RuntimeError):
    """A committed (non-tail) journal line failed validation."""

    code = "journal_corrupt"


@dataclass
class JournalScan:
    """Result of reading one journal file."""

    lines: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    truncated_bytes: int = 0
    last_sha256: str | None = None
    next_seq: int = 1


def build_line(
    *,
    project_id: str,
    paper_id: str,
    seq: int,
    previous_sha256: str | None,
    body: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    """Assemble a JournalLine and compute its ``line_sha256``."""
    if not isinstance(body, dict):
        raise TypeError("journal body must be an object")
    if seq < 1:
        raise ValueError("journal seq starts at 1")
    line: dict[str, Any] = {
        "project_id": project_id,
        "paper_id": paper_id,
        "schema_version": SCHEMA_VERSION,
        "seq": seq,
        "previous_sha256": previous_sha256,
        "line_sha256": "",
        "created_at": created_at,
        "body": body,
    }
    line["line_sha256"] = journal_line_hash(line)
    return line


def append_line(path: Path, line: dict[str, Any]) -> int:
    """Append one line, ``flush()`` and ``fsync()`` before returning.

    Returns the byte offset the line was written at. The caller holds the
    workspace writer lock, so a single append is never interleaved.
    """
    payload = canonical_json(line).encode("utf-8") + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as handle:
        offset = handle.tell()
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    return offset


def _truncate(path: Path, offset: int) -> None:
    with open(path, "r+b") as handle:
        handle.truncate(offset)
        handle.flush()
        os.fsync(handle.fileno())


def scan_journal(path: Path, *, repair: bool = True) -> JournalScan:
    """Read a journal, validating length + hash + chain, recovering a torn tail.

    Rules (TASKBOOK 3.1, decision D5):

    * a trailing chunk without ``\\n`` is a torn write → drop it;
    * a *tail* line that does not parse, whose hash disagrees, or that breaks the
      ``previous_sha256``/``seq`` chain is treated the same way;
    * the same defect in a non-tail line is a real corruption and raises
      :class:`JournalCorrupt` — silently skipping committed history is worse than
      failing loudly.
    """
    scan = JournalScan()
    if not path.is_file():
        return scan

    raw = path.read_bytes()
    chunks = raw.split(b"\n")
    # A file ending in "\n" yields a trailing empty chunk: not a line.
    complete = chunks[:-1] if chunks and chunks[-1] == b"" else chunks
    has_torn_tail = bool(chunks) and chunks[-1] != b""
    offsets: list[int] = []
    cursor = 0
    for chunk in complete:
        offsets.append(cursor)
        cursor += len(chunk) + 1
    if has_torn_tail:
        # The partial chunk starts after the last complete line.
        torn_offset = cursor
    else:
        torn_offset = len(raw)

    previous: str | None = None
    expected_seq = 1
    for index, chunk in enumerate(complete):
        is_tail = index == len(complete) - 1
        reason: str | None = None
        line: dict[str, Any] | None = None
        try:
            parsed = json.loads(chunk.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = None
            reason = "unparsable_json"
        if isinstance(parsed, dict):
            line = parsed
            if parsed.get("previous_sha256") != previous:
                reason = "chain_break"
            elif parsed.get("seq") != expected_seq:
                reason = "seq_gap"
            else:
                try:
                    recomputed = journal_line_hash(parsed)
                except Exception:  # pragma: no cover - canonical_json is total for JSON values
                    recomputed = None
                if recomputed != parsed.get("line_sha256"):
                    reason = "line_sha256_mismatch"
        elif parsed is not None:
            reason = "not_an_object"

        if reason is not None:
            if not is_tail:
                raise JournalCorrupt(
                    f"{path}: committed journal line {index + 1} is invalid ({reason})"
                )
            break

        assert line is not None
        scan.lines.append(line)
        previous = line["line_sha256"]
        expected_seq += 1

    consumed_lines = len(scan.lines)
    valid_end = offsets[consumed_lines] if consumed_lines < len(offsets) else (
        offsets[-1] + len(complete[-1]) + 1 if offsets else 0
    )
    if consumed_lines < len(complete) or has_torn_tail:
        scan.truncated_bytes = max(len(raw) - valid_end, 0)
        if scan.truncated_bytes:
            scan.warnings.append(
                f"recovered torn journal tail at {path}: truncated {scan.truncated_bytes} byte(s) "
                f"after {consumed_lines} committed line(s)"
            )
            if repair:
                _truncate(path, valid_end)

    scan.last_sha256 = previous
    scan.next_seq = expected_seq
    return scan
