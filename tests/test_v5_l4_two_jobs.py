"""Contract tests for the two-job L4 AvgFlow flow.

No GPU, no QC binary and no JAX: these tests pin the *boundaries* that made the
old single-job design fail loudly in review -- atom order, failure codes,
energy-free generation assets, honest engine versions.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from rph_core.utils import avgflow_interface, qc_jobs
from rph_core.v5 import contracts
from rph_core.v5.planning.executor import ExecutionError, JobOutcome, build_real_asset, RealExecutor


def test_expected_symbols_is_addhs_order() -> None:
    symbols = avgflow_interface.expected_symbols("CCO")
    # Heavy atoms keep SMILES parse order; hydrogens are appended.
    assert symbols[:3] == ("C", "C", "O")
    assert symbols[-1] == "H"
    assert len(symbols) == 9


def test_expected_symbols_rejects_multi_fragment() -> None:
    with pytest.raises(avgflow_interface.AvgFlowError) as exc:
        avgflow_interface.expected_symbols("CCO.CCO")
    assert exc.value.reason == "multi_fragment"


def test_preflight_fails_closed_when_avgflow_is_unconfigured() -> None:
    with pytest.raises(avgflow_interface.AvgFlowError) as exc:
        avgflow_interface.preflight(
            {"mapped_smiles": "CCO"},
            {"v5": {"avgflow": {"enabled": False}}},
        )
    assert exc.value.code == avgflow_interface.EXIT_CHECKPOINT
    assert exc.value.reason == "avgflow_disabled"


def test_preflight_rejects_unsupported_elements() -> None:
    config = {
        "v5": {
            "avgflow": {
                "enabled": True,
                "repo": __file__,
                "python": __file__,
                "checkpoint": __file__,
            }
        }
    }
    with pytest.raises(avgflow_interface.AvgFlowError) as exc:
        avgflow_interface.preflight({"mapped_smiles": "[Sn](C)(C)C"}, config)
    assert exc.value.code == avgflow_interface.EXIT_ATOM_LIMIT
    assert exc.value.reason == "element_not_supported"


def test_run_conformer_generate_maps_avgflow_error_to_failure() -> None:
    with patch.object(
        avgflow_interface,
        "generate_raw_ensemble",
        side_effect=avgflow_interface.AvgFlowError(avgflow_interface.EXIT_NO_GPU, "no_gpu"),
    ):
        result = qc_jobs.run_conformer_generate(
            species={},
            obligation={},
            options={},
            directory=Path("/tmp/avgflow-test"),
            config={},
        )
    assert result.status == "failed"
    assert result.failure_type == "avgflow_10"
    assert "no_gpu" in (result.error or "")


def test_run_conformer_search_without_raw_fails_loud(tmp_path: Path) -> None:
    """A missing upstream seed bank is an error, never a silent RDKit fallback."""

    result = qc_jobs.run_conformer_search(
        species={"mapped_smiles": "CCO"},
        raw_ensemble=tmp_path / "missing.xyz",
        obligation={},
        options={},
        directory=tmp_path / "job",
        config={},
        resources={},
    )
    assert result.status == "failed"
    assert result.failure_type == "missing_raw_ensemble"
    assert "not found" in (result.error or "")


def test_generation_asset_has_no_energy_and_honest_engine_version(
    tmp_path: Path,
) -> None:
    raw = tmp_path / "raw.xyz"
    raw.write_text("1\navgflow frame=0\nC 0.0 0.0 0.0\n", encoding="utf-8")
    manifest = tmp_path / "generation_manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    accepted = tmp_path / "accepted.xyz"
    accepted.write_text("1\navgflow frame=0 mirrored=0\nC 0.0 0.0 0.0\n", encoding="utf-8")
    stereo = tmp_path / "stereo.jsonl"
    stereo.write_text("{}\n", encoding="utf-8")

    obligation = {
        "job_key": "k" * 64,
        "obligation_id": "ob_generate",
        "job_type": "conformer_generate",
        "job_spec": "conformer_generate",
        "level": "L4",
        "role": "active_species",
        "engine": "avgflow",
        "engine_version": "64M (ICML 2025)",
        "job_options": {"engine": "avgflow"},
        "expected_atom_count": 1,
    }
    outcome = JobOutcome(
        status="done",
        job_type="conformer_generate",
        level="L4",
        obligation_id="ob_generate",
        input_geometry=None,
        result_geometry=raw,
        output_file=None,
        converged=True,
    )
    outcome.extra_files["generation_manifest.json"] = manifest
    outcome.extra_files["accepted.xyz"] = accepted
    outcome.extra_files["stereo.jsonl"] = stereo

    asset = build_real_asset(
        obligation=obligation,
        graph=None,
        run_id="run_test",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="asset_generate",
    )
    # A generation asset is geometry only: no fabricated hartree, and the
    # engine version must be AvgFlow's -- never ORCA's "6.1.1".
    assert asset["energy"] is None
    assert asset["engine"] == "avgflow"
    assert asset["engine_version"] == "64M (ICML 2025)"
    kinds = {entry["kind"] for entry in asset["files"]}
    assert kinds == {
        "raw_xyz",
        "accepted_xyz",
        "stereo_jsonl",
        "generation_manifest",
    }
    assert asset["evidence"]["energy_source"] is None


def test_real_executor_generate_calls_qc_jobs_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The GPU handler must actually reach the qc_jobs boundary and come back done.

    This is the regression test for two bugs found in independent acceptance:
    a missing ``species_by_id`` mapping and treating the ``QCJobResult``
    dataclass as a mapping.
    """

    from rph_core.utils.qc_models import QCJobResult
    from rph_core.v5.planning.executor import RealExecutor

    raw = tmp_path / "raw.xyz"
    raw.write_text("1\navgflow\nC 0.0 0.0 0.0\n", encoding="utf-8")
    manifest = tmp_path / "generation_manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    log = tmp_path / "avgflow.log"
    log.write_text("ok", encoding="utf-8")

    def fake_run_conformer_generate(**kwargs):
        return QCJobResult(
            "complete",
            raw,
            output_xyz=raw,
            output_file=manifest,
            extra={
                "raw_xyz": str(raw),
                "generation_manifest": str(manifest),
                "log": str(log),
                "n_frames": 1,
                "raw_sha256": "sha256:test",
                "evidence": {"model": "avgflow_64m"},
            },
        )

    monkeypatch.setattr(
        "rph_core.utils.qc_jobs.run_conformer_generate",
        fake_run_conformer_generate,
    )
    executor = RealExecutor(
        graph={"species": [{"species_id": "sp_x"}], "steps": [], "pathways": []},
        config={},
        run_dir=tmp_path / "run",
    )
    obligation = {
        "obligation_id": "ob_generate",
        "job_key": "k" * 64,
        "job_type": "conformer_generate",
        "level": "L4",
        "species_id": "sp_x",
        "role": "active_species",
        "job_options": {"engine": "avgflow"},
        "charge": 0,
        "multiplicity": 1,
    }
    outcome = executor._run_conformer_generate(obligation)
    assert outcome.status == "done"
    assert outcome.result_geometry == raw
    assert outcome.output_file == log
    assert outcome.evidence["n_frames"] == 1
    assert outcome.extra_files["generation_manifest.json"] == manifest


