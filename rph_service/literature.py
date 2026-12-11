"""Read-only literature (RPH-E workspace) projections for the service API (R4-1d).

These helpers back the first-layer literature review workbench (section 10.3,
view 1) and the second-layer structure viewer:

==========================================  ==============================
endpoint                                    source (all read-only)
==========================================  ==============================
``GET /papers/{id}``                        RPH-E workspace projection
``GET /papers/{id}/reactions``              RPH-E committed reactions
``GET /papers/{id}/literature-graph``       ``rph_e.literature_graph`` builder
``GET /papers/{id}/pages/{n}.png``          the attached source PDF (on-demand
                                            rasterisation; PDF bytes are never
                                            returned)
``GET /assets/{aid}``                       RPH-E workspace content store or
                                            the service content-addressed asset
                                            store (metadata by default; display
                                            images only when ``content=1``)
==========================================  ==============================

Hard rules:

* **no writes** -- the module only reads the RPH-E workspace projections, the
  service ingest registry and the content-addressed stores; it opens no write
  transaction and creates no cache file;
* **no bytes in DTOs** -- list/detail responses carry ids, metadata, sha256 and
  size only (negative case I-4, design section 8.6).  The dedicated page route
  returns a PNG image; ``/assets`` returns bytes only for displayable raster
  images when explicitly asked for them;
* **no invented data** -- a missing paper/asset/source is a ``not_found`` error
  with a stable ``reason_code``; reaction fields are projected field-for-field
  from the committed RPH-E projection (no normalisation, no identity merging, no
  energy conversion -- rule K-2 / G-3).
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from rph_service.errors import CommandError, invalid_payload
from rph_service.projections import (
    DTO_VERSION,
    MAX_TEXT,
    READ_ONLY,
    deferred,
    projection_dto,
)

__all__ = [
    "PageOutOfRange",
    "PageRendererUnavailable",
    "asset_payload",
    "get_paper",
    "paper_literature_graph",
    "paper_page",
    "paper_reactions",
    "render_pdf_page",
]

logger = logging.getLogger(__name__)

#: Kept in sync with :data:`rph_service.api.API_PREFIX` (no HTTP import here).
API_PREFIX = "/api/rph/v1"

#: Response caps (metadata projections only; design section 8.6).
MAX_REACTIONS = 500
MAX_PARTICIPANTS = 32
MAX_EVIDENCE = 20
MAX_CROPS = 20
MAX_OUTCOMES = 20
MAX_FLAGS = 50
MAX_QUOTE = 1024
MAX_STRUCTURE_TEXT = 8192
MAX_PAGE_NUMBER = 10000
MAX_INLINE_IMAGE_BYTES = 8 * 1024 * 1024

#: Source kinds preferred when a paper has several attached PDFs.
_SOURCE_KIND_PRIORITY = ("main", "source", "si", "workbook")
#: MIME types whose bytes may be returned by ``GET /assets/{aid}?content=1``.
_INLINE_IMAGE_MIME = frozenset({"image/png", "image/jpeg"})
#: Content suffixes the RPH-E workspace content store recognises.
_WORKSPACE_KINDS = {"source": "pdf", "crops": "png", "baseline": "review-package.json"}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


class PageRendererUnavailable(RuntimeError):
    """No optional PDF rasteriser (pypdfium2 / PyMuPDF) is installed."""


class PageOutOfRange(ValueError):
    """The requested 1-based page is outside the source PDF."""

    def __init__(self, page: int, page_count: int | None = None) -> None:
        super().__init__(f"page {page} is outside the source PDF")
        self.page = page
        self.page_count = page_count


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _safe_segment(value: Any, *, kind: str) -> str:
    """Validate an id that becomes a path component (RPH-E rule set)."""

    from rph_e.workspace.paths import PathEscapeError, safe_segment

    try:
        return safe_segment(value, kind=kind)
    except (PathEscapeError, ValueError) as error:
        raise invalid_payload(f"{kind} is not a portable path segment: {error}") from None


def _relative(runtime: Any, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(runtime.config.data_root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, AttributeError):  # pragma: no cover - Python < 3.9 / races
        return False


def _url(value: Any) -> str:
    return quote(str(value), safe="")


def _url_segment(value: Any) -> str:
    """Quote an id for use inside a URL path (reaction ids contain ``%XX``)."""

    return quote(str(value), safe="%._-:~")


def _clip(value: Any, limit: int = MAX_TEXT) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[:limit]


def _sanitize_bounded(value: Any, *, depth: int = 0, max_items: int = 100) -> Any:
    """Pass an unknown RPH-E value through with size bounds (never a byte field)."""

    if depth > 4:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _clip(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_sanitize_bounded(item, depth=depth + 1, max_items=max_items) for item in list(value)[:max_items]]
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_bounded(item, depth=depth + 1, max_items=max_items)
            for key, item in list(value.items())[:max_items]
        }
    return None


def _workspace(runtime: Any) -> Any:
    return runtime.workspace


def _journal_sha(state: Any) -> str | None:
    lines = getattr(state, "journal_lines", None) or []
    if not lines:
        return None
    return lines[-1].get("line_sha256")


# --------------------------------------------------------------------------
# paper resolution
# --------------------------------------------------------------------------


def _resolve_paper(
    runtime: Any,
    paper_id: str,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Resolve one paper across projects by replaying its RPH-E projection."""

    paper_segment = _safe_segment(paper_id, kind="paper_id")
    workspace = _workspace(runtime)
    if project_id is not None:
        project_segment = _safe_segment(project_id, kind="project_id")
        if workspace.read_project(project_segment) is None:
            raise CommandError(
                "not_found",
                f"project {project_id!r} does not exist",
                details={
                    "reason_code": "project_not_found",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": {"kind": "absent"},
                    "deferred": [],
                },
            )
        state = workspace.paper_state(
            {"project_id": project_segment, "paper_id": paper_segment}
        )
        if state.paper is None:
            raise _paper_not_found(paper_id, project_id=project_segment)
        return {
            "project_id": project_segment,
            "paper": state.paper,
            "state": state,
            "project_ids": [project_segment],
            "ambiguous": False,
        }

    matches: list[tuple[str, Any]] = []
    for project in workspace.list_projects():
        found_project = project.get("project_id")
        if not isinstance(found_project, str) or not found_project:
            continue
        try:
            papers = workspace.list_papers(found_project)
        except Exception:  # pragma: no cover - a corrupt project is surfaced elsewhere
            continue
        for paper in papers:
            if str(paper.get("paper_id") or "") == paper_segment:
                matches.append((found_project, paper))
    if not matches:
        raise _paper_not_found(paper_id, project_id=None)
    matches.sort(key=lambda item: item[0])
    selected_project, paper = matches[0]
    state = workspace.paper_state(
        {"project_id": selected_project, "paper_id": paper_segment}
    )
    resolved_paper = state.paper if state.paper is not None else paper
    return {
        "project_id": selected_project,
        "paper": resolved_paper,
        "state": state,
        "project_ids": sorted({project for project, _ in matches}),
        "ambiguous": len({project for project, _ in matches}) > 1,
    }


