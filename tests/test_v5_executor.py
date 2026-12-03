"""Synthetic tests for the V5 real executor (C workstream M1 wiring).

No QC binary is launched: ``qc_jobs.run_optimization`` / ``run_single_point``
are monkeypatched, following ``tests/AGENTS.md``.  The tests cover

* the geometry provider keeps the mapped heavy-atom order (map -> XYZ lookup);
* the executor translates a V5 obligation into a ``QCJobSpec`` and routes it to
  the right ``qc_jobs`` entry point;
* an optimisation records the **last** ``FINAL SINGLE POINT ENERGY`` (the
  first one belongs to the input geometry and is not a thermodynamic value);
* a real asset is structurally valid, marked ``synthetic: false`` and carries
  real file hashes.
"""

from __future__ import annotations

import json
from pathlib import Path
from collections.abc import Mapping
from typing import Any

import pytest

from rph_core.utils import qc_jobs
from rph_core.utils.qc_models import QCJobResult
from rph_core.v5 import contracts
from rph_core.v5.mechanism import api as papi
from rph_core.v5.planning import api as capi
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning import executor as executor_module
from rph_core.v5.planning import geometry as geometry_module

FIXTURES = Path(__file__).resolve().parent / "v5_fixtures" / "m0"


def _nitrone_mapped() -> str:
    return "[CH2:1]=[N+:2]([O-:3])[CH3:4]"


def test_embed_species_keeps_map_order() -> None:
    embedded = geometry_module.embed_species(_nitrone_mapped())
    lines = embedded.xyz_text.splitlines()
    assert int(lines[0]) == embedded.atom_count()
    assert embedded.heavy_atom_count == 4
    assert embedded.map_to_xyz == {1: 0, 2: 1, 3: 2, 4: 3}
    # The first four atoms of the XYZ are the mapped heavy atoms in SMILES order.
    symbols = [line.split()[0] for line in lines[2:6]]
    assert symbols == ["C", "N", "O", "C"]


def test_lst_guess_has_the_right_composition() -> None:
    guess = geometry_module.linear_interpolation_guess(
        [_nitrone_mapped(), "[CH2:5]=[CH2:6]"],
        "[CH2:1]1[N:2]([CH3:4])[O:3][CH2:5][CH2:6]1",
    )
    # C4H9NO = 15 atoms including hydrogens.
    assert guess.atom_count() == 15
    assert guess.heavy_atom_count == 6


def _graph_and_obligation(level: str = "L2", job_type: str = "single_point") -> tuple[dict, dict]:
    candidates = json.loads((FIXTURES / "structure_candidates.v1.json").read_text(encoding="utf-8"))
    edits = json.loads((FIXTURES / "approved_edits.v1.json").read_text(encoding="utf-8"))
    graph = papi.compile_graph(candidates, edits, "[3+2]")
    profile = capi.load_profile(level)
    obligations = capi.plan_jobs(graph, profile)
    obligation = next(item for item in obligations if item["job_type"] == job_type)
    return graph, obligation