def test_real_executor_search_without_dependency_fails_loud(
    tmp_path: Path,
) -> None:
    """No upstream raw means an error, never a silent RDKit single-conformer run."""

    from rph_core.v5.planning.executor import ExecutionError, RealExecutor

    executor = RealExecutor(
        graph={"species": [{"species_id": "sp_x"}], "steps": [], "pathways": []},
        config={},
        run_dir=tmp_path / "run",
    )
    obligation = {
        "obligation_id": "ob_search",
        "job_key": "k" * 64,
        "job_type": "conformer_search",
        "level": "L4",
        "species_id": "sp_x",
        "role": "active_species",
        "job_options": {"engine": "xtb"},
        "depends_on": ["ob_generate"],
        "charge": 0,
        "multiplicity": 1,
    }
    with pytest.raises(ExecutionError, match="raw ensemble is missing"):
        executor._run_conformer_search(obligation)


def test_single_point_with_missing_dependency_does_not_fall_back_to_rdkit(
    tmp_path: Path,
) -> None:
    executor = RealExecutor(
        graph={"species": [{"species_id": "sp_x"}], "steps": [], "pathways": []},
        config={},
        run_dir=tmp_path / "run",
    )
    obligation = {
        "obligation_id": "ob_sp",
        "job_type": "single_point",
        "level": "L4",
        "species_id": "sp_x",
        "job_options": {"engine": "orca", "method": "HF-3c"},
        "depends_on": ["ob_missing_search"],
        "conformer_scope": "ranked_retained_conformers",
        "charge": 0,
        "multiplicity": 1,
    }
    with pytest.raises(ExecutionError, match="dependency geometry is missing"):
        executor._run_single_point(obligation)


