"""Versioned event log + SSE (section 10.5, recon section 4).

Covers: backlog replay, ``Last-Event-ID`` continuation taking precedence over the
``after_seq`` query parameter, the synthetic ``resync`` frame when the client
cursor is ahead of the log head, per-stream filtering, authentication, and live
push while ``follow=true``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service import events as events_module  # noqa: E402
from rph_service.api import create_app  # noqa: E402
from rph_service.application import CommandRequest, ServiceRuntime  # noqa: E402
from rph_service.config import ServiceConfig  # noqa: E402
from rph_service.identity import Actor  # noqa: E402
from rph_service.util import payload_digest  # noqa: E402

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")


def make_command(
    command_type: str,
    aggregate_type: str,
    aggregate_id: str,
    *,
    expected_revision: int = 0,
    payload: dict | None = None,
) -> CommandRequest:
    body = dict(payload or {})
    return CommandRequest(
        command_id=f"cmd_{uuid.uuid4().hex[:12]}",
        command_type=command_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        expected_revision=expected_revision,
        idempotency_key=f"idem_{uuid.uuid4().hex[:12]}",
        execution_mode="dry_run",
        payload=body,
        payload_schema=f"rph.command.{command_type}.v1",
        payload_digest=payload_digest(body),
    )


def parse_sse(text: str) -> list[dict]:
    frames: list[dict] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                frames.append(current)
                current = {}
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        current[field.strip()] = value.strip()
    if current:
        frames.append(current)
    return frames


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


@pytest.fixture()
def client(runtime: ServiceRuntime):
    application = create_app(runtime=runtime)
    with TestClient(application, raise_server_exceptions=False) as test_client:
        yield test_client


def login(runtime: ServiceRuntime, client: TestClient) -> None:
    bootstrap = runtime.identity.bootstrap_human()
    response = client.post("/api/rph/v1/session/link", json={"nonce": bootstrap["link"]["nonce"]})
    assert response.status_code == 200, response.text


def seed(runtime: ServiceRuntime) -> list[int]:
    """Two commands on project p1; returns the event sequence so far."""

    runtime.execute_command(
        make_command("project.create", "project", "p1", payload={"title": "One"}), actor=HUMAN
    )
    runtime.execute_command(
        make_command(
            "project.configure",
            "project",
            "p1",
            expected_revision=1,
            payload={"project_id": "p1", "trusted_reviewers": ["human"]},
        ),
        actor=HUMAN,
    )
    return [event.seq for event in events_module.read_events(runtime.db)]


def test_sse_backlog_replay(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seeded = seed(runtime)

    response = client.get("/api/rph/v1/events?follow=false")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = parse_sse(response.text)
    assert frames, response.text

    ids = [int(frame["id"]) for frame in frames]
    assert ids == seeded
    types = [frame["event"] for frame in frames]
    assert types == ["command.accepted", "command.succeeded", "command.accepted", "command.succeeded"]
    payload = json.loads(frames[0]["data"])
    assert payload["stream"] == "project:p1"
    assert payload["actor"] == {"actor_id": "human", "kind": "human"}


def test_last_event_id_continuation_wins_over_query(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seeded = seed(runtime)
    resume_after = seeded[2]

    runtime.execute_command(
        make_command("project.create", "project", "p2", payload={"title": "Two"}), actor=HUMAN
    )

    response = client.get(
        "/api/rph/v1/events?after_seq=0&follow=false",
        headers={"Last-Event-ID": str(resume_after)},
    )
    assert response.status_code == 200
    frames = parse_sse(response.text)
    ids = [int(frame["id"]) for frame in frames]
    assert ids and all(seq > resume_after for seq in ids), ids
    assert any(json.loads(frame["data"])["aggregate"]["id"] == "p2" for frame in frames)


def test_resync_when_cursor_is_ahead_of_head(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seed(runtime)
    head = events_module.head_seq(runtime.db)

    response = client.get(
        "/api/rph/v1/events?follow=false", headers={"Last-Event-ID": str(head + 1000)}
    )
    assert response.status_code == 200
    frames = parse_sse(response.text)
    assert len(frames) == 1
    assert frames[0]["event"] == "resync"
    data = json.loads(frames[0]["data"])
    assert data["head_seq"] == head
    assert data["reason"] == "cursor_ahead_of_head"


def test_invalid_last_event_id_is_rejected(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    response = client.get("/api/rph/v1/events?follow=false", headers={"Last-Event-ID": "abc"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_stream_filter_only_returns_matching_events(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed(runtime)
    runtime.execute_command(
        make_command("project.create", "project", "p2", payload={"title": "Two"}), actor=HUMAN
    )

    response = client.get("/api/rph/v1/events?stream=project:p2&follow=false")
    assert response.status_code == 200
    frames = parse_sse(response.text)
    assert len(frames) == 2
    for frame in frames:
        assert json.loads(frame["data"])["stream"] == "project:p2"


def test_follow_true_pushes_new_events(runtime: ServiceRuntime) -> None:
    """The live pump: a command committed while a follower streams is delivered."""

    async def scenario() -> list[str]:
        loop = asyncio.get_running_loop()
        runtime.bus.bind_loop(loop)
        head = events_module.head_seq(runtime.db)
        frames: list[str] = []
        command_id = f"cmd_live_{uuid.uuid4().hex[:8]}"

        async def listener() -> None:
            generator = events_module.sse_stream(
                runtime.db,
                runtime.bus,
                after_seq=head,
                follow=True,
                keepalive_seconds=0,
                poll_seconds=0.02,
            )
            try:
                async for frame in generator:
                    frames.append(frame)
                    if len(frames) >= 2:
                        break
            finally:
                await generator.aclose()

        async def fire() -> None:
            await asyncio.sleep(0.1)
            command = CommandRequest(
                command_id=command_id,
                command_type="project.create",
                aggregate_type="project",
                aggregate_id="p-live",
                expected_revision=0,
                idempotency_key=f"idem_live_{uuid.uuid4().hex[:8]}",
                execution_mode="dry_run",
                payload={"title": "Live"},
                payload_schema="rph.command.project.create.v1",
                payload_digest=payload_digest({"title": "Live"}),
            )
            runtime.execute_command(command, actor=HUMAN)

        try:
            await asyncio.wait_for(asyncio.gather(listener(), fire()), timeout=10)
        finally:
            runtime.bus.unbind_loop()
        return frames

    frames = asyncio.run(scenario())
    assert len(frames) >= 2, frames
    events_seen = [frame.splitlines()[1] for frame in frames]
    assert "event: command.accepted" in events_seen
    assert "event: command.succeeded" in events_seen


def test_event_documents_are_versioned_records(runtime: ServiceRuntime) -> None:
    seed(runtime)
    records = events_module.read_events(runtime.db)
    assert records
    document = records[0].to_dict()
    assert set(document) >= {
        "event_id",
        "seq",
        "stream",
        "aggregate",
        "event_type",
        "command_id",
        "actor",
        "payload",
        "created_at",
    }
    assert [record.seq for record in records] == sorted(record.seq for record in records)
