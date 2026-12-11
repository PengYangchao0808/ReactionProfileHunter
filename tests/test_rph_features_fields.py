"""Field-asset manifest (design section 8.2): declared artifacts + postprocess permit.

The manifest is a read-only projection (D-025): it only registers what an asset
declares (never a directory scan), and the generation path must hold an active
``postprocess`` launch permit (R2-2).  Negative cases: no permit, non-real source,
missing declared file, size limit.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rph_core.utils import launch_guard
from rph_core.v5 import contracts
from rph_features import fields, schema, sources

PROFILE = "v5_L2_r2scan3c_irc_v1"
METHOD = "r2SCAN-3c"
SITE = fields.DEFAULT_POSTPROCESS_SITE


def _write(path: Path, data: bytes = b"synthetic") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _asset(tmp_path: Path, *, asset_id: str, declared: list[dict], **overrides) -> dict:
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    files = []
    for entry in declared:
        path = _write(run / entry["path"], b"x" * 32)
        files.append(
            {
                "kind": entry.get("kind", "wavefunction"),
                "path": entry["path"],
                "sha256": contracts.sha256_file(path),
                "size_bytes": path.stat().st_size,
                "mime_type": contracts.mime_type_for(entry["path"]),
                "role": entry.get("role", "output"),
                "artifact_ref": f"{asset_id}:{entry['path']}",
            }
        )
    payload = {
        "asset_id": asset_id,
        "species_id": "sp_a",
        "step_id": None,
        "profile_id": PROFILE,
        "level": "L2",
        "job_type": "single_point",
        "role": "precursor",
        "status": "done",
        "geometry_sha256": "",
        "engine": "orca",
        "execution_mode": "real",
        "observed_engine_version": "6.1.0",
        "synthetic": False,
        "input_digest": "sha256:" + "1" * 64,
        "output_digest": "sha256:" + "2" * 64,
        "input_fingerprint": "sha256:" + "3" * 64,
        "geometry_ref": "a" * 64,
        "atom_order_ref": "sha256:" + "4" * 64,
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "integrity": {"status": "verified", "errors": []},
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": files,
        "energy": {
            "value": -100.0,
            "unit": "hartree",
            "kind": "electronic_energy",
            "model_profile_ref": PROFILE,
            "reference": "gas",
            "ensemble_scope": "single_conformer",
            "method": METHOD,
            "hartree": -100.0,
        },
        "evidence": {},
        "derivation": {"research_mode": "predict"},
    }
    payload.update(overrides)
    return payload


def _context(tmp_path: Path, assets: list[dict]):
    run = tmp_path / "run"
    run.mkdir(parents=True, exist_ok=True)
    return sources.normalize_asset_index(
        {
            "schema_version": "qc_asset.v1",
            "run_id": "run-fields",
            "profile_id": PROFILE,
            "assets": assets,
        },
        work_dir=run,
    )


def _permit_fields(**overrides) -> dict:
    payload = {
        "site": SITE,
        "run_id": "run-fields",
        "obligation_id": "ob-1",
        "job_key": "job-1",
        "attempt": 1,
        "execution_mode": "real",
    }
    payload.update(overrides)
    return payload


def test_field_kinds_levels_and_limits_are_frozen() -> None:
    assert set(fields.FIELD_KINDS) == {
        "wavefunction",
        "orbital_cube",
        "esp_cube",
        "nci_cube",
        "igm_cube",
        "density_cube",
        "vibration_mode",
    }
    assert fields.DETAIL_LEVELS == ("coarse", "medium", "fine")
    assert (
        fields.DETAIL_LEVEL_MAX_BYTES["coarse"]
        < fields.DETAIL_LEVEL_MAX_BYTES["medium"]
        < fields.DETAIL_LEVEL_MAX_BYTES["fine"]
    )
    assert fields.PERMIT_KIND == launch_guard.POSTPROCESS


def test_manifest_indexes_only_declared_field_artifacts(tmp_path: Path) -> None:
    declared = [
        {"path": "assets/hf.gbw", "kind": "wavefunction", "role": "output"},
        {"path": "assets/orbital_1.cube", "kind": "orbital_cube", "role": "output"},
    ]
    asset = _asset(tmp_path, asset_id="qc_fields", declared=declared)
    context = _context(tmp_path, [asset])
    # An undeclared cube in the run directory must never be picked up.
    _write(tmp_path / "run" / "assets" / "undeclared.cube")
    payload = fields.build_field_asset_manifest(context)
    schema.validate_field_asset_manifest(payload, kinds=fields.FIELD_KINDS)
    kinds = [entry["kind"] for entry in payload["entries"]]
    assert sorted(kinds) == ["orbital_cube", "wavefunction"]
    assert payload["summary"]["entries"] == 2
    assert payload["summary"]["available"] == 2
    assert payload["summary"]["by_kind"]["wavefunction"] == 1
    for entry in payload["entries"]:
        assert entry["source_execution_mode"] == "real"
        assert entry["integrity_ok"] is True
        assert entry["permit_kind"] == fields.PERMIT_KIND
        assert entry["sha256"] == contracts.sha256_file(tmp_path / "run" / entry["relative_path"])
    assert "undeclared" not in str(payload)


def test_manifest_reads_evidence_declared_fields(tmp_path: Path) -> None:
    asset = _asset(
        tmp_path,
        asset_id="qc_fields",
        declared=[{"path": "assets/esp.cube", "kind": "esp_cube"}],
    )
    asset["evidence"] = {
        "field_assets": [
            {"kind": "nci_cube", "path": "assets/nci.cube", "detail_level": "coarse"}
        ]
    }
    _write(tmp_path / "run" / "assets" / "nci.cube", b"n" * 16)
    context = _context(tmp_path, [asset])
    payload = fields.build_field_asset_manifest(context)
    entry_by_kind = {entry["kind"]: entry for entry in payload["entries"]}
    assert entry_by_kind["nci_cube"]["detail_level"] == "coarse"
    assert entry_by_kind["nci_cube"]["status"] == "available"


def test_non_real_assets_are_excluded_from_the_manifest(tmp_path: Path) -> None:
    declared = [{"path": "assets/hf.gbw", "kind": "wavefunction"}]
    asset = _asset(
        tmp_path,
        asset_id="qc_dry",
        declared=declared,
        execution_mode="dry_run",
        synthetic=True,
    )
    context = _context(tmp_path, [asset])
    payload = fields.build_field_asset_manifest(context)
    assert payload["entries"] == []
    assert payload["summary"]["excluded_assets"] == 1
    assert payload["excluded_assets"][0]["reason"] == "execution_mode_not_real"


def test_missing_declared_field_is_recorded_not_invented(tmp_path: Path) -> None:
    asset = _asset(tmp_path, asset_id="qc_fields", declared=[])
    asset["files"] = [
        {
            "kind": "density_cube",
            "path": "assets/missing.cube",
            "sha256": "0" * 64,
            "size_bytes": 1,
            "mime_type": "application/octet-stream",
            "role": "output",
            "artifact_ref": "qc_fields:missing",
        }
    ]
    context = _context(tmp_path, [asset])
    payload = fields.build_field_asset_manifest(context)
    entry = payload["entries"][0]
    assert entry["status"] == "missing"
    assert entry["reason"] == "missing_file"
    assert entry["integrity_ok"] is False


def test_field_generation_requires_a_postprocess_permit(tmp_path: Path) -> None:
    asset = _asset(
        tmp_path,
        asset_id="qc_fields",
        declared=[{"path": "assets/hf.gbw", "kind": "wavefunction"}],
    )
    context = _context(tmp_path, [asset])
    request = {"asset_id": "qc_fields", "kind": "orbital_cube"}
    with pytest.raises(launch_guard.LaunchForbidden):
        fields.build_field_asset_manifest(context, generation_requests=[request])
    with launch_guard.mint_postprocess_permit(**_permit_fields()):
        payload = fields.build_field_asset_manifest(
            context, generation_requests=[request]
        )
    requested = [
        entry for entry in payload["entries"] if entry["status"] == "requested"
    ]
    assert len(requested) == 1
    assert requested[0]["permit_kind"] == fields.PERMIT_KIND
    assert requested[0]["permit_site"] == SITE


def test_field_generation_refuses_non_real_source(tmp_path: Path) -> None:
    asset = _asset(
        tmp_path,
        asset_id="qc_dry",
        declared=[],
        execution_mode="dry_run",
        synthetic=True,
    )
    context = _context(tmp_path, [asset])
    request = {"asset_id": "qc_dry", "kind": "esp_cube"}
    with launch_guard.mint_postprocess_permit(**_permit_fields()):
        with pytest.raises(contracts.ContractError, match="real, integrity-verified"):
            fields.build_field_asset_manifest(context, generation_requests=[request])


def test_field_generator_receives_the_active_permit(tmp_path: Path) -> None:
    asset = _asset(
        tmp_path,
        asset_id="qc_fields",
        declared=[{"path": "assets/hf.gbw", "kind": "wavefunction"}],
    )
    context = _context(tmp_path, [asset])
    seen: dict = {}

    def generator(entry):
        seen["permit"] = launch_guard.require_launch_permit(entry["permit_site"], fields.PERMIT_KIND)
        return {
            "relative_path": "assets/generated.cube",
            "sha256": "f" * 64,
            "size_bytes": 10,
            "mime_type": "application/octet-stream",
        }

    with launch_guard.mint_postprocess_permit(**_permit_fields()):
        payload = fields.build_field_asset_manifest(
            context,
            generation_requests=[{"asset_id": "qc_fields", "kind": "orbital_cube"}],
            generator=generator,
        )
    assert seen["permit"]["site"] == SITE
    generated = [entry for entry in payload["entries"] if entry["status"] == "generated"]
    assert generated and generated[0]["relative_path"] == "assets/generated.cube"


def test_write_field_manifest_roundtrip(tmp_path: Path) -> None:
    asset = _asset(
        tmp_path,
        asset_id="qc_fields",
        declared=[{"path": "assets/hf.gbw", "kind": "wavefunction"}],
    )
    context = _context(tmp_path, [asset])
    payload = fields.build_field_asset_manifest(context)
    path = fields.write_field_asset_manifest(payload, tmp_path / "out")
    assert path.name == schema.FILE_FIELD_ASSET_MANIFEST
    assert path.is_file()