def test_real_executor_routes_single_point(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")
    captured: dict[str, Any] = {}

    def fake_single_point(spec, input_xyz, output_dir, config, subprocess_callback=None):
        captured["spec"] = spec
        captured["input"] = Path(input_xyz)
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "sp.out"
        out.write_text("FINAL SINGLE POINT ENERGY -321.0\n", encoding="utf-8")
        return QCJobResult(
            status="complete",
            input_xyz=Path(input_xyz),
            output_file=out,
            energy_hartree=-321.0,
            orca_version="6.1.1",
        )

    monkeypatch.setattr(qc_jobs, "run_single_point", fake_single_point)
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    outcome = executor.execute(obligation)

    assert outcome.status == "done"
    assert outcome.energy_hartree == -321.0
    assert captured["spec"].task == "sp"
    assert captured["spec"].method == "r2SCAN-3c"
    assert captured["spec"].charge == obligation["charge"]
    assert captured["spec"].multiplicity == obligation["multiplicity"]
    assert captured["input"].is_file()


def test_optimisation_uses_last_scf_energy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    graph, obligation = _graph_and_obligation("L2", "geometry_opt")

    def fake_optimization(spec, input_xyz, output_dir, config, subprocess_callback=None):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "opt.out"
        out.write_text(
            "FINAL SINGLE POINT ENERGY      -100.000000\n"
            "FINAL SINGLE POINT ENERGY      -100.010000\n"
            "FINAL SINGLE POINT ENERGY      -100.020000\n",
            encoding="utf-8",
        )
        opt_xyz = output_dir / "opt.xyz"
        opt_xyz.write_text(
            Path(input_xyz).read_text(encoding="utf-8"), encoding="utf-8"
        )
        return QCJobResult(
            status="complete",
            input_xyz=Path(input_xyz),
            output_xyz=opt_xyz,
            output_file=out,
            optimization_converged=True,
            orca_version="6.1.1",
        )

    monkeypatch.setattr(qc_jobs, "run_optimization", fake_optimization)
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    outcome = executor.execute(obligation)

    assert outcome.status == "done"
    assert outcome.energy_hartree == pytest.approx(-100.02)


def test_build_real_asset_is_valid(tmp_path: Path) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")
    input_xyz = tmp_path / "input.xyz"
    input_xyz.write_text("3\nwater\nO 0 0 0.119\nH 0 0.763 -0.477\nH 0 -0.763 -0.477\n", encoding="utf-8")
    out_file = tmp_path / "sp.out"
    out_file.write_text("FINAL SINGLE POINT ENERGY -76.4\n", encoding="utf-8")
    outcome = executor_module.JobOutcome(
        status="done",
        job_type="single_point",
        level=str(obligation["level"]),
        obligation_id=str(obligation["obligation_id"]),
        input_geometry=input_xyz,
        result_geometry=input_xyz,
        output_file=out_file,
        energy_hartree=-76.4,
        converged=True,
        orca_version="6.1.1",
    )
    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5test-run",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_test0001",
    )
    assert asset["synthetic"] is False
    assert asset["status"] == "done"
    assert asset["energy"]["hartree"] == pytest.approx(-76.4)
    assert asset["files"]
    for entry in asset["files"]:
        path = tmp_path / entry["path"]
        assert path.is_file()
        assert entry["sha256"] == contracts.sha256_file(path)

    asset_file = asset_module.build_asset_file(
        run_id="v5test-run",
        profile_id=str(obligation["profile_id"]),
        graph_id=graph.get("graph_id"),
        assets=[asset],
        level=str(obligation["level"]),
        units={"energy": contracts.UNITS["energy_hartree"], "distance": contracts.UNITS["distance_angstrom"]},
    )
    contracts.validate_qc_asset(asset_file)
    report = asset_module.validate_asset_file(asset_file, graph)
    assert report["ok"] is True, report["errors"]


def test_runner_real_executor_writes_non_synthetic_assets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation("L4", "single_point")

    class FakeExecutor:
        def __init__(self, **kwargs: Any) -> None:
            self.run_dir = Path(kwargs["run_dir"])

        def execute(self, item: Mapping[str, Any]) -> executor_module.JobOutcome:
            geometry = self.run_dir / "work" / "fake.xyz"
            geometry.parent.mkdir(parents=True, exist_ok=True)
            geometry.write_text("3\nx\nO 0 0 0\nH 0 0 1\nH 0 1 0\n", encoding="utf-8")
            return executor_module.JobOutcome(
                status="done",
                job_type=str(item["job_type"]),
                level=str(item["level"]),
                obligation_id=str(item["obligation_id"]),
                input_geometry=geometry,
                result_geometry=geometry,
                output_file=None,
                energy_hartree=-10.0,
                converged=True,
            )

        def write_geometry_index(self) -> Path:
            return self.run_dir / "geometry_index.json"

    import rph_core.v5.planning.executor as executor_pkg

    monkeypatch.setattr(executor_pkg, "RealExecutor", FakeExecutor)
    result = capi.run_pending(
        [obligation],
        None,
        out_dir=tmp_path / "run",
        graph=graph,
        executor={"kind": "qc"},
        config={},
    )
    assert result["status"] == "complete"
    assets = capi.read_assets(tmp_path / "run" / contracts.FILE_QC_ASSET)
    assert len(assets["assets"]) == 1
    assert assets["assets"][0]["synthetic"] is False
