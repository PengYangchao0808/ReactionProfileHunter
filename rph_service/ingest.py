r"""Ingest saga (design section 10.6; R4-1c).

State machine::

    prepared --> verified --> publishing --> published
         \            \
          `------------`-----> compensated   (part/digest mismatch, expiry, bad state)

The four steps are exactly the ones named by the plan:

``ingest.prepare`` (command)
    Allocate a private staging directory below
    ``<data_root>/service/staging/<upload_id>/`` and record the declared part
    manifest (size + sha256 per part) in the service database.  The staging area
    is private: half-finished uploads are invisible to the RPH-E projections.
``PUT /api/rph/v1/uploads/{upload_id}/{part}`` (raw-bytes route)
    Read the request body **once**, hash exactly those bytes and write the same
    bytes to one staged part.  A body whose length or sha256 does not match the
    manifest is refused (negative case I-3) and the upload stays ``prepared`` so
    the client can simply re-send the part.
``ingest.verify`` (command)
    Read every staged part once, assemble the payload into one private
    ``blob`` file while hashing it, and compare the file digest with the
    declared digest.  A mismatch moves the upload to ``compensated`` and nothing
    is published (I-3).
``ingest.publish`` (command)
    Read the assembled blob once, write it to its content-addressed destination
    (RPH-E workspace content store for paper attachments, :attr:`ASSETS_DIR` for
    generic artifacts -- section 8.6 "local file directory + SQLite asset
    index"), then register the publication in **one short service-database
    transaction** (rule C2: "files complete and verified, then one transaction
    records the published state").

Identity is the byte digest, never the path or the file name:

* the same file name with different bytes creates a new object (I-1);
* re-publishing the same bytes (after a ``prepared``/``publishing`` crash, or as
  a second upload) never creates a second content-addressed object (I-2), because
  the destination path is derived from the digest and the staged blob survives
  until the publication transaction commits.

Restart recovery runs once, right after the rule-C-5 operation recovery, under
the data-root instance lock: every ``publishing`` row is completed idempotently
and every expired ``prepared`` staging directory is removed and marked
``compensated`` (section 10.6: "启动时续做 publishing、清理超时 prepared").
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from rph_service import events as events_module
from rph_service.errors import CommandError, invalid_payload
from rph_service.store import query_one
from rph_service.util import (
    canonical_json,
    parse_iso,
    sha256_hex,
    to_iso,
    utc_now,
)

if TYPE_CHECKING:  # pragma: no cover - typing only (avoids an import cycle)
    from rph_service.application import ServiceRuntime

__all__ = [
    "ARTIFACT_KIND",
    "ASSETS_DIR",
    "INGEST_KINDS",
    "INGEST_STATES",
    "MAX_INGEST_BYTES",
    "MAX_INGEST_PARTS",
    "PREPARED_TTL_SECONDS",
    "REQUIRED_KINDS",
    "WORKSPACE_KINDS",
    "cleanup_expired",
    "get_view",
    "list_views",
    "prepare",
    "publish",
    "receive_part",
    "recover",
    "verify",
]

logger = logging.getLogger(__name__)

#: The saga states of section 10.6 (``compensated`` is the failure sink).
INGEST_STATES = ("prepared", "verified", "publishing", "published", "compensated")
TERMINAL_STATES = frozenset({"published", "compensated"})

#: Paper-attachment kinds: published into the RPH-E workspace content store.
#: ``kind -> (suffix, mime_type)`` -- the same three content classes the RPH-E
#: workspace already addresses by digest (``source/<sha256>.pdf`` etc.).
WORKSPACE_KINDS: dict[str, tuple[str, str]] = {
    "source": (".pdf", "application/pdf"),
    "crops": (".png", "image/png"),
    "baseline": (".review-package.json", "application/json"),
}

#: Generic artifact kind (section 8.6): any bytes, indexed in the service asset
#: store ``<data_root>/assets/<sha256>``.  The mime type is declared by the client.
ARTIFACT_KIND = "artifact"
ASSETS_DIR = "assets"

#: Every kind the ingest saga accepts.
INGEST_KINDS = tuple(WORKSPACE_KINDS) + (ARTIFACT_KIND,)
#: Kinds that need a ``paper_id`` (the workspace content store is paper-scoped).
REQUIRED_KINDS = frozenset(WORKSPACE_KINDS)

#: Upload bounds (local single-user service; not an approval system).
MAX_INGEST_BYTES = 512 * 1024 * 1024
MAX_INGEST_PARTS = 1000

#: A ``prepared``/``verified`` upload whose staging is not published in time is
#: cleaned up at startup (section 10.6).  Tests pass an explicit ``now``.
PREPARED_TTL_SECONDS = 24 * 3600

_CHUNK_BYTES = 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MIME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$")
_PART_FILE = "part-{:04d}.bin"
_ASSEMBLED_BLOB = "blob"

#: Fields of the public ingest view.  Negative case I-4: a list/detail response
#: must never contain artifact bytes (no content/xyz/cube/pdf payload fields).
_VIEW_FIELDS = (
    "upload_id",
    "project_id",
    "paper_id",
    "kind",
    "mime_type",
    "filename",
    "total_bytes",
    "state",
    "sha256",
    "content_path",
    "expires_at",
    "created_at",
    "updated_at",
    "published_at",
)


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _safe_segment(value: object, kind: str) -> str:
    from rph_e.workspace.paths import safe_segment

    try:
        return safe_segment(value, kind=kind)
    except ValueError as error:
        raise invalid_payload(f"{kind} is not a portable path segment: {error}") from None


def _require_sha256(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.match(value):
        raise invalid_payload(f"payload.{label} must be 64 lowercase hex characters")
    return value


def _require_int(value: object, label: str, *, minimum: int, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise invalid_payload(f"payload.{label} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise invalid_payload(f"payload.{label} must be in {bound} (got {value})")
    return value


def _require_row(runtime: "ServiceRuntime", upload_id: object) -> dict[str, Any]:
    if not isinstance(upload_id, str) or not upload_id:
        raise invalid_payload("upload_id must be a non-empty string")
    row = runtime.db.get_ingest(upload_id)
    if row is None:
        raise CommandError("not_found", f"upload {upload_id!r} does not exist")
    return row


def _parse_parts_json(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        parts = json.loads(row["parts_json"])
    except (TypeError, json.JSONDecodeError):  # pragma: no cover - defensive
        raise CommandError("internal_error", f"upload {row['upload_id']!r} has a corrupt part manifest") from None
    if not isinstance(parts, list):  # pragma: no cover - defensive
        raise CommandError("internal_error", f"upload {row['upload_id']!r} has a corrupt part manifest")
    return parts


def _parts_digest(parts: list[Mapping[str, Any]]) -> str:
    """Canonical identity of a declared part manifest (retry comparison)."""

    normalized = [
        {
            "part": int(part["part"]),
            "bytes": int(part["bytes"]),
            "sha256": str(part["sha256"]),
        }
        for part in parts
    ]
    digest = hashlib.sha256(canonical_json(normalized)).hexdigest()
    return digest


def _revision(runtime: "ServiceRuntime", upload_id: str) -> int:
    return runtime.db.current_revision("ingest", upload_id)


def _view(runtime: "ServiceRuntime", row: Mapping[str, Any]) -> dict[str, Any]:
    """Whitelisted metadata view (never includes bytes -- negative case I-4).

    The returned mapping is the complete wire shape of an upload: identifiers,
    declared metadata, the state machine + revision, part *counts* and (after
    publication) the relative content path.  Artifact bytes have no field here,
    so a list/detail response cannot leak a PDF or grid payload.
    """

    parts = _parse_parts_json(row)
    received = sum(1 for part in parts if part.get("received"))
    view: dict[str, Any] = {
        "upload_id": str(row["upload_id"]),
        "project_id": str(row["project_id"]),
        "paper_id": row["paper_id"],
        "kind": str(row["kind"]),
        "mime_type": str(row["mime_type"]),
        "filename": str(row["filename"]),
        "total_bytes": int(row["total_bytes"]),
        "state": str(row["state"]),
        "sha256": row["target_digest"] or row["declared_sha256"],
        "content_path": row["content_path"],
        "expires_at": row["expires_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "published_at": row["published_at"],
        "revision": _revision(runtime, str(row["upload_id"])),
        "parts": {
            "total": int(row["part_count"]),
            "received": received,
            "missing": int(row["part_count"]) - received,
        },
    }
    error_json = row.get("error_json")
    if error_json:
        try:
            error = json.loads(error_json)
        except json.JSONDecodeError:  # pragma: no cover - defensive
            error = {"code": "internal_error", "message": str(error_json)}
        view["error"] = error
    return {name: view[name] for name in _VIEW_FIELDS if name in view} | {
        name: value
        for name, value in view.items()
        if name not in _VIEW_FIELDS
    }


def get_view(runtime: "ServiceRuntime", upload_id: str) -> dict[str, Any]:
    """Detail projection of one upload for ``GET /uploads/{upload_id}``."""

    return _view(runtime, _require_row(runtime, upload_id))


def list_views(
    runtime: "ServiceRuntime",
    *,
    state: str | None = None,
    project_id: str | None = None,
    paper_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Metadata-only list projection for ``GET /uploads`` (I-4)."""

    if state is not None and state not in INGEST_STATES:
        raise invalid_payload(f"state must be one of {list(INGEST_STATES)}")
    rows = runtime.db.list_ingests(
        state=state, project_id=project_id, paper_id=paper_id, limit=limit
    )
    return [_view(runtime, row) for row in rows]


