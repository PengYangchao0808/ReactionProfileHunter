"""Zero-diff gate of the generated code and the structural check of every schema file."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from acp_contracts import models

from conftest import CONTRACTS_DIR, PACKAGE_PYTHON_DIR, RPH_ROOT, TOOLS_DIR, load_tool_module

GENERATED_PY = PACKAGE_PYTHON_DIR / "models.py"
GENERATED_TS = CONTRACTS_DIR / "generated" / "typescript" / "acp_contracts.d.ts"
EXPECTED_SCHEMAS = {
    "cli_envelope.v1",
    "computation_asset.v1",
    "compute_spec.v1",
    "legacy_status_crosswalk.v1",
    "path_bundle.v1",
    "rph.electron_flow_proposal.v1",
    "rph.reaction_graph.v2",
    "seed_proposal.v1",
    "states.v1",
    "status_crosswalk.v1",
    "validation_result.v1",
}


def lf(path: Path) -> str:
    """Committed text with CRLF normalised (git may re-checkout with CRLF; generators always write LF)."""

    return path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")


def test_models_py_is_byte_identical_to_a_fresh_generation():
    generate = load_tool_module("generate")
    fresh = generate.generate()
    assert fresh == lf(GENERATED_PY)
    assert generate.generate() == fresh  # deterministic: no time stamps, no environment dependence
    assert GENERATED_PY.read_bytes().count(b"\r\n") == 0, "the committed generated file must keep LF line endings"


def test_generator_cli_check_mode_accepts_the_committed_file(tmp_path: Path):
    environment = {"PYTHONIOENCODING": "utf-8", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    for args in (["--check"], ["--out", str(tmp_path)]):
        completed = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "generate.py"), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=environment,
        )
        assert completed.returncode == 0, completed.stderr
    assert (tmp_path / "models.py").read_bytes().replace(b"\r\n", b"\n") == GENERATED_PY.read_bytes().replace(b"\r\n", b"\n")


def test_typescript_is_byte_identical_to_a_fresh_generation(tmp_path: Path, node_bin: str):
    completed = subprocess.run(
        [node_bin, str(TOOLS_DIR / "generate_ts.mjs"), "--out", str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    fresh = (tmp_path / "acp_contracts.d.ts").read_bytes()
    assert fresh == lf(GENERATED_TS).encode("utf-8")
    again = tmp_path / "again"
    completed = subprocess.run(
        [node_bin, str(TOOLS_DIR / "generate_ts.mjs"), "--out", str(again)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0 and (again / "acp_contracts.d.ts").read_bytes() == fresh  # deterministic
    completed = subprocess.run([node_bin, str(TOOLS_DIR / "generate_ts.mjs"), "--check"], capture_output=True, text=True, encoding="utf-8", check=False)
    assert completed.returncode == 0, completed.stderr


def test_generated_headers():
    assert lf(GENERATED_PY).startswith('"""GENERATED - do not edit.')
    assert "acp.canonical-json.v1" in lf(GENERATED_PY)
    typescript = lf(GENERATED_TS)
    assert typescript.startswith("/* GENERATED - do not edit.")
    for fragment in (
        "export interface CliEnvelope {",
        "export interface CliEnvelopeError {",
        "export interface LegacyProvenance {",
        "export interface EvidenceFields {",
        "export interface CanonicalAxes {",
        "export type ExecutionState =",
        "export interface ComputeSpec {",
        "export interface ComputationAssetFile {",
        "export interface StatusCrosswalkResult {",
        "export interface PathBundle {",
        "@rule non_real_evidence_is_never_validated",
        "@pattern ^[0-9a-f]{64}$",
    ):
        assert fragment in typescript, fragment
    assert "STRUCTURAL TYPES ONLY" in typescript


def test_typescript_declares_every_model_and_alias_exactly_once():
    """The TypeScript side names the same models and scalar definitions as the Python side."""

    typescript = lf(GENERATED_TS)
    declared = re.findall(r"^export (?:interface|type) ([A-Za-z0-9_]+)", typescript, flags=re.MULTILINE)
    assert len(declared) == len(set(declared)), "a type is declared twice"
    expected = {name for name in models.__all__ if name not in {"CROSSWALK", "CROSSWALK_JSON", "SCHEMA_SHA256"}}
    assert set(declared) == expected, (sorted(set(declared) - expected), sorted(expected - set(declared)))
    # every named type used in a type position is declared (no dangling reference)
    body = re.sub(r"/\*.*?\*/", "", typescript, flags=re.DOTALL)
    used = set(re.findall(r"(?<![\w.\"'`])([A-Z][A-Za-z0-9]+)(?=\??[\s\[,;)<]|$)", body, flags=re.MULTILINE))
    used -= {"GENERATED", "TypeScript", "STRUCTURAL", "JSON", "Validate", "NEVER", "Record"}  # prose + the built-in Record<K, V>
    assert used <= set(declared), sorted(used - set(declared))


