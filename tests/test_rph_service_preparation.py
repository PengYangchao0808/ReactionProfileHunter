"""Preparation publishes native E results through the authenticated writer."""

import json
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.routing import APIRoute

from rph_service.api import create_app, require_actor
from rph_service.application import ServiceRuntime
from rph_service.config import ServiceConfig
from rph_service import compute_port
from rph_service.errors import CommandError
from rph_service.identity import Actor
from rph_service.preparation import PreparationScope, read_projection
from rph_service.util import canonical_json
from test_rph_service_ingest import submit_full_upload
from test_rph_service_projections import seed_paper, synthetic_reaction


SCOPE = {"project_id": "p1", "paper_id": "p05", "reaction_id": "rx1"}
ROUTE = "/api/rph/v1/projects/p1/papers/p05/reactions/rx1/preparation"
ACTOR = Actor(actor_id="agent", kind="agent", credential_id="cred-agent", display_name="Agent")


def _structure(smiles):
    return {"state": "reported", "value": {"canonical_smiles": smiles}, "evidence_ids": ["ev1"], "origin": "experiment"}


def _seed(runtime, *, second=False):
    reviewed = synthetic_reaction("p1", "p05", "a" * 64, reaction_id="rx1")
    reviewed["reactants"][0]["structure"] = _structure("C[N+]([O-])=CC")
    reviewed["reactants"].append({
        **reviewed["reactants"][0], "participant_id": "pt_alkene", "structure": _structure("C=C"),
    })
    reviewed["products"][0]["structure"] = _structure("CC")
    reactions = [reviewed, {**reviewed, "reaction_id": "rx2"}] if second else [reviewed]
    seed_paper(runtime, reactions=reactions, with_pdf=False, with_crop=False)


def _command(runtime, name, payload, *, key, revision=0, aggregate_type="preparation", aggregate_id=None):
    return runtime.execute_command({
        "command_id": key, "idempotency_key": key,
        "command_type": f"preparation.{name}", "aggregate_type": aggregate_type,
        "aggregate_id": aggregate_id or PreparationScope.from_payload(payload).aggregate_id,
        "expected_revision": revision, "payload": payload,
    }, actor=ACTOR)


def test_publish_reviewed_graph_is_idempotent_and_readable_after_restart(tmp_path: Path):
    config = ServiceConfig(data_root=tmp_path / "service")
    with ServiceRuntime.open(config) as runtime:
        _seed(runtime)
        result = _command(runtime, "compile", SCOPE, key="compile1")
        assert result.status == "succeeded"
        assert result.result["schema_version"] == "rph.reaction_graph.v2"
        replay = _command(runtime, "compile", SCOPE, key="compile1")
        assert replay.replayed and replay.result == result.result
        repeat = _command(runtime, "compile", SCOPE, key="compile2", revision=1)
        assert repeat.result["artifact_id"] == result.result["artifact_id"]
        assert repeat.result["compute"]["new_intent_ids"] == []
        _, token = runtime.identity.create_credential(kind="agent", actor_id="agent", display_name="Agent")

    with ServiceRuntime.open(config) as runtime:
        app = create_app(runtime=runtime)
        route = next(route for route in app.routes if isinstance(route, APIRoute) and route.name == "reaction_preparation")
        assert {item.call for item in route.dependant.dependencies} == {require_actor}
        assert route.path == "/api/rph/v1/projects/{project_id}/papers/{paper_id}/reactions/{reaction_id}/preparation"
        with pytest.raises(CommandError, match="unauthenticated"):
            require_actor(Request({"type": "http", "app": app, "headers": [], "path": ROUTE}))
        headers = [(b"authorization", f"Bearer {token}".encode("ascii"))]
        actor = require_actor(Request({"type": "http", "app": app, "headers": headers, "path": ROUTE}))
        projected = route.endpoint(**SCOPE, actor=actor)["value"]
        assert projected["data_source"]["artifact_id"] == result.result["artifact_id"]
        assert projected["graph"]["transitions"] and "observations" not in projected["graph"]
        depiction = next(route for route in app.routes if isinstance(route, APIRoute) and route.name == "preparation_depiction")
        species_id, species = next(iter(projected["graph"]["species"].items()))
        drawing = depiction.endpoint(**SCOPE, species_id=species_id, explicit_hydrogens=True, actor=actor)["value"]
        assert {atom["atom_id"] for atom in drawing["atoms"]} == {atom["atom_id"] for atom in species["atoms"]}
        assert drawing["mime_type"] == "image/svg+xml" and "<svg" in drawing["svg"]
        path = config.data_root / "assets" / result.result["artifact_id"]
        path.write_text("{}", encoding="utf-8")
        with pytest.raises(CommandError, match="SHA-256"):
            read_projection(runtime, PreparationScope.from_payload(SCOPE))


