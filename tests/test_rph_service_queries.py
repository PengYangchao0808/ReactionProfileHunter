"""Read-only query surface: /projects, /projects/{id}, papers, reactions, health.

The service must serve reads without touching the write path, and a project that
does not exist must be a clean ``not_found`` envelope rather than an exception.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service.api import create_app  # noqa: E402
from rph_service.application import CommandRequest, ServiceRuntime  # noqa: E402
from rph_service.config import ServiceConfig  # noqa: E402
from rph_service.identity import Actor  # noqa: E402
from rph_service.util import payload_digest  # noqa: E402

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")


def make_command(command_type: str, aggregate_type: str, aggregate_id: str, *, payload: dict, expected_revision: int = 0) -> CommandRequest:
    return CommandRequest(
        command_id=f"cmd_{uuid.uuid4().hex[:12]}",
        command_type=command_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        expected_revision=expected_revision,
        idempotency_key=f"idem_{uuid.uuid4().hex[:12]}",
        execution_mode="dry_run",
        payload=payload,
        payload_schema=f"rph.command.{command_type}.v1",
        payload_digest=payload_digest(payload),
    )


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


def seed_project(runtime: ServiceRuntime) -> None:
    runtime.execute_command(
        make_command("project.create", "project", "p1", payload={"title": "Project One"}),
        actor=HUMAN,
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


def test_health_is_public_and_reports_the_log_head(client: TestClient, runtime: ServiceRuntime) -> None:
    client.cookies.clear()
    for path in ("/health", "/api/rph/v1/health"):
        response = client.get(path)
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["service"] == "rph-service"
        assert payload["head_seq"] == 0


def test_projects_list_and_detail(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seed_project(runtime)

    listing = client.get("/api/rph/v1/projects")
    assert listing.status_code == 200
    projects = listing.json()["value"]
    assert [project["project_id"] for project in projects] == ["p1"]
    assert projects[0]["title"] == "Project One"
    assert projects[0]["config"]["trusted_reviewers"] == ["human"]

    detail = client.get("/api/rph/v1/projects/p1")
    assert detail.status_code == 200
    value = detail.json()["value"]
    assert value["project_id"] == "p1"
    assert value["paper_count"] == 0
    assert value["config"]["trusted_reviewers"] == ["human"]


def test_unknown_project_is_a_not_found_envelope(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    for path in ("/api/rph/v1/projects/nope", "/api/rph/v1/projects/nope/papers", "/api/rph/v1/projects/nope/reactions"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json()["error"]["code"] == "not_found"


def test_empty_papers_and_reactions_for_a_new_project(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seed_project(runtime)
    papers = client.get("/api/rph/v1/projects/p1/papers")
    assert papers.status_code == 200
    assert papers.json()["value"] == []
    reactions = client.get("/api/rph/v1/projects/p1/reactions")
    assert reactions.status_code == 200
    assert reactions.json()["value"] == []


def test_command_status_poll(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    created = client.post(
        "/api/rph/v1/commands",
        json={
            "command_id": "cmd_poll",
            "command_type": "project.create",
            "aggregate_type": "project",
            "aggregate_id": "p1",
            "expected_revision": 0,
            "idempotency_key": "idem_poll",
            "execution_mode": "dry_run",
            "payload": {"title": "Polled"},
            "payload_schema": "rph.command.project.create.v1",
            "payload_digest": payload_digest({"title": "Polled"}),
        },
    )
    assert created.status_code == 200, created.text
    status = client.get("/api/rph/v1/commands/cmd_poll")
    assert status.status_code == 200
    value = status.json()["value"]
    assert value["status"] == "succeeded"
    assert value["revision"] == 1
    assert value["actor"] == {"actor_id": "human", "kind": "human"}
    assert value["result"]["project"]["title"] == "Polled"

    missing = client.get("/api/rph/v1/commands/cmd_does_not_exist")
    assert missing.status_code == 404


def test_command_list(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seed_project(runtime)
    response = client.get("/api/rph/v1/commands?limit=10")
    assert response.status_code == 200
    operations = response.json()["value"]
    assert len(operations) == 2
    assert {operation["command_type"] for operation in operations} == {
        "project.create",
        "project.configure",
    }
    filtered = client.get("/api/rph/v1/commands?aggregate_id=p1")
    assert len(filtered.json()["value"]) == 2
