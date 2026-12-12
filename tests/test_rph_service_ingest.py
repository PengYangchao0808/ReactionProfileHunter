"""Ingest saga tests (R4-1c, design section 10.6; negative cases I-1..I-4).

The saga is exercised with real commands through :func:`execute_command` (the
same write entry the HTTP API uses) and real files under a ``tmp_path`` data
root: a private staging directory, the RPH-E content-addressed workspace for
paper attachments and ``<data_root>/assets/<sha256>`` for generic artifacts.
``TestClient`` is only used for the raw ``PUT /uploads/...`` route and the
metadata-only list/detail responses of I-4.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from rph_service import ingest
from rph_service.application import CommandRequest, ServiceRuntime, execute_command
from rph_service.config import ServiceConfig
from rph_service.errors import CommandError
from rph_service.identity import Actor
from rph_service.util import payload_digest, sha256_hex, to_iso, utc_now

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")

PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(range(64))
GRID_MARKER = "GRID-PAYLOAD-MARKER-0123456789"
GRID_BYTES = GRID_MARKER.encode("ascii") + b"\x00\x01\x02\x03" * 512


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def make_command(
    command_type: str,
    aggregate_type: str,
    aggregate_id: str,
    *,
    expected_revision: int = 0,
    payload: dict | None = None,
    idempotency_key: str | None = None,
    command_id: str | None = None,
) -> CommandRequest:
    body = dict(payload or {})
    return CommandRequest(
        command_id=command_id or f"cmd_{uuid.uuid4().hex[:12]}",
        command_type=command_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        expected_revision=expected_revision,
        idempotency_key=idempotency_key or f"idem_{uuid.uuid4().hex[:12]}",
        execution_mode="dry_run",
        payload=body,
        payload_schema=f"rph.command.{command_type}.v1",
        payload_digest=payload_digest(body),
    )


def run(runtime: ServiceRuntime, command: CommandRequest, *, actor: Actor = HUMAN):
    return execute_command(command, runtime=runtime, actor=actor)


def expect_error(callable_, code: str) -> CommandError:
    with pytest.raises(CommandError) as info:
        callable_()
    assert info.value.code == code, f"expected {code}, got {info.value.code}: {info.value}"
    return info.value


def split_bytes(content: bytes, part_size: int) -> list[bytes]:
    assert part_size > 0
    return [content[index : index + part_size] for index in range(0, len(content), part_size)]


def prepare_payload(
    content: bytes,
    *,
    project_id: str = "p1",
    paper_id: str | None = "paper1",
    kind: str = "source",
    filename: str = "paper.pdf",
    parts: list[bytes] | None = None,
    declared_sha256: str | None = None,
    mime_type: str | None = None,
) -> dict:
    chunks = parts if parts is not None else [content]
    payload: dict = {
        "project_id": project_id,
        "kind": kind,
        "filename": filename,
        "total_bytes": len(content),
        "declared_sha256": declared_sha256 or sha256_hex(content),
        "parts": [
            {"part": index + 1, "bytes": len(chunk), "sha256": sha256_hex(chunk)}
            for index, chunk in enumerate(chunks)
        ],
    }
    if paper_id is not None:
        payload["paper_id"] = paper_id
    if mime_type is not None:
        payload["mime_type"] = mime_type
    return payload


def prepare_upload(
    runtime: ServiceRuntime,
    *,
    upload_id: str,
    payload: dict,
    expected_revision: int = 0,
):
    return run(
        runtime,
        make_command(
            "ingest.prepare",
            "ingest",
            upload_id,
            expected_revision=expected_revision,
            payload=payload,
        ),
    )


def put_parts(runtime: ServiceRuntime, upload_id: str, chunks: list[bytes]) -> None:
    for index, chunk in enumerate(chunks):
        ingest.receive_part(runtime, upload_id, index + 1, chunk)


def verify_upload(runtime: ServiceRuntime, upload_id: str, expected_revision: int):
    return run(
        runtime,
        make_command(
            "ingest.verify", "ingest", upload_id, expected_revision=expected_revision
        ),
    )


def publish_upload(runtime: ServiceRuntime, upload_id: str, expected_revision: int):
    return run(
        runtime,
        make_command(
            "ingest.publish", "ingest", upload_id, expected_revision=expected_revision
        ),
    )


def submit_full_upload(
    runtime: ServiceRuntime,
    *,
    upload_id: str,
    content: bytes,
    part_size: int | None = None,
    **payload_kwargs,
) -> dict:
    chunks = split_bytes(content, part_size) if part_size else [content]
    prepared = prepare_upload(
        runtime, upload_id=upload_id, payload=prepare_payload(content, parts=chunks, **payload_kwargs)
    )
    assert prepared.status == "succeeded"
    assert prepared.result["state"] == "prepared"
    put_parts(runtime, upload_id, chunks)
    verified = verify_upload(runtime, upload_id, expected_revision=prepared.revision)
    assert verified.status == "succeeded"
    assert verified.result["state"] == "verified"
    published = publish_upload(
        runtime, upload_id, expected_revision=verified.revision
    )
    assert published.status == "succeeded"
    assert published.result["state"] == "published"
    return published.result


def content_files(workspace_root: Path) -> list[Path]:
    return sorted(
        path for path in workspace_root.rglob("*") if path.is_file() and path.name != "project.json"
    )


def revisions(runtime: ServiceRuntime, upload_id: str) -> int:
    return runtime.db.current_revision("ingest", upload_id)


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


# --------------------------------------------------------------------------
# happy path: prepared -> verified -> publishing -> published
# --------------------------------------------------------------------------


def test_ingest_moves_through_the_saga_states_and_lands_content_addressed(
    runtime: ServiceRuntime,
) -> None:
    chunks = split_bytes(PDF_BYTES, 16)
    digest = sha256_hex(PDF_BYTES)
    prepared = prepare_upload(
        runtime,
        upload_id="up-saga",
        payload=prepare_payload(PDF_BYTES, parts=chunks),
    )
    assert prepared.status == "succeeded"
    assert prepared.result["state"] == "prepared"
    assert prepared.result["parts"] == {"total": len(chunks), "received": 0, "missing": len(chunks)}
    assert prepared.result["upload_urls"][0]["url"] == "/api/rph/v1/uploads/up-saga/1"
    staging = runtime.config.staging_dir / "up-saga"
    assert staging.is_dir(), "prepare must allocate the private staging directory"

    put_parts(runtime, "up-saga", chunks)
    after_parts = ingest.get_view(runtime, "up-saga")
    assert after_parts["parts"]["received"] == len(chunks)

    verified = verify_upload(runtime, "up-saga", expected_revision=prepared.revision)
    assert verified.result["state"] == "verified"
    assert verified.result["sha256"] == digest
    assert ingest.get_view(runtime, "up-saga")["state"] == "verified"

    published = publish_upload(runtime, "up-saga", expected_revision=verified.revision)
    view = published.result
    assert view["state"] == "published"
    assert view["sha256"] == digest
    assert view["content_path"] == f"workspace/projects/p1/papers/paper1/source/{digest}.pdf"
    object_path = runtime.config.data_root / view["content_path"]
    assert object_path.read_bytes() == PDF_BYTES
    # The private staging directory is removed once the publication committed.
    assert not staging.exists()

    phases = [
        event.payload["phase"]
        for event in _read_ingest_events(runtime, "up-saga")
        if event.event_type == "ingest.phase"
    ]
    assert phases == ["prepared", "verified", "publishing", "published"]
    # The command lifecycle events share the same ``ingest:<upload_id>`` stream.
    lifecycle = [
        event.event_type
        for event in _read_ingest_events(runtime, "up-saga")
        if event.event_type.startswith("command.")
    ]
    assert lifecycle.count("command.succeeded") == 3
    assert revisions(runtime, "up-saga") == 3


def _read_ingest_events(runtime: ServiceRuntime, upload_id: str):
    from rph_service.events import read_events

    return [
        event
        for event in read_events(runtime.db)
        if event.stream == f"ingest:{upload_id}"
    ]


def test_generic_artifact_is_stored_in_the_service_asset_store(
    runtime: ServiceRuntime,
) -> None:
    """Section 8.6: generic artifacts land in ``assets/<sha256>`` (metadata-indexed)."""

    published = submit_full_upload(
        runtime,
        upload_id="up-grid",
        content=GRID_BYTES,
        kind="artifact",
        paper_id=None,
        filename="density.cube",
        mime_type="application/octet-stream",
    )
    digest = sha256_hex(GRID_BYTES)
    assert published["content_path"] == f"assets/{digest}"
    assert published["mime_type"] == "application/octet-stream"
    assert (runtime.config.data_root / published["content_path"]).read_bytes() == GRID_BYTES


# --------------------------------------------------------------------------
# I-1: the same path with new content is a new object
# --------------------------------------------------------------------------


def test_i1_same_path_new_content_yields_a_new_object(runtime: ServiceRuntime) -> None:
    older = b"%PDF-1.4 older paper body\n"
    newer = b"%PDF-1.4 the same file name, different bytes\n"
    first = submit_full_upload(
        runtime, upload_id="up-i1-a", content=older, filename="paper.pdf"
    )
    second = submit_full_upload(
        runtime, upload_id="up-i1-b", content=newer, filename="paper.pdf"
    )
    assert first["content_path"] != second["content_path"]
    assert first["sha256"] == sha256_hex(older)
    assert second["sha256"] == sha256_hex(newer)
    objects = content_files(runtime.config.workspace_root)
    assert len(objects) == 2, objects
    assert {path.read_bytes() for path in objects} == {older, newer}
    listing = ingest.list_views(runtime, paper_id="paper1")
    assert {item["sha256"] for item in listing} == {sha256_hex(older), sha256_hex(newer)}


# --------------------------------------------------------------------------
# I-2: a crash in prepared / publishing does not produce a second object
# --------------------------------------------------------------------------


def test_i2_prepared_crash_and_retry_pubishes_exactly_one_object(tmp_path: Path) -> None:
    data_root = tmp_path / "data-root"
    content = b"%PDF-1.4 prepared crash before verify\n"
    chunks = split_bytes(content, 8)
    runtime = ServiceRuntime.open(ServiceConfig(data_root=data_root))
    try:
        prepared = prepare_upload(
            runtime, upload_id="up-i2", payload=prepare_payload(content, parts=chunks)
        )
        put_parts(runtime, "up-i2", chunks)
        # Simulated crash: the process dies after the parts were staged but
        # before ingest.verify / ingest.publish ran.
    finally:
        runtime.close()

    with ServiceRuntime.open(ServiceConfig(data_root=data_root)) as restarted:
        view = ingest.get_view(restarted, "up-i2")
        assert view["state"] == "prepared"
        assert view["parts"]["received"] == len(chunks)
        assert view["revision"] == prepared.revision
        verified = verify_upload(restarted, "up-i2", expected_revision=view["revision"])
        published = publish_upload(restarted, "up-i2", expected_revision=verified.revision)
        object_path = data_root / published.result["content_path"]
        assert object_path.read_bytes() == content
        # Replaying the whole saga with the same bytes under a new upload id
        # reuses the content-addressed object: no second object (I-2).
        replay = submit_full_upload(restarted, upload_id="up-i2-replay", content=content)
        assert replay["content_path"] == published.result["content_path"]
        assert len(content_files(data_root / "workspace")) == 1


def test_i2_publishing_crash_is_resumed_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data-root"
    content = b"%PDF-1.4 publishing crash window\n"
    runtime = ServiceRuntime.open(ServiceConfig(data_root=data_root))
    try:
        prepared = prepare_upload(
            runtime, upload_id="up-i2b", payload=prepare_payload(content)
        )
        put_parts(runtime, "up-i2b", [content])
        verified = verify_upload(runtime, "up-i2b", expected_revision=prepared.revision)

        original_append = ingest._append_phase

        def crash_on_publication(conn, *, runtime, upload_id, phase, extra=None):
            if phase == "published":
                # Crash between "content written" and "publication transaction
                # committed": the state row stays ``publishing``.
                raise RuntimeError("simulated crash in the publishing window")
            return original_append(
                conn, runtime=runtime, upload_id=upload_id, phase=phase, extra=extra
            )

        monkeypatch.setattr(ingest, "_append_phase", crash_on_publication)
        failed = expect_error(
            lambda: publish_upload(runtime, "up-i2b", expected_revision=verified.revision),
            "internal_error",
        )
        assert "simulated crash" in failed.message
        assert ingest.get_view(runtime, "up-i2b")["state"] == "publishing"
        destinations = content_files(data_root / "workspace")
        assert len(destinations) == 1, "the content-addressed object was already written"
    finally:
        monkeypatch.undo()
        runtime.close()

    with ServiceRuntime.open(ServiceConfig(data_root=data_root)) as restarted:
        assert restarted.recovery is not None
        recovered = restarted.recovery["ingest"]["recovered_ingests"]
        assert [item["upload_id"] for item in recovered] == ["up-i2b"]
        view = ingest.get_view(restarted, "up-i2b")
        assert view["state"] == "published"
        assert len(content_files(data_root / "workspace")) == 1
        # A retry of the publish command is an idempotent success, not a second object.
        retried = publish_upload(restarted, "up-i2b", expected_revision=view["revision"])
        assert retried.status == "succeeded"
        assert retried.result["state"] == "published"
        assert len(content_files(data_root / "workspace")) == 1


# --------------------------------------------------------------------------
# I-3: a part / digest mismatch is never published
# --------------------------------------------------------------------------


def test_i3_part_digest_mismatch_is_refused_and_stays_prepared(
    runtime: ServiceRuntime,
) -> None:
    content = b"%PDF-1.4 two parts to stage\n"
    chunks = split_bytes(content, 10)
    prepared = prepare_upload(
        runtime, upload_id="up-i3", payload=prepare_payload(content, parts=chunks)
    )
    corrupt = bytearray(chunks[0])
    corrupt[0] ^= 0xFF
    error = expect_error(
        lambda: ingest.receive_part(runtime, "up-i3", 1, bytes(corrupt)),
        "part_digest_mismatch",
    )
    assert error.details["part"] == 1
    view = ingest.get_view(runtime, "up-i3")
    assert view["state"] == "prepared"  # not compensated, the client can re-send
    assert view["parts"]["received"] == 0
    staging_parts = runtime.config.staging_dir / "up-i3" / "parts"
    assert sorted(path.name for path in staging_parts.iterdir()) == []
    assert content_files(runtime.config.workspace_root) == []


def test_i3_assembled_digest_mismatch_compensates_and_never_publishes(
    runtime: ServiceRuntime,
) -> None:
    content = b"%PDF-1.4 assembled body\n"
    wrong_declared = sha256_hex(b"%PDF-1.4 a different document\n")
    prepared = prepare_upload(
        runtime,
        upload_id="up-i3b",
        payload=prepare_payload(content, declared_sha256=wrong_declared),
    )
    put_parts(runtime, "up-i3b", [content])
    error = expect_error(
        lambda: verify_upload(runtime, "up-i3b", expected_revision=prepared.revision),
        "digest_mismatch",
    )
    assert error.details["actual_sha256"] == sha256_hex(content)
    view = ingest.get_view(runtime, "up-i3b")
    assert view["state"] == "compensated"
    assert view["error"]["code"] == "digest_mismatch"
    assert content_files(runtime.config.workspace_root) == []
    assert not (runtime.config.staging_dir / "up-i3b").exists()
    expect_error(
        lambda: publish_upload(runtime, "up-i3b", expected_revision=revisions(runtime, "up-i3b")),
        "invalid_transition",
    )


# --------------------------------------------------------------------------
# state-machine / validation edges
# --------------------------------------------------------------------------


def test_prepare_is_idempotent_for_the_same_manifest_and_rejects_reuse(
    runtime: ServiceRuntime,
) -> None:
    payload = prepare_payload(PDF_BYTES)
    first = prepare_upload(runtime, upload_id="up-idem", payload=payload)
    put_parts(runtime, "up-idem", [PDF_BYTES])
    retry = prepare_upload(
        runtime, upload_id="up-idem", payload=payload, expected_revision=first.revision
    )
    assert retry.status == "succeeded"
    assert retry.result["state"] == "prepared"
    assert retry.result["parts"]["received"] == 1  # staged parts are preserved
    conflicting = prepare_payload(b"%PDF-1.4 different bytes\n")
    expect_error(
        lambda: prepare_upload(
            runtime, upload_id="up-idem", payload=conflicting, expected_revision=retry.revision
        ),
        "invalid_payload",
    )


def test_verify_requires_every_part_before_it_advances(runtime: ServiceRuntime) -> None:
    chunks = split_bytes(PDF_BYTES, 25)
    prepared = prepare_upload(
        runtime, upload_id="up-missing", payload=prepare_payload(PDF_BYTES, parts=chunks)
    )
    ingest.receive_part(runtime, "up-missing", 1, chunks[0])
    error = expect_error(
        lambda: verify_upload(runtime, "up-missing", expected_revision=prepared.revision),
        "invalid_payload",
    )
    assert error.details["missing_parts"] == list(range(2, len(chunks) + 1))
    assert ingest.get_view(runtime, "up-missing")["state"] == "prepared"


def test_publish_requires_verify_first(runtime: ServiceRuntime) -> None:
    prepared = prepare_upload(runtime, upload_id="up-order", payload=prepare_payload(PDF_BYTES))
    put_parts(runtime, "up-order", [PDF_BYTES])
    expect_error(
        lambda: publish_upload(runtime, "up-order", expected_revision=prepared.revision),
        "invalid_transition",
    )


def test_expired_prepared_upload_is_compensated_and_staging_removed(
    runtime: ServiceRuntime,
) -> None:
    prepared = prepare_upload(runtime, upload_id="up-expired", payload=prepare_payload(PDF_BYTES))
    put_parts(runtime, "up-expired", [PDF_BYTES])
    assert prepared.revision >= 1
    past = to_iso(utc_now() - timedelta(hours=2))
    with runtime.db.transaction() as conn:
        runtime.db.update_ingest(conn, "up-expired", expires_at=past)
    expired = ingest.cleanup_expired(runtime)
    assert [item["upload_id"] for item in expired] == ["up-expired"]
    view = ingest.get_view(runtime, "up-expired")
    assert view["state"] == "compensated"
    assert view["error"]["code"] == "ingest_expired"
    assert not (runtime.config.staging_dir / "up-expired").exists()


def test_startup_recovery_cleans_expired_prepared_uploads(tmp_path: Path) -> None:
    """Section 10.6: the *startup* recovery path removes stale prepared staging."""

    data_root = tmp_path / "data-root"
    runtime = ServiceRuntime.open(ServiceConfig(data_root=data_root))
    try:
        prepare_upload(runtime, upload_id="up-stale", payload=prepare_payload(PDF_BYTES))
        with runtime.db.transaction() as conn:
            runtime.db.update_ingest(
                conn, "up-stale", expires_at=to_iso(utc_now() - timedelta(hours=1))
            )
    finally:
        runtime.close()
    with ServiceRuntime.open(ServiceConfig(data_root=data_root)) as restarted:
        assert restarted.recovery is not None
        expired = restarted.recovery["ingest"]["expired_uploads"]
        assert [item["upload_id"] for item in expired] == ["up-stale"]
        assert ingest.get_view(restarted, "up-stale")["state"] == "compensated"
        assert not (data_root / "service" / "staging" / "up-stale").exists()


# --------------------------------------------------------------------------
# HTTP surface: part upload route + I-4 metadata-only responses
# --------------------------------------------------------------------------


pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service.api import create_app  # noqa: E402


def login(runtime: ServiceRuntime, client: TestClient) -> None:
    bootstrap = runtime.identity.bootstrap_human()
    response = client.post(
        "/api/rph/v1/session/link", json={"nonce": bootstrap["link"]["nonce"]}
    )
    assert response.status_code == 200, response.text


def test_http_part_upload_route_stages_bytes_and_publishes(
    runtime: ServiceRuntime,
) -> None:
    client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False)
    with client:
        login(runtime, client)
        prepared = client.post(
            "/api/rph/v1/commands",
            json=make_command(
                "ingest.prepare",
                "ingest",
                "up-http",
                payload=prepare_payload(PDF_BYTES),
            ).to_dict(),
        )
        assert prepared.status_code == 200, prepared.text
        value = prepared.json()["value"]
        assert value["result"]["state"] == "prepared"

        staged = client.put(
            "/api/rph/v1/uploads/up-http/1", content=PDF_BYTES
        )
        assert staged.status_code == 200, staged.text
        assert staged.json()["value"]["parts"]["received"] == 1

        bad = client.put("/api/rph/v1/uploads/up-http/1", content=b"not the manifest bytes")
        assert bad.status_code == 400, bad.text
        assert bad.json()["error"]["code"] == "invalid_payload"

        verified = client.post(
            "/api/rph/v1/commands",
            json=make_command(
                "ingest.verify",
                "ingest",
                "up-http",
                expected_revision=value["revision"],
            ).to_dict(),
        )
        assert verified.status_code == 200, verified.text
        published = client.post(
            "/api/rph/v1/commands",
            json=make_command(
                "ingest.publish",
                "ingest",
                "up-http",
                expected_revision=verified.json()["value"]["revision"],
            ).to_dict(),
        )
        assert published.status_code == 200, published.text
        assert published.json()["value"]["result"]["state"] == "published"
        detail = client.get("/api/rph/v1/uploads/up-http")
        assert detail.status_code == 200
        assert detail.json()["value"]["state"] == "published"

        # An unauthenticated client cannot list uploads (same credential rule as
        # every other read/write route).
        client.cookies.clear()
        assert client.get("/api/rph/v1/uploads").status_code == 401


def test_i4_upload_list_and_detail_never_return_artifact_bytes(
    runtime: ServiceRuntime,
) -> None:
    published_pdf = submit_full_upload(
        runtime, upload_id="up-i4-pdf", content=PDF_BYTES, filename="paper.pdf"
    )
    published_png = submit_full_upload(
        runtime,
        upload_id="up-i4-png",
        content=PNG_BYTES,
        kind="crops",
        paper_id="paper1",
        filename="page-1.png",
    )
    published_grid = submit_full_upload(
        runtime,
        upload_id="up-i4-grid",
        content=GRID_BYTES,
        kind="artifact",
        paper_id=None,
        filename="density.cube",
        mime_type="application/octet-stream",
    )
    assert published_pdf["content_path"].endswith(".pdf")
    assert published_png["content_path"].endswith(".png")
    assert published_grid["content_path"].startswith("assets/")
    # Sanity: the bytes really are stored (only the API responses must not carry them).
    assert (runtime.config.data_root / published_pdf["content_path"]).read_bytes() == PDF_BYTES
    assert (runtime.config.data_root / published_grid["content_path"]).read_bytes() == GRID_BYTES

    client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False)
    with client:
        login(runtime, client)
        listing = client.get("/api/rph/v1/uploads")
        assert listing.status_code == 200, listing.text
        assert len(listing.json()["value"]) == 3
        assert len(listing.content) < 16_384, "the metadata list must stay small"
        detail = client.get("/api/rph/v1/uploads/up-i4-grid")
        assert detail.status_code == 200, detail.text

        for response in (listing, detail):
            text = response.text
            for marker in (
                "%PDF",
                GRID_MARKER,
                base64.b64encode(GRID_BYTES).decode("ascii")[:64],
                base64.b64encode(PDF_BYTES).decode("ascii")[:64],
            ):
                assert marker not in text, f"{marker!r} leaked into a metadata response"
            assert "\x00" not in text

        allowed = {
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
            "revision",
            "parts",
            "error",
        }
        item = listing.json()["value"][0]
        assert set(item) <= allowed, set(item) - allowed
        assert set(item["parts"]) == {"total", "received", "missing"}
        # The direct projection (used by non-HTTP consumers) follows the same rule.
        for view in ingest.list_views(runtime):
            assert set(view) <= allowed
            assert view["total_bytes"] == len(
                (runtime.config.data_root / view["content_path"]).read_bytes()
            )
