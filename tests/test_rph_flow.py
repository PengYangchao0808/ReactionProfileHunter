"""R3-6: ``bin/rph-flow`` vertical closed loop (dry-run / real-check / verify).

The extension-less ``bin/rph-flow`` CLI is loaded in-process (no subprocess) and
every test stays off the QC layer:

* the dry-run chain is the real E -> P -> C -> F -> ML orchestration over the
  frozen native V2 p05 fixtures plus the frozen simulated P record; it never
  launches a QC program and never creates a ZIP;
* the real-compute branch is walked with a monkeypatched ``run_pending`` that
  dispatches through the *dry-run* executor, so the admission chain
  (``qc.plan`` -> A2/A3/A4 -> ``qc.run`` -> ``integrity_report.v1``) is exercised
  without starting ORCA/CREST/xTB.

Covered requirements: deterministic summary, no real QC / no ZIP, dry-run data
is never real-training eligible, stable non-zero exit codes, A4 refusal for
null-identity chemistry (D-040), and ``verify`` reporting missing/tampered
files.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_core.v5.planning import api as planning_api
from rph_core.v5.planning import assets as assets_module
from rph_core.v5.planning import integrity as integrity_module

REPO_ROOT = Path(__file__).resolve().parents[1]
FLOW_SCRIPT = REPO_ROOT / "bin" / "rph-flow"
NULL_IDENTITY_RECORD = (
    REPO_ROOT
    / "tests"
    / "rph_p_fixtures"
    / "null_identity"
    / "record_predict_null_identity.json"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_flow_module():
    """Load the extension-less ``bin/rph-flow`` script as a module."""

    loader = importlib.machinery.SourceFileLoader("rph_flow_cli", str(FLOW_SCRIPT))
    spec = importlib.util.spec_from_loader("rph_flow_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _read_summary(out_dir: Path) -> dict:
    payload = (Path(out_dir) / "rph_flow_summary.v1.json").read_text(encoding="utf-8")
    return json.loads(payload)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _file_entry(run_dir: Path, relative: str, kind: str, role: str) -> dict:
    path = run_dir / relative
    return {
        "artifact_ref": f"qc_real:{path.name}",
        "kind": kind,
        "path": relative,
        "sha256": contracts.sha256_file(path),
        "size_bytes": path.stat().st_size,
        "mime_type": contracts.mime_type_for(path.name),
        "role": role,
    }


def _file_hashes(root: Path) -> dict[str, str]:
    """sha256 of every file below *root*, keyed by POSIX relative path."""

    root = Path(root)
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _tree_entries(root: Path) -> list[str]:
    """Every file and directory below *root* (directories end with '/')."""

    root = Path(root)
    return sorted(
        path.relative_to(root).as_posix() + ("/" if path.is_dir() else "")
        for path in root.rglob("*")
    )


def _obligation() -> dict:
    return {
        "obligation_id": "ob_flow_verify",
        "job_key": "f" * 64,
        "job_type": "single_point",
        "job_spec": "single_point",
        "level": "L2",
        "profile_id": "v5_L2_flow_test",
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


def _build_real_run(run_dir: Path) -> Path:
    """A minimal contract-valid real ``qc_asset.v1`` run directory (verify only)."""

    asset_id = "qc_flowverify0001"
    asset_dir = run_dir / "assets" / asset_id
    _write(asset_dir / "input.xyz", "3\nwater\nO 0 0 0.119\nH 0 0.763 -0.477\nH 0 -0.763 -0.477\n")
    _write(
        asset_dir / "input.inp",
        "! r2SCAN-3c sp\n%pal nprocs 1 end\n* xyz 0 1\nO 0 0 0.12\nH 0 0.76 -0.48\nH 0 -0.76 -0.48\n*\n",
    )
    _write(
        asset_dir / "output.out",
        "FINAL SINGLE POINT ENERGY -76.4\n****ORCA TERMINATED NORMALLY****\n",
    )
    files = [
        _file_entry(run_dir, f"assets/{asset_id}/input.xyz", "input_xyz", "input"),
        _file_entry(run_dir, f"assets/{asset_id}/input.inp", "input_deck", "deck"),
        _file_entry(run_dir, f"assets/{asset_id}/output.out", "log", "log"),
    ]
    obligation = _obligation()
    input_sha = contracts.sha256_file(asset_dir / "input.xyz")
    deck_sha = contracts.sha256_file(asset_dir / "input.inp")
    asset = {
        "asset_id": asset_id,
        "job_key": obligation["job_key"],
        "obligation_id": obligation["obligation_id"],
        "run_id": "v5-flow-verify-run",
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
        "input_digest": "sha256:"
        + contracts.hash_json(
            {"input_geometry_sha256": input_sha, "input_deck_sha256": deck_sha}
        ),
        "output_digest": "sha256:" + contracts.hash_json({"artifacts": ["log"]}),
        "input_fingerprint": integrity_module.input_fingerprint(
            obligation, input_geometry_sha256=input_sha
        ),
        "observed_engine_version": "6.1.1",
        "engine": "orca",
        "engine_version": "6.1.1",
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {
            "terminated_normally": True,
            "optimization_converged": True,
            "n_imaginary": 0,
        },
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": files,
        "energy": {
            "value": -76.4,
            "unit": "hartree",
            "kind": "electronic_energy",
            "model_profile_ref": obligation["profile_id"],
            "reference": "gas",
            "ensemble_scope": "single_conformer",
            "method": "r2SCAN-3c",
            "basis": None,
            "hartree": -76.4,
        },
        "evidence": {"natoms": 3, "synthetic": False},
        "error": None,
    }
    payload = assets_module.build_asset_file(
        run_id="v5-flow-verify-run",
        profile_id=obligation["profile_id"],
        graph_id=None,
        assets=[asset],
        level="L2",
        units={"energy": "hartree", "distance": "angstrom"},
    )
    contracts.write_json(run_dir / contracts.FILE_QC_ASSET, payload)
    return run_dir


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def flow():
    return _load_flow_module()


@pytest.fixture(scope="module")
def dry_run_run(tmp_path_factory, flow):
    """Run the dry-run chain once; return ``(run_dir, summary)``."""

    out_dir = tmp_path_factory.mktemp("rph_flow_dry_run")
    assert flow.main(["dry-run", "--out", str(out_dir)]) == flow.EXIT_OK
    return out_dir, _read_summary(out_dir)


# ---------------------------------------------------------------------------
# CLI surface
# ---------------------------------------------------------------------------


def test_help_is_runnable(flow, capsys) -> None:
    with pytest.raises(SystemExit) as top_level:
        flow.main(["--help"])
    assert top_level.value.code == 0
    text = capsys.readouterr().out
    for command in ("dry-run", "real-check", "verify"):
        assert command in text

    for command in ("dry-run", "real-check", "verify"):
        with pytest.raises(SystemExit) as sub_command:
            flow.main([command, "--help"])
        assert sub_command.value.code == 0
        assert command in capsys.readouterr().out


# ---------------------------------------------------------------------------
# dry-run: deterministic E -> P -> C -> F -> ML loop
# ---------------------------------------------------------------------------


def test_dry_run_summary_is_deterministic(tmp_path, flow, dry_run_run, capsys) -> None:
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    assert flow.main(["dry-run", "--out", str(first_dir)]) == flow.EXIT_OK
    printed_first = json.loads(capsys.readouterr().out)
    assert flow.main(["dry-run", "--out", str(second_dir)]) == flow.EXIT_OK

    reference_out, reference_summary = dry_run_run
    first = _read_summary(first_dir)
    second = _read_summary(second_dir)
    assert first == second == reference_summary
    # The stdout JSON is exactly the machine-readable summary written to disk.
    assert printed_first == first
    # No timestamp or absolute output path leaks into the deterministic summary.
    serialized = json.dumps(first, sort_keys=True)
    assert str(first_dir) not in serialized
    assert "created_utc" not in serialized
    assert "2026-12-05T" not in serialized
    assert str(reference_out) not in serialized


def test_dry_run_walks_the_full_e_to_ml_chain(dry_run_run) -> None:
    _out_dir, summary = dry_run_run
    stages = summary["stages"]
    assert summary["ok"] is True
    assert summary["execution_mode"] == "dry_run"

    e_block = stages["e"]
    assert e_block["source"]["kind"] == "native_chemex_v2"
    assert e_block["source"]["fixtures"] == ["p05.paper", "p05.reactions"]
    assert e_block["source"]["paper_id"] == "p05"
    assert e_block["review"]["simulated"] is True
    assert e_block["review"]["machine_candidate"] is True
    assert e_block["review"]["verified"] == e_block["review"]["reactions"] == 6
    assert e_block["literature_graph"]["hyperedges"] == 6
    assert e_block["literature_graph"]["nodes"] == 0
    assert e_block["literature_graph"]["unresolved_participants"] == 12
    assert e_block["observation_evidence"]["observations"] == 6
    raws = sorted(row["raw"] for row in e_block["observation_evidence"]["qty"])
    assert raws == ["29%", "32%", "34%", "35%", "35%", "n.r."]

    # p05 carries no reported structures (D-028/D-040): the E -> P batch must be
    # honest about it, and no structure is invented to force a record.
    e_to_p = e_block["e_to_p"]
    assert e_to_p["mode"] == "predict"
    assert e_to_p["records"] == 0
    assert e_to_p["unresolved"] == 6
    assert e_to_p["by_reason"] == {"no_structures": 6}
    assert e_to_p["predict_inputs"] == 0

    p_block = stages["p"]
    assert p_block["projection"]["status"] == "projected"
    assert p_block["graph"]["schema_version"] == contracts.SCHEMA_REACTION_GRAPH
    assert p_block["graph"]["graph_id"].startswith("rg_")
    assert len(p_block["graph"]["content_hash"]) == 64
    assert p_block["graph"]["mechanism_review_status"] == "machine_candidate"
    assert p_block["graph"]["species"] > 0
    assert p_block["graph"]["steps"] > 0

    c_block = stages["c"]
    assert c_block["run"]["executor"] == "dry_run"
    assert c_block["run"]["dry_run"] is True
    assert c_block["run"]["status"] == "complete"
    assert c_block["run"]["counts"]["done"] == c_block["run"]["counts"]["executed"]
    assert c_block["assets"]["execution_modes"] == ["dry_run"]
    assert c_block["assets"]["statuses"] == ["done"]
    assert c_block["assets"]["total"] == c_block["obligations"]

    f_block = stages["f"]
    assert f_block["feature_version"] == "f1.3.0"
    assert f_block["qc_calls"] == 0
    assert f_block["features_execution_mode"] == "dry_run"
    assert f_block["execution_modes"]["overall"] == "dry_run"
    assert f_block["execution_modes"]["dry_run"] == c_block["assets"]["total"]
    assert f_block["tables"]["species"] > 0
    assert len(f_block["provenance_sha256"]) == 64

    assert summary["checks"]["executor"] == "dry_run"
    assert summary["checks"]["assets_all_dry_run"] is True
    assert summary["checks"]["features_dry_run"] is True

    for artifact in summary["artifacts"]:
        assert (_out_dir / artifact).is_file(), artifact


def test_dry_run_never_launches_qc_or_writes_a_zip(dry_run_run) -> None:
    out_dir, summary = dry_run_run
    assert summary["checks"]["real_qc_launched"] is False
    assert summary["checks"]["qc_calls"] == 0
    assert summary["checks"]["zip_archives"] == 0
    assert list(out_dir.rglob("*.zip")) == []

    asset_file = contracts.read_json_mapping(out_dir / "c" / contracts.FILE_QC_ASSET)
    for asset in asset_file["assets"]:
        assert asset["execution_mode"] == "dry_run"
        assert contracts.synthetic_flag(asset) is True
    # The dry-run executor never creates the real attempt directories.
    assert not (out_dir / "c" / "work").exists()


def test_dry_run_features_are_never_real_training_data(dry_run_run) -> None:
    out_dir, summary = dry_run_run
    ml_block = summary["stages"]["ml"]
    assert ml_block["training_mode"] == "real"
    assert ml_block["real_training_eligible"] is False
    assert ml_block["summary"]["n_admitted"] == 0
    assert ml_block["summary"]["n_observations"] == summary["stages"]["e"][
        "observation_evidence"
    ]["observations"]

    gate = ml_block["feature_gate"]
    assert gate is not None
    assert gate["execution_mode"] == "dry_run"
    assert "execution_mode_not_real" in gate["reasons"]
    assert gate["verdict"] == "refused"
    assert ml_block["verdict"] == "dry_run_not_trainable"

    report = json.loads(
        (out_dir / "ml" / "admission_report.v1.json").read_text(encoding="utf-8")
    )
    assert report["schema_version"] == "admission_report.v1"
    assert report["training_mode"] == "real"
    assert report["real_training_eligible"] is False
    assert report["summary"]["n_admitted"] == 0
    assert all(
        decision["decision"] == "rejected" for decision in report["decisions"]
    )


def test_flow_script_has_no_launch_or_archive_code() -> None:
    source = FLOW_SCRIPT.read_text(encoding="utf-8")
    for banned in (
        "import subprocess",
        "from subprocess",
        "import zipfile",
        "mint_qc_permit",
        "mint_postprocess_permit",
    ):
        assert banned not in source, banned


# ---------------------------------------------------------------------------
# dry-run / real-check failure modes
# ---------------------------------------------------------------------------


def test_dry_run_refuses_to_overwrite_without_force(tmp_path, flow, capsys) -> None:
    out_dir = tmp_path / "occupied"
    (out_dir / "e").mkdir(parents=True)
    assert flow.main(["dry-run", "--out", str(out_dir)]) == flow.EXIT_INPUT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "output_exists"


def test_dry_run_missing_record_exits_non_zero(tmp_path, flow, capsys) -> None:
    code = flow.main(
        [
            "dry-run",
            "--out",
            str(tmp_path / "missing_record"),
            "--record",
            str(tmp_path / "does-not-exist.json"),
        ]
    )
    assert code == flow.EXIT_INPUT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "missing_record"


def test_real_check_bad_graph_exits_input_error(tmp_path, flow, capsys) -> None:
    bad_graph = _write(tmp_path / "bad_graph.json", "{}")
    code = flow.main(
        ["real-check", "--out", str(tmp_path / "rc_bad"), "--graph", str(bad_graph)]
    )
    assert code == flow.EXIT_INPUT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False


def test_dry_run_force_with_missing_record_preserves_the_previous_run(
    tmp_path, flow, capsys
) -> None:
    """``--force`` may remove the previous run only after the inputs are valid."""

    out_dir = tmp_path / "flow"
    assert flow.main(["dry-run", "--out", str(out_dir)]) == flow.EXIT_OK
    capsys.readouterr()
    files_before = _file_hashes(out_dir)
    entries_before = _tree_entries(out_dir)
    assert files_before, "the first dry-run must create a real run to protect"

    code = flow.main(
        [
            "dry-run",
            "--out",
            str(out_dir),
            "--force",
            "--record",
            str(tmp_path / "does-not-exist.json"),
        ]
    )
    assert code == flow.EXIT_INPUT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "missing_record"
    # Nothing was removed and nothing was created: the run is byte-identical.
    assert _file_hashes(out_dir) == files_before, "the previous run was modified"
    assert _tree_entries(out_dir) == entries_before, "the previous run changed shape"


def test_real_check_force_with_malformed_graph_preserves_the_previous_run(
    tmp_path, flow, capsys
) -> None:
    """Without ``--execute`` real-check launches nothing; an invalid graph is caught first."""

    out_dir = tmp_path / "real-check"
    assert flow.main(["real-check", "--out", str(out_dir)]) == flow.EXIT_OK
    capsys.readouterr()
    files_before = _file_hashes(out_dir)
    entries_before = _tree_entries(out_dir)
    assert files_before, "the first real-check must create a real run to protect"

    bad_graph = _write(tmp_path / "bad_graph.json", "{}")
    code = flow.main(
        ["real-check", "--out", str(out_dir), "--force", "--graph", str(bad_graph)]
    )
    assert code == flow.EXIT_INPUT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_input"
    assert _file_hashes(out_dir) == files_before, "the previous run was modified"
    assert _tree_entries(out_dir) == entries_before, "the previous run changed shape"


def test_force_with_valid_inputs_still_replaces_the_run(tmp_path, flow, capsys) -> None:
    """The ordering fix must not disable ``--force`` for a valid run."""

    out_dir = tmp_path / "flow"
    assert flow.main(["dry-run", "--out", str(out_dir)]) == flow.EXIT_OK
    summary_before = _read_summary(out_dir)
    capsys.readouterr()
    # Damage the previous run and give it a non-owned file: --force replaces the
    # owned entries (and only those) once the inputs are known good.
    _write(out_dir / "e" / "stale-sentinel.txt", "stale\n")
    _write(out_dir / "p" / "reaction_graph.v1.json", "stale\n")
    _write(out_dir / "notes.txt", "not owned by rph-flow\n")

    assert flow.main(["dry-run", "--out", str(out_dir), "--force"]) == flow.EXIT_OK
    capsys.readouterr()
    assert not (out_dir / "e" / "stale-sentinel.txt").exists()
    assert (out_dir / "notes.txt").is_file(), "a non-owned file was removed"
    contracts.read_json_mapping(out_dir / "p" / "reaction_graph.v1.json")
    assert _read_summary(out_dir) == summary_before


# ---------------------------------------------------------------------------
# real-check: qc.plan -> A2/A3/A4 -> qc.run (mocked) -> integrity
# ---------------------------------------------------------------------------


def test_real_check_preflight_is_admitted_and_dispatches_nothing(tmp_path, flow) -> None:
    out_dir = tmp_path / "real_check"
    assert flow.main(["real-check", "--out", str(out_dir)]) == flow.EXIT_OK
    summary = _read_summary(out_dir)
    assert summary["verdict"] == "admitted_preflight"
    assert summary["execute"]["performed"] is False
    admission = summary["admission_report"]
    assert admission["schema_version"] == "rph_flow_dispatch_admission.v1"
    assert admission["a4"]["checked"] == admission["plan"]["obligations"] > 0
    assert admission["a4"]["refused"] == []
    assert admission["a4"]["eligible"] is True
    assert admission["a2"]["reason"] == "run_not_started"
    assert admission["a3"]["reason"] == "run_not_started"
    # The preflight must not have created a run directory or dispatched anything.
    assert not (out_dir / "runs").exists()
    assert summary["integrity_report"] is None


def test_real_check_reuses_the_graph_of_a_previous_dry_run(
    tmp_path, flow, dry_run_run
) -> None:
    flow_dir, dry_summary = dry_run_run
    out_dir = tmp_path / "real_check_from_flow"
    code = flow.main(["real-check", "--out", str(out_dir), "--flow-dir", str(flow_dir)])
    assert code == flow.EXIT_OK
    summary = _read_summary(out_dir)
    assert summary["graph"]["graph_id"] == dry_summary["stages"]["p"]["graph"]["graph_id"]
    assert summary["admission_report"]["graph"]["source"]["kind"] == "flow_dir"


def test_real_check_refuses_null_identity_chemistry(tmp_path, flow) -> None:
    """D-040: native p05-style null identities must be refused by rule A4."""

    out_dir = tmp_path / "real_check_null"
    assert (
        flow.main(
            [
                "real-check",
                "--out",
                str(out_dir),
                "--record",
                str(NULL_IDENTITY_RECORD),
            ]
        )
        == flow.EXIT_PARTIAL
    )
    summary = _read_summary(out_dir)
    admission = summary["admission_report"]
    a4 = admission["a4"]
    assert summary["verdict"] == "refused"
    assert a4["eligible"] is False
    assert 0 < len(a4["refused"]) <= a4["checked"]
    for refused in a4["refused"]:
        assert refused["reason"] == "identity_unresolved"
        assert refused["missing"]
    assert admission["refusal_reasons"] == {
        "identity_unresolved": len(a4["refused"])
    }
    assert summary["execute"]["performed"] is False


def test_real_check_execute_walks_the_admission_chain_under_mock(
    tmp_path, flow, monkeypatch
) -> None:
    """--execute reaches qc.run, but the mocked runner never starts a QC program."""

    calls: list[dict] = []
    original_run_pending = planning_api.run_pending

    def fake_run_pending(obligations, resources, *, out_dir, graph, executor=None, **kwargs):
        calls.append(
            {
                "executor": dict(executor or {}),
                "obligations": len(obligations),
                "graph_id": graph.get("graph_id"),
            }
        )
        # Walk the same admission chain without launching real QC.
        return original_run_pending(
            obligations,
            resources,
            out_dir=out_dir,
            graph=graph,
            executor={"kind": "dry_run"},
            **kwargs,
        )

    monkeypatch.setattr(planning_api, "run_pending", fake_run_pending)

    out_dir = tmp_path / "real_check_execute"
    assert flow.main(["real-check", "--out", str(out_dir), "--execute"]) == flow.EXIT_OK
    summary = _read_summary(out_dir)

    assert calls, "qc.run was never reached"
    assert calls[0]["executor"] == {"kind": "qc"}
    assert calls[0]["obligations"] == summary["plan"]["obligations"]
    assert calls[0]["graph_id"] == summary["admission_report"]["graph"]["graph_id"]
    assert summary["verdict"] == "admitted"
    assert summary["execute"]["performed"] is True
    assert summary["execute"]["skipped_reason"] is None
    assert summary["execute"]["run"]["status"] == "complete"
    assert summary["execute"]["run"]["counts"]["done"] == summary["plan"]["obligations"]

    integrity = summary["integrity_report"]
    assert integrity["schema_version"] == "integrity_report.v1"
    assert integrity["ok"] is True
    assert integrity["checked"] == summary["plan"]["obligations"]
    assert integrity["summary"]["not_real"] == integrity["checked"]
    run_dir = out_dir / "runs" / str(summary["level"])
    assert (run_dir / contracts.FILE_QC_ASSET).is_file()
    assert (run_dir / contracts.FILE_RUN_MANIFEST).is_file()


def test_real_check_execute_never_dispatches_a_refused_system(
    tmp_path, flow, monkeypatch
) -> None:
    """Rule A4 is an admission gate: --execute must not start QC for null identities."""

    def exploding_run_pending(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("run_pending must not be reached when rule A4 refuses")

    monkeypatch.setattr(planning_api, "run_pending", exploding_run_pending)

    out_dir = tmp_path / "real_check_refused"
    code = flow.main(
        [
            "real-check",
            "--out",
            str(out_dir),
            "--record",
            str(NULL_IDENTITY_RECORD),
            "--execute",
        ]
    )
    assert code == flow.EXIT_PARTIAL
    summary = _read_summary(out_dir)
    assert summary["verdict"] == "refused"
    assert summary["execute"]["performed"] is False
    assert "rule A4" in summary["execute"]["skipped_reason"]
    assert summary["admission_report"]["executed"] is False
    assert not (out_dir / "runs").exists()


def test_real_check_execute_resume_reuses_the_existing_run(
    tmp_path, flow, monkeypatch
) -> None:
    calls: list[dict] = []
    original_run_pending = planning_api.run_pending

    def fake_run_pending(obligations, resources, *, out_dir, graph, executor=None, **kwargs):
        calls.append({"resume": bool(kwargs.get("resume")), "executor": dict(executor or {})})
        return original_run_pending(
            obligations,
            resources,
            out_dir=out_dir,
            graph=graph,
            executor={"kind": "dry_run"},
            **kwargs,
        )

    monkeypatch.setattr(planning_api, "run_pending", fake_run_pending)

    out_dir = tmp_path / "real_check_resume"
    assert flow.main(["real-check", "--out", str(out_dir), "--execute"]) == flow.EXIT_OK
    second = flow.main(
        ["real-check", "--out", str(out_dir), "--execute", "--resume", "--force"]
    )
    assert second == flow.EXIT_OK
    summary = _read_summary(out_dir)
    assert calls[-1]["resume"] is True
    assert calls[-1]["executor"] == {"kind": "qc"}
    assert summary["execute"]["run"]["counts"]["reused"] == summary["plan"]["obligations"]
    assert (out_dir / "runs" / str(summary["level"]) / contracts.FILE_QC_ASSET).is_file()


# ---------------------------------------------------------------------------
# verify: integrity_report.v1 conclusions and non-zero integrity failures
# ---------------------------------------------------------------------------


def test_verify_accepts_a_synthetic_run_as_not_real(
    tmp_path, flow, dry_run_run, capsys
) -> None:
    out_dir, _summary = dry_run_run
    run_dir = out_dir / "c"
    assert flow.main(["verify", "--run", str(run_dir)]) == flow.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["verdict"] == "verified"
    report = payload["integrity_report"]
    assert report["schema_version"] == "integrity_report.v1"
    assert report["summary"]["not_real"] == report["checked"] > 0
    assert report["error_codes"] == {}


def test_verify_reports_a_missing_run_as_integrity_error(tmp_path, flow, capsys) -> None:
    code = flow.main(["verify", "--run", str(tmp_path / "no-such-run")])
    assert code == flow.EXIT_INTEGRITY_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["integrity_report"]["error_codes"] == {"missing_file": 1}


def test_verify_reports_a_missing_declared_file(tmp_path, flow, capsys) -> None:
    run_dir = _build_real_run(tmp_path / "real_run")
    assert flow.main(["verify", "--run", str(run_dir)]) == flow.EXIT_OK
    capsys.readouterr()

    (run_dir / "assets" / "qc_flowverify0001" / "output.out").unlink()
    code = flow.main(["verify", "--run", str(run_dir)])
    assert code == flow.EXIT_INTEGRITY_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["integrity_report"]["error_codes"] == {"missing_file": 1}
    assert any(
        error["asset_id"] == "qc_flowverify0001"
        for error in payload["integrity_report"]["errors"]
    )


def test_verify_reports_a_tampered_file_hash(tmp_path, flow, capsys) -> None:
    run_dir = _build_real_run(tmp_path / "real_run")
    assert flow.main(["verify", "--run", str(run_dir)]) == flow.EXIT_OK
    capsys.readouterr()

    tampered = run_dir / "assets" / "qc_flowverify0001" / "output.out"
    tampered.write_text("FINAL SINGLE POINT ENERGY -1.0\n", encoding="utf-8")
    code = flow.main(["verify", "--run", str(run_dir)])
    assert code == flow.EXIT_INTEGRITY_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["integrity_report"]["error_codes"] == {"hash_mismatch": 1}


def test_verify_writes_the_report_to_an_output_directory(tmp_path, flow, capsys) -> None:
    run_dir = _build_real_run(tmp_path / "real_run")
    out_dir = tmp_path / "verify_out"
    code = flow.main(["verify", "--run", str(run_dir), "--out", str(out_dir)])
    capsys.readouterr()
    assert code == flow.EXIT_OK
    assert (out_dir / "integrity_report.v1.json").is_file()
    assert (out_dir / "rph_flow_summary.v1.json").is_file()

    # A second run into the same directory needs --force (never silent overwrite).
    code = flow.main(["verify", "--run", str(run_dir), "--out", str(out_dir)])
    assert code == flow.EXIT_INPUT_ERROR
    capsys.readouterr()
    code = flow.main(["verify", "--run", str(run_dir), "--out", str(out_dir), "--force"])
    assert code == flow.EXIT_OK
    capsys.readouterr()


# ---------------------------------------------------------------------------
# C-3: a data root owned by a live rph-serve is refused; dev dirs stay writable
# ---------------------------------------------------------------------------


@pytest.fixture()
def live_service(tmp_path):
    """A temporary live ``rph-serve`` runtime owning ``<tmp>/service-data-root``."""

    from rph_service.application import ServiceRuntime
    from rph_service.config import ServiceConfig

    with ServiceRuntime.open(
        ServiceConfig(data_root=tmp_path / "service-data-root")
    ) as runtime:
        yield runtime


def _error_payload(capsys: pytest.CaptureFixture[str]) -> dict:
    return json.loads(capsys.readouterr().out)


def test_c3_dry_run_refuses_the_service_root_and_allows_a_dev_directory(
    live_service, flow, tmp_path, capsys
) -> None:
    """The dry-run output is a write entry: service root refused, tmp dir allowed."""

    root = live_service.config.data_root
    refused = root / "runs" / "flow-dry-run"
    code = flow.main(["dry-run", "--out", str(refused)])
    payload = _error_payload(capsys)
    assert code == flow.EXIT_INPUT_ERROR
    assert payload["ok"] is False
    assert payload["error"]["code"] == "forbidden_writer"
    assert "rph-serve" in payload["error"]["message"]
    assert not refused.exists(), "the guard must run before any stage writes"

    # A temporary development directory is not owned by the service: still writable.
    dev_out = tmp_path / "dev-scratch" / "flow-dry-run"
    assert flow.main(["dry-run", "--out", str(dev_out)]) == flow.EXIT_OK
    capsys.readouterr()
    assert (dev_out / "rph_flow_summary.v1.json").is_file()


def test_c3_real_check_outputs_are_guarded(live_service, flow, tmp_path, capsys) -> None:
    """``--out`` and the ``--execute`` run directory are both write entries."""

    root = live_service.config.data_root
    missing_graph = tmp_path / "missing-graph.json"

    refused_out = root / "runs" / "flow-real-check"
    code = flow.main(
        ["real-check", "--graph", str(missing_graph), "--out", str(refused_out)]
    )
    payload = _error_payload(capsys)
    assert code == flow.EXIT_INPUT_ERROR
    assert payload["error"]["code"] == "forbidden_writer"
    assert not refused_out.exists()

    refused_run = root / "runs" / "existing"
    dev_out = tmp_path / "dev-scratch" / "flow-real-check"
    code = flow.main(
        [
            "real-check",
            "--graph",
            str(missing_graph),
            "--execute",
            "--run-dir",
            str(refused_run),
            "--out",
            str(dev_out),
        ]
    )
    payload = _error_payload(capsys)
    assert code == flow.EXIT_INPUT_ERROR
    assert payload["error"]["code"] == "forbidden_writer"
    assert not refused_run.exists()
    assert not dev_out.exists(), "the guard must run before any stage writes"


def test_c3_verify_reads_the_service_root_and_writes_a_dev_directory(
    live_service, flow, tmp_path, capsys
) -> None:
    """C-3 gates writes only: reading a service-owned run dir stays allowed."""

    root = live_service.config.data_root
    missing_run = root / "runs" / "unknown"
    code = flow.main(["verify", "--run", str(missing_run)])
    payload = _error_payload(capsys)
    assert code == flow.EXIT_INTEGRITY_ERROR
    assert "forbidden_writer" not in json.dumps(payload)

    dev_out = tmp_path / "dev-scratch" / "verify-out"
    code = flow.main(["verify", "--run", str(missing_run), "--out", str(dev_out)])
    payload = _error_payload(capsys)
    assert code == flow.EXIT_INTEGRITY_ERROR
    assert "forbidden_writer" not in json.dumps(payload)
    assert (dev_out / "rph_flow_summary.v1.json").is_file()