def test_explain_uses_the_same_blind_topology_and_own_publication_scope(tmp_path: Path):
    config = ServiceConfig(data_root=tmp_path / "service")
    with ServiceRuntime.open(config) as runtime:
        _seed(runtime)
        for mode in ("predict", "explain"):
            _command(runtime, "compile", {**SCOPE, "mode": mode}, key=mode)
        predict = read_projection(runtime, PreparationScope.from_payload(SCOPE))
        explain = read_projection(runtime, PreparationScope.from_payload({**SCOPE, "mode": "explain"}))
        assert explain["graph"]["topology_id"] == predict["graph"]["topology_id"]
        assert explain["graph"]["observations"]["product_smiles"] == "CC"
        assert predict["graph"]["context"]["conditions"]["temperature"]["value"] == 145
        assert "raw" not in predict["graph"]["context"]["conditions"]["temperature"]
        assert predict["data_source"]["artifact_id"] != explain["data_source"]["artifact_id"]
        with pytest.raises(CommandError, match="no published"):
            read_projection(runtime, PreparationScope.from_payload(SCOPE), artifact_id=explain["data_source"]["artifact_id"])


def test_batch_preserves_per_row_failure_and_reuses_published_row(tmp_path: Path):
    config = ServiceConfig(data_root=tmp_path / "service")
    with ServiceRuntime.open(config) as runtime:
        _seed(runtime)
        payload = {"reactions": [SCOPE, {**SCOPE, "reaction_id": "unknown"}]}
        one = _command(runtime, "batch", payload, key="batch1", aggregate_type="preparation_batch", aggregate_id="study")
        two = _command(runtime, "batch", payload, key="batch2", aggregate_type="preparation_batch", aggregate_id="study", revision=1)
        assert one.result["status"] == "partial"
        assert one.result == two.result
        assert one.result["rows"][1]["error"]["code"] == "not_found"
        assert runtime.db.current_revision("preparation", "p1/p05/rx1/predict") == 1


def test_batch_restart_retries_only_interrupted_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import rph_preparation

    actual = rph_preparation.compile_reaction

    def interrupt_second(record, config):
        if record["reaction_id"] == "rx2":
            raise KeyboardInterrupt
        return actual(record, config)

    config = ServiceConfig(data_root=tmp_path / "service")
    payload = {"reactions": [SCOPE, {**SCOPE, "reaction_id": "rx2"}]}
    arguments = {"aggregate_type": "preparation_batch", "aggregate_id": "resume"}
    with ServiceRuntime.open(config) as runtime, monkeypatch.context() as patch:
        _seed(runtime, second=True)
        patch.setattr(rph_preparation, "compile_reaction", interrupt_second)
        with pytest.raises(KeyboardInterrupt):
            _command(runtime, "batch", payload, key="first", **arguments)
        before = read_projection(runtime, PreparationScope.from_payload(SCOPE))["data_source"]

    with ServiceRuntime.open(config) as runtime:
        resumed = _command(runtime, "batch", payload, key="resume", revision=1, **arguments)
        assert resumed.result["counts"] == {"ready": 2, "partial": 0, "failed": 0}
        assert resumed.result["rows"][0]["command_id"] == before["command_id"]
        assert runtime.db.current_revision("preparation", "p1/p05/rx1/predict") == 1
        assert runtime.db.current_revision("preparation", "p1/p05/rx2/predict") == 2


