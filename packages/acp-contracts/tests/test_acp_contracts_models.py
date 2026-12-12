"""Generated models: forward / backward compatibility vectors, strict JSON typing, declared extra-field policy."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from acp_contracts import models

from conftest import SCHEMAS_DIR, compat_entries, load_tool_module

PARAM = pytest.mark.parametrize
SCHEMA_FILES = sorted(path.name for path in SCHEMAS_DIR.glob("*.schema.json"))
ROOT_MODELS = {
    "cli_envelope.v1": "CliEnvelope",
    "computation_asset.v1": "ComputationAssetFile",
    "compute_spec.v1": "ComputeSpec",
    "legacy_status_crosswalk.v1": "LegacyStatusCrosswalk",
    "path_bundle.v1": "PathBundle",
    "rph.electron_flow_proposal.v1": "ElectronFlowProposalV1",
    "rph.reaction_graph.v2": "ReactionGraphV2",
    "seed_proposal.v1": "SeedProposal",
    "states.v1": "ComputationEvidenceState",
    "status_crosswalk.v1": "StatusCrosswalkResult",
    "validation_result.v1": "ValidationResult",
}
ALL_MODELS = [name for name in dir(models) if not name.startswith("_") and isinstance(getattr(models, name), type) and issubclass(getattr(models, name), BaseModel)]


@PARAM("case", compat_entries(), ids=lambda case: case["id"])
def test_compat_vector(case):
    model: type[BaseModel] = getattr(models, case["model"])
    if case["expect"] == "valid":
        parsed = model.model_validate(case["document"])
        # nothing is lost, coerced or added: the model round-trips the document exactly
        assert parsed.model_dump(exclude_unset=True) == case["document"]
        return
    with pytest.raises(ValidationError) as info:
        model.model_validate(case["document"])
    errors = info.value.errors()
    assert errors, case["id"]
    if "loc" in case:
        wanted = tuple(case["loc"])
        matching = [error for error in errors if tuple(error["loc"]) == wanted]
        assert matching, (case["id"], [(error["loc"], error["type"]) for error in errors])
        if case["id"].split(".")[-1].startswith("missing_"):
            assert matching[0]["type"] == "missing"  # the structured error names the missing field
    if "rule" in case:
        assert any(case["rule"] in error["msg"] for error in errors), (case["id"], [error["msg"] for error in errors])


def test_compat_vectors_cover_every_document_schema(compat_vectors):
    """Every schema that describes wire documents has valid and invalid cases.

    ``legacy_status_crosswalk.v1`` describes the crosswalk table itself; the real
    table and a mutated one are exercised in test_acp_contracts_crosswalk.py.
    """

    covered = {case["id"].rsplit(".", 1)[0] for case in compat_vectors["cases"]}
    for schema_id in ROOT_MODELS:
        if schema_id == "legacy_status_crosswalk.v1":
            continue
        assert schema_id.rsplit(".", 1)[0] in covered, schema_id
    for case in compat_vectors["cases"]:
        if case["id"].endswith(".unknown_field"):
            assert case["expect"] in {"valid", "invalid"}


def every_schema() -> list[dict[str, Any]]:
    return [json.loads((SCHEMAS_DIR / name).read_text(encoding="utf-8")) for name in SCHEMA_FILES]


def test_declared_extra_field_policy_matches_the_generated_models():
    """Each schema states whether unknown fields are tolerated; the generated model does exactly that."""

    assert len(SCHEMA_FILES) == len(ROOT_MODELS)
    for document in every_schema():
        schema_id = document["x-schema-id"]
        policy = document["x-extra-fields"]
        root: type[BaseModel] = getattr(models, ROOT_MODELS[schema_id])
        assert root.model_config.get("extra") == ("allow" if policy == "allow" else "forbid"), schema_id
        declared = set(document["properties"])
        for name, field in root.model_fields.items():
            assert name in declared, (schema_id, name)


def test_unknown_field_behaves_as_declared_and_missing_required_is_a_structured_error():
    extra_ok = {"CliEnvelope": {"schema_version": "rph.compute.envelope.v1", "command": "x", "ok": True, "exit_code": 0, "request_id": None, "error": None, "data": None}}
    model = models.CliEnvelope.model_validate({**extra_ok["CliEnvelope"], "brand_new": 1})
    assert model.model_extra == {"brand_new": 1}
    with pytest.raises(ValidationError) as info:
        models.CliEnvelope.model_validate({k: v for k, v in extra_ok["CliEnvelope"].items() if k != "command"})
    (error,) = info.value.errors()
    assert error["type"] == "missing" and error["loc"] == ("command",)
    with pytest.raises(ValidationError) as info:
        models.ComputeSpec.model_validate({"schema_version": "1.0", "request_id": "r", "capability_id": "qc.x", "execution_policy": {"provider": "p", "implementation_version": "1", "protocol_sha256": "0" * 64, "execution_mode": "dry_run"}, "inputs": [], "required_evidence": [], "output": {"relative_path": "o/"}, "typo": 1})
    (error,) = info.value.errors()
    assert error["type"] == "extra_forbidden" and error["loc"] == ("typo",)


def test_scalars_are_strict_json_types():
    base = {"schema_version": "rph.compute.envelope.v1", "command": "x", "ok": True, "exit_code": 0, "request_id": None, "error": None, "data": None}
    for field, bad in (("exit_code", "4"), ("exit_code", True), ("exit_code", 2.5), ("ok", "yes"), ("ok", 1), ("command", 5), ("request_id", 7)):
        with pytest.raises(ValidationError):
            models.CliEnvelope.model_validate({**base, field: bad})
    assert models.AssetFileEntry.model_validate({"kind": "log", "path": "a/b.out", "size_bytes": 2.0}).size_bytes == 2  # 2.0 IS a JSON integer
    assert models.CliEnvelope.model_validate({**base, "exit_code": 0.0}).exit_code == 0
    spec = {"schema_version": "1.0", "request_id": "r", "capability_id": "qc.x", "execution_policy": {"provider": "p", "implementation_version": "1", "protocol_sha256": "0" * 64, "execution_mode": "dry_run"}, "inputs": [{"artifact_id": "a", "relative_path": "i/x.xyz", "sha256": "1" * 64}], "required_evidence": [], "output": {"relative_path": "o/"}}
    with pytest.raises(ValidationError):
        models.ComputeSpec.model_validate({**spec, "inputs": (spec["inputs"][0],)})  # a tuple is not a JSON array
    assert models.ComputeSpec.model_validate(spec).inputs[0].sha256 == "1" * 64


def test_optional_non_nullable_field_absent_is_none_and_explicit_null_is_rejected():
    asset = {"asset_id": "qc_1", "level": "L2", "job_type": "ts_opt", "role": "ts", "status": "done", "geometry_sha256": "x", "engine": "orca", "units": {}, "files": [], "evidence": {}}
    assert models.ComputationAsset.model_validate(asset).synthetic is None  # absent = unknown
    with pytest.raises(ValidationError) as info:
        models.ComputationAsset.model_validate({**asset, "synthetic": None})
    assert info.value.errors()[0]["loc"] == ("synthetic",)
    nullable = {"execution_state": "completed", "validation_state": "not_run", "execution_mode": "real"}
    assert models.ComputationEvidenceState.model_validate(nullable).execution_mode == "real"
    assert models.LegacyProvenance.model_validate({"source_system": "a.b", "legacy_status": None, "rule_ids": [], "missing_evidence": [], "notes": []}).legacy_status is None
    # a block of the crosswalk result is either a state object or null -- never anything else
    with pytest.raises(ValidationError):
        models.StatusCrosswalkResult.model_validate({"schema_version": "status_crosswalk.v1", "review": "verified", "computation": None, "legacy_provenance": {"source_system": "a.b", "legacy_status": None, "rule_ids": [], "missing_evidence": [], "notes": []}})
    with pytest.raises(ValidationError):
        models.StatusCrosswalkResult.model_validate({"schema_version": "status_crosswalk.v1", "review": None, "computation": {"execution_state": "done"}, "legacy_provenance": {"source_system": "a.b", "legacy_status": None, "rule_ids": [], "missing_evidence": [], "notes": []}})
    with pytest.raises(ValidationError):  # with_complete_evidence is a Verdict or null, not "anything"
        models.LegacyStatusCrosswalk.model_validate({**models.CROSSWALK, "review_rules": [{**models.CROSSWALK["review_rules"][0], "with_complete_evidence": {"lifecycle_stage": "decided", "review_verdict": "verifed"}}]})


def test_every_model_builds_a_json_schema_and_is_exported():
    for name in ALL_MODELS:
        model = getattr(models, name)
        assert name in models.__all__, name
        assert model.__doc__, name
        schema = model.model_json_schema()
        assert isinstance(schema, dict) and schema.get("type") == "object"
    for name in models.__all__:
        assert hasattr(models, name), name


def test_states_root_and_crosswalk_block_are_one_definition():
    annotation = models.StatusCrosswalkResult.model_fields["computation"].annotation
    assert models.ComputationEvidenceState in getattr(annotation, "__args__", ())


def test_generated_module_header_and_digests():
    source = (SCHEMAS_DIR.parent.parent / "acp_contracts" / "models.py").read_text(encoding="utf-8")
    assert source.startswith('"""GENERATED - do not edit.')
    assert set(models.SCHEMA_SHA256) == set(ROOT_MODELS)
    load = load_tool_module("generate")
    for name in SCHEMA_FILES:
        assert models.SCHEMA_SHA256[name[: -len(".schema.json")]] == load.sha256_file(SCHEMAS_DIR / name), name
