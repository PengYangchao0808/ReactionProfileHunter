"""S0 gate: the vendored ChemEx V2 contract is byte-frozen and reproducible.

Gates (task card R3-1a S0, decision D-002):

* every vendored file is byte-identical to the pinned ChemEx source copy
  (read-only: the ChemEx tree is never written);
* ``schema-manifest.json`` still hashes the 14 vendored schemas;
* replaying the golden ``journal-chain.json`` through the *vendored* ``jcs.py``
  reproduces ``journal-chain.expected.json`` exactly, twice, identically;
* the contract is located explicitly inside ``rph_e`` (no parent walk, no
  environment override).
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from rph_e import contracts

REPO_ROOT = Path(__file__).resolve().parents[1]
_CONTRACT_V2 = contracts.v2_dir()


def _candidate_chemex_v2_dirs() -> list[Path]:
    """Read-only locations of the frozen ChemEx contract copy.

    The environment variable wins; otherwise try the sibling layout used by the
    integration checkout. The list intentionally contains no user-specific path.
    """
    candidates: list[Path] = []
    override = os.environ.get("RPH_E_CHEMX_CONTRACTS_SOURCE")
    if override:
        candidates.append(Path(override).expanduser())
    candidates.append(REPO_ROOT.parent.parent / "Phobol" / "dsh-plugin-chemdata" / "contracts" / "v2")
    candidates.append(REPO_ROOT.parent / "dsh-plugin-chemdata" / "contracts" / "v2")
    return candidates


def _chemex_v2() -> Path:
    for candidate in _candidate_chemex_v2_dirs():
        if (candidate / "jcs.py").is_file():
            return candidate
    pytest.skip(
        "frozen ChemEx contracts/v2 source not found; set RPH_E_CHEMX_CONTRACTS_SOURCE "
        "to run the dual-copy drift gate"
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _vendored_relative_files() -> list[str]:
    """Every file that must be a byte-for-byte copy of the frozen contract."""
    files = ["jcs.py", "schema-manifest.json"]
    files.extend(sorted(f"schemas/{path.name}" for path in (_CONTRACT_V2 / "schemas").glob("*.schema.json")))
    files.extend(sorted(f"fixtures/{path.name}" for path in (_CONTRACT_V2 / "fixtures").glob("*.json")))
    return files


# --------------------------------------------------------------------------- #
# Vendored layout and locators
# --------------------------------------------------------------------------- #


def test_vendored_layout_is_complete() -> None:
    assert (_CONTRACT_V2 / "jcs.py").is_file()
    assert (_CONTRACT_V2 / "schema-manifest.json").is_file()
    assert len(list((_CONTRACT_V2 / "schemas").glob("*.schema.json"))) == 14
    # journal-chain (the S0 gate fixtures) + p05/synthetic native V2 fixtures
    # used by S1-S4; decision D-002 vendors the whole frozen fixtures directory.
    assert len(list((_CONTRACT_V2 / "fixtures").glob("*.json"))) == 11
    assert contracts.CONTRACT_SCHEMA_VERSION == "2.0.0"
    assert contracts.HASH_ALGORITHM == "rfc8785-jcs+sha-256"
    assert contracts.contracts_dir() == _CONTRACT_V2.parent


def test_explicit_locator_is_inside_the_package_and_ignores_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """The contract is located from ``__file__`` only (replaces the parent walk)."""
    monkeypatch.setenv("CHEMEX_CONTRACTS_JCS", r"Z:\does\not\exist\jcs.py")
    jcs = contracts.jcs_path()
    assert jcs.is_file()
    assert jcs == _CONTRACT_V2 / "jcs.py"
    assert jcs.resolve().is_relative_to(REPO_ROOT / "rph_e")
    # Repeated loads return the same module object (one ContractError class).
    assert contracts.load_jcs() is contracts.load_jcs()


# --------------------------------------------------------------------------- #
# Dual-copy drift gate: python authority == frozen TS-side copy
# --------------------------------------------------------------------------- #


def test_vendored_copy_is_byte_identical_to_chemex() -> None:
    source = _chemex_v2()
    mismatches = []
    for relative in _vendored_relative_files():
        source_file = source / relative
        assert source_file.is_file(), f"frozen ChemEx contract file missing: {source_file}"
        if _sha256(source_file) != _sha256(_CONTRACT_V2 / relative):
            mismatches.append(relative)
    assert not mismatches, f"vendored contract drifted from ChemEx copy: {mismatches}"


def test_schema_manifest_hashes_the_vendored_schemas() -> None:
    manifest = contracts.load_schema_manifest()
    assert manifest["schema_version"] == "2.0.0"
    entries = manifest["files"]
    assert len(entries) == 14
    manifest_paths = {entry["path"] for entry in entries}
    vendored_paths = {f"schemas/{path.name}" for path in (_CONTRACT_V2 / "schemas").glob("*.schema.json")}
    assert manifest_paths == vendored_paths
    for entry in entries:
        assert _sha256(_CONTRACT_V2 / entry["path"]) == entry["sha256"], entry["path"]
        schema = contracts.load_schema(Path(entry["path"]).name)
        assert isinstance(schema, dict)


# --------------------------------------------------------------------------- #
# Journal-chain replay: the S0 digest gate
# --------------------------------------------------------------------------- #


def _replay_journal_chain() -> dict[str, Any]:
    chain = contracts.load_fixture("journal-chain")
    assert isinstance(chain, list) and len(chain) == 3

    line_hashes = []
    body_hashes = []
    previous_hashes = []
    previous: str | None = None
    for line in chain:
        recomputed = contracts.journal_line_hash(line)
        assert recomputed == line["line_sha256"]
        assert line["previous_sha256"] == previous
        line_hashes.append(recomputed)
        body_hashes.append(contracts.sha256_hex(contracts.canonical_json(line["body"])))
        previous_hashes.append(line["previous_sha256"])
        previous = recomputed
    return {
        "line_sha256": line_hashes,
        "body_sha256": body_hashes,
        "previous_sha256": previous_hashes,
        "last_line_sha256": previous,
    }


def test_journal_chain_replay_matches_expected_digests() -> None:
    expected = contracts.load_fixture("journal-chain.expected")
    assert expected["schema_version"] == "2.0.0"
    replayed = _replay_journal_chain()
    for key in ("line_sha256", "body_sha256", "previous_sha256", "last_line_sha256"):
        assert replayed[key] == expected["journal"][key], key


def test_journal_chain_replay_is_idempotent() -> None:
    first = _replay_journal_chain()
    second = _replay_journal_chain()
    assert first == second
    # And the canonical text of every line round-trips through the vendored JCS.
    for line in contracts.load_fixture("journal-chain"):
        text = contracts.canonical_json(line)
        assert contracts.canonical_json(json.loads(text)) == text


def test_rfc8785_sample_vectors_match() -> None:
    expected = contracts.load_fixture("journal-chain.expected")
    samples = expected["samples"]
    assert [sample["name"] for sample in samples] == [
        "rfc8785-numbers",
        "utf16-sorting-and-surrogate-pairs",
        "string-escaping",
        "nested-mixed",
    ]
    for sample in samples:
        text = contracts.canonical_json(sample["value"])
        assert text == sample["canonical_text"], sample["name"]
        assert contracts.sha256_hex(text) == sample["canonical_sha256"], sample["name"]


# --------------------------------------------------------------------------- #
# Loader errors are stable contract errors
# --------------------------------------------------------------------------- #


def test_loader_rejects_missing_contract_files(tmp_path: Path) -> None:
    from rph_e.contracts import ContractError

    assert issubclass(ContractError, ValueError)
    with pytest.raises(FileNotFoundError):
        contracts.load_schema("model.unknown-does-not-exist")