def _append_phase(
    conn: Any,
    *,
    runtime: "ServiceRuntime",  # noqa: ARG001 - the runtime keeps the call site explicit
    upload_id: str,
    phase: str,
    extra: Mapping[str, Any] | None = None,
) -> int:
    """Append one ``ingest.phase`` event inside the caller's short transaction.

    Returns the event sequence so the caller can wake the SSE bus **after** the
    transaction commits (a rolled-back transition must never be pushed).
    """

    payload: dict[str, Any] = {"upload_id": upload_id, "phase": phase}
    if extra:
        payload.update(dict(extra))
    record = events_module.append_event(
        conn,
        stream=f"ingest:{upload_id}",
        aggregate_type="ingest",
        aggregate_id=upload_id,
        event_type="ingest.phase",
        payload=payload,
    )
    return record.seq


def _cleanup_staging(runtime: "ServiceRuntime", row: Mapping[str, Any]) -> None:
    """Remove the private staging directory (best effort, never fails the command)."""

    staging = Path(str(row["staging_dir"]))
    if not staging.exists():
        return
    try:
        shutil.rmtree(staging)
    except OSError:  # pragma: no cover - Windows sharing violation is non-fatal
        logger.warning("could not remove ingest staging %s", staging, exc_info=True)


def _compensate(
    runtime: "ServiceRuntime",
    row: Mapping[str, Any],
    *,
    code: str,
    message: str,
) -> None:
    """Move an upload to the ``compensated`` sink and drop its private staging."""

    upload_id = str(row["upload_id"])
    moment = to_iso(utc_now())
    with runtime.db.transaction() as conn:
        runtime.db.update_ingest(
            conn,
            upload_id,
            state="compensated",
            error_json=json.dumps(
                {"code": code, "message": message}, ensure_ascii=False, sort_keys=True
            ),
            updated_at=moment,
        )
        seq = _append_phase(
            conn, runtime=runtime, upload_id=upload_id, phase="compensated",
            extra={"code": code, "message": message},
        )
    runtime.bus.publish(seq)
    _cleanup_staging(runtime, row)


