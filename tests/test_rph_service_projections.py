"""Read-only ACP projection endpoints (task R4-1d).

Covers the acceptance criteria of the R4-1d card:

* the second-layer reaction-scoped projections ``mechanism`` / ``structures`` /
  ``fields`` / ``descriptors`` / ``attribution`` / ``energy-profile`` (the R4-1b
  501 placeholder is gone) and the first-layer literature endpoints ``papers`` /
  ``papers/{id}/reactions`` / ``papers/{id}/pages/{n}.png`` / ``assets``;
* every JSON response carries the shared read-only DTO envelope
  (``dto_version`` / ``read_only`` / ``data_source`` / ``deferred``);
* missing data is a ``not_found`` **with a stable reason code**, never fabricated;
* large files are never inlined into a JSON DTO (negative case I-4);
* the projections are strictly read-only: no operation/event row, no journal
  write, no computation and no science-package import on the service side.

All fixtures are synthetic (tmp data roots, the V5 planning graph fixture and a
synthetic RPH-E paper); no real ORCA/xTB/CREST binary and no real research data
are used.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service import literature as literature_module  # noqa: E402
from rph_service.api import create_app  # noqa: E402
from rph_service.application import CommandRequest, ServiceRuntime  # noqa: E402
from rph_service.config import ServiceConfig  # noqa: E402
from rph_service.identity import Actor  # noqa: E402
from rph_service.util import payload_digest  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
GRAPH_FIXTURE = REPO_ROOT / "tests" / "v5_fixtures" / "planning" / "synthetic_graph.json"

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")

API = "/api/rph/v1"

#: A tiny but well-formed XYZ block (3 atoms) used as preserved geometry.
XYZ_TEXT = "3\nsynthetic geometry\nC 0.000000 0.000000 0.000000\nO 1.200000 0.000000 0.000000\nH 0.000000 1.000000 0.000000\n"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"synthetic-crop-payload"
_PDF_BYTES = b"%PDF-1.4\n% synthetic source pdf\n%%EOF\n"


def sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------
# fixtures + seeding helpers
# --------------------------------------------------------------------------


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
    response = client.post(f"{API}/session/link", json={"nonce": bootstrap["link"]["nonce"]})
    assert response.status_code == 200, response.text


def load_graph(**overrides: Any) -> dict[str, Any]:
    graph = json.loads(GRAPH_FIXTURE.read_text(encoding="utf-8"))
    graph.update(overrides)
    return graph


def seed_run(
    runtime: ServiceRuntime,
    *,
    run_id: str,
    reaction_id: str | None = None,
    project_id: str | None = None,
    status: str = "complete",
    execution_mode: str = "dry_run",
    summary: dict[str, Any] | None = None,
) -> Path:
    """Insert one runs-registry row and create its run directory."""

    run_dir = runtime.config.runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    with runtime.db.transaction() as conn:
        runtime.db.upsert_run(
            conn,
            run_id=run_id,
            command_id=f"cmd_{run_id}",
            command_type="qc.run",
            execution_mode=execution_mode,
            run_dir=str(run_dir),
            status=status,
            project_id=project_id,
            reaction_id=reaction_id,
            summary_json=json.dumps(summary or {"counts": {"done": 1}}, sort_keys=True),
        )
    return run_dir


def seed_graph(
    run_dir: Path,
    *,
    graph: dict[str, Any] | None = None,
    filename: str = "reaction_graph.v1.json",
) -> dict[str, Any]:
    payload = graph if graph is not None else load_graph(mechanism_review_status="machine_candidate")
    (run_dir / filename).write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return payload


def seed_receipt(run_dir: Path, graph_id: str, *, status: str = "machine_candidate") -> None:
    receipt = {
        "schema_version": "projection_receipt.v1",
        "record_id": f"rec_{graph_id}",
        "research_mode": "explain",
        "input_digest": "a" * 64,
        "reaction_graph_id": graph_id,
        "reaction_graph_content_hash": "b" * 64,
        "reaction_graph_file": "reaction_graph.json",
        "completed_graph_id": graph_id,
        "completed_graph_hash": "b" * 64,
        "validation_report_id": "val_1",
        "validation_graph_id": graph_id,
        "validation_graph_hash": "b" * 64,
        "mechanism_review_status": status,
        "projector": "rph-p",
        "rule_set_version": "rules-v1",
    }
    (run_dir / "projection_receipt.v1.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True), encoding="utf-8"
    )


def seed_species_geometry(
    run_dir: Path,
    *,
    species_id: str = "sp_precursor",
    execution_mode: str = "real",
    write_file: bool = True,
) -> dict[str, Any]:
    """Write a qc_asset.v1 + (optionally) the declared XYZ file for one species."""

    asset_id = f"asset_{species_id}"
    relative = f"assets/{asset_id}/opt.xyz"
    geometry_sha = sha256(XYZ_TEXT.encode("utf-8"))
    asset = {
        "asset_id": asset_id,
        "job_key": f"jk_{species_id}",
        "obligation_id": f"ob_{species_id}",
        "run_id": run_dir.name,
        "species_id": species_id,
        "profile_id": "L2",
        "level": "L2",
        "job_type": "geometry_opt",
        "role": "product",
        "status": "done",
        "attempt": 1,
        "execution_mode": execution_mode,
        "synthetic": execution_mode != "real",
        "geometry_sha256": geometry_sha,
        "files": [
            {
                "artifact_ref": f"{asset_id}:opt.xyz",
                "kind": "opt_xyz",
                "path": relative,
                "sha256": geometry_sha,
                "size_bytes": len(XYZ_TEXT.encode("utf-8")),
                "mime_type": "chemical/x-xyz",
                "role": "optimized",
            }
        ],
        "energy": {"value": -100.0, "unit": "hartree", "kind": "electronic_energy"},
    }
    if write_file:
        target = run_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(XYZ_TEXT.encode("utf-8"))
    (run_dir / "qc_asset.v1.json").write_text(
        json.dumps({"schema_version": "qc_asset.v1", "assets": [asset]}, indent=2),
        encoding="utf-8",
    )
    return asset


def seed_field_manifest(run_dir: Path, *, extra_entry: dict[str, Any] | None = None) -> None:
    entry = {
        "artifact_ref": "art_wavefunction_1",
        "source_asset_id": "asset_sp_precursor",
        "kind": "wavefunction",
        "relative_path": "assets/asset_sp_precursor/output.gbw",
        "sha256": "c" * 64,
        "size_bytes": 12 * 1024 * 1024,
        "mime_type": "application/octet-stream",
        "status": "available",
        "detail_level": "fine",
        "source_execution_mode": "real",
        "integrity_ok": True,
        "permit_kind": "postprocess",
    }
    if extra_entry:
        entry.update(extra_entry)
    payload = {
        "schema_version": "field_asset_manifest.v1",
        "generated_by": "rph_features.fields",
        "entries": [entry],
        "summary": {"entries": 1, "excluded_assets": 0},
    }
    (run_dir / "field_asset_manifest.v1.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )


def seed_descriptor_table(run_dir: Path) -> None:
    payload = {
        "schema_version": "descriptor_table.v1",
        "authority": {
            "source": "features.v1",
            "note": "read-only projection; features.v1.json remains the authority (D-025)",
        },
        "feature_version": "f1.3.0",
        "profile_id": "L2",
        "entities": ["sp_precursor"],
        "columns": ["table", "entity_id", "feature_id", "value", "unit", "status"],
        "entries": [
            {
                "table": "species",
                "entity_id": "sp_precursor",
                "feature_family": "F1",
                "feature_id": "F1.homo",
                "value": -0.25,
                "unit": "hartree",
                "status": "ok",
                "reason": None,
                "execution_mode": "real",
                "derivation": "explain",
            }
        ],
    }
    (run_dir / "descriptor_table.v1.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )


def seed_energy_profile(run_dir: Path, *, graph_id: str = "rg_v5_planning_fixture") -> None:
    point = {
        "pathway_id": "pw_main",
        "step_id": "st_cycle_a",
        "step_index": 0,
        "reactants": ["sp_active", "sp_dipole"],
        "products": ["sp_int"],
        "stoichiometry": True,
        "standard_state": None,
        "delta_e_kcal": -12.5,
        "reactant_energy_hartree": -300.0,
        "product_energy_hartree": -300.02,
        "status": "ok",
        "reason": None,
        "method": "B97-3c",
        "level": "L2",
        "energy_kind": "electronic_energy",
        "reference": "gas",
        "execution_mode": "real",
        "derivation": "explain",
        "source_asset_ids": ["asset_sp_active"],
    }
    payload = {
        "schema_version": "energy_profile.v1",
        "graph_id": graph_id,
        "feature_version": "f1.3.0",
        "reference": {
            "method": "B97-3c",
            "level": "L2",
            "energy_kind": "electronic_energy",
            "reference": "gas",
        },
        "references_seen": ["gas"],
        "derivation": {"research_mode": "explain"},
        "execution_modes": {"real": 2, "dry_run": 0, "skeleton": 0, "unknown": 0},
        "points": [point],
        "pathways": [
            {
                "pathway_id": "pw_main",
                "kind": "main",
                "step_ids": ["st_cycle_a"],
                "status": "ok",
                "reason": None,
                "reference": "gas",
                "relative_energies_kcal": [-12.5],
                "cumulative_energies_kcal": [-12.5],
                "delta_e_kcal": -12.5,
                "standard_state": None,
                "execution_mode": "real",
            }
        ],
        "comparisons": [],
        "deterministic": True,
    }
    (run_dir / "energy_profile.v1.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )


def seed_attribution(run_dir: Path, reaction_id: str) -> None:
    payload = {
        "schema_version": "attribution.v1",
        "reaction_id": reaction_id,
        "predicted_yield": 61.5,
        "residual": -3.2,
        "contributions": [
            {"feature_id": "F1.delta_e", "contribution": 0.42, "direction": "positive"},
            {"feature_id": "F2.conformer_spread", "contribution": -0.11, "direction": "negative"},
        ],
        "note": "exploratory attribution (no scientific verdict)",
    }
    (run_dir / "attribution.v1.json").write_text(
        json.dumps(payload, indent=2), encoding="utf-8"
    )


# -- RPH-E workspace seeding ------------------------------------------------


def seed_paper(
    runtime: ServiceRuntime,
    *,
    project_id: str = "p1",
    paper_id: str = "p05",
    title: str = "Synthetic paper",
    reactions: list[dict[str, Any]] | None = None,
    with_pdf: bool = True,
    with_crop: bool = True,
    pdf_bytes: bytes | None = None,
    crop_bytes: bytes | None = None,
) -> dict[str, Any]:
    from rph_e.workspace import append_transaction

    workspace = runtime.workspace
    workspace.ensure_project(project_id, title="Project One")
    pdf_payload = pdf_bytes if pdf_bytes is not None else _PDF_BYTES
    crop_payload = crop_bytes if crop_bytes is not None else _PNG_BYTES
    pdf_digest = sha256(pdf_payload)
    crop_digest = sha256(crop_payload)
    if with_pdf:
        pdf_path = workspace.content_path(project_id, paper_id, "source", pdf_digest)
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(pdf_payload)
    if with_crop:
        crop_path = workspace.content_path(project_id, paper_id, "crops", crop_digest)
        crop_path.parent.mkdir(parents=True, exist_ok=True)
        crop_path.write_bytes(crop_payload)
    paper = {
        "project_id": project_id,
        "paper_id": paper_id,
        "schema_version": "2.0.0",
        "title": title,
        "doi": None,
        "journal": "Synthetic Journal",
        "year": 2026,
        "corresponding_authors": ["Fixture Author"],
        "sources": [
            {
                "source_id": "src_main",
                "kind": "main",
                "label": "main.pdf",
                "sha256": pdf_digest,
                "media_id": "med_main",
                "page_count": 3,
            }
        ],
        "templates": [
            {
                "template_id": "tpl_1",
                "revision": 1,
                "scope_label": "scheme 1",
                "role": "substrate",
                "source_crop_id": "crop_1",
                "created_by": "human",
                "created_at": "2026-12-05T00:00:00Z",
                "molblock_v3000": "\n     RDKit          2D\n\n  0  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n",
            }
        ],
    }
    candidates = reactions if reactions is not None else [synthetic_reaction(project_id, paper_id, crop_digest)]
    append_transaction(
        workspace,
        {"project_id": project_id, "paper_id": paper_id},
        {
            "kind": "ingest",
            "payload": {
                "import_id": f"imp_{project_id}_{paper_id}",
                "paper": paper,
                "candidates": candidates,
                "package_sha256": "d" * 64,
            },
        },
    )
    return {
        "paper": paper,
        "pdf_digest": pdf_digest,
        "crop_digest": crop_digest,
        "pdf_bytes": pdf_payload,
        "crop_bytes": crop_payload,
        "reaction_ids": [candidate["reaction_id"] for candidate in candidates],
    }


def synthetic_reaction(
    project_id: str,
    paper_id: str,
    crop_digest: str,
    *,
    reaction_id: str | None = None,
    status: str = "verified",
    entry_label: str = "10",
    yield_raw: str = "88%",
    temperature_raw: str = "145",
) -> dict[str, Any]:
    return {
        "project_id": project_id,
        "paper_id": paper_id,
        "reaction_id": reaction_id or f"rx.{project_id}.{paper_id}.exp_{entry_label}",
        "schema_version": "2.0.0",
        "version": 1,
        "entry_label": entry_label,
        "scheme_label": "scheme 1",
        "template_ref": None,
        "legacy": {"experiment_id": f"exp_{entry_label}"},
        "description": {"state": "reported", "value": "verbatim source row", "evidence_ids": ["ev1"], "origin": "experiment"},
        "reactants": [
            {
                "participant_id": "pt_substrate",
                "role": "substrate",
                "label": None,
                "structure": {"state": "reported", "value": "CC=NO", "evidence_ids": ["ev1"], "origin": "experiment"},
                "equivalents": {
                    "state": "reported",
                    "value": {"raw": "1.0", "operator": "=", "value": 1.0, "range": None, "unit": "equiv"},
                    "evidence_ids": ["ev1"],
                    "origin": "experiment",
                },
            }
        ],
        "reagents": [],
        "products": [
            {
                "participant_id": "pt_product",
                "role": "product",
                "label": None,
                "structure": {"state": "reported", "value": "CC1CC(C)ON1", "evidence_ids": ["ev1"], "origin": "experiment"},
                "equivalents": {"state": "not_reported", "value": None, "evidence_ids": [], "origin": "experiment"},
            }
        ],
        "conditions": {
            "temperature": {
                "state": "reported",
                "value": {"raw": temperature_raw, "operator": "=", "value": 145, "range": None, "unit": "C"},
                "evidence_ids": ["ev1"],
                "origin": "experiment",
            },
            "solvents": {
                "state": "reported",
                "value": [{"name": "1,2-Dichlorobenzene", "ratio": None, "volume": None}],
                "evidence_ids": ["ev1"],
                "origin": "experiment",
            },
        },
        "outcomes": [
            {
                "outcome_id": "out_1",
                "product_id": "pt_product",
                "role": "desired",
                "yield": {
                    "state": "reported",
                    "value": {
                        "measure": {"raw": yield_raw, "operator": "=", "value": 88, "range": None, "unit": "%"},
                        "basis": "isolated",
                        "scope": "reported",
                    },
                    "evidence_ids": ["ev1"],
                    "origin": "experiment",
                },
                "selectivity": {"state": "not_reported", "value": None, "evidence_ids": [], "origin": "experiment"},
            }
        ],
        "evidence": [
            {
                "evidence_id": "ev1",
                "source_id": "src_main",
                "anchor": {"kind": "text", "page": 3, "quote_hint": "table 1"},
                "entry_label": entry_label,
                "quote": "A13=\"[doi withheld]\" | yield 88%",
            }
        ],
        "source_crops": [
            {
                "crop_id": "crop_1",
                "evidence_id": "ev1",
                "source_id": "src_main",
                "page": 3,
                "bbox": [0.1, 0.2, 0.5, 0.5],
                "media_id": "med_crop_1",
                "sha256": crop_digest,
                "width_px": 100,
                "height_px": 80,
            }
        ],
        "auto_flags": [],
        "checks": {"balance": {"ok": True}},
        "status": status,
        "last_decision": None,
        "updated_at": "2026-12-05T00:00:00Z",
    }


def count_rows(runtime: ServiceRuntime, table: str) -> int:
    row = runtime.db.query_one(f"SELECT COUNT(*) AS n FROM {table}")
    return int(row["n"]) if row else 0


def endpoints_reaction(reaction_id: str) -> list[str]:
    return [
        f"{API}/reactions/{reaction_id}/mechanism",
        f"{API}/reactions/{reaction_id}/structures/sp_precursor?meta=1",
        f"{API}/reactions/{reaction_id}/structures/sp_precursor",
        f"{API}/reactions/{reaction_id}/fields",
        f"{API}/reactions/{reaction_id}/descriptors",
        f"{API}/reactions/{reaction_id}/attribution",
        f"{API}/reactions/{reaction_id}/energy-profile",
    ]


def endpoints_literature(paper_id: str = "p05") -> list[str]:
    return [
        f"{API}/papers/{paper_id}",
        f"{API}/papers/{paper_id}/reactions",
        f"{API}/papers/{paper_id}/literature-graph",
    ]


# --------------------------------------------------------------------------
# authentication + empty data
# --------------------------------------------------------------------------


def test_projection_endpoints_require_a_credential(client: TestClient) -> None:
    paths = endpoints_reaction("rx1") + endpoints_literature()
    paths += [
        f"{API}/papers/p05/pages/1.png",
        f"{API}/assets/{'a' * 64}",
        f"{API}/projects/p1/chemical-space",
        f"{API}/projects/p1/model",
    ]
    for path in paths:
        response = client.get(path)
        assert response.status_code == 401, (path, response.text)
        assert response.json()["error"]["code"] == "unauthenticated"
    claim = client.post(
        f"{API}/reactions/rx.p1.p05.run1.exp1/claim",
        json={"command_id": "cmd_anon", "expected_revision": 0, "idempotency_key": "idem_anon"},
    )
    assert claim.status_code == 401, claim.text
    assert claim.json()["error"]["code"] == "unauthenticated"


def test_reaction_projections_without_a_run_are_404_with_reason_codes(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    expected = {
        "mechanism": {"no_projected_run"},
        "structures": {"no_projected_run"},
        "fields": {"no_projected_run"},
        "descriptors": {"no_projected_run"},
        "attribution": {"attribution_missing", "no_projected_run"},
        "energy-profile": {"no_projected_run"},
    }
    for path in endpoints_reaction("rx-no-run"):
        response = client.get(path)
        assert response.status_code == 404, (path, response.text)
        error = response.json()["error"]
        suffix = path.rsplit("/", 1)[-1].split("?")[0]
        if "/structures/" in path:
            suffix = "structures"
        assert error["code"] == "not_found"
        assert error["reason_code"] in expected[suffix], (path, error)
        assert error["read_only"] is True
        assert error["dto_version"] == "rph.projection.v1"
        assert error["deferred"], (path, error)


def test_missing_run_artifact_is_404_with_a_reason_code(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_run(runtime, run_id="run-empty", reaction_id="rx-empty")
    expected = {
        "mechanism": "mechanism_graph_missing",
        "fields": "fields_manifest_missing",
        "descriptors": "descriptor_table_missing",
        "energy-profile": "energy_profile_missing",
    }
    for suffix, reason_code in expected.items():
        response = client.get(f"{API}/reactions/rx-empty/{suffix}")
        assert response.status_code == 404, response.text
        error = response.json()["error"]
        assert error["code"] == "not_found"
        assert error["reason_code"] == reason_code
        assert error["runs"][0]["run_id"] == "run-empty"
        assert error["deferred"], suffix


# --------------------------------------------------------------------------
# mechanism
# --------------------------------------------------------------------------


def test_mechanism_projection_from_the_run_artifact(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-mech", reaction_id="rx-mech", project_id="p1")
    graph = seed_graph(run_dir)
    seed_receipt(run_dir, graph["graph_id"])

    response = client.get(f"{API}/reactions/rx-mech/mechanism")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["dto_version"] == "rph.projection.v1"
    assert value["read_only"] is True
    assert value["schema"] == "reaction_graph.v1"
    assert value["graph_id"] == graph["graph_id"]
    assert value["mechanism_review_status"] == "machine_candidate"
    assert {species["species_id"] for species in value["species"]} >= {"sp_precursor", "sp_active"}
    assert value["counts"] == {
        "species": len(graph["species"]),
        "steps": len(graph["steps"]),
        "pathways": len(graph["pathways"]),
    }
    assert [step["step_id"] for step in value["steps"]] == [step["step_id"] for step in graph["steps"]]
    assert value["projection_receipt"]["reaction_graph_id"] == graph["graph_id"]
    assert value["deferred"] == []
    source = value["data_source"]
    assert source["kind"] == "run_artifact"
    assert source["run_id"] == "run-mech"
    assert source["path"] == "runs/run-mech/reaction_graph.v1.json"
    assert source["sha256"] == sha256((run_dir / "reaction_graph.v1.json").read_bytes())
    # A trimmed DTO, not the raw artifact (design section 8.6).
    assert "padding" not in json.dumps(value)


def test_mechanism_prefers_a_legacy_graph_filename(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-legacy-name", reaction_id="rx-legacy-name")
    # The P producer writes ``reaction_graph.json`` (models.FILE_REACTION_GRAPH).
    seed_graph(run_dir, filename="reaction_graph.json")
    response = client.get(f"{API}/reactions/rx-legacy-name/mechanism")
    assert response.status_code == 200, response.text
    assert response.json()["value"]["data_source"]["path"].endswith("reaction_graph.json")


def test_mechanism_falls_back_to_an_older_run_with_the_artifact(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    older = seed_run(runtime, run_id="run-old", reaction_id="rx-multi")
    seed_graph(older)
    seed_run(runtime, run_id="run-new", reaction_id="rx-multi", status="running")
    response = client.get(f"{API}/reactions/rx-multi/mechanism")
    assert response.status_code == 200, response.text
    assert response.json()["value"]["data_source"]["run_id"] == "run-old"


def test_mechanism_invalid_artifact_is_a_visible_internal_error(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-bad-graph", reaction_id="rx-bad-graph")
    (run_dir / "reaction_graph.v1.json").write_text("{not json", encoding="utf-8")
    response = client.get(f"{API}/reactions/rx-bad-graph/mechanism")
    assert response.status_code == 500, response.text
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["reason_code"] == "invalid_artifact"


def test_mechanism_wrong_schema_is_refused(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-wrong-schema", reaction_id="rx-wrong-schema")
    seed_graph(run_dir, graph={"schema_version": "something_else", "graph_id": "g1"})
    response = client.get(f"{API}/reactions/rx-wrong-schema/mechanism")
    assert response.status_code == 500
    assert response.json()["error"]["reason_code"] == "invalid_artifact"


def test_qc_run_persists_the_graph_for_the_projection_endpoints(
    client: TestClient, runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R4-1d integration: a service qc.run records the graph as a run artifact."""

    import time

    import rph_core.v5.planning.api as planning_api

    graph = load_graph()
    obligations = [{"obligation_id": "ob1", "job_type": "geometry_opt", "status": "pending"}]
    monkeypatch.setattr(planning_api, "load_profile", lambda level, config=None: {"level": level})
    monkeypatch.setattr(planning_api, "plan_jobs", lambda call_graph, profile: [dict(item) for item in obligations])
    monkeypatch.setattr(
        planning_api,
        "resolve_resources",
        lambda resources=None, config=None: {"effective_workers": 1, "cores_per_worker": 1},
    )
    monkeypatch.setattr(
        planning_api,
        "run_pending",
        lambda call_obligations, call_resources, **kwargs: {"status": "complete", "counts": {"done": 1}},
    )
    login(runtime, client)
    command = CommandRequest(
        command_id=f"cmd_{uuid.uuid4().hex[:10]}",
        command_type="qc.run",
        aggregate_type="run",
        aggregate_id="run-from-command",
        expected_revision=0,
        idempotency_key=f"idem_{uuid.uuid4().hex[:10]}",
        execution_mode="dry_run",
        payload={
            "graph": graph,
            "profile": "L2",
            "reaction_id": "rx-from-command",
            "project_id": "p1",
            "obligations": obligations,
        },
        payload_schema="rph.command.qc.run.v1",
        payload_digest=payload_digest(
            {
                "graph": graph,
                "profile": "L2",
                "reaction_id": "rx-from-command",
                "project_id": "p1",
                "obligations": obligations,
            }
        ),
    )
    runtime.execute_command(command, actor=HUMAN)
    deadline = time.monotonic() + 30
    row = None
    while time.monotonic() < deadline:
        row = runtime.db.get_operation(command.command_id)
        if row is not None and row["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.02)
    assert row is not None and row["status"] == "succeeded", row
    run_row = runtime.db.get_run("run-from-command")
    assert run_row is not None
    run_dir = Path(run_row["run_dir"])
    assert (run_dir / "reaction_graph.v1.json").is_file()

    response = client.get(f"{API}/reactions/rx-from-command/mechanism")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["graph_id"] == graph["graph_id"]
    assert value["data_source"]["run_id"] == "run-from-command"


# --------------------------------------------------------------------------
# structures
# --------------------------------------------------------------------------


def test_structure_metadata_and_bounded_geometry(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-struct", reaction_id="rx-struct")
    seed_graph(run_dir)
    asset = seed_species_geometry(run_dir, species_id="sp_precursor")

    meta_response = client.get(f"{API}/reactions/rx-struct/structures/sp_precursor?meta=1")
    assert meta_response.status_code == 200, meta_response.text
    meta = meta_response.json()["value"]
    assert meta["meta_only"] is True
    assert meta["identity"]["species_id"] == "sp_precursor"
    assert meta["identity"]["smiles"] == "CC=NO"
    assert meta["identity"]["charge"] == 0
    assert meta["geometry"]["available"] is True
    assert meta["geometry"]["source"] == "asset_file"
    assert meta["geometry"]["sha256"] == asset["geometry_sha256"]
    assert meta["geometry"]["path"] == "runs/run-struct/assets/asset_sp_precursor/opt.xyz"
    assert meta["content"] is None, "meta=1 never inlines geometry text"
    assert meta["geometry"]["content_ref"]["kind"] == "xyz"

    full_response = client.get(f"{API}/reactions/rx-struct/structures/sp_precursor")
    assert full_response.status_code == 200, full_response.text
    full = full_response.json()["value"]
    assert full["meta_only"] is False
    assert full["content"]["format"] == "xyz"
    assert "C 0.000000 0.000000 0.000000" in full["content"]["text"]
    assert full["content"]["sha256"] == sha256(XYZ_TEXT.encode("utf-8"))
    assert full["content"]["truncated"] is False
    assert full["geometry"]["atom_count"] == 3

    # I-4: even the coordinate block is bounded metadata-scale, no binary noise.
    assert b"\x00" not in full_response.content
    assert len(full_response.content) < 200_000
    source = full["data_source"]
    assert source["kind"] == "run_artifact"
    assert source["run_id"] == "run-struct"


def test_structure_dry_run_asset_reports_declaration_only(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-dry", reaction_id="rx-dry")
    seed_graph(run_dir)
    seed_species_geometry(run_dir, execution_mode="dry_run", write_file=False)
    response = client.get(f"{API}/reactions/rx-dry/structures/sp_precursor")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["geometry"]["available"] is False
    assert value["geometry"]["source"] == "declaration_only"
    assert value["content"]["reason_code"] == "geometry_not_preserved"
    reasons = {item["reason_code"] for item in value["deferred"]}
    assert "geometry_not_preserved" in reasons


def test_structure_without_a_graph_never_invents_identity(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-nograph", reaction_id="rx-nograph")
    seed_species_geometry(run_dir, species_id="sp_precursor")
    response = client.get(f"{API}/reactions/rx-nograph/structures/sp_precursor")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["graph_available"] is False
    assert value["identity"]["species_id"] == "sp_precursor"
    assert value["identity"]["smiles"] is None
    assert {item["reason_code"] for item in value["deferred"]} >= {"graph_missing"}


def test_structure_resolves_geometry_from_the_asset_run(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    """A graph and the qc assets may live in different runs of the reaction."""

    login(runtime, client)
    graph_run = seed_run(runtime, run_id="run-graph-only", reaction_id="rx-split")
    seed_graph(graph_run)
    asset_run = seed_run(runtime, run_id="run-assets-only", reaction_id="rx-split")
    seed_species_geometry(asset_run, species_id="sp_precursor")
    response = client.get(f"{API}/reactions/rx-split/structures/sp_precursor")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["geometry"]["available"] is True
    assert value["geometry"]["path"] == "runs/run-assets-only/assets/asset_sp_precursor/opt.xyz"
    assert value["asset_run_id"] == "run-assets-only"
    assert value["data_source"]["run_id"] == "run-graph-only"


def test_structure_unknown_species_is_404(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-unknown-species", reaction_id="rx-unknown-species")
    seed_graph(run_dir)
    response = client.get(f"{API}/reactions/rx-unknown-species/structures/sp_does_not_exist")
    assert response.status_code == 404, response.text
    error = response.json()["error"]
    assert error["reason_code"] == "species_not_found"
    assert "sp_precursor" in error["available_species"]


# --------------------------------------------------------------------------
# fields / descriptors / attribution
# --------------------------------------------------------------------------


def test_fields_projection_returns_a_manifest_without_bytes(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-fields", reaction_id="rx-fields")
    seed_field_manifest(run_dir)
    response = client.get(f"{API}/reactions/rx-fields/fields")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["schema"] == "field_asset_manifest.v1"
    assert value["entry_count"] == 1
    entry = value["entries"][0]
    assert entry["kind"] == "wavefunction"
    assert entry["size_bytes"] == 12 * 1024 * 1024
    assert "content" not in entry, "large artifacts are references only (I-4)"
    assert value["summary"]["entries"] == 1
    assert value["data_source"]["kind"] == "run_artifact"
    assert value["data_source"]["run_id"] == "run-fields"


def test_fields_projection_drops_unknown_bulky_entry_keys(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-fields-bulky", reaction_id="rx-fields-bulky")
    seed_field_manifest(run_dir, extra_entry={"content": "A" * 50_000, "bytes": [1, 2, 3]})
    response = client.get(f"{API}/reactions/rx-fields-bulky/fields")
    assert response.status_code == 200, response.text
    assert "A" * 500 not in response.text
    assert len(response.content) < 100_000


def test_descriptors_projection(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-descriptors", reaction_id="rx-descriptors")
    seed_descriptor_table(run_dir)
    response = client.get(f"{API}/reactions/rx-descriptors/descriptors")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["schema"] == "descriptor_table.v1"
    assert value["feature_version"] == "f1.3.0"
    assert value["entry_count"] == 1
    assert value["entries"][0]["feature_id"] == "F1.homo"
    assert value["entries"][0]["value"] == -0.25
    assert value["data_source"]["run_id"] == "run-descriptors"


def test_descriptors_missing_defer_to_the_producer_command(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_run(runtime, run_id="run-no-descriptors", reaction_id="rx-no-descriptors")
    response = client.get(f"{API}/reactions/rx-no-descriptors/descriptors")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["reason_code"] == "descriptor_table_missing"
    reasons = [item["reason_code"] for item in error["deferred"]]
    assert "table_missing" in reasons


def test_attribution_projection_passes_fields_through(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-attr", reaction_id="rx-attr")
    seed_attribution(run_dir, "rx-attr")
    response = client.get(f"{API}/reactions/rx-attr/attribution")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["reaction_id"] == "rx-attr"
    assert value["attribution_schema"] == "attribution.v1"
    assert value["predicted_yield"] == 61.5
    assert [item["feature_id"] for item in value["contributions"]] == [
        "F1.delta_e",
        "F2.conformer_spread",
    ]
    assert value["data_source"]["kind"] == "run_artifact"
    # The service adds no scientific interpretation (K-2/G-3).
    assert any(item["reason_code"] in ("schema_passthrough", "schema_unversioned") for item in value["deferred"])


def test_attribution_missing_is_404(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seed_run(runtime, run_id="run-no-attr", reaction_id="rx-no-attr")
    response = client.get(f"{API}/reactions/rx-no-attr/attribution")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["reason_code"] == "attribution_missing"
    assert error["deferred"][0]["reason_code"] == "producer_missing"


def test_attribution_from_ml_operation_out_dir(
    client: TestClient, runtime: ServiceRuntime, tmp_path: Path
) -> None:
    """Attribution next to a recorded ml.evaluate output is served (no re-run)."""

    login(runtime, client)
    ml_out = runtime.config.data_root / "ml" / "p1" / "cmd_ml"
    ml_out.mkdir(parents=True)
    seed_attribution(ml_out, "rx-ml-attr")
    with runtime.db.transaction() as conn:
        conn.execute(
            "INSERT INTO operations (command_id, command_type, aggregate_type, aggregate_id,"
            " expected_revision, idempotency_key, payload_schema, payload_digest, execution_mode,"
            " actor_id, actor_kind, status, revision_after, result_json, event_seq, created_at,"
            " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "cmd_ml_attr",
                "ml.evaluate",
                "project",
                "p1",
                0,
                "idem_ml_attr",
                "rph.command.ml.evaluate.v1",
                "e" * 64,
                "dry_run",
                "human",
                "human",
                "succeeded",
                1,
                json.dumps({"out_dir": str(ml_out)}),
                1,
                "2026-12-05T00:00:00Z",
                "2026-12-05T00:00:00Z",
            ),
        )
    response = client.get(f"{API}/reactions/rx-ml-attr/attribution")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["data_source"]["kind"] == "ml_artifact"
    assert value["predicted_yield"] == 61.5


# --------------------------------------------------------------------------
# energy profile (replaces the R4-1b 501 placeholder)
# --------------------------------------------------------------------------


def test_energy_profile_replaces_the_501_placeholder(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-energy", reaction_id="rx-energy", execution_mode="dry_run")
    seed_energy_profile(run_dir)
    response = client.get(f"{API}/reactions/rx-energy/energy-profile")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["schema"] == "energy_profile.v1"
    assert value["graph_id"] == "rg_v5_planning_fixture"
    assert value["counts"] == {"points": 1, "ok_points": 1, "pathways": 1, "comparisons": 0}
    assert value["points"][0]["delta_e_kcal"] == -12.5
    assert value["pathways"][0]["pathway_id"] == "pw_main"
    source = value["data_source"]
    assert source["kind"] == "run_artifact"
    assert source["run_id"] == "run-energy"
    assert source["reaction_to_run"] == {
        "reaction_id": "rx-energy",
        "run_id": "run-energy",
        "execution_mode": "dry_run",
    }
    assert source["path"] == "runs/run-energy/energy_profile.v1.json"


def test_energy_profile_invalid_artifact_is_refused(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-energy-bad", reaction_id="rx-energy-bad")
    (run_dir / "energy_profile.v1.json").write_text(json.dumps({"schema_version": "nope"}), encoding="utf-8")
    response = client.get(f"{API}/reactions/rx-energy-bad/energy-profile")
    assert response.status_code == 500
    assert response.json()["error"]["reason_code"] == "invalid_artifact"


def test_run_outside_the_data_root_is_never_read(
    client: TestClient, runtime: ServiceRuntime, tmp_path: Path
) -> None:
    login(runtime, client)
    outside = tmp_path / "outside-run"
    outside.mkdir()
    seed_graph(outside)
    with runtime.db.transaction() as conn:
        runtime.db.upsert_run(
            conn,
            run_id="run-outside",
            command_id="cmd_outside",
            command_type="qc.run",
            execution_mode="dry_run",
            run_dir=str(outside),
            status="complete",
            reaction_id="rx-outside",
        )
    for suffix in ("mechanism", "energy-profile", "fields", "descriptors"):
        response = client.get(f"{API}/reactions/rx-outside/{suffix}")
        assert response.status_code == 404, (suffix, response.text)
        error = response.json()["error"]
        assert error["reason_code"] in ("mechanism_graph_missing", "energy_profile_missing", "fields_manifest_missing", "descriptor_table_missing")
        assert error["runs"][0]["run_id"] == "run-outside"


# --------------------------------------------------------------------------
# literature: paper / reactions / pages / assets
# --------------------------------------------------------------------------


def test_paper_detail_projection(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    seeded = seed_paper(runtime)
    response = client.get(f"{API}/papers/p05")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["paper_id"] == "p05"
    assert value["project_id"] == "p1"
    assert value["title"] == "Synthetic paper"
    assert value["reaction_count"] == 1
    assert value["reaction_status_counts"] == {"verified": 1}
    source = value["sources"][0]
    assert source["sha256"] == seeded["pdf_digest"]
    assert source["content_available"] is True
    assert source["page_url_template"] == f"{API}/papers/p05/pages/{{page}}.png"
    template = value["templates"][0]
    assert template["molblock_available"] is True
    assert "molblock_v3000" not in template, "molblocks are references, not list payloads"
    assert value["literature_graph"]["available"] is True
    assert value["data_source"]["kind"] == "workspace_projection"
    assert value["data_source"]["project_id"] == "p1"
    # I-4: a paper DTO never carries the PDF bytes.
    assert "%PDF" not in response.text
    assert len(response.content) < 100_000


def test_paper_reactions_are_projected_verbatim(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seeded = seed_paper(runtime)
    response = client.get(f"{API}/papers/p05/reactions")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["count"] == 1
    reaction = value["items"][0]
    assert reaction["reaction_id"] == seeded["reaction_ids"][0]
    assert reaction["status"] == "verified"
    assert reaction["reactants"][0]["structure"]["value"] == "CC=NO"
    assert reaction["conditions"]["temperature"]["value"]["raw"] == "145"
    assert reaction["conditions"]["temperature"]["value"]["unit"] == "C"
    assert reaction["outcomes"][0]["yield"]["value"]["measure"]["raw"] == "88%"
    assert reaction["outcomes"][0]["yield"]["value"]["measure"]["value"] == 88
    assert reaction["claim"] is None
    assert reaction["claim_id"] is None
    assert reaction["claimed_by"] is None
    assert reaction["claim_expires_at"] is None
    crop = reaction["source_crops"][0]
    assert crop["sha256"] == seeded["crop_digest"]
    assert crop["asset_url"] == f"{API}/assets/{seeded['crop_digest']}"
    assert reaction["evidence"][0]["quote"].startswith("A13=")
    assert reaction["reaction_url"].startswith(f"{API}/reactions/")
    # no energy conversion / normalisation / identity merging (K-2)
    assert "%PDF" not in response.text
    assert len(response.content) < 100_000


def test_paper_reactions_status_filter(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    crop = "0" * 64
    verified = synthetic_reaction("p1", "p05", crop, reaction_id="rx.p1.p05.verified", entry_label="1")
    pending = synthetic_reaction(
        "p1", "p05", crop, reaction_id="rx.p1.p05.pending", entry_label="2", status="pending"
    )
    seed_paper(runtime, reactions=[verified, pending])
    login(runtime, client)
    filtered = client.get(f"{API}/papers/p05/reactions?status=pending")
    assert filtered.status_code == 200, filtered.text
    assert [item["reaction_id"] for item in filtered.json()["value"]["items"]] == ["rx.p1.p05.pending"]
    unknown = client.get(f"{API}/papers/p05/reactions?status=nonsense")
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "invalid_payload"


def test_paper_unknown_and_ambiguous_ids(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    missing = client.get(f"{API}/papers/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["reason_code"] == "paper_not_found"

    seed_paper(runtime, project_id="p1", paper_id="shared")
    seed_paper(runtime, project_id="p2", paper_id="shared")
    ambiguous = client.get(f"{API}/papers/shared")
    assert ambiguous.status_code == 200, ambiguous.text
    value = ambiguous.json()["value"]
    assert value["project_ids"] == ["p1", "p2"]
    assert value["deferred"][0]["reason_code"] == "paper_id_ambiguous"
    scoped = client.get(f"{API}/papers/shared?project_id=p2")
    assert scoped.status_code == 200, scoped.text
    assert scoped.json()["value"]["project_id"] == "p2"
    unknown_project = client.get(f"{API}/papers/shared?project_id=nope")
    assert unknown_project.status_code == 404
    assert unknown_project.json()["error"]["reason_code"] == "project_not_found"


def test_paper_page_renders_a_png_on_demand(
    client: TestClient, runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    png = b"\x89PNG\r\n\x1a\npage-one"
    calls: list[tuple[Path, int]] = []

    def fake_render(pdf: Path, page: int, *, dpi: int = 150) -> bytes:
        calls.append((Path(pdf), int(page)))
        return png

    monkeypatch.setattr(literature_module, "render_pdf_page", fake_render)
    response = client.get(f"{API}/papers/p05/pages/1.png")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("image/png")
    assert response.headers["etag"] == f'"{sha256(png)}"'
    assert response.headers["x-rph-page"] == "1"
    assert response.headers["x-rph-source-id"] == "src_main"
    assert response.content == png
    assert calls and calls[0][1] == 1
    assert "application/pdf" not in response.headers["content-type"]


def test_paper_page_reports_a_missing_renderer(
    client: TestClient, runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(runtime, client)
    seed_paper(runtime)

    def unavailable(pdf: Path, page: int, *, dpi: int = 150) -> bytes:  # noqa: ARG001
        raise literature_module.PageRendererUnavailable("no PDF rasteriser installed")

    monkeypatch.setattr(literature_module, "render_pdf_page", unavailable)
    response = client.get(f"{API}/papers/p05/pages/1.png")
    assert response.status_code == 501, response.text
    error = response.json()["error"]
    assert error["code"] == "unsupported"
    assert error["reason_code"] == "page_renderer_unavailable"
    assert error["deferred"], "a missing renderer is an explicit deferral"
    assert b"%PDF" not in response.content


def test_paper_page_reports_an_out_of_range_page(
    client: TestClient, runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    login(runtime, client)
    seed_paper(runtime)

    def out_of_range(pdf: Path, page: int, *, dpi: int = 150) -> bytes:  # noqa: ARG001
        raise literature_module.PageOutOfRange(page, 3)

    monkeypatch.setattr(literature_module, "render_pdf_page", out_of_range)
    response = client.get(f"{API}/papers/p05/pages/9.png")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["reason_code"] == "page_out_of_range"
    assert error["page_count"] == 3


def test_paper_page_requires_a_source_pdf(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime, with_pdf=False, with_crop=False)
    response = client.get(f"{API}/papers/p05/pages/1.png")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["reason_code"] == "source_pdf_missing"

    invalid_page = client.get(f"{API}/papers/p05/pages/zero.png")
    assert invalid_page.status_code == 400
    assert invalid_page.json()["error"]["code"] == "invalid_payload"


def test_assets_metadata_and_display_content(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seeded = seed_paper(runtime)
    crop_digest = seeded["crop_digest"]

    meta_response = client.get(f"{API}/assets/{crop_digest}")
    assert meta_response.status_code == 200, meta_response.text
    meta = meta_response.json()["value"]
    assert meta["asset_id"] == crop_digest
    assert meta["mime_type"] == "image/png"
    assert meta["content_available"] is True
    assert meta["content_inline_allowed"] is True
    assert meta["content_served"] is False
    assert meta["content"] is None, "metadata responses never inline bytes (I-4)"
    assert meta["sha256"] == crop_digest
    assert "%PDF" not in meta_response.text

    content_response = client.get(f"{API}/assets/{crop_digest}?content=1")
    assert content_response.status_code == 200, content_response.text
    assert content_response.headers["content-type"].startswith("image/png")
    assert content_response.content == _PNG_BYTES
    assert content_response.headers["etag"] == f'"{sha256(_PNG_BYTES)}"'

    # A PDF is never streamed inline (I-4): metadata with a reason code instead.
    pdf_response = client.get(f"{API}/assets/{seeded['pdf_digest']}?content=1")
    assert pdf_response.status_code == 200, pdf_response.text
    pdf_value = pdf_response.json()["value"]
    assert pdf_value["content"] is None
    assert pdf_value["content_served"] is False
    assert "bytes_not_inlined" in {item["reason_code"] for item in pdf_value["deferred"]}
    assert b"%PDF" not in pdf_response.content


def test_assets_unknown_and_unsafe_ids(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    missing = client.get(f"{API}/assets/{'f' * 64}")
    assert missing.status_code == 404
    assert missing.json()["error"]["reason_code"] == "asset_not_found"
    unsafe = client.get(f"{API}/assets/{'a' * 300}")
    assert unsafe.status_code == 400
    assert unsafe.json()["error"]["code"] == "invalid_payload"


def test_assets_from_the_published_ingest_registry(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    payload = b"\x89PNG\r\n\x1a\npublished-artifact"
    digest = sha256(payload)
    asset_dir = runtime.config.data_root / "assets"
    asset_dir.mkdir(parents=True, exist_ok=True)
    (asset_dir / digest).write_bytes(payload)
    with runtime.db.transaction() as conn:
        runtime.db.insert_ingest(
            conn,
            {
                "upload_id": "upl_png_1",
                "project_id": "p1",
                "paper_id": None,
                "kind": "artifact",
                "mime_type": "image/png",
                "filename": "panel.png",
                "total_bytes": len(payload),
                "declared_sha256": digest,
                "part_count": 1,
                "parts_json": "[]",
                "state": "published",
                "staging_dir": str(runtime.config.staging_dir / "upl_png_1"),
                "target_digest": digest,
                "content_path": f"assets/{digest}",
                "created_at": "2026-12-05T00:00:00Z",
                "expires_at": "2026-12-06T00:00:00Z",
                "updated_at": "2026-12-05T00:00:00Z",
                "published_at": "2026-12-05T00:00:00Z",
            },
        )
    meta = client.get(f"{API}/assets/upl_png_1")
    assert meta.status_code == 200, meta.text
    value = meta.json()["value"]
    assert value["asset_id"] == "upl_png_1"
    assert value["project_id"] == "p1"
    assert value["filename"] == "panel.png"
    assert value["content_inline_allowed"] is True
    assert value["data_source"]["kind"] == "ingest_registry"
    content = client.get(f"{API}/assets/upl_png_1?content=1")
    assert content.status_code == 200
    assert content.content == payload


def test_literature_graph_projection(client: TestClient, runtime: ServiceRuntime) -> None:
    login(runtime, client)
    crop = "0" * 64
    verified = synthetic_reaction("p1", "p05", crop, reaction_id="rx.p1.p05.verified", entry_label="1")
    pending = synthetic_reaction(
        "p1", "p05", crop, reaction_id="rx.p1.p05.pending", entry_label="2", status="pending"
    )
    seed_paper(runtime, reactions=[verified, pending])
    response = client.get(f"{API}/papers/p05/literature-graph")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    graph = value["graph"]
    assert graph["schema_version"] == "literature_graph.v1"
    assert graph["paper_id"] == "p05"
    assert [edge["reaction_id"] for edge in graph["hyperedges"]] == ["rx.p1.p05.verified"]
    assert graph["exclusions"]["pending"] == 1
    assert value["graph_digest"] == graph["digest"]["canonical_sha256"]
    assert value["data_source"]["kind"] == "workspace_projection"


# --------------------------------------------------------------------------
# read-only guarantees (no writes, no computation, no science imports)
# --------------------------------------------------------------------------


def test_read_endpoints_never_write_state(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    run_dir = seed_run(runtime, run_id="run-ro", reaction_id="rx-ro", project_id="p1")
    seed_graph(run_dir)
    seed_receipt(run_dir, "rg_v5_planning_fixture")
    seed_species_geometry(run_dir)
    seed_field_manifest(run_dir)
    seed_descriptor_table(run_dir)
    seed_energy_profile(run_dir)
    seed_attribution(run_dir, "rx-ro")
    seeded = seed_paper(runtime)

    journal = runtime.workspace.journal_path("p1", "p05")
    run_manifest_before = (run_dir / "reaction_graph.v1.json").read_bytes()
    run_files_before = sorted(
        (path.relative_to(run_dir).as_posix(), path.stat().st_size)
        for path in run_dir.rglob("*")
        if path.is_file()
    )
    operations_before = count_rows(runtime, "operations")
    events_before = count_rows(runtime, "events")

    for path in (
        endpoints_reaction("rx-ro")
        + endpoints_literature()
        + [
            f"{API}/papers/p05/pages/1.png",
            f"{API}/assets/{seeded['crop_digest']}",
            f"{API}/assets/{seeded['crop_digest']}?content=1",
            f"{API}/projects/p1/chemical-space",
            f"{API}/projects/p1/model",
        ]
    ):
        client.get(path)

    assert count_rows(runtime, "operations") == operations_before
    assert count_rows(runtime, "events") == events_before
    assert runtime.db.in_transaction is False
    assert journal.is_file()
    assert (run_dir / "reaction_graph.v1.json").read_bytes() == run_manifest_before
    run_files_after = sorted(
        (path.relative_to(run_dir).as_posix(), path.stat().st_size)
        for path in run_dir.rglob("*")
        if path.is_file()
    )
    assert run_files_after == run_files_before


def test_projection_modules_are_read_only_and_science_free() -> None:
    """Static guard: no write calls, no compute imports, no launch/thread code."""

    import ast

    service_dir = REPO_ROOT / "rph_service"
    modules = [service_dir / "projections.py", service_dir / "literature.py"]
    forbidden_imports = {
        "rph_core",
        "rph_features",
        "rph_ml",
        "subprocess",
        "threading",
    }
    forbidden_names = {
        "mint_qc_permit",
        "mint_postprocess_permit",
        "execute_command",
        "Thread",
        "Popen",
    }
    write_methods = {
        "write_text",
        "write_bytes",
        "unlink",
        "mkdir",
        "rmdir",
        "touch",
        "rename",
        "replace",
        "chmod",
    }
    allowed_lazy_e_imports = {"rph_e.workspace", "rph_e.workspace.paths", "rph_e.literature_graph"}
    for path in modules:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        parents: dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == name or alias.name.startswith(name + ".")
                        for name in forbidden_imports
                    ), f"{path.name}: import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(
                    node.module == name or node.module.startswith(name + ".")
                    for name in forbidden_imports
                ), f"{path.name}: from {node.module}"
                if node.module == "rph_e" or node.module.startswith("rph_e."):
                    assert node.module in allowed_lazy_e_imports, f"{path.name}: {node.module}"
                    parent = parents.get(node)
                    assert not isinstance(parent, ast.Module), (
                        f"{path.name}: rph_e must only be imported lazily, not at module import time"
                    )
            elif isinstance(node, ast.Attribute) and node.attr in forbidden_names:
                raise AssertionError(f"{path.name}: forbidden call target {node.attr}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in write_methods, (
                    f"{path.name}: write method {node.func.attr}() in a read-only projection"
                )
        assert "subprocess" not in source
        assert "os.environ" not in source
        assert "transaction(" not in source


def test_energy_profile_endpoint_is_no_longer_a_placeholder() -> None:
    api_source = (REPO_ROOT / "rph_service" / "api.py").read_text(encoding="utf-8")
    assert "energy_profile" in api_source
    assert "runs import" in api_source or "from rph_service.runs import" in api_source
    runs_source = (REPO_ROOT / "rph_service" / "runs.py").read_text(encoding="utf-8")
    assert "def energy_profile" not in runs_source
    assert "501 placeholder" not in runs_source


# --------------------------------------------------------------------------
# review claim lease (R4-1e A: POST /reactions/{rid}/claim, section 10.3)
# --------------------------------------------------------------------------

CLAIM_REACTION_ID = "rx.p1.p05.run1.exp1"


def canonical_reaction(
    *,
    project_id: str = "p1",
    paper_id: str = "p05",
    run_id: str = "run1",
    experiment_id: str = "exp1",
    **kwargs: Any,
) -> dict[str, Any]:
    from rph_e.workspace import encode_reaction_id

    reaction_id = encode_reaction_id(
        {
            "project_id": project_id,
            "paper_id": paper_id,
            "run_id": run_id,
            "experiment_id": experiment_id,
        }
    )
    return synthetic_reaction(project_id, paper_id, "0" * 64, reaction_id=reaction_id, **kwargs)


def seed_claimable_paper(runtime: ServiceRuntime) -> dict[str, Any]:
    return seed_paper(runtime, reactions=[canonical_reaction()])


def claim_body(
    *,
    expected_revision: int = 0,
    command_id: str | None = None,
    idempotency_key: str | None = None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "command_id": command_id or f"cmd_{uuid.uuid4().hex[:10]}",
        "expected_revision": expected_revision,
        "idempotency_key": idempotency_key or f"idem_{uuid.uuid4().hex[:10]}",
        "execution_mode": "dry_run",
        "payload": payload or {},
    }


def test_claim_is_acquired_through_the_write_entry_and_exposed(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_claimable_paper(runtime)
    body = claim_body()
    response = client.post(f"{API}/reactions/{CLAIM_REACTION_ID}/claim", json=body)
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["status"] == "succeeded"
    assert value["command_type"] == "literature.claim"
    assert value["aggregate_type"] == "paper"
    assert value["aggregate_id"] == "p1/p05"
    assert value["revision"] == 1
    result = value["result"]
    claim_id = result["claim_id"]
    assert claim_id.startswith("clm_")
    assert result["claim"]["actor_id"] == "human"
    assert result["claim"]["paper_id"] == "p05"
    assert result["reaction_id"] == CLAIM_REACTION_ID

    # The operation log + event stream recorded the command (rule C1/C2).
    status = client.get(f"{API}/commands/{body['command_id']}")
    assert status.status_code == 200, status.text
    operation = status.json()["value"]
    assert operation["status"] == "succeeded"
    assert operation["command_type"] == "literature.claim"
    assert operation["result"]["claim_id"] == claim_id
    # The versioned event stream carries the claim command lifecycle too.
    events = client.get(f"{API}/events?stream=paper:p1/p05&follow=false")
    assert events.status_code == 200, events.text
    assert "literature.claim" in events.text
    assert "command.succeeded" in events.text

    # The read projections expose the effective claim fields.
    reactions = client.get(f"{API}/papers/p05/reactions").json()["value"]["items"]
    assert reactions[0]["claim_id"] == claim_id
    assert reactions[0]["claimed_by"] == "human"
    assert reactions[0]["claim_expires_at"]
    assert reactions[0]["claim"]["claim_id"] == claim_id
    paper = client.get(f"{API}/papers/p05").json()["value"]
    assert paper["claim_id"] == claim_id
    assert paper["claimed_by"] == "human"


def test_claim_resume_by_the_same_actor_keeps_the_claim_id(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_claimable_paper(runtime)
    first = client.post(f"{API}/reactions/{CLAIM_REACTION_ID}/claim", json=claim_body())
    assert first.status_code == 200, first.text
    first_claim = first.json()["value"]["result"]["claim_id"]
    second = client.post(
        f"{API}/reactions/{CLAIM_REACTION_ID}/claim", json=claim_body(expected_revision=1)
    )
    assert second.status_code == 200, second.text
    value = second.json()["value"]
    assert value["revision"] == 2
    assert value["result"]["claim_id"] == first_claim
    reactions = client.get(f"{API}/papers/p05/reactions").json()["value"]["items"]
    assert reactions[0]["claim_id"] == first_claim


def test_claim_held_by_another_actor_is_423_and_changes_nothing(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_claimable_paper(runtime)
    first = client.post(f"{API}/reactions/{CLAIM_REACTION_ID}/claim", json=claim_body())
    assert first.status_code == 200, first.text
    first_claim = first.json()["value"]["result"]["claim_id"]
    public, token = runtime.identity.create_credential(
        kind="agent", actor_id="agent-2", display_name="Agent Two"
    )
    assert public["actor_id"] == "agent-2"
    conflict = client.post(
        f"{API}/reactions/{CLAIM_REACTION_ID}/claim",
        json=claim_body(expected_revision=1),
        headers={"authorization": f"Bearer {token}"},
    )
    assert conflict.status_code == 423, conflict.text
    error = conflict.json()["error"]
    assert error["code"] == "claim_held"
    # The live lease is unchanged and the failed command is recorded.
    reactions = client.get(f"{API}/papers/p05/reactions").json()["value"]["items"]
    assert reactions[0]["claim_id"] == first_claim
    assert reactions[0]["claimed_by"] == "human"


def test_claim_replay_does_not_acquire_twice(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_claimable_paper(runtime)
    body = claim_body()
    first = client.post(f"{API}/reactions/{CLAIM_REACTION_ID}/claim", json=body)
    assert first.status_code == 200, first.text
    replay = client.post(f"{API}/reactions/{CLAIM_REACTION_ID}/claim", json=body)
    assert replay.status_code == 200, replay.text
    value = replay.json()["value"]
    assert value["replayed"] is True
    assert value["revision"] == 1
    assert value["result"]["claim_id"] == first.json()["value"]["result"]["claim_id"]


def test_claim_requires_a_canonical_reaction_id(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    response = client.post(f"{API}/reactions/not-canonical/claim", json=claim_body())
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_payload"


def test_claim_unknown_reaction_or_paper_is_404(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_claimable_paper(runtime)
    unknown_reaction = canonical_reaction(experiment_id="exp_unknown")
    response = client.post(
        f"{API}/reactions/{unknown_reaction['reaction_id']}/claim", json=claim_body()
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"

    missing_paper = canonical_reaction(paper_id="p99")
    response = client.post(
        f"{API}/reactions/{missing_paper['reaction_id']}/claim", json=claim_body()
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


# --------------------------------------------------------------------------
# real PDF rendering (R4-1e C: pypdfium2 installed per D-053)
# --------------------------------------------------------------------------


def build_pdf_bytes(path: Path, *, pages: int = 1, width: int = 200, height: int = 300) -> bytes:
    """Create a minimal real PDF with pypdfium2 (skips when the renderer is absent)."""

    pdfium = pytest.importorskip("pypdfium2")
    document = pdfium.PdfDocument.new()
    try:
        for _ in range(pages):
            document.new_page(width, height)
        document.save(str(path))
    finally:
        document.close()
    return path.read_bytes()


def test_render_pdf_page_uses_the_installed_renderer(tmp_path: Path) -> None:
    pdf = tmp_path / "one-page.pdf"
    pdf_bytes = build_pdf_bytes(pdf, pages=1)
    assert pdf_bytes.startswith(b"%PDF")
    png = literature_module.render_pdf_page(pdf, 1)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(png) > 500
    with pytest.raises(literature_module.PageOutOfRange) as error:
        literature_module.render_pdf_page(pdf, 2)
    assert error.value.page_count == 1
    with pytest.raises(Exception) as invalid:
        literature_module.render_pdf_page(pdf, 0)
    assert "page" in str(invalid.value).lower()

    multi = tmp_path / "three-pages.pdf"
    build_pdf_bytes(multi, pages=3)
    for page in (1, 2, 3):
        assert literature_module.render_pdf_page(multi, page).startswith(b"\x89PNG")
    with pytest.raises(literature_module.PageOutOfRange) as error:
        literature_module.render_pdf_page(multi, 4)
    assert error.value.page_count == 3


def test_paper_page_renders_a_real_pdf_end_to_end(
    client: TestClient, runtime: ServiceRuntime, tmp_path: Path
) -> None:
    login(runtime, client)
    real_pdf = build_pdf_bytes(tmp_path / "real.pdf", pages=1)
    seeded = seed_paper(runtime, pdf_bytes=real_pdf)
    assert seeded["pdf_digest"] == sha256(real_pdf)

    response = client.get(f"{API}/papers/p05/pages/1.png")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("image/png")
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert response.headers["etag"] == f'"{sha256(response.content)}"'
    assert response.headers["x-rph-page"] == "1"
    assert response.headers["x-rph-source-id"] == "src_main"
    Image = pytest.importorskip("PIL.Image")
    import io

    image = Image.open(io.BytesIO(response.content))
    # 200x300 pt at the default 150 dpi -> 417x625 px.
    assert image.size[0] >= 200 and image.size[1] >= 300
    assert image.size != (200, 300)

    # The real renderer reports an out-of-range page through the API (no mock).
    out_of_range = client.get(f"{API}/papers/p05/pages/2.png")
    assert out_of_range.status_code == 404, out_of_range.text
    error = out_of_range.json()["error"]
    assert error["reason_code"] == "page_out_of_range"
    assert error["page_count"] == 1

    low_dpi = client.get(f"{API}/papers/p05/pages/1.png?dpi=72")
    assert low_dpi.status_code == 200, low_dpi.text
    low_image = Image.open(io.BytesIO(low_dpi.content))
    assert low_image.size[0] < image.size[0]
    invalid_dpi = client.get(f"{API}/papers/p05/pages/1.png?dpi=5")
    assert invalid_dpi.status_code == 400
    assert invalid_dpi.json()["error"]["code"] == "invalid_payload"


# --------------------------------------------------------------------------
# project chemical space (R4-1e A: R4-5 view 2 expectation)
# --------------------------------------------------------------------------


def test_chemical_space_missing_is_404_with_reason(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    response = client.get(f"{API}/projects/p1/chemical-space")
    assert response.status_code == 404, response.text
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["reason_code"] == "chemical_space_missing"
    assert error["read_only"] is True
    assert error["deferred"][0]["reason_code"] == "producer_missing"
    assert any("chemical_space.v1.json" in path for path in error["expected_paths"])


def test_chemical_space_clusters_projection(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    payload = {
        "schema_version": "chemical_space.v1",
        "algorithm": {"name": "umap", "version": "0.5"},
        "cache_key": "molset:abc|algo:umap-v1",
        "source": {"molecule_set_digest": "sha256:abc"},
        "clusters": [
            {
                "cluster_id": "cl_1",
                "label": "nitrone substrate",
                "member_count": 2,
                "members": ["sp_a", "sp_b"],
                "silhouette": 0.42,
                "padding": "A" * 20_000,
            },
            {"cluster_id": "cl_2", "name": "product", "reaction_ids": ["rx.1", "rx.2"]},
        ],
    }
    path = runtime.workspace.project_dir("p1") / "chemical_space.v1.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    response = client.get(f"{API}/projects/p1/chemical-space")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["shape"] == "clusters"
    assert value["counts"] == {"clusters": 2, "returned_clusters": 2}
    assert [cluster["cluster_id"] for cluster in value["clusters"]] == ["cl_1", "cl_2"]
    assert value["clusters"][0]["members"] == ["sp_a", "sp_b"]
    assert value["clusters"][0]["silhouette"] == 0.42
    assert value["clusters"][1]["member_count"] == 2
    # Unknown scalar extras are kept (R4-5 renders them verbatim) but bounded:
    # the 20k padding field is clipped to the projection text cap (I-4).
    assert len(value["clusters"][0]["padding"]) <= 4096
    assert "A" * 5000 not in response.text
    assert len(response.content) < 100_000
    assert value["data_source"]["kind"] == "workspace_projection"
    assert value["data_source"]["path"] == "workspace/projects/p1/chemical_space.v1.json"
    assert value["data_source"]["sha256"] == sha256(path.read_bytes())


def test_chemical_space_network_projection(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    payload = {
        "schema_version": "chemical_space.v1",
        "nodes": [{"id": "n1", "label": "sp_a"}, {"id": "n2", "label": "sp_b"}],
        "edges": [{"source": "n1", "target": "n2", "weight": 0.5}],
    }
    (runtime.workspace.project_dir("p1") / "chemical_space.v1.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    response = client.get(f"{API}/projects/p1/chemical-space")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["shape"] == "network"
    assert value["counts"] == {"nodes": 2, "edges": 1, "returned_nodes": 2, "returned_edges": 1}
    assert value["nodes"][0]["id"] == "n1"
    assert value["edges"][0]["weight"] == 0.5


def test_chemical_space_unrecognized_shape_is_reported(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    (runtime.workspace.project_dir("p1") / "chemical_space.v1.json").write_text(
        json.dumps({"schema_version": "chemical_space.v1", "n_molecules": 3}), encoding="utf-8"
    )
    response = client.get(f"{API}/projects/p1/chemical-space")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["shape"] == "unrecognized"
    assert value["fields"]["n_molecules"] == 3
    assert any(item["reason_code"] == "shape_unknown" for item in value["deferred"])


def test_chemical_space_unknown_project_is_404(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    response = client.get(f"{API}/projects/nope/chemical-space")
    assert response.status_code == 404
    assert response.json()["error"]["reason_code"] == "project_not_found"


# --------------------------------------------------------------------------
# project ML model projection (R4-1e A: R4-5 view 3 expectation)
# --------------------------------------------------------------------------


def model_metrics() -> dict[str, Any]:
    return {
        "B0": {"n": 9, "mae_pp": 14.2, "rmse_pp": 18.0, "bias_pp": -1.0, "macro_mae_pp": 13.5, "n_groups": 3},
        "B2": {
            "n": 9,
            "mae_pp": 9.5,
            "rmse_pp": 12.0,
            "bias_pp": 0.5,
            "max_abs_error_pp": 15.0,
            "macro_mae_pp": 9.0,
            "n_groups": 2,
            "per_fold": {"0": {"n": 5, "mae_pp": 8.0}, "1": {"n": 4, "mae_pp": 11.0}},
            "per_group": [{"group_id": "g1", "n": 2, "mae_pp": 12.5}],
        },
        "B3": {"n": 9, "mae_pp": 10.1, "rmse_pp": 13.0, "macro_mae_pp": 9.8, "n_groups": 2},
    }


def evaluation_payload() -> dict[str, Any]:
    return {
        "schema_version": "evaluation.v1",
        "generated_utc": "2026-12-05T00:00:00Z",
        "target": "yield",
        "status": "ok",
        "training_mode": "exploratory",
        "admission": {"training_mode": "exploratory", "n_admitted": 9},
        "inputs": {"observations": "sha256:obs", "features": "sha256:feat"},
        "n_observations": 12,
        "n_trainable": 9,
        "fold_fingerprint": "fp_1",
        "models": model_metrics(),
        "oof_rows": 18,
        "oof_rows_by_model": {"B0": 9, "B2": 9},
        "per_group_residuals": {
            "B2": [
                {"group_id": "g1", "n": 2, "mae_pp": 12.5, "bias_pp": -3.0, "max_abs_error_pp": 15.0},
                {"group_id": "g2", "n": 2, "mae_pp": 4.0, "bias_pp": 1.0, "max_abs_error_pp": 5.0},
            ],
            "B3": [
                {"group_id": "g1", "n": 2, "mae_pp": 8.0, "bias_pp": 0.5, "max_abs_error_pp": 9.0}
            ],
        },
        "restricted_labels": [],
        "value_kind_counts": {"point": 9},
        "ablation": {"status": "available", "steps": [{"step": "B2", "macro_mae_pp": 9.0}]},
        "selectivity": {"status": "not_available"},
        "notes": ["errors are in percentage points (pp)"],
    }


def models_payload() -> dict[str, Any]:
    return {
        "schema_version": "models.v1",
        "generated_utc": "2026-12-05T00:00:00Z",
        "status": "ok",
        "target": "yield",
        "training_mode": "exploratory",
        "n_observations": 12,
        "n_trainable": 9,
        "fold_fingerprint": "fp_1",
        "admission": {"training_mode": "exploratory", "n_admitted": 9},
        "metrics": {"models": model_metrics(), "n_oof_rows": 18},
        "model_configs": {"B0": {"type": "mean"}, "B2": {"type": "ridge", "alpha": 1.0}},
        "feature_report": {"intrinsic_features_available": True, "missing_reasons": {}},
        "input_provenance": {"observations": "sha256:obs"},
        "notes": ["errors are in percentage points (pp)"],
    }


def seed_ml_operation(
    runtime: ServiceRuntime,
    *,
    out_dir: Path,
    command_id: str = "cmd_ml_model",
    command_type: str = "ml.evaluate",
    status: str = "succeeded",
    project_id: str = "p1",
) -> None:
    with runtime.db.transaction() as conn:
        conn.execute(
            "INSERT INTO operations (command_id, command_type, aggregate_type, aggregate_id,"
            " expected_revision, idempotency_key, payload_schema, payload_digest, execution_mode,"
            " actor_id, actor_kind, status, revision_after, result_json, event_seq, created_at,"
            " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                command_id,
                command_type,
                "project",
                project_id,
                0,
                f"idem_{command_id}",
                f"rph.command.{command_type}.v1",
                "e" * 64,
                "dry_run",
                "human",
                "human",
                status,
                1,
                json.dumps({"out_dir": str(out_dir)}),
                1,
                "2026-12-05T00:00:00Z",
                "2026-12-05T00:00:00Z",
            ),
        )


def write_model_artifacts(
    directory: Path,
    *,
    evaluation: dict[str, Any] | None = None,
    models: dict[str, Any] | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if models is not None:
        (directory / "models.v1.json").write_text(json.dumps(models), encoding="utf-8")
    if evaluation is not None:
        (directory / "evaluation.v1.json").write_text(json.dumps(evaluation), encoding="utf-8")
    return directory


def test_project_model_missing_is_404_with_reason(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    response = client.get(f"{API}/projects/p1/model")
    assert response.status_code == 404, response.text
    error = response.json()["error"]
    assert error["reason_code"] == "model_projection_missing"
    assert error["deferred"][0]["reason_code"] == "producer_missing"
    assert error["read_only"] is True


def test_project_model_projection_from_ml_artifacts(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    out_dir = write_model_artifacts(
        runtime.config.data_root / "ml" / "p1" / "run_1",
        evaluation=evaluation_payload(),
        models=models_payload(),
    )
    seed_ml_operation(runtime, out_dir=out_dir)
    operations_before = count_rows(runtime, "operations")

    response = client.get(f"{API}/projects/p1/model")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["status"] == "ok"
    assert value["target"] == "yield"
    assert value["training_mode"] == "exploratory"
    assert value["fold_fingerprint"] == "fp_1"
    assert value["n_trainable"] == 9
    assert value["models"]["B2"]["mae_pp"] == 9.5
    assert value["models"]["B2"]["per_fold"]["1"]["mae_pp"] == 11.0
    assert value["metrics"]["n_oof_rows"] == 18
    assert len(value["residuals"]) == 3
    # Outliers are the group-level residuals ordered by absolute MAE (pp).
    assert [row["mae_pp"] for row in value["outliers"]] == [12.5, 8.0, 4.0]
    assert value["outliers"][0]["rank"] == 1
    assert value["outliers"][0]["model_id"] == "B2"
    assert value["labels"]["value_kind_counts"] == {"point": 9}
    assert value["ablation"]["steps"][0]["step"] == "B2"
    assert value["model_configs"]["B2"]["type"] == "ridge"
    assert value["feature_report"]["intrinsic_features_available"] is True
    assert value["available"] == {"models": True, "evaluation": True}
    source = value["data_source"]
    assert source["kind"] == "ml_artifact"
    assert source["project_id"] == "p1"
    assert source["path"] == "ml/p1/run_1/evaluation.v1.json"
    assert source["evaluation_path"] == "ml/p1/run_1/evaluation.v1.json"
    assert source["models_path"] == "ml/p1/run_1/models.v1.json"
    assert source["command_id"] == "cmd_ml_model"
    assert value["execution"]["origin"] == "operation_log"
    assert count_rows(runtime, "operations") == operations_before


def test_project_model_with_only_models_defers_evaluation(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    out_dir = write_model_artifacts(
        runtime.config.data_root / "ml" / "p1" / "fit_only", models=models_payload()
    )
    seed_ml_operation(runtime, out_dir=out_dir, command_type="ml.fit")
    response = client.get(f"{API}/projects/p1/model")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["available"] == {"models": True, "evaluation": False}
    assert value["models"]["B0"]["mae_pp"] == 14.2
    assert value["residuals"] == []
    assert value["outliers"] == []
    assert any(item["reason_code"] == "evaluation_missing" for item in value["deferred"])
    assert value["data_source"]["path"] == "ml/p1/fit_only/models.v1.json"


def test_project_model_falls_back_to_the_ml_directory(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    write_model_artifacts(
        runtime.config.data_root / "ml" / "p1" / "manual_run",
        evaluation=evaluation_payload(),
        models=models_payload(),
    )
    response = client.get(f"{API}/projects/p1/model")
    assert response.status_code == 200, response.text
    value = response.json()["value"]
    assert value["execution"]["origin"] == "ml_directory_scan"
    assert value["data_source"]["out_dir"] == "ml/p1/manual_run"


def test_project_model_invalid_artifact_is_a_visible_error(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    seed_paper(runtime)
    out_dir = runtime.config.data_root / "ml" / "p1" / "broken"
    out_dir.mkdir(parents=True)
    (out_dir / "evaluation.v1.json").write_text("{not json", encoding="utf-8")
    seed_ml_operation(runtime, out_dir=out_dir)
    response = client.get(f"{API}/projects/p1/model")
    assert response.status_code == 500, response.text
    assert response.json()["error"]["reason_code"] == "invalid_artifact"


def test_project_model_unknown_project_is_404(
    client: TestClient, runtime: ServiceRuntime
) -> None:
    login(runtime, client)
    response = client.get(f"{API}/projects/nope/model")
    assert response.status_code == 404
    assert response.json()["error"]["reason_code"] == "project_not_found"