def _paper_not_found(paper_id: str, *, project_id: str | None) -> CommandError:
    return CommandError(
        "not_found",
        f"paper {paper_id!r} does not exist"
        + (f" in project {project_id!r}" if project_id else " in any project"),
        details={
            "reason_code": "paper_not_found",
            "dto_version": DTO_VERSION,
            "read_only": READ_ONLY,
            "data_source": {"kind": "workspace_projection", "project_id": project_id}
            if project_id
            else {"kind": "absent"},
            "deferred": [],
            "paper_id": str(paper_id),
        },
    )


def _paper_source(runtime: Any, resolved: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    workspace = _workspace(runtime)
    journal_path = workspace.journal_path(resolved["project_id"], resolved["paper"]["paper_id"])
    source: dict[str, Any] = {
        "kind": "workspace_projection",
        "project_id": resolved["project_id"],
        "paper_id": resolved["paper"]["paper_id"],
        "seq": getattr(resolved["state"], "seq", None),
        "journal_sha256": _journal_sha(resolved["state"]),
        "journal_path": _relative(runtime, journal_path),
    }
    source.update({key: value for key, value in extra.items() if value is not None})
    return source


# --------------------------------------------------------------------------
# paper detail
# --------------------------------------------------------------------------


def _public_source(workspace: Any, project_id: str, paper_id: str, raw: Mapping[str, Any]) -> dict[str, Any]:
    digest = raw.get("sha256")
    digest = digest if isinstance(digest, str) and _SHA256_RE.match(digest) else None
    content_available = False
    content_path: Path | None = None
    if digest:
        try:
            content_path = workspace.content_path(project_id, paper_id, "source", digest)
            content_available = content_path.is_file()
        except (ValueError, OSError):  # pragma: no cover - malformed digest
            content_available = False
    return {
        "source_id": raw.get("source_id"),
        "kind": raw.get("kind"),
        "label": raw.get("label"),
        "sha256": digest,
        "media_id": raw.get("media_id"),
        "page_count": raw.get("page_count"),
        "content_available": bool(content_available),
        "content_kind": "pdf" if digest else None,
        "page_url_template": f"{API_PREFIX}/papers/{_url(paper_id)}/pages/{{page}}.png",
    }


def _public_template(raw: Mapping[str, Any]) -> dict[str, Any]:
    molblock = raw.get("molblock_v3000")
    return {
        "template_id": raw.get("template_id"),
        "revision": raw.get("revision"),
        "scope_label": raw.get("scope_label"),
        "role": raw.get("role"),
        "source_reaction_id": raw.get("source_reaction_id"),
        "source_participant_id": raw.get("source_participant_id"),
        "source_crop_id": raw.get("source_crop_id"),
        "created_by": raw.get("created_by"),
        "created_at": raw.get("created_at"),
        "molblock_available": isinstance(molblock, str) and bool(molblock.strip()),
        "molblock_chars": len(molblock) if isinstance(molblock, str) else 0,
    }


def _paper_claim(runtime: Any, project_id: str, paper_id: str) -> dict[str, Any] | None:
    """The effective RPH-E claim lease of one paper (read-only ``peek``)."""

    try:
        claim = runtime.claims.peek({"project_id": project_id, "paper_id": paper_id})
    except Exception:  # noqa: BLE001 - a claim-store failure must not break reads
        return None
    return dict(claim) if isinstance(claim, Mapping) else None


def _claim_fields(claim: Mapping[str, Any] | None) -> dict[str, Any]:
    """Flat + nested claim fields the ACP review panel reads (null when absent)."""

    if claim is None:
        return {
            "claim": None,
            "claim_id": None,
            "claimed_by": None,
            "claim_expires_at": None,
        }
    return {
        "claim": dict(claim),
        "claim_id": claim.get("claim_id"),
        "claimed_by": claim.get("actor_id"),
        "claim_expires_at": claim.get("expires_at"),
    }


def get_paper(
    runtime: Any,
    paper_id: str,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Read-only paper detail (metadata only; no PDF bytes -- negative case I-4)."""

    resolved = _resolve_paper(runtime, paper_id, project_id)
    paper = resolved["paper"]
    workspace = _workspace(runtime)
    pid = resolved["project_id"]
    paper_segment = str(paper.get("paper_id"))
    sources = [
        _public_source(workspace, pid, paper_segment, item)
        for item in (paper.get("sources") or [])
        if isinstance(item, Mapping)
    ]
    templates = [
        _public_template(item)
        for item in (paper.get("templates") or [])
        if isinstance(item, Mapping)
    ]
    reactions = list(getattr(resolved["state"], "reactions", {}).values())
    status_counts: dict[str, int] = {}
    for reaction in reactions:
        status = str(reaction.get("status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
    deferrals: list[dict[str, Any]] = []
    if not any(source["content_available"] for source in sources):
        deferrals.append(
            deferred(
                "pdf_source",
                "source_pdf_missing",
                "the paper has no readable attached source PDF in the RPH-E content store; "
                "page rendering needs the ingested PDF",
            )
        )
    if templates and all(not item["molblock_available"] for item in templates):
        deferrals.append(
            deferred(
                "template_molblocks",
                "molblock_missing",
                "no template carries an inline molblock",
            )
        )
    value: dict[str, Any] = {
        "paper_id": paper_segment,
        "project_id": pid,
        "schema_version": paper.get("schema_version"),
        "title": paper.get("title"),
        "doi": paper.get("doi"),
        "journal": paper.get("journal"),
        "year": paper.get("year"),
        "corresponding_authors": paper.get("corresponding_authors") or [],
        "sources": sources,
        "templates": templates,
        "reaction_count": len(reactions),
        "reaction_status_counts": dict(sorted(status_counts.items())),
        **_claim_fields(_paper_claim(runtime, pid, paper_segment)),
        "literature_graph": {
            "available": True,
            "endpoint": f"{API_PREFIX}/papers/{_url(paper_segment)}/literature-graph",
        },
        "page_url_template": f"{API_PREFIX}/papers/{_url(paper_segment)}/pages/{{page}}.png",
        "note": (
            "PDF/crop bytes are never embedded in this DTO (I-4); fetch pages via "
            "the page endpoint and crop images via /assets/{sha256}"
        ),
    }
    if resolved["ambiguous"]:
        value["project_ids"] = resolved["project_ids"]
        deferrals.append(
            deferred(
                "project_scope",
                "paper_id_ambiguous",
                "the same paper_id exists in several projects; pass ?project_id= to disambiguate",
                project_ids=resolved["project_ids"],
            )
        )
    return projection_dto(
        value,
        schema=None,
        source=_paper_source(runtime, resolved),
        deferrals=deferrals,
    )


# --------------------------------------------------------------------------
# paper reactions
# --------------------------------------------------------------------------


def _qty(value: Any) -> Any:
    """Project one reported ``Qty`` value verbatim (never converted -- K-2)."""

    if not isinstance(value, Mapping):
        return _sanitize_bounded(value)
    projected = {
        key: value.get(key)
        for key in ("raw", "operator", "value", "range", "unit")
        if key in value
    }
    return projected or _sanitize_bounded(value)


def _observable(node: Any) -> dict[str, Any] | None:
    """Project one RPH-E ``Observable``/``StructureValue`` wrapper."""

    if not isinstance(node, Mapping):
        return None
    value = node.get("value")
    if isinstance(value, Mapping):
        value = _qty(value)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        value = _sanitize_bounded(value)
    elif isinstance(value, str):
        text = _clip(value, MAX_STRUCTURE_TEXT)
        value = text
    projected = {
        "state": node.get("state"),
        "origin": node.get("origin"),
        "value": value,
    }
    evidence_ids = node.get("evidence_ids")
    if isinstance(evidence_ids, Sequence) and not isinstance(evidence_ids, (str, bytes)):
        projected["evidence_ids"] = [str(item) for item in list(evidence_ids)[:MAX_EVIDENCE]]
    return projected


def _participants(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    projected: list[dict[str, Any]] = []
    for item in list(raw)[:MAX_PARTICIPANTS]:
        if not isinstance(item, Mapping):
            continue
        structure = item.get("structure")
        projected.append(
            {
                "participant_id": item.get("participant_id"),
                "role": item.get("role"),
                "label": item.get("label"),
                "structure": _observable(structure) if isinstance(structure, Mapping) else None,
                "equivalents": _observable(item.get("equivalents")),
            }
        )
    return projected


def _conditions(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    projected: dict[str, Any] = {}
    for name, node in list(raw.items())[:20]:
        if not isinstance(node, Mapping):
            continue
        projected[str(name)] = _observable(node)
    return projected


def _outcomes(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    projected: list[dict[str, Any]] = []
    for item in list(raw)[:MAX_OUTCOMES]:
        if not isinstance(item, Mapping):
            continue
        projected.append(
            {
                "outcome_id": item.get("outcome_id"),
                "product_id": item.get("product_id"),
                "role": item.get("role"),
                "yield": _observable(item.get("yield")),
                "selectivity": _observable(item.get("selectivity")),
            }
        )
    return projected


def _evidence(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    projected: list[dict[str, Any]] = []
    for item in list(raw)[:MAX_EVIDENCE]:
        if not isinstance(item, Mapping):
            continue
        projected.append(
            {
                "evidence_id": item.get("evidence_id"),
                "source_id": item.get("source_id"),
                "anchor": _sanitize_bounded(item.get("anchor")),
                "entry_label": item.get("entry_label"),
                "quote": _clip(item.get("quote"), MAX_QUOTE),
            }
        )
    return projected


def _crops(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    projected: list[dict[str, Any]] = []
    for item in list(raw)[:MAX_CROPS]:
        if not isinstance(item, Mapping):
            continue
        digest = item.get("sha256")
        digest = digest if isinstance(digest, str) and _SHA256_RE.match(digest) else None
        entry = {
            "crop_id": item.get("crop_id"),
            "evidence_id": item.get("evidence_id"),
            "source_id": item.get("source_id"),
            "page": item.get("page"),
            "bbox": _sanitize_bounded(item.get("bbox")),
            "media_id": item.get("media_id"),
            "sha256": digest,
            "width_px": item.get("width_px"),
            "height_px": item.get("height_px"),
            "asset_id": digest,
            "asset_url": f"{API_PREFIX}/assets/{_url(digest)}" if digest else None,
            "asset_kind": "image/png" if digest else None,
        }
        projected.append(entry)
    return projected


def _project_reaction(
    reaction: Mapping[str, Any],
    claim: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project one committed RPH-E Reaction without normalising any value."""

    entry: dict[str, Any] = {
        "reaction_id": reaction.get("reaction_id"),
        "paper_id": reaction.get("paper_id"),
        "project_id": reaction.get("project_id"),
        "schema_version": reaction.get("schema_version"),
        "version": reaction.get("version"),
        "entry_label": reaction.get("entry_label"),
        "scheme_label": reaction.get("scheme_label"),
        "template_ref": reaction.get("template_ref"),
        "status": reaction.get("status"),
        **_claim_fields(claim),
        "last_decision": _sanitize_bounded(reaction.get("last_decision")),
        "updated_at": reaction.get("updated_at"),
        "description": _observable(reaction.get("description")),
        "reactants": _participants(reaction.get("reactants")),
        "reagents": _participants(reaction.get("reagents")),
        "products": _participants(reaction.get("products")),
        "conditions": _conditions(reaction.get("conditions")),
        "outcomes": _outcomes(reaction.get("outcomes")),
        "evidence": _evidence(reaction.get("evidence")),
        "source_crops": _crops(reaction.get("source_crops")),
        "auto_flags": _sanitize_bounded(reaction.get("auto_flags"), max_items=MAX_FLAGS),
        "checks": _sanitize_bounded(reaction.get("checks"), max_items=MAX_FLAGS),
        "reaction_url": f"{API_PREFIX}/reactions/{_url_segment(reaction.get('reaction_id'))}",
        "literature_graph_url": f"{API_PREFIX}/papers/{_url(reaction.get('paper_id'))}/literature-graph",
    }
    return entry


def paper_reactions(
    runtime: Any,
    paper_id: str,
    *,
    project_id: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Read-only structured reaction list of one paper (R4-4 review cards)."""

    resolved = _resolve_paper(runtime, paper_id, project_id)
    reactions = list(getattr(resolved["state"], "reactions", {}).values())
    status_counts: dict[str, int] = {}
    for reaction in reactions:
        token = str(reaction.get("status") or "unknown")
        status_counts[token] = status_counts.get(token, 0) + 1
    if status is not None and status not in status_counts and status not in {
        "pending",
        "verified",
        "flagged",
        "rejected",
    }:
        raise invalid_payload(f"unknown reaction status filter {status!r}")
    selected = [
        reaction
        for reaction in reactions
        if status is None or str(reaction.get("status") or "unknown") == status
    ]
    selected.sort(key=lambda item: str(item.get("reaction_id") or ""))
    bounded_limit = max(1, min(int(limit), MAX_REACTIONS))
    claim = _paper_claim(
        runtime, resolved["project_id"], str(resolved["paper"].get("paper_id"))
    )
    items = [_project_reaction(reaction, claim) for reaction in selected[:bounded_limit]]
    deferrals: list[dict[str, Any]] = []
    if len(selected) > len(items):
        deferrals.append(
            deferred(
                "reactions",
                "truncated",
                f"projection shows the first {len(items)} of {len(selected)} reactions; "
                "refine with ?status= or page through the review queue",
                count=len(selected),
            )
        )
    value: dict[str, Any] = {
        "paper_id": str(resolved["paper"].get("paper_id")),
        "project_id": resolved["project_id"],
        "items": items,
        "count": len(selected),
        "total": len(reactions),
        "status_counts": dict(sorted(status_counts.items())),
        "limit": bounded_limit,
        "note": (
            "every reaction field is projected verbatim from the committed RPH-E "
            "projection; conditions/yields stay raw Qty values (no conversion, K-2)"
        ),
    }
    return projection_dto(
        value,
        schema=None,
        source=_paper_source(runtime, resolved),
        deferrals=deferrals,
    )


# --------------------------------------------------------------------------
# paper literature graph (bonus read-only projection of plan section 10.3)
# --------------------------------------------------------------------------


def paper_literature_graph(
    runtime: Any,
    paper_id: str,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Read-only ``literature_graph.v1`` of one paper (RPH-E builder, no writes)."""

    resolved = _resolve_paper(runtime, paper_id, project_id)
    state = resolved["state"]
    created_at = None
    paper = resolved["paper"]
    if isinstance(paper, Mapping):
        created_at = paper.get("updated_at") or paper.get("created_at")
    try:
        from rph_e.literature_graph import (
            SCHEMA_LITERATURE_GRAPH,
            build_literature_graph_from_state,
            literature_graph_digest,
        )

        graph = build_literature_graph_from_state(state, created_at=created_at)
        digest = literature_graph_digest(graph)
    except CommandError:
        raise
    except Exception as error:  # noqa: BLE001 - contract failure must be visible
        raise CommandError(
            "internal_error",
            f"could not build the literature graph of paper {paper_id!r}: "
            f"{type(error).__name__}: {error}",
            details={
                "reason_code": "literature_graph_invalid",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {"kind": "workspace_projection"},
                "deferred": [],
            },
        ) from None
    value: dict[str, Any] = {
        "paper_id": str(paper.get("paper_id")),
        "project_id": resolved["project_id"],
        "graph": graph,
        "graph_digest": digest,
    }
    return projection_dto(
        value,
        schema=str(graph.get("schema_version") or SCHEMA_LITERATURE_GRAPH),
        source=_paper_source(runtime, resolved, schema=SCHEMA_LITERATURE_GRAPH),
        deferrals=[],
    )


# --------------------------------------------------------------------------
# source PDF page rendering (on demand; PDF bytes are never returned)
# --------------------------------------------------------------------------


def _pdf_page_count(pdf: Path) -> int | None:
    """A best-effort page count without a full render (``None`` when unknown)."""

    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]

        document = pdfium.PdfDocument(str(pdf))
        try:
            return len(document)
        finally:
            document.close()
    except Exception:  # noqa: BLE001 - optional renderer, any failure is unknown
        pass
    try:
        import fitz  # type: ignore[import-not-found]  # PyMuPDF

        document = fitz.open(str(pdf))
        try:
            return int(document.page_count)
        finally:
            document.close()
    except Exception:  # noqa: BLE001 - optional renderer, any failure is unknown
        return None


def render_pdf_page(pdf: Path, page: int, *, dpi: int = 150) -> bytes:
    """Render one 1-based PDF page to PNG bytes with an optional local renderer.

    The service must not gain a hard PDF dependency (the RPH venv installs only
    the frozen requirements): this adapter uses ``pypdfium2`` or PyMuPDF when the
    deployment provides one and raises :class:`PageRendererUnavailable` otherwise.
    Nothing is written to disk -- the PNG lives only in the response.
    """

    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise invalid_payload("page must be an integer >= 1")
    if page > MAX_PAGE_NUMBER:
        raise PageOutOfRange(page)
    source = Path(pdf)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]
    except ImportError:
        pdfium = None
    if pdfium is not None:
        document = pdfium.PdfDocument(str(source))
        try:
            page_count = len(document)
            if page > page_count:
                raise PageOutOfRange(page, page_count)
            pdf_page = document[page - 1]
            try:
                bitmap = pdf_page.render(scale=float(dpi) / 72.0)
                image = bitmap.to_pil()
            finally:
                pdf_page.close()
            import io

            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()
        finally:
            document.close()
    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError:
        raise PageRendererUnavailable(
            "no PDF rasteriser is installed (optional: pypdfium2 or PyMuPDF)"
        ) from None
    document = fitz.open(str(source))
    try:
        page_count = int(document.page_count)
        if page > page_count:
            raise PageOutOfRange(page, page_count)
        pdf_page = document.load_page(page - 1)
        pixmap = pdf_page.get_pixmap(dpi=int(dpi))
        return pixmap.tobytes("png")
    finally:
        document.close()


def _primary_source(workspace: Any, project_id: str, paper: Mapping[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Choose the source PDF a page request refers to, plus its content metadata."""

    paper_id = str(paper.get("paper_id"))
    sources = [item for item in (paper.get("sources") or []) if isinstance(item, Mapping)]
    ordered = sorted(
        sources,
        key=lambda item: (
            _SOURCE_KIND_PRIORITY.index(str(item.get("kind")))
            if str(item.get("kind")) in _SOURCE_KIND_PRIORITY
            else len(_SOURCE_KIND_PRIORITY),
            str(item.get("source_id") or ""),
        ),
    )
    for source in ordered:
        digest = source.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.match(digest):
            continue
        path = workspace.content_path(project_id, paper_id, "source", digest)
        if path.is_file():
            return dict(source), {
                "path": path,
                "sha256": digest,
                "source_id": source.get("source_id"),
                "page_count": source.get("page_count"),
            }
    return None, None


def paper_page(
    runtime: Any,
    paper_id: str,
    page: int,
    *,
    project_id: str | None = None,
    dpi: int = 150,
) -> tuple[bytes, dict[str, Any]]:
    """Render one source-PDF page to PNG bytes (the only binary literature route)."""

    if not isinstance(page, int) or isinstance(page, bool) or page < 1:
        raise invalid_payload("page must be an integer >= 1")
    if dpi < 36 or dpi > 400:
        raise invalid_payload("dpi must be inside 36..400")
    resolved = _resolve_paper(runtime, paper_id, project_id)
    workspace = _workspace(runtime)
    paper = resolved["paper"]
    source, content = _primary_source(workspace, resolved["project_id"], paper)
    if source is None or content is None:
        raise CommandError(
            "not_found",
            f"paper {paper_id!r} has no attached source PDF to render",
            details={
                "reason_code": "source_pdf_missing",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {"kind": "workspace_projection"},
                "deferred": [
                    deferred(
                        "pdf_source",
                        "source_pdf_missing",
                        "ingest the source PDF first (ingest.prepare/verify/publish kind='source')",
                    )
                ],
                "paper_id": str(paper_id),
                "sources": [
                    {"source_id": item.get("source_id"), "kind": item.get("kind")}
                    for item in (paper.get("sources") or [])
                    if isinstance(item, Mapping)
                ],
            },
        )
    try:
        png = render_pdf_page(content["path"], page, dpi=dpi)
    except PageRendererUnavailable as error:
        raise CommandError(
            "unsupported",
            "PDF page rasterisation is not available in this build",
            status=501,
            details={
                "reason_code": "page_renderer_unavailable",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {
                    "kind": "workspace_content",
                    "path": _relative(runtime, content["path"]),
                    "sha256": content["sha256"],
                },
                "deferred": [
                    deferred(
                        "paper_pages",
                        "page_renderer_unavailable",
                        str(error),
                        deferred_to="deployment (optional pypdfium2 / PyMuPDF)",
                    )
                ],
                "paper_id": str(paper_id),
                "page": page,
            },
        ) from None
    except PageOutOfRange as error:
        raise CommandError(
            "not_found",
            f"page {page} is outside the source PDF",
            details={
                "reason_code": "page_out_of_range",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {"kind": "workspace_content"},
                "deferred": [],
                "paper_id": str(paper_id),
                "page": page,
                "page_count": error.page_count,
            },
        ) from None
    except FileNotFoundError:
        raise CommandError(
            "not_found",
            "the attached source PDF file is missing",
            details={
                "reason_code": "source_pdf_missing",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {"kind": "workspace_content"},
                "deferred": [],
                "paper_id": str(paper_id),
            },
        ) from None
    except Exception as error:  # noqa: BLE001 - renderer failure is a provider error
        logger.warning("PDF page render failed for %s page %s", paper_id, page, exc_info=True)
        raise CommandError(
            "provider_unavailable",
            f"PDF page rendering failed: {type(error).__name__}: {error}",
            details={
                "reason_code": "page_render_failed",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {"kind": "workspace_content"},
                "deferred": [],
                "paper_id": str(paper_id),
                "page": page,
            },
        ) from None
    meta = {
        "content_type": "image/png",
        "etag": hashlib.sha256(png).hexdigest(),
        "source_id": content.get("source_id"),
        "page": page,
        "dpi": dpi,
        "paper_id": str(paper.get("paper_id")),
        "project_id": resolved["project_id"],
    }
    return png, meta


# --------------------------------------------------------------------------
# child assets (RPH-E content store + service content-addressed asset store)
# --------------------------------------------------------------------------


def _normalise_asset_id(asset_id: str) -> str:
    text = str(asset_id or "").strip()
    for prefix in ("sha256:", "asset:", "crop:", "art:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    if _SHA256_RE.match(text):
        return text
    if _ASSET_ID_RE.match(text):
        return text
    raise invalid_payload(
        "asset_id must be a sha256 digest or a plain upload/asset identifier"
    )


def _workspace_content_for_digest(
    runtime: Any,
    digest: str,
    *,
    project_id: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Locate a content-addressed paper attachment (source/crops/baseline) by digest."""

    workspace = _workspace(runtime)
    try:
        projects = (
            [workspace.read_project(project_id)] if project_id is not None else workspace.list_projects()
        )
    except Exception:  # pragma: no cover - defensive
        projects = []
    for project in projects:
        if not isinstance(project, Mapping):
            continue
        pid = project.get("project_id")
        if not isinstance(pid, str) or not pid:
            continue
        try:
            papers = workspace.list_papers(pid)
        except Exception:  # pragma: no cover - a corrupt project is surfaced elsewhere
            continue
        for paper in papers:
            paper_id = paper.get("paper_id")
            if not isinstance(paper_id, str) or not paper_id:
                continue
            for kind, suffix in _WORKSPACE_KINDS.items():
                try:
                    path = workspace.content_path(pid, paper_id, kind, digest)
                except (ValueError, OSError):  # pragma: no cover - defensive
                    continue
                if not path.is_file():
                    continue
                mime = _IMAGE_SUFFIXES.get(path.suffix.lower())
                if mime is None:
                    mime = {
                        "source": "application/pdf",
                        "crops": "image/png",
                        "baseline": "application/json",
                    }[kind]
                return {
                    "path": path,
                    "mime_type": mime,
                    "kind": kind,
                    "filename": path.name,
                    "project_id": pid,
                    "paper_id": paper_id,
                }, {"kind": "workspace_content", "path": _relative(runtime, path), "sha256": digest}
    return None, None


def _asset_store_for_digest(runtime: Any, digest: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    path = runtime.config.data_root / "assets" / digest
    try:
        if not path.is_file() or not _inside(path, runtime.config.data_root):
            return None, None
        size = path.stat().st_size
    except OSError:  # pragma: no cover - racing deletion
        return None, None
    head = b""
    try:
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError:  # pragma: no cover - unreadable file
        pass
    if head.startswith(b"%PDF"):
        mime = "application/pdf"
    elif head.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif head.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    else:
        mime = "application/octet-stream"
    return {
        "path": path,
        "mime_type": mime,
        "kind": "artifact",
        "filename": digest,
        "project_id": None,
        "paper_id": None,
        "size_bytes": int(size),
    }, {"kind": "content_store", "path": _relative(runtime, path), "sha256": digest}


def _resolve_asset(
    runtime: Any,
    asset_id: str,
    *,
    project_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve one asset id to ``(metadata, data_source)`` without reading bytes."""

    normalised = _normalise_asset_id(asset_id)
    if not _SHA256_RE.match(normalised):
        # A plain upload id: the ingest registry is the authority.
        row = runtime.db.get_ingest(normalised)
        if row is None:
            raise CommandError(
                "not_found",
                f"asset {normalised!r} does not exist",
                details={
                    "reason_code": "asset_not_found",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": {"kind": "absent"},
                    "deferred": [],
                    "asset_id": normalised,
                    "accepted_id_shapes": ["<sha256>", "sha256:<sha256>", "<upload_id>"],
                },
            )
        state = str(row.get("state") or "")
        if state != "published":
            raise CommandError(
                "not_found",
                f"asset {normalised!r} is not published",
                details={
                    "reason_code": "asset_not_published",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": {"kind": "ingest_registry"},
                    "deferred": [],
                    "asset_id": normalised,
                    "state": state,
                },
            )
        relative_path = row.get("content_path")
        if not isinstance(relative_path, str) or not relative_path:
            raise CommandError(
                "internal_error",
                f"upload {normalised!r} is published without a content path",
                details={
                    "reason_code": "invalid_artifact",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": {"kind": "ingest_registry"},
                    "deferred": [],
                },
            )
        path = runtime.config.data_root / relative_path
        if not path.is_file() or not _inside(path, runtime.config.data_root):
            raise CommandError(
                "not_found",
                f"the published content of asset {normalised!r} is missing",
                details={
                    "reason_code": "asset_content_missing",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": {"kind": "ingest_registry"},
                    "deferred": [],
                    "asset_id": normalised,
                },
            )
        metadata: dict[str, Any] = {
            "asset_id": normalised,
            "sha256": row.get("target_digest") or row.get("declared_sha256"),
            "mime_type": row.get("mime_type"),
            "kind": row.get("kind"),
            "filename": row.get("filename"),
            "size_bytes": row.get("total_bytes"),
            "project_id": row.get("project_id"),
            "paper_id": row.get("paper_id"),
            "path": path,
            "source": {"kind": "ingest_registry", "path": relative_path, "sha256": row.get("target_digest")},
        }
        return metadata, dict(metadata["source"])

    if project_id is not None:
        _safe_segment(project_id, kind="project_id")
    found, source = _workspace_content_for_digest(runtime, normalised, project_id=project_id)
    if found is None:
        found, source = _asset_store_for_digest(runtime, normalised)
    if found is None or source is None:
        raise CommandError(
            "not_found",
            f"asset {normalised!r} is not present in the content-addressed stores",
            details={
                "reason_code": "asset_not_found",
                "dto_version": DTO_VERSION,
                "read_only": READ_ONLY,
                "data_source": {"kind": "absent"},
                "deferred": [],
                "asset_id": normalised,
                "accepted_id_shapes": ["<sha256>", "sha256:<sha256>", "<upload_id>"],
            },
        )
    metadata = {"asset_id": normalised, **found}
    return metadata, source


def _asset_metadata_dto(
    runtime: Any,
    metadata: Mapping[str, Any],
    source: Mapping[str, Any],
    *,
    content_served: bool,
    extra_deferrals: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    path = Path(metadata["path"])
    try:
        size = int(metadata.get("size_bytes") or path.stat().st_size)
    except OSError:  # pragma: no cover - racing deletion
        size = None
    mime = str(metadata.get("mime_type") or "")
    inline = mime in _INLINE_IMAGE_MIME
    value: dict[str, Any] = {
        "asset_id": metadata.get("asset_id"),
        "sha256": metadata.get("sha256") or source.get("sha256"),
        "mime_type": mime or None,
        "kind": metadata.get("kind"),
        "filename": metadata.get("filename"),
        "size_bytes": size,
        "project_id": metadata.get("project_id"),
        "paper_id": metadata.get("paper_id"),
        "content_available": True,
        "content_inline_allowed": inline,
        "content_served": bool(content_served),
        "content_url": (
            f"{API_PREFIX}/assets/{_url(metadata.get('asset_id'))}?content=1" if inline else None
        ),
        "page_url_template": (
            f"{API_PREFIX}/papers/{_url(metadata.get('paper_id'))}/pages/{{page}}.png"
            if mime == "application/pdf" and metadata.get("paper_id")
            else None
        ),
        "content": None,
        "note": (
            "metadata only: bytes are streamed only for displayable raster images when "
            "content=1 is requested (negative case I-4)"
        ),
    }
    deferrals = list(extra_deferrals)
    if not inline:
        deferrals.append(
            deferred(
                "asset_content",
                "bytes_not_inlined",
                "PDF / binary / JSON artifacts are never returned inline by this endpoint (I-4); "
                "use the metadata reference (sha256/path) or the specific page endpoint",
            )
        )
    return projection_dto(
        value,
        schema=None,
        source=dict(source),
        deferrals=deferrals,
    )


def asset_payload(
    runtime: Any,
    asset_id: str,
    *,
    project_id: str | None = None,
    content: bool = False,
) -> tuple[dict[str, Any] | bytes, dict[str, Any]]:
    """Serve one asset: JSON metadata DTO by default, display-image bytes on ``content=1``.

    Returns ``(payload, response_meta)``; ``payload`` is either the JSON DTO or the
    raw image bytes.  For non-image content the DTO is returned even when
    ``content=True`` (``content: null`` + ``reason_code: bytes_not_inlined``), so a
    client can never mistake a refused byte stream for a missing asset.
    """

    metadata, source = _resolve_asset(runtime, asset_id, project_id=project_id)
    if content:
        mime = str(metadata.get("mime_type") or "")
        path = Path(metadata["path"])
        if mime not in _INLINE_IMAGE_MIME:
            return _asset_metadata_dto(
                runtime,
                metadata,
                source,
                content_served=False,
            ), {"content_type": "application/json"}
        try:
            size = path.stat().st_size
        except OSError:  # pragma: no cover - racing deletion
            raise CommandError(
                "not_found",
                f"asset {asset_id!r} content is missing",
                details={
                    "reason_code": "asset_content_missing",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": dict(source),
                    "deferred": [],
                },
            ) from None
        if size > MAX_INLINE_IMAGE_BYTES:
            return _asset_metadata_dto(
                runtime,
                metadata,
                source,
                content_served=False,
                extra_deferrals=[
                    deferred(
                        "asset_content",
                        "content_not_inlined",
                        f"image is {size} bytes (limit {MAX_INLINE_IMAGE_BYTES}); "
                        "only its reference is returned (I-4)",
                    )
                ],
            ), {"content_type": "application/json"}
        try:
            data = path.read_bytes()
        except OSError:  # pragma: no cover - racing deletion
            raise CommandError(
                "not_found",
                f"asset {asset_id!r} content is missing",
                details={
                    "reason_code": "asset_content_missing",
                    "dto_version": DTO_VERSION,
                    "read_only": READ_ONLY,
                    "data_source": dict(source),
                    "deferred": [],
                },
            ) from None
        return data, {
            "content_type": mime,
            "etag": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }
    dto = _asset_metadata_dto(runtime, metadata, source, content_served=False)
    return dto, {"content_type": "application/json"}
