"""Publish and read Preparation graphs through the existing service writer."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from rph_service.errors import CommandError, disabled_feature, invalid_payload
from rph_service.ingest import ARTIFACT_KIND, ASSETS_DIR, get_view as get_upload
from rph_service.util import canonical_json, payload_digest, sha256_hex

if TYPE_CHECKING:
    from rph_service.application import ServiceRuntime
    from rph_service.commands import CommandContext

GRAPH_SCHEMA = "rph.reaction_graph.v2"
MANIFEST_SCHEMA = "rph.preparation_manifest.v1"
AGGREGATE_TYPE = "preparation"
BATCH_AGGREGATE_TYPE = "preparation_batch"
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class PreparationScope:
    project_id: str
    paper_id: str
    reaction_id: str
    mode: str = "predict"

    @classmethod
    def from_payload(cls, value: Mapping[str, Any]) -> PreparationScope:
        from rph_e.workspace.paths import safe_segment

        mode = value.get("mode", "predict")
        if mode not in ("predict", "explain"):
            raise invalid_payload("preparation mode must be predict or explain")
        try:
            return cls(
                project_id=safe_segment(value.get("project_id"), kind="project_id"),
                paper_id=safe_segment(value.get("paper_id"), kind="paper_id"),
                reaction_id=safe_segment(value.get("reaction_id"), kind="reaction_id"),
                mode=mode,
            )
        except ValueError as error:
            raise invalid_payload(str(error)) from error

    @property
    def aggregate_id(self) -> str:
        return "/".join((self.project_id, self.paper_id, self.reaction_id, self.mode))

    @property
    def paper(self) -> dict[str, str]:
        return {"project_id": self.project_id, "paper_id": self.paper_id}


def _scope(ctx: CommandContext, payload: Mapping[str, Any], *, allowed: set[str]) -> PreparationScope:
    unknown = set(payload) - {"project_id", "paper_id", "reaction_id", "mode"} - allowed
    if unknown:
        raise invalid_payload(f"unrecognized preparation fields: {', '.join(sorted(unknown))}")
    scope = PreparationScope.from_payload(payload)
    if ctx.command.aggregate_id != scope.aggregate_id:
        raise invalid_payload("aggregate_id must be project_id/paper_id/reaction_id/mode")
    if ctx.command.execution_mode != "dry_run":
        raise invalid_payload("Preparation commands use execution_mode=dry_run and perform no QC")
    return scope


def _core() -> Any:
    try:
        import rph_preparation
    except ModuleNotFoundError as error:
        if error.name != "rph_preparation":
            raise
        raise disabled_feature("rph-preparation is required for Preparation commands") from error
    return rph_preparation


def _conditions(reaction: Mapping[str, Any]) -> dict[str, Any]:
    fields = reaction.get("conditions") or {}
    conditions = {}
    for key in ("temperature", "time", "concentration"):
        field = fields.get(key) or {}
        value = field.get("value")
        if field.get("state") == "reported" and isinstance(value, dict):
            conditions[key] = {name: value[name] for name in ("value", "range", "unit", "operator") if name in value}
    atmosphere = fields.get("atmosphere") or {}
    if atmosphere.get("state") == "reported" and isinstance(atmosphere.get("value"), str):
        conditions["atmosphere"] = atmosphere["value"]
    solvent = fields.get("solvents") or {}
    if solvent.get("state") == "reported" and isinstance(solvent.get("value"), list):
        conditions["solvent"] = [
            item["name"] for item in solvent["value"]
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        ]
    return conditions


def _reviewed_record(runtime: ServiceRuntime, scope: PreparationScope) -> dict[str, Any]:
    from rph_e.mapping.predict_input import (
        PARTICIPANT_ROLES, predict_participants_from_reaction, reported_participant_smiles,
    )
    from rph_e.mapping.record_builder import VERIFIED_STATUS, build_explain_record, is_unresolved

    workspace_state = runtime.workspace.paper_state(scope.paper)
    reaction = workspace_state.reactions.get(scope.reaction_id)
    if reaction is None:
        raise CommandError("not_found", f"reaction {scope.reaction_id!r} does not exist in the paper")
    if reaction.get("status") != VERIFIED_STATUS:
        raise CommandError(
            "invalid_transition", "Preparation requires a verified RPH-E reaction",
            details={"status": reaction.get("status")},
        )
    # RPH-E equivalent quantities do not specify discrete Petri inventory counts.
    reactants = [
        {key: participant[key] for key in ("smiles", "role", "charge", "multiplicity")}
        for participant in predict_participants_from_reaction(reaction)
    ]
    for group in ("reactants", "reagents"):
        for participant in reaction.get(group) or ():
            if not isinstance(participant, dict):
                continue
            role = participant.get("role")
            if role == "other" or (role in PARTICIPANT_ROLES and reported_participant_smiles(participant) is None):
                reactants.append({
                    "id": participant.get("participant_id"),
                    "role": "unknown" if role == "other" else role, "smiles": None,
                })
    record: dict[str, Any] = {
        "reaction_id": scope.reaction_id,
        "reviewed": True,
        "reactants": reactants,
        "conditions": _conditions(reaction),
    }
    if scope.mode == "explain":
        project_config = runtime.project_config(scope.project_id)
        reaction_type = project_config.get("default_reaction_type") or "nitrone_3_2"
        explained = build_explain_record(reaction, reaction_type=reaction_type)
        if not is_unresolved(explained):
            record["observations"] = explained["observed"]
    return record


def _digest(value: Any) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise invalid_payload("artifact_id must be a lowercase SHA-256 digest")
    return value


def _asset_path(runtime: ServiceRuntime, artifact_id: str) -> Path:
    root = runtime.config.data_root.resolve()
    candidate = root / ASSETS_DIR / _digest(artifact_id)
    if candidate.resolve() != candidate:
        raise invalid_payload("Preparation assets must use regular paths in the service asset store")
    return candidate


def _read_artifact(runtime: ServiceRuntime, artifact_id: str) -> dict[str, Any]:
    try:
        raw = _asset_path(runtime, artifact_id).read_bytes()
    except FileNotFoundError as error:
        raise CommandError("internal_error", "published Preparation asset is missing") from error
    if sha256_hex(raw) != artifact_id:
        raise CommandError("digest_mismatch", "published Preparation asset failed its SHA-256 check")
    try:
        decoded = json.loads(raw)
    except ValueError as error:
        raise invalid_payload("Preparation asset is not valid JSON") from error
    if not isinstance(decoded, dict):
        raise invalid_payload("Preparation asset must be a JSON object")
    return decoded


def _version(runtime: ServiceRuntime, scope: PreparationScope, artifact_id: str | None = None) -> dict[str, Any]:
    query = """
        SELECT command_id, revision_after, result_json FROM operations
        WHERE aggregate_type = ? AND aggregate_id = ? AND status = 'succeeded'
          AND command_type IN ('preparation.compile', 'preparation.expand', 'preparation.import')
    """
    parameters = (AGGREGATE_TYPE, scope.aggregate_id)
    if artifact_id is not None:
        query += " AND json_extract(result_json, '$.artifact_id') = ?"
        parameters += (_digest(artifact_id),)
    row = runtime.db.query_one(query + " ORDER BY revision_after DESC LIMIT 1", parameters)
    if row is None:
        raise CommandError("not_found", "no published Preparation graph for this reaction and mode")
    return {
        **json.loads(row["result_json"]),
        "command_id": row["command_id"],
        "revision": row["revision_after"],
        "mode": scope.mode,
    }


def _previous_graph(runtime: ServiceRuntime, scope: PreparationScope) -> dict[str, Any] | None:
    try:
        version = _version(runtime, scope)
    except CommandError as error:
        if error.code != "not_found":
            raise
        return None
    return _read_artifact(runtime, version["artifact_id"])


def read_projection(
    runtime: ServiceRuntime, scope: PreparationScope, *, artifact_id: str | None = None,
) -> dict[str, Any]:
    version = _version(runtime, scope, artifact_id)
    return {
        "graph": _read_artifact(runtime, version["artifact_id"]),
        "data_source": {
            "kind": "preparation_artifact", **version,
            "aggregate_revision": runtime.db.current_revision(AGGREGATE_TYPE, scope.aggregate_id),
        },
        "deferred": False,
    }


def draw_species(
    runtime: ServiceRuntime,
    scope: PreparationScope,
    species_id: str,
    *,
    artifact_id: str | None = None,
    explicit_hydrogens: bool = False,
) -> dict[str, Any]:
    """Render the actual canonical atom order for ACV atom-map inspection."""
    from rdkit import Chem
    from rdkit.Chem import rdDepictor
    from rdkit.Chem.Draw import rdMolDraw2D

    from rph_preparation.molecule import molecule

    projection = read_projection(runtime, scope, artifact_id=artifact_id)
    species = projection["graph"]["species"].get(species_id)
    if species is None:
        raise CommandError("not_found", "species does not exist in the selected Preparation graph")
    structure = molecule(species["smiles"])
    for atom in structure.GetAtoms():
        atom.SetIntProp("rph_atom_id", atom.GetIdx())
    if not explicit_hydrogens:
        structure = Chem.RemoveHs(structure)
    rdDepictor.Compute2DCoords(structure)
    structure = rdMolDraw2D.PrepareMolForDrawing(structure, addChiralHs=False)
    width, height = 480, 340
    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    drawer.drawOptions().prepareMolsBeforeDrawing = False
    drawer.DrawMolecule(structure)
    drawer.FinishDrawing()
    positions = []
    for atom in structure.GetAtoms():
        point = drawer.GetDrawCoords(atom.GetIdx())
        positions.append({"atom_id": atom.GetIntProp("rph_atom_id"), "x": point.x, "y": point.y})
    return {
        "species_id": species_id, "mime_type": "image/svg+xml", "svg": drawer.GetDrawingText(),
        "width": width, "height": height, "atoms": positions, "data_source": projection["data_source"],
    }


def _publish_graph(
    ctx: CommandContext,
    scope: PreparationScope,
    graph: dict[str, Any],
    *,
    previous: dict[str, Any] | None = None,
    uploaded_artifact_id: str | None = None,
) -> dict[str, Any]:
    from rph_e.workspace import atomic_write_bytes
    from rph_service.preparation_compute import CAPABILITY_ID, admissible_intents

    result = _core().validate_graph(graph)
    if not result["valid"]:
        raise invalid_payload("Preparation graph failed validation", diagnostics=result["diagnostics"])
    if graph.get("schema_version") != GRAPH_SCHEMA or graph["provenance"].get("reaction_id") != scope.reaction_id:
        raise invalid_payload("Preparation graph does not describe the requested reaction")
    if graph["provenance"].get("mode") != scope.mode:
        raise invalid_payload("Preparation graph does not match the requested research mode")
    if scope.mode == "predict" and ("observations" in graph or graph["provenance"].get("observation_guided")):
        raise invalid_payload("observations are prohibited in a PREDICT graph")
    artifact_id = uploaded_artifact_id
    if artifact_id is None:
        encoded = canonical_json(graph)
        artifact_id = sha256_hex(encoded)
        path = _asset_path(ctx.runtime, artifact_id)
        if path.is_file():
            _read_artifact(ctx.runtime, artifact_id)
        else:
            atomic_write_bytes(path, encoded)
    existing_intents = {item["intent_id"] for item in (previous or {}).get("compute_intents", ())}
    intent_ids = sorted(item["intent_id"] for item in graph["compute_intents"])
    minimums = sorted(admissible_intents(graph))
    status = "dry_run_minimum_available" if minimums else ("provider_contract_pending" if intent_ids else "no_intents")
    # Only the existing command result makes this immutable object visible.
    return {
        "artifact_id": artifact_id,
        "graph_id": graph["graph_id"],
        "schema_version": GRAPH_SCHEMA,
        "status": graph["coverage"]["status"],
        "compute": {
            "status": status,
            "intent_ids": intent_ids,
            "new_intent_ids": [intent_id for intent_id in intent_ids if intent_id not in existing_intents],
            "dry_run_capability_id": CAPABILITY_ID if minimums else None,
            "dry_run_minimum_intent_ids": minimums,
        },
    }


def handle_compile(ctx: CommandContext, payload: Mapping[str, Any]) -> dict[str, Any]:
    scope = _scope(ctx, payload, allowed=set())
    try:
        record = _reviewed_record(ctx.runtime, scope)
        graph = _core().compile_reaction(record, config={"mode": scope.mode})
    except ValueError as error:
        raise invalid_payload(str(error)) from error
    return _publish_graph(ctx, scope, graph, previous=_previous_graph(ctx.runtime, scope))


def handle_expand(ctx: CommandContext, payload: Mapping[str, Any]) -> dict[str, Any]:
    scope = _scope(ctx, payload, allowed={"base_artifact_id", "proposal"})
    base_id = _digest(payload.get("base_artifact_id"))
    proposal = payload.get("proposal")
    if not isinstance(proposal, dict):
        raise invalid_payload("proposal must be an object")
    version = _version(ctx.runtime, scope)
    if version["artifact_id"] != base_id:
        raise CommandError("revision_conflict", "Preparation proposal is based on a stale graph version")
    if scope.mode == "predict" and proposal.get("observation_guided"):
        raise invalid_payload("an observation-guided proposal requires EXPLAIN mode")
    original = _read_artifact(ctx.runtime, base_id)
    try:
        graph = _core().expand_graph(original, proposal)
    except ValueError as error:
        raise invalid_payload(str(error)) from error
    return _publish_graph(ctx, scope, graph, previous=original)


def _uploaded_asset(ctx: CommandContext, scope: PreparationScope, upload_id: Any) -> tuple[str, dict[str, Any]]:
    upload = get_upload(ctx.runtime, upload_id)
    if upload["state"] != "published" or upload["kind"] != ARTIFACT_KIND:
        raise invalid_payload("Preparation import requires published artifact uploads")
    if upload["project_id"] != scope.project_id or upload["paper_id"] not in (None, scope.paper_id):
        raise invalid_payload("Preparation upload does not belong to the reaction's project and paper")
    digest = _digest(upload["sha256"])
    return digest, _read_artifact(ctx.runtime, digest)


def handle_import(ctx: CommandContext, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Admit CLI output by its published upload IDs and original artifact digest."""
    scope = _scope(ctx, payload, allowed={"manifest_upload_id", "graph_upload_id"})
    manifest_digest, manifest = _uploaded_asset(ctx, scope, payload.get("manifest_upload_id"))
    graph_digest, graph = _uploaded_asset(ctx, scope, payload.get("graph_upload_id"))
    if manifest.get("schema_version") != MANIFEST_SCHEMA or manifest.get("mode") != scope.mode:
        raise invalid_payload("manifest type or research mode is inconsistent with the import")
    artifacts, records = manifest.get("artifacts"), manifest.get("records")
    if not isinstance(artifacts, list) or not isinstance(records, list):
        raise invalid_payload("Preparation manifest must list artifacts and record outcomes")
    expected = {
        "artifact_id": f"sha256_{graph_digest}",
        "path": f"graphs/{graph_digest}.json",
        "sha256": graph_digest,
        "schema_version": GRAPH_SCHEMA,
        "graph_id": graph.get("graph_id"),
        "reaction_id": scope.reaction_id,
    }
    selected = [item for item in artifacts if isinstance(item, dict) and item.get("artifact_id") == expected["artifact_id"]]
    if len(selected) != 1 or any(selected[0].get(key) != value for key, value in expected.items()):
        raise invalid_payload("the manifest artifact does not match the uploaded graph bytes and identity")
    coverage = graph.get("coverage")
    if not isinstance(coverage, dict) or manifest.get("ruleset_version") != coverage.get("ruleset_version"):
        raise invalid_payload("the manifest rule version does not match the uploaded graph")
    if not any(
        isinstance(row, dict) and row.get("artifact_id") == expected["artifact_id"]
        and row.get("reaction_id") == scope.reaction_id and row.get("status") in ("ready", "partial")
        and row["status"] == coverage.get("status")
        for row in records
    ):
        raise invalid_payload("the manifest lacks a successful or partial record for the uploaded graph")
    try:
        record = _reviewed_record(ctx.runtime, scope)
        original = _core().compile_reaction(record, config={"mode": scope.mode})
    except ValueError as error:
        raise invalid_payload(str(error)) from error
    if graph.get("initial_marking") != original["initial_marking"]:
        raise invalid_payload("imported graph inventory differs from the verified reaction")
    if graph.get("observations") and graph["observations"] != original.get("observations"):
        raise invalid_payload("imported observations differ from the verified reaction")
    return {
        **_publish_graph(ctx, scope, graph, previous=_previous_graph(ctx.runtime, scope), uploaded_artifact_id=graph_digest),
        "manifest_sha256": manifest_digest,
    }