def test_failed_search_marks_dependent_single_point_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed conformer_search must not let its single_point run on a fallback."""

    from test_v5_planning import _graph, _payload, _plan, _run

    graph = _graph()
    obligations = _plan("L4", graph)

    class _FakeExecutor:
        def __init__(self, **kwargs):
            self.run_dir = Path(kwargs.get("run_dir") or tmp_path / "run")

        def adopt_reused_asset(self, *_args, **_kwargs):
            return False

        def write_geometry_index(self):
            return None

        def execute(self, obligation, *, run_id=None, attempt=1):
            job_type = str(obligation.get("job_type"))
            if job_type == "conformer_generate":
                raw = self.run_dir / "work" / "fake_raw.xyz"
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_text("1\nfake\nC 0 0 0\n", encoding="utf-8")
                manifest = raw.parent / "fake_manifest.json"
                manifest.write_text("{}", encoding="utf-8")
                outcome = JobOutcome(
                    status="done",
                    job_type=job_type,
                    level=str(obligation.get("level")),
                    obligation_id=str(obligation.get("obligation_id")),
                    result_geometry=raw,
                )
                outcome.extra_files["generation_manifest.json"] = manifest
                return outcome
            if job_type == "conformer_search":
                return JobOutcome(
                    status="failed",
                    job_type=job_type,
                    level=str(obligation.get("level")),
                    obligation_id=str(obligation.get("obligation_id")),
                    error="injected search failure",
                )
            return JobOutcome(
                status="done",
                job_type=job_type,
                level=str(obligation.get("level")),
                obligation_id=str(obligation.get("obligation_id")),
            )

    monkeypatch.setattr(
        "rph_core.v5.planning.executor.RealExecutor", _FakeExecutor
    )
    summary = _run(
        tmp_path / "run",
        level="L4",
        graph=graph,
        obligations=obligations,
        executor={"kind": "qc"},
    )
    assert summary["counts"]["done"] == 2  # generation only
    assert summary["counts"]["failed"] == 2  # the two searches
    assert summary["counts"]["waiting_dependency"] == 2  # the two single points
    payload = _payload(tmp_path / "run")
    assert {asset["job_type"] for asset in payload["assets"]} == {
        "conformer_generate",
        "conformer_search",
    }


def test_missing_upstream_file_marks_cpu_and_sp_waiting_without_mutating_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A done generation asset whose raw file vanished must not let the rest run."""

    from test_v5_planning import _graph, _plan, _run

    graph = _graph()
    obligations = _plan("L4", graph)
    out_dir = tmp_path / "run"

    class _GenerationExecutor:
        def __init__(self, **kwargs):
            self.run_dir = Path(kwargs.get("run_dir") or out_dir)

        def adopt_reused_asset(self, *_args, **_kwargs):
            return False

        def write_geometry_index(self):
            return None

        def preview_input_geometry(self, obligation):
            # The runner recomputes the rule-A3 fingerprint from this path
            # before dispatch; a fake without it would make every generation
            # asset non-reusable.
            path = self.run_dir / "work" / "embedded_input.xyz"
            return path if path.is_file() else None

        def execute(self, obligation, *, run_id=None, attempt=1):
            if obligation.get("job_type") != "conformer_generate":
                raise AssertionError("only generation jobs may run in this setup")
            directory = self.run_dir / "work" / "jobs" / str(obligation["obligation_id"])
            directory.mkdir(parents=True, exist_ok=True)
            raw = directory / "raw.xyz"
            raw.write_text("1\navgflow\nH 0.0 0.0 0.0\n", encoding="utf-8")
            manifest = directory / "generation_manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "symbols": ["H"],
                        "n_frames": 1,
                        "stereo_filtered": True,
                        "n_accepted": 1,
                        "target_accepted": 1,
                        "raw_sha256": "sha256:" + contracts.sha256_file(raw),
                    }
                ),
                encoding="utf-8",
            )
            # A real generation attempt records its declared input deck
            # (rule A2/D-017); a fake that omits it would be stored as an
            # integrity failure and could never satisfy a dependency.
            deck = directory / "input_deck.json"
            deck.write_text("{}", encoding="utf-8")
            embedded = self.run_dir / "work" / "embedded_input.xyz"
            embedded.parent.mkdir(parents=True, exist_ok=True)
            embedded.write_text("1\nembedded\nH 0.0 0.0 0.0\n", encoding="utf-8")
            outcome = JobOutcome(
                status="done",
                job_type="conformer_generate",
                level="L4",
                obligation_id=str(obligation["obligation_id"]),
                input_geometry=embedded,
                result_geometry=raw,
                input_deck=deck,
                job_directory=directory,
                terminated_normally=True,
                engine_status="complete",
            )
            outcome.extra_files["generation_manifest.json"] = manifest
            return outcome

    monkeypatch.setattr(
        "rph_core.v5.planning.executor.RealExecutor", _GenerationExecutor
    )
    # L4's generation job is CPU class now, so isolate it explicitly: a class
    # filter would also let the refinement jobs through.
    generation_only = [
        item for item in obligations if item["job_type"] == "conformer_generate"
    ]
    first = _run(
        out_dir,
        level="L4",
        graph=graph,
        obligations=generation_only,
        executor={"kind": "qc"},
        resource_class="cpu",
    )
    assert first["counts"]["done"] == 2

    # Simulate a stray cleanup/crash that removed the seed bank after the
    # generation asset was committed.
    for path in (out_dir / "assets").glob("*/raw.xyz"):
        path.unlink()

    second = _run(
        out_dir,
        level="L4",
        graph=graph,
        obligations=obligations,
        executor={"kind": "qc"},
        resource_class="cpu",
        resume=True,
    )
    assert second["counts"]["waiting_dependency"] == 4
    # The finished generation asset stays recorded (the ledger is keyed by
    # job_key, not by the on-disk copy); what matters is that no refinement or
    # single-point job ran on the vanished seed bank.
    assert second["counts"]["done"] == 2
    payload = json.loads((out_dir / "qc_asset.v1.json").read_text(encoding="utf-8"))
    for asset in payload["assets"]:
        for entry in asset.get("files") or []:
            assert "status" not in entry
            assert "error" not in entry