def test_import_requires_a_manifest_matching_the_original_uploaded_bytes(tmp_path: Path):
    from rph_preparation.cli import main as prepare

    config = ServiceConfig(data_root=tmp_path / "service")
    cli_input, staging = tmp_path / "reviewed.jsonl", tmp_path / "cli"
    cli_input.write_bytes(canonical_json({
        "reaction_id": "rx1", "reviewed": True,
        "reactants": [{"smiles": smiles, "role": "substrate"} for smiles in ("C[N+]([O-])=CC", "C=C")],
    }) + b"\n")
    assert prepare(["run", "--input", str(cli_input), "--output", str(staging), "--mode", "predict", "--json"]) == 0
    manifest_bytes = (staging / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    artifact = manifest["artifacts"][0]
    graph_bytes = (staging / artifact["path"]).read_bytes()
    with ServiceRuntime.open(config) as runtime:
        _seed(runtime)
        _command(runtime, "compile", SCOPE, key="compile1")
        scope = PreparationScope.from_payload(SCOPE)
        upload_fields = {"kind": "artifact", "project_id": "p1", "paper_id": "p05", "mime_type": "application/json"}
        submit_full_upload(runtime, upload_id="graph", content=graph_bytes, filename="graph.json", **upload_fields)
        broken = {**manifest, "artifacts": [{**artifact, "graph_id": "bad"}]}
        submit_full_upload(runtime, upload_id="bad_manifest", content=canonical_json(broken), filename="manifest.json", **upload_fields)
        with pytest.raises(CommandError, match="does not match"):
            _command(runtime, "import", {**SCOPE, "manifest_upload_id": "bad_manifest", "graph_upload_id": "graph"}, key="bad", revision=1)

        submit_full_upload(runtime, upload_id="manifest", content=manifest_bytes, filename="manifest.json", **upload_fields)
        good = _command(runtime, "import", {**SCOPE, "manifest_upload_id": "manifest", "graph_upload_id": "graph"}, key="good", revision=2)
        assert good.result["artifact_id"] == artifact["sha256"]
        assert read_projection(runtime, scope)["graph"] == json.loads(graph_bytes)


def test_only_a_valid_proposal_can_extend_the_current_scientific_graph(tmp_path: Path):
    config = ServiceConfig(data_root=tmp_path / "service")
    with ServiceRuntime.open(config) as runtime:
        _seed(runtime)
        compiled = _command(runtime, "compile", SCOPE, key="base")
        scope = PreparationScope.from_payload(SCOPE)
        original = read_projection(runtime, scope)["graph"]
        base_artifact = compiled.result["artifact_id"]
        step = next(iter(original["transitions"].values()))
        proposal = {
            "schema_version": "rph.electron_flow_proposal.v1",
            "starting_graph": original["graph_id"],
            "source": "llm", "representation": "net_edits_only",
            "steps": [{"participant_slots": step["inputs"], "net_edits": step["edits"], "mechanism": "alternate_hypothesis"}],
        }
        request = {**SCOPE, "base_artifact_id": base_artifact, "proposal": proposal}
        guided_request = {**request, "proposal": {**proposal, "observation_guided": True}}
        with pytest.raises(CommandError, match="requires EXPLAIN"):
            _command(runtime, "expand", guided_request, key="guided", revision=1)
        assert read_projection(runtime, scope)["data_source"]["artifact_id"] == base_artifact

        new = _command(runtime, "expand", request, key="expand", revision=2)
        assert new.result["artifact_id"] != base_artifact
        assert len(new.result["compute"]["new_intent_ids"]) == 1
        assert read_projection(runtime, scope, artifact_id=base_artifact)["graph"] == original
        with pytest.raises(CommandError, match="stale graph"):
            _command(runtime, "expand", request, key="stale", revision=3)


def test_compute_port_species_minimum_dry_run_is_versioned_and_resumable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from rdkit import Chem
    from rph_service.projections import reaction_mechanism

    recorded = []
    execute = compute_port.execute_command

    def spy(command, **kwargs):
        recorded.append(command)
        return execute(command, **kwargs)

    monkeypatch.setattr(compute_port, "execute_command", spy)
    config = ServiceConfig(data_root=tmp_path / "service", compute_enabled=True)
    with ServiceRuntime.open(config) as runtime:
        _seed(runtime)
        compiled = _command(runtime, "compile", SCOPE, key="compiled")
        graph = read_projection(runtime, PreparationScope.from_payload(SCOPE))["graph"]
        intent = next(item for item in graph["compute_intents"] if item["kind"] == "species_minimum" and item["species_id"] in graph["initial_marking"])
        assert intent["intent_id"] in compiled.result["compute"]["dry_run_minimum_intent_ids"]
        species = graph["species"][intent["species_id"]]
        reference = {**SCOPE, "artifact_id": compiled.result["artifact_id"], "intent_id": intent["intent_id"]}
        payload = {"preparation": reference, "capability_id": "qc.single_point@L3", "execution_mode": "dry_run"}

        def port(command, body, request_id):
            return compute_port.handle(runtime, {"command": command, "payload": body, "request_id": request_id}, actor=ACTOR)

        rejected = port("submit", {**payload, "execution_mode": "real"}, "real-forbidden")
        assert rejected["error"]["code"] == "execution_mode_refused"
        for excluded in graph["compute_intents"]:
            if excluded.get("species_id") in graph["initial_marking"]:
                continue
            unsupported = {**payload, "preparation": {**reference, "intent_id": excluded["intent_id"]}}
            assert port("submit", unsupported, "no-unsupported-approval")["error"]["code"] == "invalid_payload"
        assert not recorded

        submit = port("submit", payload, "prep-minimum")
        assert submit["ok"], submit
        data = submit["data"]
        assert data["state"] == "complete" and data["result"]["executor"] == "dry_run"
        assert data["counts"]["executed"] == 1
        provenance = data["preparation"]
        assert provenance["source_graph_id"] == graph["graph_id"] and provenance["intent_id"] == intent["intent_id"]
        assert provenance == recorded[0].payload["compute_port"]["preparation"]
        projected = recorded[0].payload["graph"]
        assert projected["steps"] == projected["pathways"] == []
        assert len(projected["species"]) == 1 and projected["species"][0]["multiplicity"] is None
        assert projected["species"][0]["charge"] == species["charge"]
        pars = Chem.SmilesParserParams()
        pars.removeHs = False
        mapped = Chem.MolFromSmiles(projected["species"][0]["mapped_smiles"], pars)
        by_number = {atom.GetAtomMapNum(): atom for atom in mapped.GetAtoms()}
        assert len(by_number) == len(species["atoms"]) == len(provenance["atom_map"])
        for pair in provenance["atom_map"]:
            actual = by_number[pair["atom_map_number"]]
            expected = species["atoms"][pair["atom_id"]]
            assert (actual.GetSymbol(), actual.GetIsotope(), actual.GetFormalCharge()) == (
                expected["element"], expected["isotope"], expected["formal_charge"],
            )

        run_id = data["run_id"]
        assert port("submit", payload, "prep-minimum")["data"]["replayed"] is True
        status = port("status", {"run_id": run_id}, "observe")["data"]
        assert status["state"] == "complete" and status["run"]["preparation"] == provenance
        with pytest.raises(CommandError, match="no projected run"):
            reaction_mechanism(runtime, SCOPE["reaction_id"])
        collect = port("collect", {"run_id": run_id}, "collect")
        assert collect["ok"] and collect["data"]["artifact_count"]
        resume = port("resume", {"preparation": reference, "capability_id": payload["capability_id"]}, "resume")
        assert resume["ok"], resume
        assert resume["data"]["run_id"] == run_id and resume["data"]["counts"]["executed"] == 0