def _compile_batch_row(ctx: CommandContext, row: Any) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise invalid_payload("each batch reaction must be an object")
    expected_revision = row.get("expected_revision", 0)
    if type(expected_revision) is not int or expected_revision < 0:
        raise invalid_payload("expected_revision must be an integer >= 0")
    payload = {key: value for key, value in row.items() if key != "expected_revision"}
    scope = PreparationScope.from_payload(payload)
    payload["mode"] = scope.mode
    command_key = payload_digest([ctx.command.aggregate_id, payload, expected_revision])
    command_id = f"cmd_prepare_{command_key}"
    previous = ctx.runtime.db.get_operation(command_id)
    # After an interruption resume an incomplete row only if its aggregate
    # still belongs to its interrupted command. Unchanged successful rows replay.
    while previous and previous["status"] == "failed":
        error = json.loads(previous["error_json"] or "{}")
        if error.get("code") != "interrupted":
            break
        expected_revision = previous["revision_after"]
        command_id = f"cmd_prepare_{command_key}_{expected_revision}"
        previous = ctx.runtime.db.get_operation(command_id)
    try:
        result = ctx.runtime.execute_command({
            "command_id": command_id,
            "command_type": "preparation.compile",
            "aggregate_type": AGGREGATE_TYPE,
            "aggregate_id": scope.aggregate_id,
            "expected_revision": expected_revision,
            "idempotency_key": command_id,
            "payload": payload,
        }, actor=ctx.actor)
    except CommandError as error:
        return {"status": "failed", "command_id": command_id, "error": error.to_body()}
    if result.status in ("accepted", "running"):
        raise CommandError("revision_conflict", "batch reaction is already running")
    return {"status": result.result["status"], "command_id": command_id, **result.result}


def handle_batch(ctx: CommandContext, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Run the same single-reaction service command for each independent scope."""
    if ctx.command.execution_mode != "dry_run":
        raise invalid_payload("Preparation commands use execution_mode=dry_run and perform no QC")
    rows = payload.get("reactions")
    if set(payload) != {"reactions"} or not isinstance(rows, list) or not rows:
        raise invalid_payload("preparation.batch requires a nonempty reactions array")
    results = []
    counts = {"ready": 0, "partial": 0, "failed": 0}
    for index, row in enumerate(rows):
        try:
            result = _compile_batch_row(ctx, row)
        except CommandError as error:
            result = {"status": "failed", "error": error.to_body()}
        counts[result["status"]] += 1
        results.append({"index": index, "reaction_id": row.get("reaction_id") if isinstance(row, dict) else None, **result})
    status = "ready" if counts["ready"] == len(rows) else "failed" if counts["failed"] == len(rows) else "partial"
    return {"status": status, "counts": counts, "rows": results}
