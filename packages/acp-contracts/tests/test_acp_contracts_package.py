"""Distribution metadata, documented files and the standalone vector check."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

import acp_contracts
from acp_contracts import models

from conftest import CONTRACTS_DIR, PACKAGE_PYTHON_DIR, PROJECT_DIR, VECTORS_DIR

PYPROJECT = PROJECT_DIR / "pyproject.toml"


def test_pyproject_declares_the_kernel_as_an_independent_distribution():
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    project = data["project"]
    assert project["name"] == "acp-contracts" and project["version"] == acp_contracts.__version__ == "0.1.0"
    assert project["requires-python"] == ">=3.11"
    assert project["dependencies"] == ["pydantic>=2.0"], "pydantic only: nothing else is imported by the package"
    assert "scripts" not in project and "entry-points" not in project and "script-files" not in project
    assert data["build-system"]["build-backend"] == "setuptools.build_meta"
    # the import package lives at the repository root and is mapped explicitly
    assert data["tool"]["setuptools"]["package-dir"] == {"": "../.."}
    assert data["tool"]["setuptools"]["packages"] == ["acp_contracts", "acp_contracts.legacy"]
    assert data["tool"]["setuptools"]["package-data"] == {"acp_contracts": ["py.typed"]}


def test_public_surface_is_complete():
    assert acp_contracts.__all__ == ["HASH_ALGORITHM", "CanonicalizationError", "__version__", "canonical_bytes", "canonical_text", "digest", "verify_digest"]
    for name in acp_contracts.__all__:
        assert hasattr(acp_contracts, name), name
    assert (PACKAGE_PYTHON_DIR / "py.typed").is_file()


def test_documented_layout():
    assert (PROJECT_DIR / "README.md").is_file()
    readme = (PROJECT_DIR / "README.md").read_text(encoding="utf-8")
    assert "sdist" in readme and "NOT verified" in readme  # the limitation is stated
    assert "repository root" in readme
    protocol = (CONTRACTS_DIR / "PROTOCOL.md").read_text(encoding="utf-8")
    for schema_id in ("cli_envelope.v1", "states.v1", "status_crosswalk.v1", "legacy_status_crosswalk.v1", "compute_spec.v1", "computation_asset.v1", "path_bundle.v1", "seed_proposal.v1", "validation_result.v1"):
        assert schema_id in protocol, schema_id
    for name in (acp_contracts.HASH_ALGORITHM, "rfc8785-jcs+sha-256", "rph.v5.sorted-json+sha256", "rph.service.sorted-json+sha256"):
        assert name in protocol, name
    assert {path.name for path in VECTORS_DIR.glob("*.json")} == {"canonical.v1.json", "legacy-hash.v1.json", "crosswalk.v1.json", "compat.v1.json"}
    assert (CONTRACTS_DIR / "generated" / "typescript" / "acp_contracts.d.ts").is_file()


def test_standalone_vector_check_passes_with_the_checkout_package():
    completed = subprocess.run(
        [sys.executable, str(PROJECT_DIR / "tools" / "check_vectors.py"), str(VECTORS_DIR)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=str(PROJECT_DIR),
        env={"PYTHONPATH": str(PACKAGE_PYTHON_DIR.parent), "PYTHONIOENCODING": "utf-8", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.strip().endswith("OK")
    assert "canonical.v1.json:" in completed.stdout and "crosswalk.v1.json:" in completed.stdout and "legacy-hash.v1.json:" in completed.stdout


def test_computeport_envelope_reconciliation():
    """The `cli_envelope.v1` schema and the shipped ComputePort envelope agree (reconciled 2026-12-10).

    The schema is `x-draft`; its first real consumer is `rph_service.compute_port`.  The two
    were reconciled by aligning the draft to the shipped producer (wire version literal,
    `command: null` for a usage error), after which every envelope the producer emits is
    valid against the generated `models.CliEnvelope`.  Key ORDER is not asserted: a JSON
    object is unordered, and the protocol's digests use the canonical sorted form.
    """

    compute_port = pytest.importorskip("rph_service.compute_port", reason="NOT_VERIFIED: rph_service.compute_port is not importable here")
    schema = json.loads((CONTRACTS_DIR / "schemas" / "cli_envelope.v1.schema.json").read_text(encoding="utf-8"))
    assert schema["x-draft"] is True

    # The wire version literal is the producer's, not a second convention.
    assert schema["properties"]["schema_version"]["const"] == compute_port.ENVELOPE_SCHEMA

    success = compute_port._envelope("capabilities", None, data={"capabilities": []})
    assert set(success) == set(schema["properties"]) == set(schema["required"])  # the same seven keys
    assert models.CliEnvelope.model_validate(success) is not None

    for code in (1, 2, 3, 4, 5):
        envelope = compute_port.failure_envelope("submit", "req-1", compute_port.ComputePortError("some_code", "message", exit_code=code, details={"k": 1}))
        assert set(envelope["error"]) == set(schema["properties"]["error"]["properties"]) == {"code", "message", "retryable", "details"}
        assert envelope["error"]["retryable"] is (code == 4)  # the schema rule: exit 4 is the only retryable outcome
        assert envelope["ok"] is False and envelope["exit_code"] == code and envelope["error"] is not None
        assert models.CliEnvelope.model_validate(envelope) is not None, envelope
        assert compute_port.failure_envelope("submit", None, compute_port.ComputePortError("some_code", "message", exit_code=code)).get("request_id") is None

    # A usage error (the command line itself could not be parsed) is a real output category:
    # command and request_id are null, exit class 2, and the envelope still validates.
    usage = compute_port.failure_envelope(None, None, compute_port._invalid("usage"))
    assert usage["command"] is None and usage["request_id"] is None
    assert usage["ok"] is False and usage["exit_code"] == 2
    assert models.CliEnvelope.model_validate(usage) is not None

    # Nothing outside the reconciled schema is silently tolerated: a wrong version or a
    # non-null error on success must be rejected by the generated model.
    with pytest.raises(ValidationError):
        models.CliEnvelope.model_validate({**success, "schema_version": "cli_envelope.v1"})
    with pytest.raises(ValidationError):
        models.CliEnvelope.model_validate({**success, "error": {"code": "x", "message": "y", "retryable": False, "details": {}}})
