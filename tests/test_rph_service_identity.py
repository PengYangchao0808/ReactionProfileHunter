"""Credential identity + negative case C-6 (rule C3).

C-6 assertions (recon section 3):
1. an agent token calling a human-only command -> 403 ``forbidden_actor``;
2. agent token plus a body ``actor`` claiming human -> still 403;
3. an unauthenticated client calling a write command -> 401;
4. a human link used twice -> 401.

Also covered: the server stores only sha256(token), trusted-reviewer gating comes
from the project configuration, and the event actor is the credential actor
(never the body).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service.api import create_app  # noqa: E402
from rph_service.application import CommandRequest, ServiceRuntime  # noqa: E402
from rph_service.config import ServiceConfig  # noqa: E402
from rph_service.identity import Actor  # noqa: E402
from rph_service.util import payload_digest, utc_now  # noqa: E402

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")


def make_body(
    command_type: str,
    aggregate_type: str,
    aggregate_id: str,
    *,
    expected_revision: int = 0,
    payload: dict | None = None,
    **extra,
) -> dict:
    body = dict(payload or {})
    request = {
        "command_id": f"cmd_{uuid.uuid4().hex[:12]}",
        "command_type": command_type,
        "aggregate_type": aggregate_type,
        "aggregate_id": aggregate_id,
        "expected_revision": expected_revision,
        "idempotency_key": f"idem_{uuid.uuid4().hex[:12]}",
        "execution_mode": "dry_run",
        "payload": body,
        "payload_schema": f"rph.command.{command_type}.v1",
        "payload_digest": payload_digest(body),
    }
    request.update(extra)
    return request


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


@pytest.fixture()
def client(runtime: ServiceRuntime):
    application = create_app(runtime=runtime)
    with TestClient(application, raise_server_exceptions=False) as test_client:
        yield test_client


def login_human(runtime: ServiceRuntime, client: TestClient, actor_id: str = "human") -> dict:
    bootstrap = runtime.identity.bootstrap_human(actor_id=actor_id)
    response = client.post(
        "/api/rph/v1/session/link", json={"nonce": bootstrap["link"]["nonce"]}
    )
    assert response.status_code == 200, response.text
    return response.json()["value"]["actor"]


def create_agent(runtime: ServiceRuntime, actor_id: str = "agent-1") -> str:
    _public, token = runtime.identity.create_credential(kind="agent", actor_id=actor_id)
    return token


def verify_body() -> dict:
    return {
        "project_id": "p1",
        "paper_id": "paper1",
        "reaction_id": "rxn1",
        "client_op_id": "op1",
        "claim_id": "clm1",
        "expected_version": 1,
        "operation": {"kind": "verify"},
    }


# --------------------------------------------------------------------------
# credential storage (rule C3: only hashes on disk)
# --------------------------------------------------------------------------


def test_credential_token_is_stored_only_as_hash(runtime: ServiceRuntime) -> None:
    public, token = runtime.identity.create_credential(
        kind="agent", actor_id="agent-1", display_name="Agent One"
    )
    assert len(token) >= 32
    row = runtime.db.query_one(
        "SELECT * FROM credentials WHERE credential_id = ?", (public["credential_id"],)
    )
    assert row["token_sha256"] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token not in str(dict(row))
    listed = runtime.identity.list_credentials()
    assert listed and all("token" not in item for item in listed)
    assert listed[0]["display_name"] == "Agent One"


# --------------------------------------------------------------------------
# C-6 (4): a one-shot link is really single use
# --------------------------------------------------------------------------


def test_one_shot_link_is_single_use(runtime: ServiceRuntime, client: TestClient) -> None:
    bootstrap = runtime.identity.bootstrap_human()
    nonce = bootstrap["link"]["nonce"]

    first = client.post("/api/rph/v1/session/link", json={"nonce": nonce})
    assert first.status_code == 200
    assert "rph_session" in client.cookies

    client.cookies.clear()
    second = client.post("/api/rph/v1/session/link", json={"nonce": nonce})
    assert second.status_code == 401
    assert second.json()["error"]["code"] == "unauthenticated"


def test_link_expiry(runtime: ServiceRuntime) -> None:
    bootstrap = runtime.identity.bootstrap_human()
    nonce = bootstrap["link"]["nonce"]
    later = utc_now() + timedelta(seconds=runtime.config.link_ttl_seconds + 1)
    with pytest.raises(Exception) as info:
        runtime.identity.redeem_link(nonce, now=later)
    assert getattr(info.value, "code", None) == "unauthenticated"


# --------------------------------------------------------------------------
# C-6 (3): no credential -> 401 on every write
# --------------------------------------------------------------------------


def test_anonymous_cannot_write(runtime: ServiceRuntime, client: TestClient) -> None:
    client.cookies.clear()
    response = client.post("/api/rph/v1/commands", json=make_body("project.create", "project", "p1"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    # ... and reads are protected too.
    assert client.get("/api/rph/v1/projects").status_code == 401
    assert client.get("/api/rph/v1/events").status_code == 401


def test_invalid_bearer_token_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/api/rph/v1/commands",
        json=make_body("project.create", "project", "p1"),
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert response.status_code == 401


def test_bogus_session_cookie_is_rejected(client: TestClient) -> None:
    client.cookies.set("rph_session", "bogus-session-token")
    response = client.post("/api/rph/v1/commands", json=make_body("project.create", "project", "p1"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


# --------------------------------------------------------------------------
# C-6 (1) + (2): agent token cannot run a human-only command
# --------------------------------------------------------------------------


def test_agent_cannot_run_human_command(client: TestClient, runtime: ServiceRuntime) -> None:
    token = create_agent(runtime, "agent-1")
    headers = {"Authorization": f"Bearer {token}"}

    first = client.post(
        "/api/rph/v1/commands",
        json=make_body(
            "literature.verify",
            "paper",
            "p1/paper1",
            expected_revision=1,
            payload=verify_body(),
        ),
        headers=headers,
    )
    assert first.status_code == 403
    assert first.json()["error"]["code"] == "forbidden_actor"

    # (2) the same agent claims to be human in the request body: still rejected.
    body = make_body(
        "literature.verify",
        "paper",
        "p1/paper1",
        expected_revision=1,
        payload=verify_body(),
        actor={"actor_id": "human", "kind": "human", "display_name": "not really"},
    )
    second = client.post("/api/rph/v1/commands", json=body, headers=headers)
    assert second.status_code == 403
    assert second.json()["error"]["code"] == "forbidden_actor"

    # mechanism.approve is human-only as well.
    third = client.post(
        "/api/rph/v1/commands",
        json=make_body("mechanism.approve", "reaction", "rxn1"),
        headers=headers,
    )
    assert third.status_code == 403


def test_agent_bearer_can_run_allowed_commands(client: TestClient, runtime: ServiceRuntime) -> None:
    token = create_agent(runtime, "agent-1")
    response = client.post(
        "/api/rph/v1/commands",
        json=make_body("project.create", "project", "p-agent", payload={"title": "By agent"}),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["value"]["status"] == "succeeded"
    assert runtime.workspace.read_project("p-agent")["title"] == "By agent"


def test_agent_cannot_create_credentials(client: TestClient, runtime: ServiceRuntime) -> None:
    token = create_agent(runtime, "agent-1")
    response = client.post(
        "/api/rph/v1/credentials",
        json={"kind": "agent", "actor_id": "escalated"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_actor"


# --------------------------------------------------------------------------
# body actor is ignored: the credential is the only subject
# --------------------------------------------------------------------------


def test_body_actor_is_ignored(runtime: ServiceRuntime, client: TestClient) -> None:
    login_human(runtime, client)
    body = make_body(
        "project.create",
        "project",
        "p1",
        payload={"title": "Mine"},
        actor={"actor_id": "someone-else", "kind": "human", "display_name": "Impostor"},
    )
    response = client.post("/api/rph/v1/commands", json=body)
    assert response.status_code == 200, response.text
    command_id = response.json()["value"]["command_id"]

    event = runtime.db.query_one(
        "SELECT actor_id, actor_kind FROM events WHERE command_id = ? AND event_type = 'command.accepted'",
        (command_id,),
    )
    assert event["actor_id"] == "human"
    assert event["actor_kind"] == "human"


# --------------------------------------------------------------------------
# trusted reviewers come from the project configuration
# --------------------------------------------------------------------------


def test_untrusted_human_cannot_verify(runtime: ServiceRuntime, client: TestClient) -> None:
    login_human(runtime, client)
    created = client.post("/api/rph/v1/commands", json=make_body("project.create", "project", "p1"))
    assert created.status_code == 200

    response = client.post(
        "/api/rph/v1/commands",
        json=make_body(
            "literature.verify",
            "paper",
            "p1/paper1",
            expected_revision=1,
            payload=verify_body(),
        ),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_actor"
    assert "trusted reviewer" in response.json()["error"]["message"]


def test_trusted_reviewer_verify_injects_session_actor(
    runtime: ServiceRuntime, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rph_e.review.commands as review_commands

    captured: dict = {}

    def fake_apply(workspace, command, *, claims, actor):
        captured["workspace"] = workspace
        captured["command"] = command
        captured["actor"] = actor
        return {"event": {"event_id": "evt_trusted", "next_version": 2}, "seq": 11}

    monkeypatch.setattr(review_commands, "apply_review_command", fake_apply)
    login_human(runtime, client)

    created = client.post("/api/rph/v1/commands", json=make_body("project.create", "project", "p1"))
    assert created.status_code == 200
    configured = client.post(
        "/api/rph/v1/commands",
        json=make_body(
            "project.configure",
            "project",
            "p1",
            expected_revision=1,
            payload={"project_id": "p1", "trusted_reviewers": ["human"]},
        ),
    )
    assert configured.status_code == 200, configured.text

    verified = client.post(
        "/api/rph/v1/commands",
        json=make_body(
            "literature.verify",
            "paper",
            "p1/paper1",
            expected_revision=1,
            payload=verify_body(),
        ),
    )
    assert verified.status_code == 200, verified.text
    value = verified.json()["value"]
    assert value["status"] == "succeeded"
    assert value["result"]["event_id"] == "evt_trusted"
    assert captured["actor"] == {"actor_id": "human", "display_name": "human"}
    assert captured["command"]["operation"]["kind"] == "verify"


# --------------------------------------------------------------------------
# credential administration + revocation
# --------------------------------------------------------------------------


def test_human_creates_agent_credential_and_token_is_shown_once(
    runtime: ServiceRuntime, client: TestClient
) -> None:
    login_human(runtime, client)
    response = client.post(
        "/api/rph/v1/credentials", json={"kind": "agent", "actor_id": "agent-2"}
    )
    assert response.status_code == 200, response.text
    payload = response.json()["value"]
    token = payload["token"]
    assert token
    assert payload["credential"]["actor_id"] == "agent-2"

    listing = client.get("/api/rph/v1/credentials")
    assert listing.status_code == 200
    assert all("token" not in item for item in listing.json()["value"])


def test_revoked_credential_is_rejected(
    runtime: ServiceRuntime, client: TestClient
) -> None:
    token = create_agent(runtime, "agent-1")
    headers = {"Authorization": f"Bearer {token}"}
    ok = client.post(
        "/api/rph/v1/commands",
        json=make_body("project.create", "project", "p-before"),
        headers=headers,
    )
    assert ok.status_code == 200

    login_human(runtime, client)
    rows = runtime.identity.list_credentials()
    agent_row = next(row for row in rows if row["kind"] == "agent")
    revoked = client.post(f"/api/rph/v1/credentials/{agent_row['credential_id']}/revoke")
    assert revoked.status_code == 200

    client.cookies.clear()
    blocked = client.post(
        "/api/rph/v1/commands",
        json=make_body("project.create", "project", "p-after"),
        headers=headers,
    )
    assert blocked.status_code == 401


def test_session_cookie_is_http_only_and_same_site_strict(
    runtime: ServiceRuntime, client: TestClient
) -> None:
    bootstrap = runtime.identity.bootstrap_human()
    response = client.post("/api/rph/v1/session/link", json={"nonce": bootstrap["link"]["nonce"]})
    assert response.status_code == 200
    cookie = response.headers.get("set-cookie", "")
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie

    session = client.get("/api/rph/v1/session")
    assert session.status_code == 200
    actor = session.json()["value"]
    assert actor["actor_id"] == "human"
    assert actor["kind"] == "human"
