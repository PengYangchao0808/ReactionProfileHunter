"""Explicit locator for the vendored ChemEx V2 contracts (decision D-002).

``rph_e.contracts.v2`` is a byte-identical copy of
``dsh-plugin-chemdata/contracts/v2/{jcs.py,schemas,fixtures,schema-manifest.json}``
frozen at ChemEx ``ce90eff``. RPH is the authoritative Python side; the ChemEx
tree keeps its copy frozen and read-only for TypeScript. Drift between the two
copies is caught by ``tests/test_rph_e_contracts.py``.

Unlike the original ``chemex_local.workspace.hashing`` this module never walks
parent directories and never honours a process-environment override: the
contract lives inside ``rph_e`` and is located from ``__file__`` only. That is
what makes the vendored copy authoritative for an installed package.
"""

from __future__ import annotations

import functools
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "HASH_ALGORITHM",
    "ContractError",
    "canonical_json",
    "contracts_dir",
    "fixture_path",
    "fixtures_dir",
    "jcs_path",
    "journal_line_hash",
    "load_fixture",
    "load_jcs",
    "load_schema",
    "load_schema_manifest",
    "schema_manifest_path",
    "schema_path",
    "schemas_dir",
    "sha256_hex",
    "v2_dir",
]

CONTRACTS_DIR = Path(__file__).resolve().parent
V2_DIR = CONTRACTS_DIR / "v2"

#: ``schema_version`` of the frozen wire objects (``contracts/v2/model.ts``).
CONTRACT_SCHEMA_VERSION = "2.0.0"

#: Tag that keeps the RFC 8785 / SHA-256 family separate from the RPH V5 hash
#: family (plan §9.3). Every E-layer digest is tagged with this string.
HASH_ALGORITHM = "rfc8785-jcs+sha-256"

#: Name the vendored module is registered under; fixed so repeated loads of
#: ``jcs.py`` cannot create two competing ``ContractError`` classes.
_JCS_MODULE_NAME = "rph_e_contracts_v2_jcs"


def contracts_dir() -> Path:
    """Root directory of the vendored contract (``rph_e/contracts``)."""
    return CONTRACTS_DIR


def v2_dir() -> Path:
    """Directory of the frozen ``contracts/v2`` copy."""
    return V2_DIR


def jcs_path() -> Path:
    """Explicit path of the vendored RFC 8785 implementation."""
    path = V2_DIR / "jcs.py"
    if not path.is_file():  # pragma: no cover - packaging defect
        raise FileNotFoundError(
            f"vendored contracts/v2/jcs.py is missing at {path}; rph_e must ship its own copy"
        )
    return path


def schemas_dir() -> Path:
    """Directory holding the 14 frozen JSON schemas."""
    return V2_DIR / "schemas"


def fixtures_dir() -> Path:
    """Directory holding the frozen golden fixtures."""
    return V2_DIR / "fixtures"


def schema_manifest_path() -> Path:
    """Path of ``schema-manifest.json`` (sha256 of every frozen schema)."""
    return V2_DIR / "schema-manifest.json"


@functools.lru_cache(maxsize=1)
def load_jcs() -> ModuleType:
    """Load the vendored ``jcs.py`` once and return the module.

    The file is a frozen contract artefact, not an installed package module, so
    it is imported from its explicit path. Loading it here (instead of walking
    parents in ``workspace.hashing``) keeps one authoritative implementation.
    """
    spec = importlib.util.spec_from_file_location(_JCS_MODULE_NAME, jcs_path())
    if spec is None or spec.loader is None:  # pragma: no cover - interpreter defect
        raise ImportError(f"cannot load the vendored JCS implementation at {jcs_path()}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_JCS = load_jcs()

#: Re-exported so callers import one namespace, never a second JCS copy.
ContractError = _JCS.ContractError
canonical_json = _JCS.canonical_json
journal_line_hash = _JCS.journal_line_hash
sha256_hex = _JCS.sha256_hex


def load_schema_manifest() -> dict[str, Any]:
    """Read ``schema-manifest.json`` (``{"schema_version", "files": [...]}``)."""
    value = json.loads(schema_manifest_path().read_text(encoding="utf-8"))
    if not isinstance(value, dict):  # pragma: no cover - frozen artefact
        raise ContractError("invalid_schema_manifest", "schema-manifest.json must be an object")
    return value


def schema_path(name: str) -> Path:
    """Path of one frozen schema; *name* may omit ``schemas/`` and ``.json``."""
    file_name = name if name.endswith(".json") else f"{name}.schema.json"
    return schemas_dir() / file_name


def load_schema(name: str) -> dict[str, Any]:
    """Read one frozen schema document."""
    return json.loads(schema_path(name).read_text(encoding="utf-8"))


def fixture_path(name: str) -> Path:
    """Path of one frozen golden fixture (``.json`` appended when absent)."""
    file_name = name if name.endswith(".json") else f"{name}.json"
    return fixtures_dir() / file_name


def load_fixture(name: str) -> Any:
    """Read one frozen golden fixture."""
    return json.loads(fixture_path(name).read_text(encoding="utf-8"))
