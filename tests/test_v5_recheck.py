"""Tests for ``rph_core.v5.planning.recheck`` (IRC re-judgement).

All fixtures are synthetic files on disk: no QC process is launched.  The tests
prove that a normally terminated IRC attempt preserved in ``work/jobs/<ob>`` is
re-judged ``done`` with auditable endpoint evidence, that stale files from other
attempts are never used, and that an unreadable/mismatched attempt leaves the
asset file byte-identical.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from rph_core.v5 import contracts
from rph_core.v5.planning import api
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning import cli
from rph_core.v5.planning import recheck as recheck_module

OBLIGATION_ID = "ob_recheck_irc"
JOB_KEY = "a" * 64
RUN_ID = "v5-test-recheck"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _graph() -> dict[str, Any]:
    return {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_recheck_fixture",
        "revision": 1,
        "reaction_type": "test",
        "species": [
            {
                "species_id": "sp_reactant",
                "role": "active_species",
                "smiles": "CCO",
                "canonical_smiles": "CCO",
                "formula": "C2H6O",
                "charge": 0,
                "multiplicity": 1,
            },
            {
                "species_id": "sp_product",
                "role": "product",
                "smiles": "COC",
                "canonical_smiles": "COC",
                "formula": "C2H6O",
                "charge": 0,
                "multiplicity": 1,
            },
        ],
        "steps": [
            {
                "step_id": "st_recheck",
                "pathway_id": "pw_recheck",
                "reactants": ["sp_reactant"],
                "products": ["sp_product"],
                "bond_edits": [{"op": "change_order", "a": 0, "b": 1, "order": 1.0}],
            }
        ],
        "pathways": [
            {
                "pathway_id": "pw_recheck",
                "kind": "main",
                "product_species_id": "sp_product",
                "step_ids": ["st_recheck"],
                "review_status": "approved",
            }
        ],
    }


def _write_xyz(smiles: str, path: Path) -> Path:
    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    params = AllChem.ETKDGv3()
    params.randomSeed = 0xF00D
    assert AllChem.EmbedMolecule(molecule, params) == 0
    conformer = molecule.GetConformer()
    lines = [str(molecule.GetNumAtoms()), smiles]
    for atom in molecule.GetAtoms():
        position = conformer.GetAtomPosition(atom.GetIdx())
        lines.append(
            f"{atom.GetSymbol():2s} {position.x:12.8f} {position.y:12.8f} {position.z:12.8f}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _obligation() -> dict[str, Any]:
    return {
        "obligation_id": OBLIGATION_ID,
        "job_key": JOB_KEY,
        "level": "L2",
        "profile_id": "v5_test_irc",
        "job_type": "irc",
        "job_spec": "irc",
        "role": "ts",
        "species_id": None,
        "step_id": "st_recheck",
        "pathway_id": "pw_recheck",
        "conformer_id": None,
        "charge": 0,
        "multiplicity": 1,
        "job_options": {
            "engine": "orca",
            "task": "irc",
            "method": "r2SCAN-3c",
            "basis": "",
            "solvent": "acetone",
            "solvent_model": "CPCM",
            "directions": "both",
            "max_iter": 50,
        },
    }


def _touch_older(path: Path, seconds: float) -> None:
    stat = path.stat()
    os.utime(path, (stat.st_atime - seconds, stat.st_mtime - seconds))


def _make_run(tmp_path: Path, *, termination: bool = True, distinct_endpoints: bool = True) -> dict[str, Any]:
    """Create a synthetic run directory with one failed IRC asset."""

    graph = _graph()
    contracts.validate_reaction_graph(graph)
    graph_dir = tmp_path / "graph"
    graph_dir.mkdir()
    graph_path = graph_dir / "reaction_graph.v1.json"
    contracts.write_json(graph_path, graph)

    run_dir = tmp_path / "run"
    job_dir = run_dir / "work" / "jobs" / OBLIGATION_ID
    job_dir.mkdir(parents=True)
    old_asset_id = asset_module.asset_id_for(JOB_KEY, attempt=2)
    asset_dir = run_dir / "assets" / old_asset_id
    asset_dir.mkdir(parents=True)
    input_xyz = _write_xyz("CCO", asset_dir / "input.xyz")

    old_out = job_dir / "ts_irc_old00000.out"
    old_out.write_text(
        "Error (ORCA/IRC): The hessian file  does not exist\n", encoding="utf-8"
    )
    stale_f = _write_xyz("COC", job_dir / "ts_irc_old00000_IRC_F.xyz")
    stale_b = _write_xyz("CCO", job_dir / "ts_irc_old00000_IRC_B.xyz")
    for path in (old_out, stale_f, stale_b):
        _touch_older(path, 5000.0)

    base = "ts_irc_abcd1234"
    out_file = job_dir / f"{base}.out"
    marker = "****ORCA TERMINATED NORMALLY****\n" if termination else "  ITERATION   4: --\n"
    out_file.write_text(
        "FINAL SINGLE POINT ENERGY      -154.123456789012\n" + marker,
        encoding="utf-8",
    )
    # The rendered input deck of the judged attempt (rule A2 / D-017): a done
    # real asset must be able to record the exact input that was computed.
    (job_dir / f"{base}.inp").write_text(
        "! r2SCAN-3c irc\n* xyz 0 1\n", encoding="utf-8"
    )
    # ORCA's forward endpoint is not necessarily the product; identity decides.
    _write_xyz("COC", job_dir / f"{base}_IRC_F.xyz")
    _write_xyz("CCO", job_dir / f"{base}_IRC_B.xyz")
    # The stitched trajectory must never be used as an endpoint.
    (job_dir / f"{base}_IRC_Full_trj.xyz").write_text(
        _write_xyz("CCO", job_dir / "_full_a.xyz").read_text(encoding="utf-8")
        + _write_xyz("COC", job_dir / "_full_b.xyz").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (job_dir / "_full_a.xyz").unlink()
    (job_dir / "_full_b.xyz").unlink()
    if not distinct_endpoints:
        (job_dir / f"{base}_IRC_F.xyz").write_text(
            (job_dir / f"{base}_IRC_B.xyz").read_text(encoding="utf-8"), encoding="utf-8"
        )
    # A newer output that did NOT terminate normally must not shadow the judged
    # (older) normally terminated attempt.
    newer_incomplete = job_dir / "ts_irc_99999999.out"
    newer_incomplete.write_text("  ITERATION   0: running\n", encoding="utf-8")

    obligation = _obligation()
    old_asset = asset_module.build_asset(
        obligation,
        graph=graph,
        run_id=RUN_ID,
        attempt=2,
        status="failed",
        error="Unrecognized ORCA failure (rc=2)",
        synthetic=False,
    )
    old_asset["files"] = [
        {
            "kind": "input_xyz",
            "path": f"assets/{old_asset_id}/input.xyz",
            "sha256": contracts.sha256_file(input_xyz),
            "role": "input",
        }
    ]
    old_asset["energy"] = {
        "method": "r2SCAN-3c",
        "basis": None,
        "hartree": None,
        "reference": "cpcm(acetone)",
    }
    old_asset["evidence"] = {
        "error": "Unrecognized ORCA failure (rc=2)",
        "endpoint_ok": False,
        "identity_ok": False,
        "irc_endpoints": {"forward": None, "reverse": None, "identity_ok": False},
        "irc_attempt": old_out.name,
    }
    payload = asset_module.build_asset_file(
        run_id=RUN_ID,
        profile_id="v5_test_irc",
        graph_id=graph["graph_id"],
        assets=[old_asset],
        level="L2",
    )
    asset_path = run_dir / contracts.FILE_QC_ASSET
    contracts.write_json(asset_path, payload)

    run_manifest = {
        "schema_version": "run_manifest.v1",
        "run_id": RUN_ID,
        "graph_id": graph["graph_id"],
        "level": "L2",
        "profile_id": "v5_test_irc",
        "status": "partial_failure",
        "obligations": [
            {
                "obligation_id": OBLIGATION_ID,
                "job_key": JOB_KEY,
                "job_type": "irc",
                "level": "L2",
                "profile_id": "v5_test_irc",
                "species_id": None,
                "step_id": "st_recheck",
                "pathway_id": "pw_recheck",
                "status": "failed",
                "asset_id": old_asset_id,
                "attempts": 2,
            }
        ],
    }
    contracts.write_json(run_dir / contracts.FILE_RUN_MANIFEST, run_manifest)

    return {
        "graph": graph,
        "graph_path": graph_path,
        "run_dir": run_dir,
        "job_dir": job_dir,
        "job_key": JOB_KEY,
        "old_asset_id": old_asset_id,
        "out_file": out_file,
        "asset_path": asset_path,
    }


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------


def test_recheck_dry_run_finds_the_recoverable_irc_attempt(tmp_path: Path) -> None:
    fixture = _make_run(tmp_path)
    before = fixture["asset_path"].read_bytes()

    summary = recheck_module.recheck_run(fixture["run_dir"])

    assert summary["status"] == "dry_run"
    assert summary["checked"] == 1
    assert summary["applied"] == []
    recoverable = summary["recoverable"]
    assert len(recoverable) == 1
    finding = recoverable[0]
    assert finding["old_asset_id"] == fixture["old_asset_id"]
    assert finding["forward"] == "sp_product"
    assert finding["reverse"] == "sp_reactant"
    assert finding["identity_ok"] is True
    assert finding["irc_attempt"] == fixture["out_file"].name
    # The newer, non-terminated .out must not be judged.
    assert fixture["out_file"].stat().st_mtime < (
        fixture["job_dir"] / "ts_irc_99999999.out"
    ).stat().st_mtime
    assert finding["endpoint_files"]["forward"] is not None
    assert finding["endpoint_files"]["forward"].endswith("_IRC_F.xyz")
    assert finding["endpoint_files"]["reverse"].endswith("_IRC_B.xyz")
    assert finding["attempt"] == 3
    assert finding["new_asset_id"] == asset_module.asset_id_for(JOB_KEY, attempt=3)
    assert finding["energy_hartree"] == pytest.approx(-154.123456789012)

    # Dry run writes nothing (no backup, no new asset directory, same bytes).
    assert fixture["asset_path"].read_bytes() == before
    assert not list(fixture["run_dir"].glob("qc_asset.v1.json.pre-recheck-*"))
    assert not (fixture["run_dir"] / "assets" / finding["new_asset_id"]).exists()


def test_recheck_dry_run_does_not_use_stale_files_from_other_attempts(
    tmp_path: Path,
) -> None:
    fixture = _make_run(tmp_path)
    # Remove this attempt's own forward endpoint: the stale attempt's F/B files
    # must NOT be substituted, so the job is unrecoverable.
    (fixture["job_dir"] / f"{fixture['out_file'].stem}_IRC_F.xyz").unlink()

    summary = recheck_module.recheck_run(fixture["run_dir"])

    assert summary["status"] == "no_recoverable_irc_asset"
    finding = summary["unrecoverable"][0]
    assert "endpoint_discovery_failed" in (finding["reason"] or "")


def test_recheck_rejects_no_normally_terminated_output(tmp_path: Path) -> None:
    fixture = _make_run(tmp_path, termination=False)
    before = fixture["asset_path"].read_bytes()

    summary = recheck_module.recheck_run(fixture["run_dir"])

    assert summary["status"] == "no_recoverable_irc_asset"
    assert summary["unrecoverable"][0]["reason"] == "no_normally_terminated_output"
    assert fixture["asset_path"].read_bytes() == before


def test_recheck_rejects_endpoints_that_do_not_identify(tmp_path: Path) -> None:
    fixture = _make_run(tmp_path, distinct_endpoints=False)
    before = fixture["asset_path"].read_bytes()

    summary = recheck_module.recheck_run(fixture["run_dir"])

    assert summary["status"] == "no_recoverable_irc_asset"
    finding = summary["unrecoverable"][0]
    assert finding["identity_ok"] is False
    assert "endpoints_do_not_identify" in (finding["reason"] or "")
    assert fixture["asset_path"].read_bytes() == before


def test_recheck_obligation_filter(tmp_path: Path) -> None:
    fixture = _make_run(tmp_path)
    summary = recheck_module.recheck_run(fixture["run_dir"], obligation="ob_missing")
    assert summary["status"] == "nothing_to_recheck"


# ---------------------------------------------------------------------------
# Apply
# ---------------------------------------------------------------------------


def test_recheck_apply_appends_done_asset_and_supersedes_failed_one(
    tmp_path: Path,
) -> None:
    fixture = _make_run(tmp_path)
    before = fixture["asset_path"].read_bytes()

    summary = recheck_module.recheck_run(fixture["run_dir"], apply=True)

    assert summary["status"] == "applied"
    backup_path = Path(summary["backup"])
    assert backup_path.is_file()
    assert backup_path.read_bytes() == before
    assert backup_path.name.startswith(f"{contracts.FILE_QC_ASSET}.pre-recheck-")

    payload = contracts.read_json_mapping(fixture["asset_path"])
    contracts.validate_qc_asset(payload)
    report = api.validate_assets(payload, fixture["graph"])
    assert report["ok"] is True, report["errors"]

    by_id = {asset["asset_id"]: asset for asset in payload["assets"]}
    old_asset = by_id[fixture["old_asset_id"]]
    new_asset_id = asset_module.asset_id_for(JOB_KEY, attempt=3)
    new_asset = by_id[new_asset_id]
    assert new_asset_id in by_id

    # Old failed attempt: kept for audit, marked superseded by the new verdict.
    assert old_asset["status"] == "superseded"
    assert old_asset["superseded_by"] == new_asset_id
    assert old_asset["evidence"]["superseded_by"] == new_asset_id
    # The original failure evidence is preserved, not rewritten.
    assert old_asset["evidence"]["endpoint_ok"] is False
    assert old_asset["evidence"]["error"]

    # New done asset: attempt 3, traceable to preserved files.
    assert new_asset["status"] == "done"
    assert new_asset["attempt"] == 3
    assert new_asset["supersedes"] == fixture["old_asset_id"]
    assert new_asset["energy"]["hartree"] == pytest.approx(-154.123456789012)
    assert new_asset["energy"]["method"] == "r2SCAN-3c"
    assert new_asset["energy"]["reference"] == "cpcm(acetone)"
    evidence = new_asset["evidence"]
    assert evidence["endpoint_ok"] is True
    assert evidence["identity_ok"] is True
    assert evidence["irc_attempt"] == fixture["out_file"].name
    assert evidence["irc_endpoints"]["forward"] == "sp_product"
    assert evidence["irc_endpoints"]["reverse"] == "sp_reactant"
    assert evidence["endpoint_files"]["forward"].endswith("_IRC_F.xyz")
    assert evidence["endpoint_files"]["reverse"].endswith("_IRC_B.xyz")
    assert evidence["match_kind"] == "isomeric"
    assert evidence["recheck_reason"]
    assert evidence["supersedes"] == fixture["old_asset_id"]
    assert evidence["recheck"]["judged_output"] == fixture["out_file"].name
    file_kinds = {entry["kind"] for entry in new_asset["files"]}
    assert {"input_xyz", "log", "endpoint_forward", "endpoint_reverse"} <= file_kinds
    for entry in new_asset["files"]:
        assert (fixture["run_dir"] / entry["path"]).is_file()
        assert contracts.sha256_file(fixture["run_dir"] / entry["path"]) == entry["sha256"]

    # A second dry run finds no failed IRC asset left to rejudge.
    again = recheck_module.recheck_run(fixture["run_dir"])
    assert again["status"] == "nothing_to_recheck"


def test_recheck_apply_handles_real_first_attempt_asset_without_attempt_field(
    tmp_path: Path,
) -> None:
    """A real first-attempt asset predates the ``attempt`` field.

    ``build_real_asset`` used to omit ``attempt``; the recheck next-attempt
    calculation then reused attempt 1 and wrote a duplicate ``asset_id``.
    """

    fixture = _make_run(tmp_path)
    payload = contracts.read_json_mapping(fixture["asset_path"])
    failed = next(asset for asset in payload["assets"] if asset["status"] == "failed")
    old_real_id = asset_module.asset_id_for(JOB_KEY, attempt=1)
    failed.pop("attempt", None)
    failed["asset_id"] = old_real_id
    contracts.write_json(fixture["asset_path"], payload)

    summary = recheck_module.recheck_run(fixture["run_dir"], apply=True)

    assert summary["status"] == "applied"
    finding = summary["recoverable"][0]
    assert finding["attempt"] == 2
    assert finding["new_asset_id"] == asset_module.asset_id_for(JOB_KEY, attempt=2)
    written = contracts.read_json_mapping(fixture["asset_path"])
    contracts.validate_qc_asset(written)
    asset_ids = [asset["asset_id"] for asset in written["assets"]]
    assert len(asset_ids) == len(set(asset_ids))
    assert asset_module.asset_id_for(JOB_KEY, attempt=2) in asset_ids


def test_recheck_cli_dry_run_and_apply(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fixture = _make_run(tmp_path)
    before = fixture["asset_path"].read_bytes()

    assert cli.main(["recheck", "--run", str(fixture["run_dir"]), "--json"]) == cli.EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "dry_run"
    assert summary["recoverable"][0]["forward"] == "sp_product"
    assert fixture["asset_path"].read_bytes() == before

    assert (
        cli.main(["recheck", "--run", str(fixture["run_dir"]), "--apply", "--json"])
        == cli.EXIT_OK
    )
    applied = json.loads(capsys.readouterr().out)
    assert applied["status"] == "applied"
    assert applied["applied"][0]["new_asset_id"] == asset_module.asset_id_for(
        JOB_KEY, attempt=3
    )


# ---------------------------------------------------------------------------
# Identity null propagation (R3-3): recheck must not fabricate 0/1
# ---------------------------------------------------------------------------


def test_identity_opt_keeps_explicit_null() -> None:
    assert recheck_module._identity_opt(None) is None
    assert recheck_module._identity_opt(0) == 0
    assert recheck_module._identity_opt(1) == 1
    assert recheck_module._identity_opt("2") == 2
    assert recheck_module._identity_opt(True) is None


def test_step_charge_returns_none_when_a_reactant_is_unresolved() -> None:
    graph = _graph()
    assert recheck_module._step_charge(graph, "st_recheck") == 0

    graph["species"][0]["charge"] = None
    assert recheck_module._step_charge(graph, "st_recheck") is None
    graph["species"][1]["charge"] = None
    assert recheck_module._step_charge(graph, "st_recheck") is None


def test_judge_asset_reports_identity_unresolved_instead_of_assuming_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    job_dir = run_dir / "work" / "jobs" / OBLIGATION_ID
    job_dir.mkdir(parents=True)
    out_file = job_dir / "ts_irc_judged.out"
    out_file.write_text(
        "FINAL SINGLE POINT ENERGY      -154.000000000000\n"
        "****ORCA TERMINATED NORMALLY****\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        recheck_module, "_endpoint_sources", lambda out_file: [Path("a.xyz"), Path("b.xyz")]
    )
    monkeypatch.setattr(
        recheck_module,
        "_materialize_endpoints",
        lambda sources, staging: (Path("a.xyz"), Path("b.xyz")),
    )
    graph = _graph()
    for species in graph["species"]:
        species["charge"] = None
        species["multiplicity"] = None
    finding = recheck_module._judge_asset(
        run_dir=run_dir,
        graph=graph,
        payload={"assets": []},
        run_manifest={},
        old_asset={
            "obligation_id": OBLIGATION_ID,
            "asset_id": "qc_legacy_without_identity",
            "job_key": JOB_KEY,
            "step_id": "st_recheck",
        },
        staging_dir=tmp_path / "staging",
    )
    assert finding["recoverable"] is False
    assert (finding["reason"] or "").startswith("identity_unresolved")


def test_build_new_asset_keeps_null_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def fake_build_real_asset(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"asset_id": "qc_new_asset", "energy": {}, "evidence": {}}

    monkeypatch.setattr(recheck_module, "build_real_asset", fake_build_real_asset)
    staging = tmp_path / "staging"
    staging.mkdir()
    forward = staging / "endpoint_a.xyz"
    reverse = staging / "endpoint_b.xyz"
    for path in (forward, reverse):
        path.write_text("1\nx\nH 0 0 0\n", encoding="utf-8")
    out_file = staging / "ts_irc_judged.out"
    out_file.write_text("****ORCA TERMINATED NORMALLY****\n", encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    asset = recheck_module._build_new_asset(
        run_dir=run_dir,
        graph=_graph(),
        payload={"run_id": RUN_ID},
        old_asset={
            "obligation_id": OBLIGATION_ID,
            "job_key": JOB_KEY,
            "level": "L2",
            "profile_id": "v5_test_irc",
            "asset_id": "qc_old_asset",
            "multiplicity": None,
            "charge": None,
        },
        finding={
            "out_file": out_file,
            "energy_hartree": -154.0,
            "charge": None,
            "job_options": {},
            "ir_endpoint_evidence": {
                "forward": "sp_product",
                "reverse": "sp_reactant",
                "forward_label": "a",
                "reverse_label": "b",
            },
            "endpoint_paths": {"a": forward, "b": reverse},
            "endpoint_files": {"forward": "a", "reverse": "b"},
            "irc_attempt": out_file.name,
            "job_dir": str(tmp_path),
            "recheck_reason": "test",
            "attempt": 3,
            "new_asset_id": "qc_new_asset",
        },
    )
    outcome = captured["outcome"]
    assert outcome.charge is None
    assert outcome.multiplicity is None
    obligation = captured["obligation"]
    assert obligation["charge"] is None
    assert obligation["multiplicity"] is None
    assert asset["asset_id"] == "qc_new_asset"


# ---------------------------------------------------------------------------
# Attempt directories (rule C2): newest attempt first, legacy layout read-only
# ---------------------------------------------------------------------------


def _write_job_output(job_dir: Path, base: str, *, terminated: bool = True) -> Path:
    job_dir.mkdir(parents=True, exist_ok=True)
    out_file = job_dir / f"{base}.out"
    marker = "****ORCA TERMINATED NORMALLY****\n" if terminated else "  ITERATION 1\n"
    out_file.write_text(
        "FINAL SINGLE POINT ENERGY      -154.000000000000\n" + marker,
        encoding="utf-8",
    )
    (job_dir / f"{base}.inp").write_text("! r2SCAN-3c irc\n* xyz 0 1\n", encoding="utf-8")
    return out_file


def test_candidate_job_dirs_orders_attempts_then_legacy(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    base = run_dir / "work" / "jobs" / OBLIGATION_ID
    for attempt in (1, 3, 2):
        (base / f"attempt-{attempt}").mkdir(parents=True)
    base.mkdir(parents=True, exist_ok=True)

    candidates = recheck_module._candidate_job_dirs(run_dir, OBLIGATION_ID)

    names = [path.name for path in candidates]
    assert names[:3] == ["attempt-3", "attempt-2", "attempt-1"]
    assert names[3] == OBLIGATION_ID  # legacy fallback is read last
    assert recheck_module._candidate_job_dirs(tmp_path / "missing", OBLIGATION_ID) == []


def test_judge_asset_selects_the_newest_attempt_with_a_terminated_output(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    base = run_dir / "work" / "jobs" / OBLIGATION_ID
    _write_job_output(base / "attempt-1", "ts_irc_first", terminated=False)
    _write_job_output(base / "attempt-2", "ts_irc_second", terminated=True)

    finding = recheck_module._judge_asset(
        run_dir=run_dir,
        graph=_graph(),
        payload={"assets": []},
        run_manifest={},
        old_asset={
            "obligation_id": OBLIGATION_ID,
            "asset_id": "qc_legacy_without_identity",
            "job_key": JOB_KEY,
            "step_id": "st_recheck",
        },
        staging_dir=tmp_path / "staging",
    )

    # Attempt 2 was selected (attempt 1 terminated abnormally); the endpoint
    # discovery then fails because no endpoint files were written.
    assert Path(str(finding["job_dir"])).name == "attempt-2"
    assert finding["irc_attempt"] == "ts_irc_second.out"
    assert "endpoint_discovery_failed" in (finding["reason"] or "")


def test_judge_asset_reads_the_legacy_job_layout_as_fallback(tmp_path: Path) -> None:
    fixture = _make_run(tmp_path)

    candidates = recheck_module._candidate_job_dirs(fixture["run_dir"], OBLIGATION_ID)
    assert [path.name for path in candidates] == [OBLIGATION_ID]
    assert recheck_module._find_input_deck(
        fixture["job_dir"], fixture["out_file"]
    ) == fixture["job_dir"] / f"{fixture['out_file'].stem}.inp"


def test_judge_asset_rejects_an_attempt_without_input_deck(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_dir = tmp_path / "run"
    job_dir = run_dir / "work" / "jobs" / OBLIGATION_ID / "attempt-2"
    out_file = _write_job_output(job_dir, "ts_irc_nodeck", terminated=True)
    (job_dir / "ts_irc_nodeck.inp").unlink()
    monkeypatch.setattr(
        recheck_module,
        "identify_irc_endpoints",
        lambda *args, **kwargs: {
            "identity_ok": True,
            "forward": "sp_product",
            "reverse": "sp_reactant",
            "forward_file": "a",
            "reverse_file": "b",
        },
    )
    monkeypatch.setattr(
        recheck_module,
        "_endpoint_sources",
        lambda out: [out.with_name("ts_irc_nodeck_IRC_F.xyz"), out.with_name("ts_irc_nodeck_IRC_B.xyz")],
    )
    monkeypatch.setattr(
        recheck_module,
        "_materialize_endpoints",
        lambda sources, staging: (
            staging / "endpoint_a.xyz",
            staging / "endpoint_b.xyz",
        ),
    )
    for name in ("endpoint_a.xyz", "endpoint_b.xyz"):
        (tmp_path / name).write_text("1\nx\nH 0 0 0\n", encoding="utf-8")

    finding = recheck_module._judge_asset(
        run_dir=run_dir,
        graph=_graph(),
        payload={"assets": []},
        run_manifest={},
        old_asset={
            "obligation_id": OBLIGATION_ID,
            "asset_id": "qc_legacy_without_identity",
            "job_key": JOB_KEY,
            "step_id": "st_recheck",
            "charge": 0,
            "multiplicity": 1,
        },
        staging_dir=tmp_path / "staging",
    )

    assert finding["recoverable"] is False
    assert "input_deck_missing" in (finding["reason"] or "")