# -- the schemas are well formed (small own checker; `jsonschema` is not installed) --


def test_every_schema_passes_the_structural_checker():
    generate = load_tool_module("generate")
    files = generate.schema_files()
    assert {path.name[: -len(".schema.json")] for path in files} == EXPECTED_SCHEMAS
    for path, (name, document) in zip(files, generate.load_schemas()):
        assert path.name == name
        assert generate.check_schema_structure(document, name) == [], name
    assert generate.shared_definition_problems(generate.load_schemas()) == []


def test_the_checker_rejects_malformed_schemas():
    generate = load_tool_module("generate")
    good = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:acp:contracts:x.v1",
        "title": "X",
        "x-schema-id": "x.v1",
        "x-extra-fields": "forbid",
        "description": "toy",
        "type": "object",
        "additionalProperties": False,
        "required": ["a"],
        "properties": {"a": {"$ref": "#/$defs/A"}},
        "$defs": {"A": {"type": "string", "minLength": 2}},
    }
    assert generate.check_schema_structure(good, "x.v1.schema.json") == []

    def problems(**changes):
        document = json_roundtrip(good)
        document.update(changes)
        return generate.check_schema_structure(document, "x.v1.schema.json")

    assert problems(patternProperties={})  # unknown keyword
    assert problems(properties={"a": {"$ref": "#/$defs/Missing"}})  # dangling reference
    assert problems(required=["a", "b"])  # required field not declared
    assert problems(**{"$defs": {"A": {"type": "string", "minLength": 5, "maxLength": 2}}})  # inconsistent bounds
    assert problems(**{"$defs": {"A": {"type": "strng"}}})  # invalid type
    assert problems(**{"$schema": "http://json-schema.org/draft-07/schema#"})
    assert problems(**{"x-extra-fields": "maybe"})
    assert problems(**{"$defs": {"A": {"type": "string", "pattern": "("}}})  # pattern does not compile
    assert problems(properties={"a": {"$ref": "#/$defs/A", "minLength": 1}})  # $ref with a sibling constraint


def json_roundtrip(document):
    return json.loads(json.dumps(document))


def test_generator_refuses_constructs_it_cannot_map():
    """Inside the checker's subset the emitter still raises rather than approximating."""

    generate = load_tool_module("generate")

    def toy(properties):
        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "urn:acp:contracts:y.v1",
            "title": "Y",
            "x-schema-id": "y.v1",
            "x-extra-fields": "forbid",
            "description": "toy",
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
        }

    # a nullable inline object is supported (CliEnvelope.error uses it) ...
    inline_nullable = {"a": {"type": ["object", "null"], "additionalProperties": True, "required": ["b"], "properties": {"b": {"type": "string"}}}}
    assert "class YA(" in generate.Generator([("y.v1.schema.json", toy(inline_nullable))], {}).render()
    # ... but these are refused instead of approximated:
    with pytest.raises(generate.UnsupportedSchema):  # a format the emitter does not assert
        generate.Generator([("y.v1.schema.json", toy({"a": {"type": "string", "format": "email"}}))], {}).render()
    second = ("z.v1.schema.json", {**toy({"a": {"type": "integer"}}), "x-schema-id": "z.v1"})
    with pytest.raises(generate.UnsupportedSchema):  # two different object schemas with the same name
        generate.Generator([("y.v1.schema.json", toy({"a": {"type": "string"}})), second], {}).render()
    with pytest.raises(generate.UnsupportedSchema):  # a typed member inside allOf
        generate.Generator([("y.v1.schema.json", toy({"a": {"type": "string", "allOf": [{"minLength": 2}]}}))], {}).render()
    with pytest.raises(generate.UnsupportedSchema):  # a property whose name collides with the Pydantic namespace
        generate.Generator([("y.v1.schema.json", toy({"model_config": {"type": "string"}}))], {}).render()


def test_schema_digests_in_the_generated_module_are_current():
    generate = load_tool_module("generate")
    assert set(models.SCHEMA_SHA256) == EXPECTED_SCHEMAS
    for path in generate.schema_files():
        assert models.SCHEMA_SHA256[path.name[: -len(".schema.json")]] == generate.sha256_file(path), path.name