# --------------------------------------------------------------------------
# ingest.prepare
# --------------------------------------------------------------------------


def _parse_prepare_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    project_id = _safe_segment(payload.get("project_id"), "project_id")
    kind = payload.get("kind")
    if kind not in INGEST_KINDS:
        raise invalid_payload(
            f"payload.kind must be one of {list(INGEST_KINDS)}", supported=list(INGEST_KINDS)
        )
    paper_id = payload.get("paper_id")
    if kind in REQUIRED_KINDS:
        paper_id = _safe_segment(paper_id, "paper_id")
    elif paper_id is not None:
        paper_id = _safe_segment(paper_id, "paper_id")

    filename = payload.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        raise invalid_payload("payload.filename must be a non-empty string")
    if len(filename) > 255 or "/" in filename or "\\" in filename or "\x00" in filename:
        raise invalid_payload("payload.filename must be a plain file name without path separators")

    total_bytes = _require_int(
        payload.get("total_bytes"), "total_bytes", minimum=1, maximum=MAX_INGEST_BYTES
    )
    declared_sha256 = _require_sha256(payload.get("declared_sha256"), "declared_sha256")

    raw_parts = payload.get("parts")
    if not isinstance(raw_parts, list) or not raw_parts:
        raise invalid_payload("payload.parts must be a non-empty list of part descriptors")
    if len(raw_parts) > MAX_INGEST_PARTS:
        raise invalid_payload(f"payload.parts must contain at most {MAX_INGEST_PARTS} parts")
    parts: list[dict[str, Any]] = []
    offset = 0
    for index, raw in enumerate(raw_parts):
        if not isinstance(raw, Mapping):
            raise invalid_payload(f"payload.parts[{index}] must be an object")
        part_number = _require_int(raw.get("part", index + 1), f"parts[{index}].part", minimum=1)
        if part_number != index + 1:
            raise invalid_payload("payload.parts must be numbered sequentially starting at 1")
        part_bytes = _require_int(
            raw.get("bytes"), f"parts[{index}].bytes", minimum=1, maximum=MAX_INGEST_BYTES
        )
        part_sha256 = _require_sha256(raw.get("sha256"), f"parts[{index}].sha256")
        parts.append(
            {
                "part": part_number,
                "bytes": part_bytes,
                "sha256": part_sha256,
                "offset": offset,
                "received": False,
            }
        )
        offset += part_bytes
    if offset != total_bytes:
        raise invalid_payload(
            f"payload.parts total {offset} bytes does not match payload.total_bytes {total_bytes}"
        )

    # Validate the destination path *before* any staging exists, so a bad
    # project/paper id or digest is a synchronous validation error.
    expected_mime = None
    if kind in WORKSPACE_KINDS:
        suffix, expected_mime = WORKSPACE_KINDS[kind]
        from rph_e.workspace.paths import PathEscapeError, content_address

        try:
            content_address(declared_sha256, suffix)
        except (PathEscapeError, ValueError) as error:  # pragma: no cover - defensive
            raise invalid_payload(f"declared_sha256 cannot name a content object: {error}") from None
    declared_mime = payload.get("mime_type")
    if kind == ARTIFACT_KIND:
        if not isinstance(declared_mime, str) or not _MIME_RE.match(declared_mime):
            raise invalid_payload(
                "payload.mime_type is required for kind='artifact' (e.g. application/octet-stream)"
            )
        mime_type = declared_mime
    else:
        mime_type = expected_mime or str(declared_mime or "")
        if declared_mime is not None and declared_mime != mime_type:
            raise invalid_payload(
                f"kind {kind!r} is always {mime_type!r} (got mime_type={declared_mime!r})"
            )
    return {
        "project_id": project_id,
        "paper_id": paper_id,
        "kind": kind,
        "mime_type": mime_type,
        "filename": filename,
        "total_bytes": total_bytes,
        "declared_sha256": declared_sha256,
        "parts": parts,
        "part_count": len(parts),
    }