def test_new_style_gpu_asset_without_accepted_xyz_fails_instead_of_raw_fallback(
    tmp_path: Path,
) -> None:
    from rph_core.v5.planning.executor import ExecutionError, RealExecutor

    executor = RealExecutor(
        graph={"species": [{"species_id": "sp_x"}], "steps": [], "pathways": []},
        config={},
        run_dir=tmp_path / "run",
    )
    raw = tmp_path / "raw.xyz"
    raw.write_text("1\nx\nH 0 0 0\n", encoding="utf-8")
    manifest = tmp_path / "generation_manifest.json"
    manifest.write_text(
        json.dumps({"stereo_filtered": True, "target_accepted": 256}),
        encoding="utf-8",
    )
    executor.outputs_by_obligation["ob_gpu"] = raw
    obligation = {
        "obligation_id": "ob_search",
        "job_key": "k" * 64,
        "job_type": "conformer_search",
        "level": "L4",
        "species_id": "sp_x",
        "role": "active_species",
        "job_options": {"engine": "xtb"},
        "depends_on": ["ob_gpu"],
        "charge": 0,
        "multiplicity": 1,
        "conformer_scope": "ranked_retained_conformers",
    }
    with pytest.raises(ExecutionError, match="accepted.xyz is missing"):
        executor._run_conformer_search(obligation)
