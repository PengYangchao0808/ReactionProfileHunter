"""FastAPI application for the RPH local service.

The whole API lives under ``/api/rph/v1`` (section 10.1/10.3):

* ``GET /health`` and ``GET /api/rph/v1/health`` -- unauthenticated liveness;
* session: ``GET /session``, ``POST /session/link`` (one-time human link) and the
  tiny ``GET /link`` landing page that redeems the URL fragment;
* credentials: human-only ``GET/POST /credentials`` and
  ``POST /credentials/{id}/revoke`` (agent tokens are created here and printed
  once);
* ``POST /commands`` -- the **only command write route**; it delegates to
  :func:`rph_service.application.execute_command` (the single write entry of
  rule C1);
* ``GET /commands/{id}`` / ``GET /commands`` -- operation-log polls (an
  asynchronous command returns its outcome through this poll and the SSE log);
* ingest saga (R4-1c, section 10.6): ``GET /uploads`` / ``GET /uploads/{id}``
  (metadata only -- negative case I-4) and ``PUT /uploads/{upload_id}/{part}``,
  which stages raw part bytes in the private ingest area; the three saga steps
  themselves are ``ingest.prepare`` / ``ingest.verify`` / ``ingest.publish``
  commands through the single write route;
* optionally the ACP static build mounted at ``/`` (``[service].static_root``,
  off by default; the API prefix never changes);
* read-only ``/projects`` views;
* authenticated Preparation projections under
  ``GET /projects/{project_id}/papers/{paper_id}/reactions/{reaction_id}/preparation``
  and its ``/depiction/{species_id}`` route for the selected scientific revision;
* read-only run views (R4-1b): ``GET /reactions/{rid}/runs``,
  ``GET /runs/{run_id}``, ``GET /runs/{run_id}/logs/{obligation_id}`` (bounded
  text previews of the attempt directories, never artifact bytes);
* read-only second-layer projections (R4-1d): ``GET /reactions/{rid}/mechanism``,
  ``/structures/{species_id}`` (``?meta=1`` metadata only),
  ``/fields``, ``/descriptors``, ``/attribution`` and ``/energy-profile``, plus
  the literature endpoints ``GET /papers/{id}``, ``/papers/{id}/reactions``,
  ``/papers/{id}/literature-graph``, ``/papers/{id}/pages/{n}.png`` and
  ``GET /assets/{aid}``, and the project-scoped projections
  ``GET /projects/{pid}/chemical-space`` / ``/model`` (R4-1e).  Every JSON
  response carries the shared read-only DTO envelope (``data_source`` /
  ``deferred``) and missing data is a ``not_found`` with a stable ``reason_code``
  -- nothing is fabricated and no artifact bytes are inlined (negative case I-4).
  The page / ``?content=1`` routes are the only binary responses;
* ``POST /reactions/{rid}/claim`` -- the review claim lease of section 10.3,
  submitted as a normal ``literature.claim`` command through the single write
  entry (``execute_command``); the projection fields ``claim_id`` /
  ``claimed_by`` / ``claim_expires_at`` expose the effective lease;
* ``GET /events`` -- Server-Sent Events with ``Last-Event-ID`` continuation and a
  synthetic ``resync`` frame when the client cursor is ahead of the log head.
* ComputePort (runbook T06, additive): ``POST /compute`` with
  ``{"command": "...", "request_id": "...", "payload": {...}}`` and the
  read-only ``GET /compute/capabilities``.  Both answer with the ComputePort
  envelope of :mod:`rph_service.compute_port` (exit classes 0-5 mapped to HTTP
  status by :func:`~rph_service.compute_port.http_status_for`) and go through
  the same public function as the ``rph-compute`` CLI; offline replay and dry
  run only.

Errors use the envelope ``{"ok": false, "error": {"code", "message", ...}}``
(recon section 4).  A body-level ``actor`` is ignored: the subject always comes
from the credential (rule C3).
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Mapping

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from rph_service import SERVICE_VERSION
from rph_service import events as events_module
from rph_service import ingest as ingest_module
from rph_service import literature as literature_module
from rph_service import projections as projections_module
from rph_service.application import CommandRequest, ServiceRuntime
from rph_service.config import ServiceConfig
from rph_service.errors import CommandError, ServiceError, forbidden_actor, invalid_payload
from rph_service.identity import COOKIE_NAME, HUMAN, Actor
from rph_service.preparation import PreparationScope, draw_species, read_projection as preparation_projection
from rph_service.queries import (
    command_status,
    list_operations,
    list_papers,
    list_projects,
    list_reactions,
    project_detail,
    service_info,
)
from rph_service.runs import (
    list_reaction_runs,
    run_detail,
    run_logs,
)

__all__ = ["ClaimBody", "CommandBody", "CredentialBody", "LinkBody", "create_app"]

logger = logging.getLogger(__name__)

API_PREFIX = "/api/rph/v1"


# --------------------------------------------------------------------------
# request bodies (extra fields are ignored: a body `actor` is inert data)
# --------------------------------------------------------------------------


class CommandBody(BaseModel):
    """Wire form of :class:`rph_service.application.CommandRequest`."""

    model_config = ConfigDict(extra="ignore")

    command_id: str
    command_type: str
    aggregate_type: str
    aggregate_id: str
    expected_revision: int
    idempotency_key: str
    execution_mode: str = "dry_run"
    payload: dict[str, Any] = Field(default_factory=dict)
    payload_schema: str | None = None
    payload_digest: str | None = None


class LinkBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    nonce: str


class CredentialBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str = "agent"
    actor_id: str
    display_name: str | None = None


class ClaimBody(BaseModel):
    """Wire form of the ``POST /reactions/{rid}/claim`` command (section 10.3).

    The route derives ``command_type``/``aggregate_type``/``aggregate_id`` from
    the reaction id (canonical ``rx.<project>.<paper>.<run>.<experiment>``); the
    body only carries the still-client-owned command identity.  A body ``actor``
    is ignored (rule C3).
    """

    model_config = ConfigDict(extra="ignore")

    command_id: str
    expected_revision: int
    idempotency_key: str
    execution_mode: str = "dry_run"
    payload: dict[str, Any] = Field(default_factory=dict)


# --------------------------------------------------------------------------
# auth dependencies
# --------------------------------------------------------------------------


def _runtime(request: Request) -> ServiceRuntime:
    return request.app.state.runtime


def require_actor(request: Request) -> Actor:
    """Resolve the credential; the body ``actor`` is never consulted (C3/C-6)."""

    runtime = _runtime(request)
    authorization = request.headers.get("authorization")
    bearer_token: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer_token = authorization.split(" ", 1)[1].strip() or None
    cookie_token = request.cookies.get(COOKIE_NAME)
    return runtime.identity.authenticate(cookie_token=cookie_token, bearer_token=bearer_token)


def require_human(actor: Actor = Depends(require_actor)) -> Actor:
    if actor.kind != HUMAN:
        raise forbidden_actor(
            "this operation is reserved for a human credential",
            actor_id=actor.actor_id,
        )
    return actor


# --------------------------------------------------------------------------
# envelope helpers
# --------------------------------------------------------------------------


def _ok(value: Any) -> dict[str, Any]:
    return {"ok": True, "value": value}


def _error_response(error: ServiceError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content=error.to_envelope())


def _binary_response(data: bytes, meta: Mapping[str, Any]) -> Response:
    """One explicit binary response (source page / display image); never a DTO."""

    headers: dict[str, str] = {
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    etag = meta.get("etag")
    if etag:
        headers["ETag"] = f'"{etag}"'
    for key, header in (
        ("paper_id", "X-RPH-Paper-Id"),
        ("project_id", "X-RPH-Project-Id"),
        ("source_id", "X-RPH-Source-Id"),
        ("page", "X-RPH-Page"),
        ("dpi", "X-RPH-Dpi"),
    ):
        value = meta.get(key)
        if value is not None:
            headers[header] = str(value)
    return Response(
        content=data,
        media_type=str(meta.get("content_type") or "application/octet-stream"),
        headers=headers,
    )


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def _service_error_handler(request: Request, error: ServiceError) -> JSONResponse:  # noqa: ARG001
        return _error_response(error)

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(request: Request, error: RequestValidationError) -> JSONResponse:  # noqa: ARG001
        issues = [
            {
                "loc": [str(part) for part in item.get("loc", ())],
                "message": item.get("msg", ""),
            }
            for item in error.errors()
        ]
        return _error_response(invalid_payload("request body failed validation", issues=issues))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(request: Request, error: StarletteHTTPException) -> JSONResponse:  # noqa: ARG001
        if error.status_code == 404:
            failure = CommandError("not_found", "no such route")
        else:
            failure = CommandError("invalid_payload", str(error.detail), status=error.status_code)
        return _error_response(failure)

    @app.exception_handler(Exception)
    async def _unexpected_error_handler(request: Request, error: Exception) -> JSONResponse:  # noqa: ARG001
        logger.exception("unhandled error in the RPH service API")
        return _error_response(
            CommandError("internal_error", f"{type(error).__name__}: {error}")
        )


# --------------------------------------------------------------------------
# link landing page (kept inline: this slice mounts no frontend yet)
# --------------------------------------------------------------------------

_LINK_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>RPH service login</title></head>
<body style="font-family: system-ui, sans-serif; margin: 3rem auto; max-width: 40rem;">
<h1>RPH local service</h1>
<p id="status">Exchanging the one-time login link ...</p>
<script>
(async () => {
  const status = document.getElementById('status');
  const nonce = decodeURIComponent((location.hash || '').replace(/^#/, ''));
  if (!nonce) { status.textContent = 'This link is missing its one-time nonce.'; return; }
  try {
    const response = await fetch('/api/rph/v1/session/link', {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify({nonce}),
    });
    const body = await response.json();
    if (body.ok) {
      history.replaceState(null, '', location.pathname);
      status.textContent = 'Signed in as ' + body.value.actor.actor_id + '. You can close this page.';
    } else {
      status.textContent = 'Login failed: ' + (body.error && body.error.message ? body.error.message : 'unknown error');
    }
  } catch (error) {
    status.textContent = 'Login failed: ' + error;
  }
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------
# app factory
# --------------------------------------------------------------------------


def create_app(
    *,
    runtime: ServiceRuntime | None = None,
    config: ServiceConfig | None = None,
    config_path: Any = None,
) -> FastAPI:
    """Build the FastAPI app around a :class:`ServiceRuntime`.

    Passing ``runtime`` (the CLI and the tests do) keeps composition explicit;
    without it a runtime is opened here and closed on shutdown.
    """

    owned_runtime = runtime is None
    active_runtime = runtime if runtime is not None else ServiceRuntime.open(
        config, config_path=config_path
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        active_runtime.bus.bind_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            active_runtime.bus.unbind_loop()
            if owned_runtime:
                active_runtime.close()

    app = FastAPI(
        title="RPH local service",
        version=SERVICE_VERSION,
        lifespan=lifespan,
    )
    app.state.runtime = active_runtime
    _install_error_handlers(app)

    # -- health (no credential) -------------------------------------------
    @app.get("/health")
    @app.get(f"{API_PREFIX}/health")
    def health() -> JSONResponse:
        try:
            payload = service_info(active_runtime)
        except Exception as error:  # pragma: no cover - broken database
            return JSONResponse(
                status_code=503,
                content={"status": "error", "detail": f"{type(error).__name__}: {error}"},
            )
        return JSONResponse(status_code=200, content=payload)

    # -- one-time human link landing page ---------------------------------
    @app.get("/link", response_class=HTMLResponse)
    def link_page() -> HTMLResponse:
        return HTMLResponse(_LINK_PAGE)

    # -- session ----------------------------------------------------------
    @app.get(f"{API_PREFIX}/session")
    def current_session(actor: Actor = Depends(require_actor)) -> dict[str, Any]:
        return _ok(actor.to_dict())

    @app.post(f"{API_PREFIX}/session/link")
    def redeem_link(body: LinkBody) -> JSONResponse:
        redeemed = active_runtime.identity.redeem_link(body.nonce)
        response = JSONResponse(
            status_code=200,
            content=_ok(
                {
                    "actor": redeemed["actor"],
                    "expires_at": redeemed["expires_at"],
                }
            ),
        )
        max_age = active_runtime.config.session_ttl_seconds
        response.set_cookie(
            COOKIE_NAME,
            redeemed["session_token"],
            max_age=max_age,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    # -- credentials (human only) -----------------------------------------
    @app.get(f"{API_PREFIX}/credentials")
    def credentials_list(actor: Actor = Depends(require_human)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(active_runtime.identity.list_credentials())

    @app.post(f"{API_PREFIX}/credentials")
    def credentials_create(body: CredentialBody, actor: Actor = Depends(require_human)) -> dict[str, Any]:  # noqa: ARG001
        public, token = active_runtime.identity.create_credential(
            kind=body.kind,
            actor_id=body.actor_id,
            display_name=body.display_name,
        )
        return _ok(
            {
                "credential": public,
                "token": token,
                "note": "this token is displayed once and stored only as sha256",
            }
        )

    @app.post(f"{API_PREFIX}/credentials/{{credential_id}}/revoke")
    def credentials_revoke(credential_id: str, actor: Actor = Depends(require_human)) -> dict[str, Any]:  # noqa: ARG001
        revoked = active_runtime.identity.revoke_credential(credential_id)
        if not revoked:
            raise CommandError("not_found", f"credential {credential_id!r} does not exist or is revoked")
        return _ok({"credential_id": credential_id, "revoked": True})

    # -- commands (the only write route) ----------------------------------
    @app.post(f"{API_PREFIX}/commands")
    def create_command(body: CommandBody, actor: Actor = Depends(require_actor)):
        request = CommandRequest.from_mapping(body.model_dump())
        result = active_runtime.execute_command(request, actor=actor)
        content = _ok(result.to_dict())
        if result.status == "accepted":
            # Section 10.5: long operations return immediately with ``accepted``;
            # 202 tells the client that the outcome arrives through events/polling.
            return JSONResponse(status_code=202, content=content)
        return content

    @app.get(f"{API_PREFIX}/commands")
    def commands_list(
        limit: int = 100,
        aggregate_id: str | None = None,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(list_operations(active_runtime, limit=max(1, min(limit, 500)), aggregate_id=aggregate_id))

    @app.get(f"{API_PREFIX}/commands/{{command_id}}")
    def command_detail(command_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(command_status(active_runtime, command_id))

    # -- ingest saga (section 10.6, R4-1c) --------------------------------
    @app.get(f"{API_PREFIX}/uploads")
    def uploads(
        state: str | None = None,
        project_id: str | None = None,
        paper_id: str | None = None,
        limit: int = 100,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(
            ingest_module.list_views(
                active_runtime,
                state=state,
                project_id=project_id,
                paper_id=paper_id,
                limit=max(1, min(limit, 500)),
            )
        )

    @app.get(f"{API_PREFIX}/uploads/{{upload_id}}")
    def upload(upload_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(ingest_module.get_view(active_runtime, upload_id))

    @app.put(f"{API_PREFIX}/uploads/{{upload_id}}/{{part}}")
    async def upload_part(
        upload_id: str,
        part: int,
        request: Request,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        """Stage one raw part.

        Raw bytes cannot travel through the JSON ``CommandRequest`` envelope, so
        this one route writes the body **only** into the service's private
        ingest staging area (never a research-data path); the publication of the
        staged bytes happens through the ``ingest.publish`` command.  The body is
        read exactly once and the same bytes are hashed and written (I-3).
        """

        declared_length = request.headers.get("content-length")
        if declared_length is not None:
            try:
                length = int(declared_length)
            except ValueError:  # pragma: no cover - malformed client header
                raise invalid_payload("Content-Length must be an integer") from None
            if length > ingest_module.MAX_INGEST_BYTES:
                raise invalid_payload(
                    f"part body exceeds the {ingest_module.MAX_INGEST_BYTES}-byte ingest limit"
                )
        body = await request.body()
        if len(body) > ingest_module.MAX_INGEST_BYTES:
            raise invalid_payload(
                f"part body exceeds the {ingest_module.MAX_INGEST_BYTES}-byte ingest limit"
            )
        return _ok(ingest_module.receive_part(active_runtime, upload_id, part, body))

    # -- read-only project views ------------------------------------------
    @app.get(f"{API_PREFIX}/projects")
    def projects(actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(list_projects(active_runtime))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}")
    def project(project_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(project_detail(active_runtime, project_id))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers")
    def papers(project_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(list_papers(active_runtime, project_id))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/reactions")
    def reactions(project_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(list_reactions(active_runtime, project_id))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/reactions/{{reaction_id}}/preparation")
    def reaction_preparation(
        project_id: str,
        paper_id: str,
        reaction_id: str,
        mode: str = "predict",
        artifact_id: str | None = None,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        scope = PreparationScope.from_payload({
            "project_id": project_id, "paper_id": paper_id, "reaction_id": reaction_id, "mode": mode,
        })
        return _ok(preparation_projection(active_runtime, scope, artifact_id=artifact_id))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/reactions/{{reaction_id}}/preparation/depiction/{{species_id}}")
    def preparation_depiction(
        project_id: str,
        paper_id: str,
        reaction_id: str,
        species_id: str,
        mode: str = "predict",
        artifact_id: str | None = None,
        explicit_hydrogens: bool = False,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        scope = PreparationScope.from_payload({
            "project_id": project_id, "paper_id": paper_id, "reaction_id": reaction_id, "mode": mode,
        })
        return _ok(draw_species(
            active_runtime, scope, species_id, artifact_id=artifact_id, explicit_hydrogens=explicit_hydrogens,
        ))

    # -- read-only project projections (R4-1e): chemical space + ML model ----
    @app.get(f"{API_PREFIX}/projects/{{project_id}}/chemical-space")
    def project_chemical_space(
        project_id: str,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(projections_module.project_chemical_space(active_runtime, project_id))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/model")
    def project_model(
        project_id: str,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(projections_module.project_model(active_runtime, project_id))

    # -- run / log / energy-profile views (second layer, R4-1b) ------------
    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/runs")
    def reaction_runs(
        reaction_id: str,
        limit: int = 100,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(
            list_reaction_runs(active_runtime, reaction_id, limit=max(1, min(limit, 500)))
        )

    @app.get(f"{API_PREFIX}/runs/{{run_id}}")
    def run(run_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        return _ok(run_detail(active_runtime, run_id))

    @app.get(f"{API_PREFIX}/runs/{{run_id}}/logs/{{obligation_id}}")
    def logs(
        run_id: str,
        obligation_id: str,
        preview_bytes: int = 4096,
        max_files: int = 200,
        max_attempts: int = 10,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(
            run_logs(
                active_runtime,
                run_id,
                obligation_id,
                preview_bytes=preview_bytes,
                max_files=max_files,
                max_attempts=max_attempts,
            )
        )

    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/energy-profile")
    def energy(reaction_id: str, actor: Actor = Depends(require_actor)) -> dict[str, Any]:  # noqa: ARG001
        # R4-1d replaced the R4-1b 501 placeholder with the real read-only
        # energy_profile.v1 projection (reaction -> run mapping); missing data is
        # a 404 with a reason_code, never a fabricated profile.
        return _ok(projections_module.reaction_energy_profile(active_runtime, reaction_id))

    # -- read-only second-layer projections (R4-1d) ------------------------
    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/mechanism")
    def reaction_mechanism(
        reaction_id: str,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(projections_module.reaction_mechanism(active_runtime, reaction_id))

    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/structures/{{species_id}}")
    def reaction_structure(
        reaction_id: str,
        species_id: str,
        meta: bool = False,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(
            projections_module.reaction_structure(
                active_runtime, reaction_id, species_id, meta=meta
            )
        )

    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/fields")
    def reaction_fields(
        reaction_id: str,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(projections_module.reaction_fields(active_runtime, reaction_id))

    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/descriptors")
    def reaction_descriptors(
        reaction_id: str,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(projections_module.reaction_descriptors(active_runtime, reaction_id))

    @app.get(f"{API_PREFIX}/reactions/{{reaction_id}}/attribution")
    def reaction_attribution(
        reaction_id: str,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(projections_module.reaction_attribution(active_runtime, reaction_id))

    # -- review claim lease (R4-1e; section 10.3 ``POST /reactions/{rid}/claim``)
    @app.post(f"{API_PREFIX}/reactions/{{reaction_id}}/claim")
    def claim_reaction(
        reaction_id: str,
        body: ClaimBody,
        actor: Actor = Depends(require_actor),
    ) -> dict[str, Any]:
        """Acquire/resume the paper claim lease through the single write entry.

        The route derives the paper aggregate from the canonical reaction id and
        submits a normal ``literature.claim`` command, so operation log, events,
        idempotency and revision CAS all go through ``execute_command`` (rule C1).
        """

        from rph_e.workspace import decode_reaction_id

        try:
            parts = decode_reaction_id(reaction_id)
        except ValueError as error:
            raise invalid_payload(f"reaction_id is not canonical: {error}") from None
        payload = dict(body.payload or {})
        payload.update(
            {
                "project_id": parts["project_id"],
                "paper_id": parts["paper_id"],
                "reaction_id": reaction_id,
            }
        )
        request = CommandRequest.from_mapping(
            {
                "command_id": body.command_id,
                "command_type": "literature.claim",
                "aggregate_type": "paper",
                "aggregate_id": f"{parts['project_id']}/{parts['paper_id']}",
                "expected_revision": body.expected_revision,
                "idempotency_key": body.idempotency_key,
                "execution_mode": body.execution_mode,
                "payload": payload,
                "payload_schema": "rph.command.literature.claim.v1",
            }
        )
        result = active_runtime.execute_command(request, actor=actor)
        return _ok(result.to_dict())

    # -- read-only literature projections (R4-1d / R4-4 view 1) ------------
    @app.get(f"{API_PREFIX}/papers/{{paper_id}}")
    def paper(
        paper_id: str,
        project_id: str | None = None,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(literature_module.get_paper(active_runtime, paper_id, project_id=project_id))

    @app.get(f"{API_PREFIX}/papers/{{paper_id}}/reactions")
    def paper_reactions(
        paper_id: str,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 200,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(
            literature_module.paper_reactions(
                active_runtime,
                paper_id,
                project_id=project_id,
                status=status,
                limit=limit,
            )
        )

    @app.get(f"{API_PREFIX}/papers/{{paper_id}}/literature-graph")
    def paper_literature_graph(
        paper_id: str,
        project_id: str | None = None,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> dict[str, Any]:
        return _ok(
            literature_module.paper_literature_graph(
                active_runtime, paper_id, project_id=project_id
            )
        )

    @app.get(f"{API_PREFIX}/papers/{{paper_id}}/pages/{{page}}.png")
    def paper_page(
        paper_id: str,
        page: int,
        project_id: str | None = None,
        dpi: int = 150,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> Response:
        png, meta = literature_module.paper_page(
            active_runtime, paper_id, page, project_id=project_id, dpi=dpi
        )
        return _binary_response(png, meta)

    @app.get(f"{API_PREFIX}/assets/{{asset_id}}")
    def asset(
        asset_id: str,
        project_id: str | None = None,
        content: bool = False,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> Any:
        payload, meta = literature_module.asset_payload(
            active_runtime, asset_id, project_id=project_id, content=content
        )
        if isinstance(payload, bytes):
            return _binary_response(payload, meta)
        return _ok(payload)

    # -- events (SSE) ------------------------------------------------------
    @app.get(f"{API_PREFIX}/events")
    async def stream_events(
        request: Request,
        stream: str | None = None,
        after_seq: int | None = None,
        follow: bool = True,
        actor: Actor = Depends(require_actor),  # noqa: ARG001
    ) -> StreamingResponse:
        cursor = _resolve_cursor(request, after_seq)
        generator = events_module.sse_stream(
            active_runtime.db,
            active_runtime.bus,
            after_seq=cursor,
            stream=stream,
            follow=follow,
        )
        return StreamingResponse(
            generator,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # -- ComputePort (runbook T06; additive, refactor 2026-12-10b) ---------
    # The six compute commands and the read-only capability registry.  The two
    # routes are registered here -- before the optional static mount, like
    # every route above -- and defined at the end of this module; no existing
    # route, behaviour or import is touched.
    _register_compute_routes(app, active_runtime)

    # -- optional ACP static build (section 10.1 / 10.7) ------------------
    # Configurable and **off by default**: the API prefix is unchanged and
    # ``GET /`` only exists when ``[service].static_root`` points at a real
    # directory.  API routes are registered above, so they always win over the
    # mount; the mount only serves the ACP frontend build and its assets.
    static_root = active_runtime.config.static_root
    if static_root is not None:
        static_dir = Path(static_root)
        if static_dir.is_dir():
            from starlette.staticfiles import StaticFiles

            app.mount(
                "/",
                StaticFiles(directory=str(static_dir), html=True),
                name="acp-static",
            )
        else:  # pragma: no cover - a configuration mistake must be visible
            logger.warning(
                "static_root %s is not a directory; the ACP static build is not mounted",
                static_dir,
            )

    return app


def _resolve_cursor(request: Request, after_seq: int | None) -> int:
    """``Last-Event-ID`` wins over the ``after_seq`` query parameter (recon section 4)."""

    header = request.headers.get("last-event-id")
    if header is not None and header.strip() != "":
        try:
            value = int(header.strip())
        except ValueError:
            raise invalid_payload("Last-Event-ID must be an integer event sequence") from None
        if value < 0:
            raise invalid_payload("Last-Event-ID must be >= 0")
        return value
    if after_seq is None:
        return 0
    if after_seq < 0:
        raise invalid_payload("after_seq must be >= 0")
    return after_seq


# --------------------------------------------------------------------------
# ComputePort (runbook T06; additive section, refactor 2026-12-10b)
#
# One command route plus the read-only capability registry.  Both answer with
# the ComputePort envelope of :mod:`rph_service.compute_port` -- the same
# object the ``rph-compute`` CLI prints -- produced by the same public function
# (:func:`rph_service.compute_port.handle`), so request identity, idempotency
# and the exit classes are identical on both surfaces.  The HTTP status is the
# documented mapping of the exit class (handled -> 200, contract -> 400,
# request conflict -> 409, unauthenticated -> 401, unknown run -> 404, science
# validation failed -> 422, transient -> 503, retired-writer write -> 410).
#
# The body is parsed by the route itself (not by a pydantic model) so that a
# malformed document, a missing credential or an unknown command is reported
# in the ComputePort envelope instead of the generic request-validation error.
# --------------------------------------------------------------------------


def _compute_handle(runtime: ServiceRuntime, document: Any, request: Request) -> dict[str, Any]:
    """Run one ComputePort document in a worker thread (blocking job wait)."""

    from rph_service import compute_port

    return compute_port.handle(
        runtime,
        document,
        # Resolved inside the port so an authentication failure is reported in
        # the same envelope (the body ``actor`` is never consulted, rule C3).
        actor=lambda: require_actor(request),
    )


def _register_compute_routes(app: FastAPI, runtime: ServiceRuntime) -> None:
    from rph_service import compute_port

    @app.get(f"{API_PREFIX}/compute/capabilities")
    async def compute_capabilities(request: Request):
        from starlette.concurrency import run_in_threadpool

        envelope = await run_in_threadpool(
            _compute_handle, runtime, {"command": "capabilities"}, request
        )
        return JSONResponse(status_code=compute_port.http_status_for(envelope), content=envelope)

    @app.post(f"{API_PREFIX}/compute")
    async def compute_command(request: Request):
        """``{"command": "...", "request_id": "...", "payload": {...}, "wait_seconds": n}``.

        ``command`` is one of capabilities / status / collect / submit / resume
        / cancel.  A write command waits up to ``wait_seconds`` (default 30,
        at most 300) for its job and otherwise answers ``pending: true`` with a
        ``poll`` hint (the server keeps running the job; ask ``status``).
        """

        import json

        from starlette.concurrency import run_in_threadpool

        raw = await request.body()
        try:
            document = json.loads(raw) if raw else None
        except ValueError:
            document = None
        envelope = await run_in_threadpool(_compute_handle, runtime, document, request)
        return JSONResponse(status_code=compute_port.http_status_for(envelope), content=envelope)