def _row_matches_prepare(row: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    if str(row["project_id"]) != spec["project_id"]:
        return False
    if (row["paper_id"] or None) != (spec["paper_id"] or None):
        return False
    if str(row["kind"]) != spec["kind"] or str(row["mime_type"]) != spec["mime_type"]:
        return False
    if str(row["filename"]) != spec["filename"]:
        return False
    if int(row["total_bytes"]) != spec["total_bytes"]:
        return False
    if str(row["declared_sha256"]) != spec["declared_sha256"]:
        return False
    try:
        current = json.loads(row["parts_json"])
    except (TypeError, json.JSONDecodeError):  # pragma: no cover - defensive
        return False
    if not isinstance(current, list) or len(current) != len(spec["parts"]):
        return False
    declared = {(int(part["part"]), int(part["bytes"]), str(part["sha256"])) for part in spec["parts"]}
    stored = {
        (int(part["part"]), int(part["bytes"]), str(part["sha256"]))
        for part in current
        if isinstance(part, Mapping)
    }
    return declared == stored


def prepare(
    runtime: "ServiceRuntime", *, upload_id: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    """``ingest.prepare``: allocate private staging + record the part manifest."""

    upload = _safe_segment(upload_id, "upload_id")
    if len(upload) > 64:
        raise invalid_payload("upload_id must be at most 64 characters")
    spec = _parse_prepare_payload(payload)

    existing = runtime.db.get_ingest(upload)
    if existing is not None:
        if _row_matches_prepare(existing, spec):
            # Idempotent retry of a prepare whose response was lost.
            return _view(runtime, existing)
        raise invalid_payload(
            f"upload_id {upload!r} already names a different upload; use a new upload_id"
        )

    now = utc_now()
    expires = now + timedelta(seconds=PREPARED_TTL_SECONDS)
    staging_dir = runtime.config.staging_dir / upload
    parts_dir = staging_dir / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "upload_id": upload,
        "project_id": spec["project_id"],
        "paper_id": spec["paper_id"],
        "kind": spec["kind"],
        "mime_type": spec["mime_type"],
        "filename": spec["filename"],
        "total_bytes": spec["total_bytes"],
        "declared_sha256": spec["declared_sha256"],
        "part_count": spec["part_count"],
        "parts_json": canonical_json(spec["parts"]).decode("utf-8"),
        "state": "prepared",
        "staging_dir": str(staging_dir),
        "created_at": to_iso(now),
        "expires_at": to_iso(expires),
        "updated_at": to_iso(now),
    }
    with runtime.db.transaction() as conn:
        runtime.db.insert_ingest(conn, record)
        seq = _append_phase(
            conn,
            runtime=runtime,
            upload_id=upload,
            phase="prepared",
            extra={"project_id": spec["project_id"], "kind": spec["kind"], "total_bytes": spec["total_bytes"]},
        )
    runtime.bus.publish(seq)
    row = runtime.db.get_ingest(upload)
    assert row is not None  # inserted one transaction above
    view = _view(runtime, row)
    view["upload_urls"] = [
        {
            "part": part["part"],
            "url": f"/api/rph/v1/uploads/{upload}/{part['part']}",
            "bytes": part["bytes"],
            "sha256": part["sha256"],
        }
        for part in spec["parts"]
    ]
    view["note"] = (
        "PUT the raw part bytes to each upload_url, then submit ingest.verify and ingest.publish"
    )
    return view


# --------------------------------------------------------------------------
# PUT /uploads/{upload_id}/{part}  (raw bytes; staging only)
# --------------------------------------------------------------------------


def receive_part(
    runtime: "ServiceRuntime",
    upload_id: str,
    part: int,
    data: bytes,
) -> dict[str, Any]:
    """Stage one part: the request bytes are read once, hashed and stored (I-3)."""

    row = _require_row(runtime, upload_id)
    state = str(row["state"])
    if state in ("verified", "publishing", "published"):
        # The part was already accepted and the upload moved on: idempotent retry.
        return {
            "upload_id": str(upload_id),
            "part": int(part),
            "state": state,
            "received": True,
            "note": "the upload already passed this part; no bytes were written again",
        }
    if state == "compensated":
        raise CommandError(
            "invalid_transition",
            f"upload {upload_id!r} is compensated; submit a new ingest.prepare",
        )
    manifest = _parse_parts_json(row)
    requested = _require_int(part, "part", minimum=1, maximum=int(row["part_count"]))
    entry = next((item for item in manifest if int(item["part"]) == requested), None)
    if entry is None:  # pragma: no cover - part_count bounds already prove it exists
        raise invalid_payload(f"upload {upload_id!r} has no part {requested}")
    if not isinstance(data, (bytes, bytearray)):
        raise invalid_payload("the part body must be raw bytes")
    payload = bytes(data)
    if len(payload) != int(entry["bytes"]):
        raise invalid_payload(
            f"part {requested} is {entry['bytes']} bytes in the manifest (got {len(payload)})"
        )
    digest = sha256_hex(payload)  # the same bytes that are written below (read once)
    if digest != entry["sha256"]:
        # Negative case I-3: a staged part that does not match the manifest is
        # never accepted, and because it is not written the upload stays prepared.
        raise CommandError(
            "part_digest_mismatch",
            f"part {requested} sha256 does not match the declared manifest",
            details={
                "upload_id": str(upload_id),
                "part": requested,
                "expected_sha256": entry["sha256"],
                "actual_sha256": digest,
            },
        )
    parts_dir = Path(str(row["staging_dir"])) / "parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    target = parts_dir / _PART_FILE.format(requested)
    temporary = target.with_suffix(".tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, target)
    moment = to_iso(utc_now())
    with runtime.db.transaction() as conn:
        fresh = query_one(conn, "SELECT * FROM ingests WHERE upload_id = ?", (str(upload_id),))
        if fresh is None:  # pragma: no cover - deleted between the two reads
            raise CommandError("not_found", f"upload {upload_id!r} does not exist")
        current = _parse_parts_json(fresh)
        for item in current:
            if int(item["part"]) == requested:
                item["received"] = True
        runtime.db.update_ingest(
            conn, str(upload_id), parts_json=canonical_json(current).decode("utf-8"), updated_at=moment
        )
    fresh = runtime.db.get_ingest(str(upload_id))
    assert fresh is not None
    view = _view(runtime, fresh)
    view["uploaded_part"] = requested
    return view


# --------------------------------------------------------------------------
# ingest.verify
# --------------------------------------------------------------------------


def verify(runtime: "ServiceRuntime", *, upload_id: str) -> dict[str, Any]:
    """Assemble + hash the staged parts once; only a matching upload advances."""

    row = _require_row(runtime, upload_id)
    state = str(row["state"])
    if state in ("publishing", "published"):
        return _view(runtime, row)
    if state == "compensated":
        raise CommandError(
            "invalid_transition", f"upload {upload_id!r} is compensated; submit a new ingest.prepare"
        )
    manifest = _parse_parts_json(row)
    parts_dir = Path(str(row["staging_dir"])) / "parts"
    missing = [
        int(entry["part"])
        for entry in manifest
        if not (parts_dir / _PART_FILE.format(int(entry["part"]))).is_file()
    ]
    if missing:
        # Not a failure of the *content*: the client simply has not sent every part.
        raise invalid_payload(
            f"upload {upload_id!r} is missing {len(missing)} part(s)",
            missing_parts=missing,
        )
    expected_bytes = int(row["total_bytes"])
    assembled = Path(str(row["staging_dir"])) / _ASSEMBLED_BLOB
    temporary = assembled.with_suffix(".tmp")
    hasher = hashlib.sha256()
    written = 0
    try:
        with open(temporary, "wb") as sink:
            for entry in manifest:
                source = parts_dir / _PART_FILE.format(int(entry["part"]))
                remaining = int(entry["bytes"])
                with open(source, "rb") as handle:
                    while remaining > 0:
                        chunk = handle.read(min(_CHUNK_BYTES, remaining))
                        if not chunk:
                            raise CommandError(
                                "internal_error",
                                f"part {entry['part']} ended before its declared {entry['bytes']} bytes",
                            )
                        hasher.update(chunk)
                        sink.write(chunk)  # one read, one hash, one write
                        written += len(chunk)
                        remaining -= len(chunk)
            sink.flush()
            os.fsync(sink.fileno())
        if written != expected_bytes:  # pragma: no cover - manifest sum is validated
            raise CommandError(
                "internal_error",
                f"assembled {written} bytes but the manifest declares {expected_bytes}",
            )
        os.replace(temporary, assembled)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:  # pragma: no cover - defensive
            pass
        raise
    actual = hasher.hexdigest()
    if actual != str(row["declared_sha256"]):
        message = (
            "the assembled upload sha256 does not match payload.declared_sha256; "
            "nothing was published"
        )
        _compensate(runtime, row, code="digest_mismatch", message=message)
        raise CommandError(
            "digest_mismatch",
            message,
            details={
                "upload_id": str(upload_id),
                "expected_sha256": str(row["declared_sha256"]),
                "actual_sha256": actual,
            },
        )
    moment = to_iso(utc_now())
    with runtime.db.transaction() as conn:
        runtime.db.update_ingest(
            conn,
            str(upload_id),
            state="verified",
            target_digest=actual,
            updated_at=moment,
            error_json=None,
        )
        seq = _append_phase(
            conn,
            runtime=runtime,
            upload_id=str(upload_id),
            phase="verified",
            extra={"sha256": actual, "total_bytes": expected_bytes},
        )
    runtime.bus.publish(seq)
    fresh = runtime.db.get_ingest(str(upload_id))
    return _view(runtime, fresh or row)


# --------------------------------------------------------------------------
# ingest.publish
# --------------------------------------------------------------------------


def _destination(runtime: "ServiceRuntime", row: Mapping[str, Any]) -> Path:
    kind = str(row["kind"])
    digest = str(row["target_digest"])
    if kind in WORKSPACE_KINDS:
        return runtime.workspace.content_path(
            str(row["project_id"]), str(row["paper_id"]), kind, digest
        )
    return runtime.config.data_root / ASSETS_DIR / digest


def _write_content(runtime: "ServiceRuntime", row: Mapping[str, Any], destination: Path, data: bytes) -> None:
    """Write the content-addressed object (a repeat with the same digest is a no-op)."""

    kind = str(row["kind"])
    digest = str(row["target_digest"])
    if kind in WORKSPACE_KINDS:
        from rph_e.workspace import archive_bytes

        archive_bytes(
            runtime.workspace,
            {"project_id": str(row["project_id"]), "paper_id": str(row["paper_id"])},
            kind,
            digest,
            data,
        )
        return
    from rph_e.workspace import atomic_write_bytes

    atomic_write_bytes(destination, data)


def _complete_publish(runtime: "ServiceRuntime", row: Mapping[str, Any]) -> dict[str, Any]:
    """Finish a ``publishing`` row: write content, then one transaction registers it."""

    upload_id = str(row["upload_id"])
    digest = str(row["target_digest"] or "")
    if not _SHA256_RE.match(digest):
        _compensate(runtime, row, code="digest_missing", message="upload has no verified digest")
        raise CommandError("invalid_transition", f"upload {upload_id!r} has no verified digest")
    destination = _destination(runtime, row)
    total_bytes = int(row["total_bytes"])
    existing = destination.is_file() and destination.stat().st_size == total_bytes
    if not existing:
        blob = Path(str(row["staging_dir"])) / _ASSEMBLED_BLOB
        if not blob.is_file():
            message = "the staged blob is gone; the upload cannot be published"
            _compensate(runtime, row, code="staging_lost", message=message)
            raise CommandError("internal_error", message, details={"upload_id": upload_id})
        data = blob.read_bytes()  # read once; the digest was verified already
        if sha256_hex(data) != digest:  # pragma: no cover - staged bytes were verified
            message = "the staged blob changed after verification; nothing was published"
            _compensate(runtime, row, code="digest_mismatch", message=message)
            raise CommandError("digest_mismatch", message, details={"upload_id": upload_id})
        _write_content(runtime, row, destination, data)
    # One short transaction registers the publication *after* the bytes are in
    # place (rule C2 "files complete, then one transaction records published").
    moment = to_iso(utc_now())
    content_path = destination.relative_to(runtime.config.data_root).as_posix()
    with runtime.db.transaction() as conn:
        runtime.db.update_ingest(
            conn,
            upload_id,
            state="published",
            content_path=content_path,
            error_json=None,
            updated_at=moment,
            published_at=moment,
        )
        seq = _append_phase(
            conn,
            runtime=runtime,
            upload_id=upload_id,
            phase="published",
            extra={"sha256": digest, "total_bytes": total_bytes, "content_path": content_path},
        )
    runtime.bus.publish(seq)
    _cleanup_staging(runtime, row)
    fresh = runtime.db.get_ingest(upload_id)
    assert fresh is not None
    return _view(runtime, fresh)


def publish(runtime: "ServiceRuntime", *, upload_id: str) -> dict[str, Any]:
    """``ingest.publish``: content-addressed write, then one publication transaction."""

    row = _require_row(runtime, upload_id)
    state = str(row["state"])
    if state == "published":
        return _view(runtime, row)
    if state == "compensated":
        raise CommandError(
            "invalid_transition", f"upload {upload_id!r} is compensated; submit a new ingest.prepare"
        )
    if state == "prepared" or not row["target_digest"]:
        raise CommandError(
            "invalid_transition",
            f"upload {upload_id!r} is not verified yet; submit ingest.verify first",
            details={"upload_id": str(upload_id), "state": state},
        )
    if state == "verified":
        moment = to_iso(utc_now())
        with runtime.db.transaction() as conn:
            runtime.db.update_ingest(conn, str(upload_id), state="publishing", updated_at=moment)
            seq = _append_phase(
                conn, runtime=runtime, upload_id=str(upload_id), phase="publishing"
            )
        runtime.bus.publish(seq)
        row = runtime.db.get_ingest(str(upload_id))
        assert row is not None
    return _complete_publish(runtime, row)


# --------------------------------------------------------------------------
# restart recovery + expiry cleanup (section 10.6)
# --------------------------------------------------------------------------


def cleanup_expired(runtime: "ServiceRuntime", *, now: Any = None) -> list[dict[str, Any]]:
    """Mark expired ``prepared`` uploads ``compensated`` and drop their staging."""

    moment = now or utc_now()
    expired: list[dict[str, Any]] = []
    while True:
        rows = runtime.db.list_ingests(state="prepared", limit=500)
        if not rows:
            break
        progressed = False
        for row in rows:
            try:
                deadline = parse_iso(str(row["expires_at"]))
            except ValueError:  # pragma: no cover - defensive
                deadline = moment
            if deadline > moment:
                continue
            progressed = True
            upload_id = str(row["upload_id"])
            message = (
                f"the prepared upload expired at {row['expires_at']} before publish; "
                "its private staging was removed"
            )
            _compensate(runtime, row, code="ingest_expired", message=message)
            expired.append({"upload_id": upload_id, "state": "compensated"})
        if not progressed:
            break
    return expired


def recover(runtime: "ServiceRuntime") -> dict[str, Any]:
    """Resume ``publishing`` rows and clean expired ``prepared`` uploads at startup."""

    recovered: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for row in runtime.db.list_ingests(state="publishing", limit=500):
        upload_id = str(row["upload_id"])
        try:
            view = _complete_publish(runtime, row)
        except Exception as error:  # noqa: BLE001 - never abort service startup
            logger.warning("could not resume ingest publication %s", upload_id, exc_info=True)
            failed.append({"upload_id": upload_id, "error": f"{type(error).__name__}: {error}"})
            continue
        recovered.append(
            {
                "upload_id": upload_id,
                "state": view["state"],
                "sha256": view["sha256"],
                "content_path": view["content_path"],
            }
        )
        logger.warning(
            "rule C-5-style ingest recovery: resumed publication of %s -> %s",
            upload_id,
            view["content_path"],
        )
    expired = cleanup_expired(runtime)
    return {
        "recovered_ingests": recovered,
        "failed_ingests": failed,
        "expired_uploads": expired,
    }
