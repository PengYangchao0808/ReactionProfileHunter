"""Tests for the V5 real-asset integrity layer (rules A2/A3/A7; R3-4).

Everything here is synthetic: no QC process is launched and every file is
created in ``tmp_path``.  The tests cover

* the rule-A2 incremental asset contract (new-written real assets are strict,
  historical assets stay readable through the legacy adapter -- D-016);
* the rule-A7 file existence/SHA-256 review and the ``done`` semantics;
* the rule-A3 deterministic input fingerprint and the three-condition reuse
  gate (including negative cases A-2/F-1);
* the structured ``integrity_report.v1`` (no scientific-verdict field, no
  launch-guard bypass -- G-1/D-5).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rph_core.v5 import contracts
from rph_core.v5.planning import api
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning import integrity

FIXTURES = Path(__file__).resolve().parent / "v5_fixtures" / "m0"


# ---------------------------------------------------------------------------
# Synthetic real asset builder
# ---------------------------------------------------------------------------


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _file_entry(run_dir: Path, relative: str, kind: str, role: str, asset_id: str) -> dict[str, Any]:
    path = run_dir / relative
    return {
        "artifact_ref": f"{asset_id}:{path.name}",
        "kind": kind,
        "path": relative,
        "sha256": contracts.sha256_file(path),
        "size_bytes": path.stat().st_size,
        "mime_type": contracts.mime_type_for(path.name),
        "role": role,
    }


def _obligation(job_type: str = "single_point") -> dict[str, Any]:
    return {
        "obligation_id": "ob_integrity",
        "job_key": "abc123" * 10,
        "job_type": job_type,
        "job_spec": job_type,
        "level": "L2",
        "profile_id": "v5_L2_test",
        "engine": "orca",
        "engine_version": "6.1.1",
        "charge": 0,
        "multiplicity": 1,
        "job_options": {
            "engine": "orca",
            "task": "sp",
            "method": "r2SCAN-3c",
            "basis": "",
            "solvent": "",
            "solvent_model": "CPCM",
        },
    }


def _real_run(
    tmp_path: Path,
    *,
    observed_version: str | None = "6.1.1",
    terminated: bool = True,
    asset_id: str = "qc_real000001",
) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    """Create a run directory with one complete, valid real asset."""

    run_dir = tmp_path / "run"
    asset_dir = run_dir / "assets" / asset_id
    _write(asset_dir / "input.xyz", "3\nwater\nO 0 0 0.119\nH 0 0.763 -0.477\nH 0 -0.763 -0.477\n")
    _write(asset_dir / "input.inp", "! r2SCAN-3c sp\n* xyz 0 1\nO 0 0 0.12\nH 0 0.76 -0.48\nH 0 -0.76 -0.48\n*\n")
    _write(asset_dir / "output.out", "FINAL SINGLE POINT ENERGY -76.4\n****ORCA TERMINATED NORMALLY****\n")
    files = [
        _file_entry(run_dir, f"assets/{asset_id}/input.xyz", "input_xyz", "input", asset_id),
        _file_entry(run_dir, f"assets/{asset_id}/input.inp", "input_deck", "deck", asset_id),
        _file_entry(run_dir, f"assets/{asset_id}/output.out", "log", "log", asset_id),
    ]
    obligation = _obligation()
    input_sha = contracts.sha256_file(asset_dir / "input.xyz")
    deck_sha = contracts.sha256_file(asset_dir / "input.inp")
    asset = {
        "asset_id": asset_id,
        "job_key": obligation["job_key"],
        "obligation_id": obligation["obligation_id"],
        "run_id": "v5-integrity-run",
        "species_id": None,
        "step_id": None,
        "pathway_id": None,
        "conformer_id": None,
        "profile_id": obligation["profile_id"],
        "level": "L2",
        "job_type": "single_point",
        "job_spec": "single_point",
        "job_spec_options": dict(obligation["job_options"]),
        "role": "complex",
        "status": "done",
        "attempt": 1,
        "execution_mode": "real",
        "synthetic": False,
        "geometry_sha256": input_sha,
        "geometry_ref": input_sha,
        "atom_order_ref": "sha256:" + "b" * 64,
        "input_digest": "sha256:" + contracts.hash_json(
            {"input_geometry_sha256": input_sha, "input_deck_sha256": deck_sha}
        ),
        "output_digest": "sha256:" + contracts.hash_json({"artifacts": ["log"]}),
        "input_fingerprint": integrity.input_fingerprint(
            obligation, input_geometry_sha256=input_sha
        ),
        "observed_engine_version": observed_version,
        "engine": "orca",
        "engine_version": observed_version,
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": bool(terminated),
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": files,
        "energy": {
            "value": -76.4,
            "unit": "hartree",
            "kind": "electronic_energy",
            "model_profile_ref": "v5_L2_test",
            "reference": "gas",
            "ensemble_scope": "single_conformer",
            "method": "r2SCAN-3c",
            "basis": None,
            "hartree": -76.4,
        },
        "evidence": {"natoms": 3, "synthetic": False},
        "error": None,
    }
    payload = asset_module.build_asset_file(
        run_id="v5-integrity-run",
        profile_id="v5_L2_test",
        graph_id=None,
        assets=[asset],
        level="L2",
        units={"energy": "hartree", "distance": "angstrom"},
    )
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)
    return run_dir, payload, asset


def _reload(asset_file: Path) -> dict[str, Any]:
    return contracts.read_json_mapping(asset_file)


# ---------------------------------------------------------------------------
# Rule A2: incremental asset contract + legacy adapter (D-016)
# ---------------------------------------------------------------------------


def test_a2_valid_real_asset_passes_the_contract(tmp_path: Path) -> None:
    _run_dir, _payload, asset = _real_run(tmp_path)
    assert contracts.execution_mode_of(asset) == "real"
    assert contracts.synthetic_flag(asset) is False


def test_legacy_asset_without_execution_mode_stays_readable() -> None:
    legacy = {
        "schema_version": contracts.SCHEMA_QC_ASSET,
        "run_id": "v4-legacy",
        "profile_id": "v4_legacy",
        "assets": [
            {
                "asset_id": "qc_legacy",
                "level": "L2",
                "job_type": "geometry_opt",
                "role": "product",
                "status": "done",
                "geometry_sha256": "a" * 64,
                "engine": "orca",
                "engine_version": "6.1.1",
                "units": {"energy": "hartree", "distance": "angstrom"},
                # Historical files carry no sha256 (rule C2 only applies going
                # forward) and there is no execution_mode at all.
                "files": [{"kind": "opt_xyz", "path": "assets/qc_legacy/opt.xyz"}],
                "evidence": {"converged": True},
                "synthetic": False,
            }
        ],
    }
    # Must not be rejected (D-016) ...
    contracts.validate_qc_asset(legacy)
    # ... but must be adapted as unknown / unverified, never as real training data.
    adapted = contracts.adapt_legacy_asset(legacy["assets"][0])
    assert adapted["execution_mode"] == contracts.LEGACY_EXECUTION_MODE
    assert contracts.execution_mode_of(legacy["assets"][0]) == "unknown"
    assert contracts.synthetic_flag(legacy["assets"][0]) is False


def test_a2_failed_real_asset_may_lack_digests(tmp_path: Path) -> None:
    """A failed attempt may have produced no input/output bytes (keys stay)."""

    run_dir, _payload, asset = _real_run(tmp_path)
    failed = json.loads(json.dumps(asset))
    failed.update(
        {
            "asset_id": "qc_failed_attempt",
            "status": "failed",
            "input_digest": None,
            "output_digest": None,
            "input_fingerprint": None,
            "geometry_ref": None,
            "energy": None,
            "files": [],
            "engine_reported": {
                "terminated_normally": False,
                "optimization_converged": None,
                "n_imaginary": 0,
            },
        }
    )
    payload = asset_module.build_asset_file(
        run_id="v5-integrity-run",
        profile_id="v5_L2_test",
        graph_id=None,
        assets=[failed],
        level="L2",
        units={"energy": "hartree", "distance": "angstrom"},
    )
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)
    contracts.validate_qc_asset(payload)

    report = integrity.verify_run(run_dir)
    # The failed attempt itself is not an integrity failure of the run: it
    # simply carries no computed data.
    assert report["ok"] is True, report["errors"]


@pytest.mark.parametrize(
    "missing_key",
    (
        "input_digest",
        "output_digest",
        "input_fingerprint",
        "observed_engine_version",
        "electronic_state",
        "engine_reported",
        "energy",
        "geometry_ref",
        "atom_order_ref",
    ),
)
def test_a2_real_asset_requires_every_field(tmp_path: Path, missing_key: str) -> None:
    run_dir, payload, _asset = _real_run(tmp_path)
    broken = _reload(run_dir / contracts.FILE_QC_ASSET)
    broken["assets"][0].pop(missing_key)
    with pytest.raises(contracts.ContractError):
        contracts.validate_qc_asset(broken)


def test_a2_observed_engine_version_null_is_legal(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path, observed_version=None)
    assert asset["observed_engine_version"] is None
    contracts.validate_qc_asset(_reload(run_dir / contracts.FILE_QC_ASSET))
    report = integrity.verify_asset(asset, run_dir=run_dir)
    assert report["integrity_status"] == integrity.STATUS_VERIFIED
    assert any(item["code"] == integrity.WARNING_VERSION_UNOBSERVED for item in report["warnings"])


def test_a2_new_written_asset_files_require_sha256(tmp_path: Path) -> None:
    run_dir, _payload, _asset = _real_run(tmp_path)
    broken = _reload(run_dir / contracts.FILE_QC_ASSET)
    broken["assets"][0]["files"][0].pop("sha256")
    with pytest.raises(contracts.ContractError, match="sha256"):
        contracts.validate_qc_asset(broken)


def test_a2_real_files_require_size_mime_and_role(tmp_path: Path) -> None:
    run_dir, _payload, _asset = _real_run(tmp_path)
    for key in ("size_bytes", "mime_type", "role", "artifact_ref"):
        broken = _reload(run_dir / contracts.FILE_QC_ASSET)
        broken["assets"][0]["files"][0].pop(key)
        with pytest.raises(contracts.ContractError):
            contracts.validate_qc_asset(broken)


def test_a2_synthetic_and_execution_mode_must_agree(tmp_path: Path) -> None:
    run_dir, _payload, _asset = _real_run(tmp_path)
    broken = _reload(run_dir / contracts.FILE_QC_ASSET)
    broken["assets"][0]["synthetic"] = True
    with pytest.raises(contracts.ContractError, match="synthetic"):
        contracts.validate_qc_asset(broken)


def test_a2_unknown_execution_mode_is_rejected() -> None:
    payload = {
        "schema_version": contracts.SCHEMA_QC_ASSET,
        "run_id": "r",
        "profile_id": "p",
        "assets": [
            {
                "asset_id": "qc_bad",
                "level": "L2",
                "job_type": "single_point",
                "role": "complex",
                "status": "failed",
                "geometry_sha256": "a" * 64,
                "engine": "orca",
                "units": {},
                "files": [],
                "evidence": {},
                "execution_mode": "simulated",
            }
        ],
    }
    with pytest.raises(contracts.ContractError, match="execution_mode"):
        contracts.validate_qc_asset(payload)


def test_refinement_manifest_file_entry_is_complete_for_real_assets(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path)
    asset = json.loads(json.dumps(asset))
    asset["role"] = "ts"
    asset["step_id"] = "st_demo"
    asset["evidence"]["irc_endpoints"] = {"forward": "sp_product", "reverse": "sp_reactant"}
    asset["evidence"]["frequencies_cm1"] = [-200.0, 100.0, 200.0]
    asset["evidence"]["imaginary_frequencies_cm1"] = [-200.0]

    relative = asset_module.attach_refinement_manifest(asset, out_dir=run_dir)

    assert relative
    entry = next(
        item for item in asset["files"] if item["kind"] == "refinement_manifest"
    )
    assert entry["role"] == "manifest"
    assert entry["size_bytes"] > 0
    assert entry["mime_type"] == "application/json"
    assert entry["artifact_ref"].endswith("refinement_manifest.v1.json")
    payload = asset_module.build_asset_file(
        run_id="v5-integrity-run",
        profile_id="v5_L2_test",
        graph_id=None,
        assets=[asset],
        level="L2",
        units={"energy": "hartree", "distance": "angstrom"},
    )
    contracts.validate_qc_asset(payload)


# ---------------------------------------------------------------------------
# Rule A7: file existence + hash review and done semantics
# ---------------------------------------------------------------------------


def test_a7_missing_declared_file_is_reported(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path)
    (run_dir / "assets" / asset["asset_id"] / "output.out").unlink()

    report = integrity.verify_asset(asset, run_dir=run_dir)

    assert report["integrity_status"] == integrity.STATUS_FAILED
    assert any(item["code"] == integrity.ERROR_MISSING_FILE for item in report["errors"])


def test_a7_tampered_file_reports_hash_mismatch(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path)
    (run_dir / "assets" / asset["asset_id"] / "input.xyz").write_text(
        "3\ntampered\nO 0 0 0\nH 0 0 1\nH 0 1 0\n", encoding="utf-8"
    )

    report = integrity.verify_asset(asset, run_dir=run_dir)

    assert report["integrity_status"] == integrity.STATUS_FAILED
    assert any(item["code"] == integrity.ERROR_HASH_MISMATCH for item in report["errors"])


def test_a7_legacy_asset_is_readable_but_unverified(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "assets").mkdir(parents=True)
    legacy = {
        "asset_id": "qc_legacy",
        "status": "done",
        "job_type": "geometry_opt",
        "files": [{"kind": "opt_xyz", "path": "assets/qc_legacy/opt.xyz"}],
        "engine_reported": {"terminated_normally": True, "optimization_converged": True, "n_imaginary": 0},
    }
    report = integrity.verify_asset(legacy, run_dir=run_dir)
    assert report["execution_mode"] == "unknown"
    assert report["integrity_status"] == integrity.STATUS_LEGACY_UNVERIFIED
    warning_codes = {item["code"] for item in report["warnings"]}
    assert integrity.WARNING_LEGACY_UNVERIFIED in warning_codes
    assert integrity.ERROR_MISSING_HASH in warning_codes


def test_dry_run_asset_is_not_reported_as_verified(tmp_path: Path) -> None:
    run_dir, _payload, _asset = _real_run(tmp_path)
    dry = {
        "asset_id": "qc_dry",
        "status": "done",
        "execution_mode": "dry_run",
        "synthetic": True,
        "files": [],
        "engine_reported": {"terminated_normally": True, "optimization_converged": True, "n_imaginary": 0},
    }
    report = integrity.verify_asset(dry, run_dir=run_dir)
    assert report["integrity_status"] == integrity.STATUS_NOT_REAL
    assert report["errors"] == []


def test_done_asset_requires_normal_termination(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path, terminated=False)
    report = integrity.verify_asset(asset, run_dir=run_dir)
    assert any(item["code"] == integrity.ERROR_NOT_TERMINATED for item in report["errors"])


def test_done_asset_requires_its_deck_and_log_artifacts(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path)
    asset = json.loads(json.dumps(asset))
    asset["files"] = [entry for entry in asset["files"] if entry["role"] != "deck"]
    report = integrity.verify_asset(asset, run_dir=run_dir)
    codes = {item["code"] for item in report["errors"]}
    assert integrity.ERROR_MISSING_FILE in codes


def test_a2_field_review_flags_forged_real_asset(tmp_path: Path) -> None:
    _run_dir, _payload, asset = _real_run(tmp_path)
    forged = json.loads(json.dumps(asset))
    forged["execution_mode"] = "real"
    forged["electronic_state"] = {"charge": None, "multiplicity": None}
    errors = integrity.check_asset_fields(forged)
    assert errors and all(item["code"] == integrity.ERROR_INTEGRITY_ERROR for item in errors)


# ---------------------------------------------------------------------------
# integrity_report.v1 -- whole-run report, determinism, API wrapper
# ---------------------------------------------------------------------------


def test_verify_run_report_is_deterministic_and_structured(tmp_path: Path) -> None:
    run_dir, _payload, _asset = _real_run(tmp_path)

    first = integrity.verify_run(run_dir)
    second = integrity.verify_run(run_dir)

    assert first == second  # deterministic: no timestamps
    assert first["schema_version"] == "integrity_report.v1"
    assert first["ok"] is True
    assert first["summary"]["total"] == 1
    assert first["summary"][integrity.STATUS_VERIFIED] == 1
    assert first["assets"][0]["asset_id"] == "qc_real000001"
    # No scientific verdict fields anywhere in the report (rule G-1).
    text = json.dumps(first)
    for forbidden in ("scientific_verdict", "proof_level", "refuted", '"supported"'):
        assert forbidden not in text


def test_verify_run_structural_error_is_a_top_level_integrity_error(tmp_path: Path) -> None:
    run_dir, _payload, _asset = _real_run(tmp_path)
    payload = _reload(run_dir / contracts.FILE_QC_ASSET)
    payload["assets"][0]["level"] = "L9"
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)

    report = integrity.verify_run(run_dir)

    assert report["ok"] is False
    assert any(item["code"] == integrity.ERROR_INTEGRITY_ERROR for item in report["errors"])


def test_verify_run_missing_asset_file_is_reported(tmp_path: Path) -> None:
    report = integrity.verify_run(tmp_path / "empty-run")
    assert report["ok"] is False
    assert report["errors"][0]["code"] == integrity.ERROR_MISSING_FILE


def test_api_verify_run_integrity_accepts_dir_file_and_payload(tmp_path: Path) -> None:
    run_dir, payload, _asset = _real_run(tmp_path)

    by_dir = api.verify_run_integrity(run_dir)
    by_file = api.verify_run_integrity(run_dir / contracts.FILE_QC_ASSET)
    by_payload = api.verify_run_integrity(payload, run_dir=run_dir)

    assert by_dir["ok"] is True
    assert by_file["ok"] is True
    assert by_payload["ok"] is True
    assert by_dir["schema_version"] == "integrity_report.v1"


# ---------------------------------------------------------------------------
# Rule A3: input fingerprint and reuse gate (negative cases A-2 / F-1)
# ---------------------------------------------------------------------------


def test_input_fingerprint_is_stable_and_deterministic() -> None:
    obligation = _obligation()
    geometry_sha = "c" * 64
    first = integrity.input_fingerprint(obligation, input_geometry_sha256=geometry_sha)
    second = integrity.input_fingerprint(dict(obligation), input_geometry_sha256=geometry_sha)
    assert first == second
    assert first is not None and first.startswith("sha256:")


def test_input_fingerprint_changes_with_geometry_options_state_and_upstream() -> None:
    obligation = _obligation()
    base = integrity.input_fingerprint(obligation, input_geometry_sha256="c" * 64)

    changed_geometry = integrity.input_fingerprint(obligation, input_geometry_sha256="d" * 64)
    assert changed_geometry != base

    changed_options = _obligation()
    changed_options["job_options"]["method"] = "wB97X-3c"
    assert (
        integrity.input_fingerprint(changed_options, input_geometry_sha256="c" * 64) != base
    )

    changed_state = _obligation()
    changed_state["multiplicity"] = 3
    assert (
        integrity.input_fingerprint(changed_state, input_geometry_sha256="c" * 64) != base
    )

    with_upstream = integrity.input_fingerprint(
        obligation,
        input_geometry_sha256="c" * 64,
        upstream_assets=[
            {"obligation_id": "ob_prev", "asset_id": "qc_prev", "output_digest": "sha256:" + "e" * 64}
        ],
    )
    assert with_upstream != base


def test_input_fingerprint_of_unresolved_input_is_none() -> None:
    assert integrity.input_fingerprint(_obligation()) is None
    assert integrity.input_fingerprint(_obligation(), input_geometry_sha256="") is None


def test_fingerprint_uses_expected_version_not_observed_version() -> None:
    obligation = _obligation()
    base = integrity.input_fingerprint(obligation, input_geometry_sha256="c" * 64)

    # The observed version lives on the asset; it never enters the fingerprint
    # (decision D-017), so a different observed version does not block reuse.
    observed_changed = dict(obligation)
    observed_changed["observed_engine_version"] = "9.9.9"
    assert (
        integrity.input_fingerprint(observed_changed, input_geometry_sha256="c" * 64) == base
    )

    expected_changed = dict(obligation)
    expected_changed["engine_version"] = "7.0.0"
    assert (
        integrity.input_fingerprint(expected_changed, input_geometry_sha256="c" * 64) != base
    )


def test_asset_is_reusable_only_for_matching_real_assets(tmp_path: Path) -> None:
    run_dir, _payload, asset = _real_run(tmp_path)
    matching = integrity.input_fingerprint(_obligation(), input_geometry_sha256="c" * 64)
    # Rebuild the fingerprint exactly as the asset recorded it.
    stored = asset["input_fingerprint"]

    reusable, report = integrity.asset_is_reusable(
        asset, run_dir=run_dir, expected_fingerprint=stored
    )
    assert reusable is True, report
    assert report["integrity_status"] == integrity.STATUS_VERIFIED

    # A-2: a changed input fingerprint refuses reuse.
    reusable, report = integrity.asset_is_reusable(
        asset, run_dir=run_dir, expected_fingerprint=matching
    )
    assert reusable is False
    assert report["reuse_reason"] == "input_fingerprint_changed"

    # F-1: a dry-run asset can never satisfy a real request.
    dry = dict(asset)
    dry["execution_mode"] = "dry_run"
    dry["synthetic"] = True
    reusable, report = integrity.asset_is_reusable(
        dry, run_dir=run_dir, expected_fingerprint=stored
    )
    assert reusable is False
    assert report["reuse_reason"] == "not_a_real_asset"

    # A-7: an integrity failure refuses reuse.
    (run_dir / "assets" / asset["asset_id"] / "input.xyz").unlink()
    reusable, report = integrity.asset_is_reusable(
        asset, run_dir=run_dir, expected_fingerprint=stored
    )
    assert reusable is False
    assert report["reuse_reason"] == "integrity_failed"


# ---------------------------------------------------------------------------
# Static boundaries: no verdict field (G-1), no launch-guard bypass (D-5)
# ---------------------------------------------------------------------------


def _integrity_source() -> str:
    return Path(integrity.__file__).read_text(encoding="utf-8")


def test_integrity_module_has_no_scientific_verdict_fields() -> None:
    source = _integrity_source()
    for forbidden in ("scientific_verdict", "proof_level", "refuted", '"supported"'):
        assert forbidden not in source, forbidden


def test_integrity_module_cannot_launch_or_mint_permits() -> None:
    source = _integrity_source()
    for forbidden in ("subprocess", "launch_guard", "mint_qc_permit", "mint_postprocess_permit", "qc_jobs"):
        assert forbidden not in source, forbidden


def test_integrity_module_is_read_only_public_surface() -> None:
    # A2/A3/A7 checks never write an asset or launch a job: only the report and
    # read helpers are exported.
    assert set(integrity.__all__) >= {
        "input_fingerprint",
        "verify_asset",
        "verify_run",
        "asset_is_reusable",
        "check_files",
        "check_done_semantics",
        "check_asset_fields",
    }
