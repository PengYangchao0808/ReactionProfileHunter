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
from collections.abc import Mapping, Sequence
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


def _legacy_peb_config():
    """The pre-V5.1 per-row config shape: L2 has no ``edge_jobs`` override.

    Frozen batch configs (``run_config.yaml``) predate the path-search switch
    and must keep planning ``peb_scan`` unchanged; this helper exercises that
    backward-compatible path.
    """

    from rph_core.utils.config_loader import load_config

    config = load_config()
    config["v5"]["levels"]["L2"].pop("edge_jobs", None)
    return config


def _graph_and_obligation(
    level: str = "L2",
    job_type: str = "single_point",
    *,
    config: dict | None = None,
) -> tuple[dict, dict]:
    candidates = json.loads((FIXTURES / "structure_candidates.v1.json").read_text(encoding="utf-8"))
    edits = json.loads((FIXTURES / "approved_edits.v1.json").read_text(encoding="utf-8"))
    graph = papi.compile_graph(candidates, edits, "[3+2]")
    profile = capi.load_profile(level, config=config)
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
    deck = tmp_path / "input_deck.json"
    deck.write_text('{"schema_version": "input_deck.v1"}', encoding="utf-8")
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
        input_deck=deck,
        terminated_normally=True,
        energy_hartree=-76.4,
        converged=True,
        orca_version="6.1.1",
        charge=obligation["charge"],
        multiplicity=obligation["multiplicity"],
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
    assert asset["execution_mode"] == "real"
    # Rule A2 strong fields (decision D-020).
    assert asset["input_digest"].startswith("sha256:")
    assert asset["output_digest"].startswith("sha256:")
    assert asset["input_fingerprint"].startswith("sha256:")
    assert asset["observed_engine_version"] == "6.1.1"
    assert asset["electronic_state"] == {
        "charge": obligation["charge"],
        "multiplicity": obligation["multiplicity"],
    }
    assert asset["engine_reported"] == {
        "terminated_normally": True,
        "optimization_converged": True,
        "n_imaginary": 0,
    }
    assert asset["energy"]["hartree"] == pytest.approx(-76.4)
    assert asset["energy"]["value"] == pytest.approx(-76.4)
    assert asset["energy"]["unit"] == "hartree"
    assert asset["energy"]["kind"] == "electronic_energy"
    assert asset["energy"]["reference"] == "gas"
    assert asset["energy"]["ensemble_scope"] == "single_conformer"
    assert asset["geometry_ref"] == asset["geometry_sha256"]
    assert asset["atom_order_ref"].startswith("sha256:")
    assert asset["files"]
    roles = {entry["role"] for entry in asset["files"]}
    assert {"input", "deck", "log"} <= roles
    for entry in asset["files"]:
        path = tmp_path / entry["path"]
        assert path.is_file()
        assert entry["sha256"] == contracts.sha256_file(path)
        assert entry["size_bytes"] == path.stat().st_size
        assert entry["mime_type"]
        assert entry["artifact_ref"]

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
    contracts.write_json(tmp_path / contracts.FILE_QC_ASSET, asset_file)
    integrity = capi.verify_run_integrity(tmp_path / contracts.FILE_QC_ASSET)
    assert integrity["schema_version"] == "integrity_report.v1"
    assert integrity["ok"] is True, integrity["errors"]
    assert integrity["summary"]["verified"] == 1


def test_build_real_asset_without_input_deck_is_not_done(tmp_path: Path) -> None:
    """Rule D-017: without the rendered input deck the asset may not claim done."""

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
        terminated_normally=True,
        charge=obligation["charge"],
        multiplicity=obligation["multiplicity"],
    )
    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5test-run",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_test0002",
    )
    assert asset["status"] == "failed"
    assert asset["input_digest"] is None
    assert "input_deck_unavailable" in asset["evidence"]["integrity_errors"]
    assert asset["error"].startswith("integrity_error:")


def test_runner_real_executor_writes_non_synthetic_assets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation("L4", "single_point")
    # This test isolates the real-executor asset builder; a dependent SP job
    # without its conformer_search upstream would (correctly) wait for it.
    obligation = dict(obligation)
    obligation["depends_on"] = []

    class FakeExecutor:
        def __init__(self, **kwargs: Any) -> None:
            self.run_dir = Path(kwargs["run_dir"])

        def preview_input_geometry(self, item: Mapping[str, Any]) -> Path | None:
            return self.run_dir / "work" / "fake_input.xyz"

        def execute(
            self, item: Mapping[str, Any], *, run_id: str | None = None, attempt: int = 1
        ) -> executor_module.JobOutcome:
            geometry = self.run_dir / "work" / "fake.xyz"
            geometry.parent.mkdir(parents=True, exist_ok=True)
            geometry.write_text("3\nx\nO 0 0 0\nH 0 0 1\nH 0 1 0\n", encoding="utf-8")
            input_copy = self.run_dir / "work" / "fake_input.xyz"
            input_copy.write_text(geometry.read_text(encoding="utf-8"), encoding="utf-8")
            job_dir = self.run_dir / "work" / "jobs" / str(item["obligation_id"]) / f"attempt-{attempt}"
            job_dir.mkdir(parents=True, exist_ok=True)
            deck = job_dir / "fake.inp"
            deck.write_text("! r2SCAN-3c sp\n* xyz 0 1\n", encoding="utf-8")
            out_file = job_dir / "fake.out"
            out_file.write_text("FINAL SINGLE POINT ENERGY -10.0\n", encoding="utf-8")
            return executor_module.JobOutcome(
                status="done",
                job_type=str(item["job_type"]),
                level=str(item["level"]),
                obligation_id=str(item["obligation_id"]),
                input_geometry=input_copy,
                result_geometry=input_copy,
                output_file=out_file,
                input_deck=deck,
                job_directory=job_dir,
                terminated_normally=True,
                energy_hartree=-10.0,
                converged=True,
                charge=item.get("charge"),
                multiplicity=item.get("multiplicity"),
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
    assert assets["assets"][0]["execution_mode"] == "real"
    assert assets["assets"][0]["status"] == "done"
    # The attempt directory layout is used for the job artefacts (rule C2).
    assert (tmp_path / "run" / "work" / "jobs" / str(obligation["obligation_id"]) / "attempt-1").is_dir()


# ---------------------------------------------------------------------------
# PEB scan: the TS seed comes from the selector, not from the energy maximum
# ---------------------------------------------------------------------------

#: A barrier whose maximum (frame 10) is NOT the selected seed: the curvature
#: knee sits at frame 8 and the knee-shift lands on frame 9.
_SCAN_ENERGIES_KCAL = (
    0.0, 0.2, 0.5, 1.0, 1.8, 2.8, 3.8, 4.6, 4.9, 4.6, 5.0, 4.2, 3.2
)


def _read_xyz_rows(path: Path) -> tuple[list[str], list[list[float]]]:
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    count = int(lines[0])
    symbols: list[str] = []
    coords: list[list[float]] = []
    for line in lines[2 : 2 + count]:
        parts = line.split()
        symbols.append(parts[0])
        coords.append([float(parts[1]), float(parts[2]), float(parts[3])])
    return symbols, coords


def _fragment_of(coords: list[list[float]], atom: int, *, cutoff: float = 1.8) -> set[int]:
    """Atoms connected to ``atom`` by a covalent-ish bond (test geometry helper)."""

    def _bonded(i: int, j: int) -> bool:
        return sum((coords[i][axis] - coords[j][axis]) ** 2 for axis in (0, 1, 2)) ** 0.5 < cutoff

    component = {atom}
    frontier = [atom]
    while frontier:
        current = frontier.pop()
        for other in range(len(coords)):
            if other in component:
                continue
            if _bonded(current, other):
                component.add(other)
                frontier.append(other)
    return component


def _scan_frames(
    base_xyz: Path,
    output_dir: Path,
    pair: tuple[int, int],
    *,
    count: int = 13,
) -> list[Path]:
    """Write ``count`` frames that close one forming bond across two fragments.

    The fragment that owns the second atom of ``pair`` is translated rigidly, so
    every intra-fragment bond survives and only the forming contact changes --
    the topology the selector's drift guard is supposed to see in a real scan.
    """

    symbols, coords = _read_xyz_rows(base_xyz)
    left, right = pair
    moving = _fragment_of(coords, right)
    output_dir.mkdir(parents=True, exist_ok=True)
    frames: list[Path] = []
    anchor = coords[left]
    for index in range(count):
        distance = 4.0 - 0.19 * index
        current = sum((coords[right][axis] - anchor[axis]) ** 2 for axis in (0, 1, 2)) ** 0.5
        unit = [
            (coords[right][axis] - anchor[axis]) / (current or 1.0) for axis in (0, 1, 2)
        ]
        shift = [
            anchor[axis] + unit[axis] * distance - coords[right][axis] for axis in (0, 1, 2)
        ]
        lines = [f"{len(symbols)}\nframe {index} d={distance:.3f}\n"]
        for atom, (symbol, row) in enumerate(zip(symbols, coords)):
            moved = [
                row[axis] + (shift[axis] if atom in moving else 0.0) for axis in (0, 1, 2)
            ]
            lines.append(f"{symbol} {moved[0]:.6f} {moved[1]:.6f} {moved[2]:.6f}\n")
        path = output_dir / f"scan_{index:02d}.xyz"
        path.write_text("".join(lines), encoding="utf-8")
        frames.append(path)
    return frames


def _scan_extras(frames: list[Path], energies_kcal: Sequence[float] | None = None) -> dict[str, Any]:
    values = list(_SCAN_ENERGIES_KCAL if energies_kcal is None else energies_kcal)
    hartree = [-100.0 + value / 627.509 for value in values]
    return {
        "frames": [str(path) for path in frames],
        "energies_hartree": hartree,
        "energy_source": "synthetic_test_scan",
    }


def _peb_pair(executor: executor_module.RealExecutor, obligation: Mapping[str, Any]) -> tuple[int, int]:
    """XYZ indices of the first forming bond, in the step complex' index space."""

    step_id = str(obligation.get("step_id") or "")
    _path, table = executor._step_complex_geometry(step_id)
    first = (obligation.get("reaction_center_bonds") or [])[0]
    return table[int(first[0])], table[int(first[1])]


def test_peb_scan_seeds_optts_from_the_knee_shift_not_the_peak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # ``knee_shift`` is an opt-in A/B policy; the batch default is ``energy_peak``
    # (see ``test_peb_scan_defaults_to_the_energy_peak``).
    graph, obligation = _graph_and_obligation(
        "L2", "peb_scan", config=_legacy_peb_config()
    )
    executor = executor_module.RealExecutor(
        graph=graph,
        config={
            "v5": {
                "planning": {
                    "select": {
                        "ts_seed_policy": "knee_shift",
                        "scan_direction": "substrate_first",
                    }
                }
            }
        },
        run_dir=tmp_path,
    )
    base_xyz = executor._input_for(obligation)
    pair = _peb_pair(executor, obligation)

    def fake_scan(spec, input_xyz, output_dir, config, subprocess_callback=None):
        frames = _scan_frames(Path(input_xyz), Path(output_dir) / "frames", pair)
        return QCJobResult(
            status="complete",
            input_xyz=Path(input_xyz),
            extra=_scan_extras(frames),
            orca_version="6.1.1",
        )

    monkeypatch.setattr(qc_jobs, "run_surface_scan", fake_scan)
    outcome = executor.execute(obligation)

    assert outcome.status == "done"
    evidence = outcome.evidence
    assert evidence["scan_frames"] == 13
    assert evidence["scan_peak_index"] == 10
    assert evidence["ts_seed_selection_mode"] == "substrate_first"
    assert evidence["ts_seed_frame_index"] == 10
    assert evidence["ts_seed_fallback_reason"] is None
    assert outcome.result_geometry is not None
    assert outcome.result_geometry.name == "ts_seed.xyz"


def test_peb_scan_defaults_to_the_energy_peak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation(
        "L2", "peb_scan", config=_legacy_peb_config()
    )
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    base_xyz = executor._input_for(obligation)
    pair = _peb_pair(executor, obligation)

    def fake_scan(spec, input_xyz, output_dir, config, subprocess_callback=None):
        frames = _scan_frames(Path(input_xyz), Path(output_dir) / "frames", pair)
        energies = [0.0] * 13
        energies[10] = 1.0
        return QCJobResult(
            status="complete",
            input_xyz=Path(input_xyz),
            extra=_scan_extras(frames, energies_kcal=energies),
            orca_version="6.1.1",
        )

    monkeypatch.setattr(qc_jobs, "run_surface_scan", fake_scan)
    outcome = executor.execute(obligation)

    assert outcome.status == "done"
    evidence = outcome.evidence
    # The batch default is the PES peak: it is the primary choice, not a fallback.
    assert evidence["ts_seed_policy"] == "energy_peak"
    assert evidence["ts_seed_selection_mode"] == "product_first"
    assert evidence["ts_seed_fallback_reason"] is None
    assert evidence["ts_seed_frame_index"] == evidence["scan_peak_index"] == 10
    # The knee-shift policy was not selected; the product-first direction is
    # recorded instead of the old knee diagnostic payload.
    assert outcome.result_geometry is not None
    assert outcome.result_geometry.name == "ts_seed.xyz"


def test_qc_spec_carries_the_v5_resource_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """ORCA ``%pal``/``%maxcore`` must follow ``v5.resources``, not the V4 block."""

    graph, obligation = _graph_and_obligation("L2", "single_point")
    captured: dict[str, Any] = {}

    def fake_single_point(spec, input_xyz, output_dir, config, subprocess_callback=None):
        captured["spec"] = spec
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

    executor = executor_module.RealExecutor(
        graph=graph,
        config={},
        run_dir=tmp_path / "run",
        resources={"cores_per_worker": 7, "memory_gb_per_worker": 14},
    )
    executor.execute(obligation)
    spec = captured["spec"]
    assert spec.nproc == 7
    assert spec.memory == "14GB"
    assert spec.maxcore == int(14 * 1024 * 0.65 // 7)

    # Without an explicit plan the V5 config section still wins over V4.
    executor = executor_module.RealExecutor(
        graph=graph,
        config={"v5": {"resources": {"cores_per_worker": 5, "memory_gb_per_worker": 10}}},
        run_dir=tmp_path / "run2",
    )
    executor.execute(obligation)
    spec = captured["spec"]
    assert spec.nproc == 5
    assert spec.memory == "10GB"
    assert spec.maxcore == int(10 * 1024 * 0.65 // 5)


_POPULATION_OUT = """\
ORBITAL ENERGIES

  NO   OCC          E(Eh)            E(eV)
   0   2.0000     -19.283746      -524.7
   1   2.0000      -0.610000       -16.6
   2   2.0000      -0.220000        -6.0
   3   0.0000      -0.040000        -1.1

MULLIKEN ATOMIC CHARGES

   0 O :   -0.610371
   1 H :    0.305186
   2 H :    0.305185

Mayer bond orders larger than 0.100000

B(  0-O ,  1-H ) :   0.9113
"""


def test_single_point_asset_carries_population_evidence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")

    def fake_single_point(spec, input_xyz, output_dir, config, subprocess_callback=None):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "sp.out"
        out.write_text(_POPULATION_OUT + "FINAL SINGLE POINT ENERGY -321.0\n", encoding="utf-8")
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
    evidence = outcome.evidence
    assert evidence["homo_hartree"] == pytest.approx(-0.22)
    assert evidence["lumo_hartree"] == pytest.approx(-0.04)
    assert evidence["charge_model"] == "Mulliken"
    assert evidence["charges"] == pytest.approx([-0.610371, 0.305186, 0.305185])
    assert evidence["bond_order_model"] == "Mayer"
    assert evidence["bond_orders"][0][:2] == [0, 1]
    assert evidence["bond_orders"][0][2] == pytest.approx(0.9113)
    assert evidence["reaction_center_atoms"] == list(obligation["reaction_center_atoms"])


# ---------------------------------------------------------------------------
# Rule A4: identity-unresolved dispatch gate (negative case A-3)
# ---------------------------------------------------------------------------

#: Every handler the executor dispatches, including ``_run_irc`` (which does not
#: build a QCJobSpec) and the CREST conformer handler.  ``single_point_bridge``
#: is a ``job_spec`` name, not a planned ``job_type``; it shares the single-point
#: handler.
_A4_JOB_TYPES = (
    "geometry_opt",
    "ts_opt",
    "frequency",
    "single_point",
    "irc",
    "peb_scan",
    "conformer_search",
)


def _null_identity_graph() -> dict[str, Any]:
    """A contract-valid reaction graph whose species identity is unresolved."""

    return {
        "schema_version": "reaction_graph.v1",
        "graph_id": "rg_null_identity",
        "revision": 1,
        "reaction_type": "[3+2]",
        "species": [
            {
                "species_id": "sp_null_nitrone",
                "role": "active_species",
                "smiles": "C[N+]([O-])=C",
                "canonical_smiles": "C[N+]([O-])=C",
                "mapped_smiles": "[CH3:1][N+:2]([O-:3])=[CH2:4]",
                "formula": "C2H5NO",
                "charge": None,
                "multiplicity": None,
            },
            {
                "species_id": "sp_null_ethene",
                "role": "dipolarophile",
                "smiles": "C=C",
                "canonical_smiles": "C=C",
                "mapped_smiles": "[CH2:5]=[CH2:6]",
                "formula": "C2H4",
                "charge": None,
                "multiplicity": None,
            },
            {
                "species_id": "sp_null_product",
                "role": "product",
                "smiles": "CN1OCC1",
                "canonical_smiles": "CN1OCC1",
                "mapped_smiles": "[CH3:1][N:2]1[O:3][CH2:5][CH2:6]1",
                "formula": "C4H9NO",
                "charge": None,
                "multiplicity": None,
            },
        ],
        "steps": [
            {
                "step_id": "st_null",
                "pathway_id": "pw_null",
                "reactants": ["sp_null_nitrone", "sp_null_ethene"],
                "products": ["sp_null_product"],
                "bond_edits": [
                    {"op": "form", "a": 0, "b": 1, "order": 1.0},
                    {"op": "form", "a": 2, "b": 3, "order": 1.0},
                ],
            }
        ],
        "pathways": [
            {
                "pathway_id": "pw_null",
                "kind": "main",
                "product_species_id": "sp_null_product",
                "step_ids": ["st_null"],
                "review_status": "approved",
            }
        ],
    }


def _obligations_by_job_type() -> dict[str, dict[str, Any]]:
    """One planned obligation per dispatched job type (L2 + L4)."""

    graph = _null_identity_graph()
    contracts.validate_reaction_graph(graph)
    by_type: dict[str, dict[str, Any]] = {}
    for level in ("L2", "L4"):
        profile = capi.load_profile(level)
        for obligation in capi.plan_jobs(graph, profile):
            by_type.setdefault(str(obligation["job_type"]), obligation)
    return by_type


@pytest.fixture(scope="module")
def a4_obligations() -> dict[str, dict[str, Any]]:
    return _obligations_by_job_type()


def _forbid_qc(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make every QC entry point, spec class and permit mint fail loudly."""

    calls: list[str] = []

    def _forbidden(label: str):
        def _inner(*args: Any, **kwargs: Any) -> Any:
            calls.append(label)
            raise AssertionError(f"rule A4 leaked into the QC layer: {label}")

        return _inner

    for name in (
        "run_optimization",
        "run_frequency",
        "run_single_point",
        "run_surface_scan",
        "run_irc",
    ):
        monkeypatch.setattr(executor_module.qc_jobs, name, _forbidden(name))
    monkeypatch.setattr(executor_module, "QCJobSpec", _forbidden("QCJobSpec"))
    monkeypatch.setattr(executor_module, "mint_qc_permit", _forbidden("mint_qc_permit"))
    return calls


@pytest.mark.parametrize("job_type", _A4_JOB_TYPES)
def test_a3_identity_unresolved_refuses_every_handler(
    job_type: str,
    a4_obligations: dict[str, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    obligation = dict(a4_obligations[job_type])
    obligation["charge"] = None
    obligation["multiplicity"] = None
    calls = _forbid_qc(monkeypatch)
    executor = executor_module.RealExecutor(
        graph=_null_identity_graph(), config={}, run_dir=tmp_path, run_id="run-a3"
    )

    with pytest.raises(executor_module.IdentityUnresolved) as excinfo:
        executor.execute(obligation)

    assert excinfo.value.code == executor_module.IDENTITY_UNRESOLVED
    assert executor_module.IDENTITY_UNRESOLVED in str(excinfo.value)
    assert calls == []
    assert not (tmp_path / "work" / "jobs").exists()


@pytest.mark.parametrize(
    ("charge", "multiplicity"),
    [(None, 1), (0, None), (None, None)],
)
def test_a3_either_unresolved_field_blocks_dispatch(
    charge: Any,
    multiplicity: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    obligation = {
        "obligation_id": "ob-a3",
        "job_key": "a3" * 20,
        "level": "L2",
        "job_type": "single_point",
        "species_id": "sp_null_nitrone",
        "charge": charge,
        "multiplicity": multiplicity,
    }
    calls = _forbid_qc(monkeypatch)
    executor = executor_module.RealExecutor(
        graph=_null_identity_graph(), config={}, run_dir=tmp_path, run_id="run-a3"
    )
    with pytest.raises(executor_module.IdentityUnresolved):
        executor.execute(obligation)
    assert calls == []


def test_a3_gate_precedes_the_launch_permit_stack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    obligation = {
        "obligation_id": "ob-a3-permit",
        "job_key": "perm" * 16,
        "level": "L2",
        "job_type": "single_point",
        "species_id": "sp_null_nitrone",
        "charge": None,
        "multiplicity": 1,
    }
    minted: list[str] = []
    monkeypatch.setattr(
        executor_module,
        "mint_qc_permit",
        lambda *args, **kwargs: minted.append("minted"),  # type: ignore[assignment]
    )
    executor = executor_module.RealExecutor(
        graph=_null_identity_graph(), config={}, run_dir=tmp_path, run_id="run-a3"
    )
    with pytest.raises(executor_module.IdentityUnresolved):
        executor.execute(obligation)
    assert minted == []
    assert not (tmp_path / "work" / "jobs").exists()


def test_qc_spec_has_no_identity_fallbacks() -> None:
    # ``_qc_spec`` itself must also refuse an unresolved obligation, so a
    # handler called outside execute() can never build a defaulted spec.
    with pytest.raises(executor_module.IdentityUnresolved):
        executor_module._qc_spec(
            {
                "obligation_id": "ob-spec",
                "job_key": "spec",
                "charge": None,
                "multiplicity": 1,
                "job_options": {"method": "r2SCAN-3c"},
            }
        )
    with pytest.raises(executor_module.IdentityUnresolved):
        executor_module._qc_spec(
            {
                "obligation_id": "ob-spec",
                "job_key": "spec",
                "charge": 0,
                "multiplicity": None,
                "job_options": {"method": "r2SCAN-3c"},
            }
        )
    spec = executor_module._qc_spec(
        {
            "obligation_id": "ob-spec",
            "job_key": "spec",
            "charge": 0,
            "multiplicity": 1,
            "job_options": {"method": "r2SCAN-3c"},
        }
    )
    assert (spec.charge, spec.multiplicity) == (0, 1)


def test_job_outcome_defaults_are_unresolved() -> None:
    outcome = executor_module.JobOutcome(
        status="failed", job_type="single_point", level="L2", obligation_id="ob"
    )
    assert outcome.charge is None
    assert outcome.multiplicity is None


# ---------------------------------------------------------------------------
# Attempt directories (rule C2), A-1 done semantics and rule-A2 provenance
# ---------------------------------------------------------------------------


def _fake_single_point(*, version: str | None = "6.1.1", rendered_deck: bool = False):
    def fake(spec, input_xyz, output_dir, config, subprocess_callback=None):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        if rendered_deck:
            (output_dir / "job_sp_rendered.inp").write_text(
                "! r2SCAN-3c sp\n* xyz 0 1\n", encoding="utf-8"
            )
        out = output_dir / "sp.out"
        out.write_text(
            "FINAL SINGLE POINT ENERGY -321.0\n****ORCA TERMINATED NORMALLY****\n",
            encoding="utf-8",
        )
        return QCJobResult(
            status="complete",
            input_xyz=Path(input_xyz),
            output_file=out,
            energy_hartree=-321.0,
            orca_version=version,
        )

    return fake


def test_attempt_directories_isolate_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")
    monkeypatch.setattr(qc_jobs, "run_single_point", _fake_single_point())
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)

    first = executor.execute(obligation, attempt=1)
    second = executor.execute(obligation, attempt=2)

    assert first.status == second.status == "done"
    job_root = tmp_path / "work" / "jobs" / str(obligation["obligation_id"])
    assert (job_root / "attempt-1" / "sp.out").is_file()
    assert (job_root / "attempt-2" / "sp.out").is_file()
    # Each attempt records its own declared input deck (D-017 fallback).
    assert (job_root / "attempt-1" / "input_deck.json").is_file()
    assert (job_root / "attempt-2" / "input_deck.json").is_file()
    assert first.job_directory == job_root / "attempt-1"
    assert second.job_directory == job_root / "attempt-2"


def test_attempt_argument_must_be_a_positive_integer(tmp_path: Path) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    for bad in (0, -1, True, "1"):
        with pytest.raises(ValueError):
            executor.execute(obligation, attempt=bad)  # type: ignore[arg-type]


def test_a1_unconverged_but_normally_terminated_opt_is_done(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Negative case A-1: done means "finished + files", not "converged"."""

    graph, obligation = _graph_and_obligation("L2", "geometry_opt")

    def fake_optimization(spec, input_xyz, output_dir, config, subprocess_callback=None):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        out = output_dir / "opt.out"
        out.write_text(
            "FINAL SINGLE POINT ENERGY      -100.000000\n"
            "****ORCA TERMINATED NORMALLY****\n",
            encoding="utf-8",
        )
        opt_xyz = output_dir / "opt.xyz"
        opt_xyz.write_text(Path(input_xyz).read_text(encoding="utf-8"), encoding="utf-8")
        return QCJobResult(
            status="partial",
            input_xyz=Path(input_xyz),
            output_xyz=opt_xyz,
            output_file=out,
            optimization_converged=False,
            orca_version="6.1.1",
        )

    monkeypatch.setattr(qc_jobs, "run_optimization", fake_optimization)
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    outcome = executor.execute(obligation)

    assert outcome.status == "done"
    assert outcome.converged is False
    assert outcome.terminated_normally is True
    assert outcome.engine_status == "partial"

    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5test-run",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_a1",
    )
    # Done and data-availability are separate: fields record that the geometry
    # did not converge, F/ML decides whether the numbers may be used (R3-5).
    assert asset["status"] == "done"
    assert asset["engine_reported"]["terminated_normally"] is True
    assert asset["engine_reported"]["optimization_converged"] is False
    assert asset["input_digest"].startswith("sha256:")
    assert asset["output_digest"].startswith("sha256:")
    assert asset["input_fingerprint"].startswith("sha256:")
    assert any(entry["kind"] == "input_deck" for entry in asset["files"])


def test_rendered_input_deck_is_preferred_over_the_declared_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")
    monkeypatch.setattr(
        qc_jobs, "run_single_point", _fake_single_point(rendered_deck=True)
    )
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    outcome = executor.execute(obligation)

    assert outcome.evidence["input_deck_source"] == "rendered"
    assert outcome.input_deck is not None
    assert outcome.input_deck.suffix == ".inp"
    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5test-run",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_deck",
    )
    deck_entries = [entry for entry in asset["files"] if entry["kind"] == "input_deck"]
    assert len(deck_entries) == 1
    assert deck_entries[0]["role"] == "deck"
    assert deck_entries[0]["path"].endswith(".inp")


def test_conformer_ensemble_members_are_declared_as_asset_artifacts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rule A2: the conformer ensemble is a declared file, not a directory hint.

    R3-5 removes F's run-directory fallback for F2, so every conformer file a
    real CREST job wrote must be reachable through ``files[]`` of the asset.
    """

    graph, obligation = _graph_and_obligation("L4", "conformer_search")
    # This test covers the rule-A2 asset contract of the *single-job* CREST
    # plan (legacy per-row config without ``conformer_generate``): such an
    # obligation carries no generate dependency.  Under the merged two-job L4
    # plan a missing ``conformer_generate`` seed bank must instead raise
    # ``ExecutionError`` before any CREST single-job fallback; that negative
    # behaviour is covered by
    # ``tests/test_v5_l4_two_jobs.py::test_conformer_search_requires_generation_seed_bank``.
    obligation = dict(obligation, depends_on=[])
    frame = "3\nframe\nO 0 0 0.0\nH 0 0 1.0\nH 0 1 0.0\n"

    class FakeCrest:
        def __init__(self, **kwargs: Any) -> None:
            self.directory = None

        def run_conformer_search(self, input_xyz: Path, output_dir: Path) -> Path:
            output_dir = Path(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            ensemble = output_dir / "crest_conformers.xyz"
            ensemble.write_text(frame + frame, encoding="utf-8")
            (output_dir / "crest.energies").write_text("0.0\n0.5\n", encoding="utf-8")
            return ensemble

    import rph_core.utils.qc_interface as qc_interface

    monkeypatch.setattr(qc_interface, "CRESTInterface", FakeCrest)
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    outcome = executor.execute(obligation)
    assert outcome.status == "done"

    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5test-run",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_ensemble",
    )
    kinds = {entry["kind"]: entry for entry in asset["files"]}
    assert "conformer_ensemble" in kinds
    assert kinds["conformer_ensemble"]["role"] == "ensemble"
    if "conformer_energies" in kinds:
        assert kinds["conformer_energies"]["role"] == "ensemble_energies"
    assert asset["energy"]["ensemble_scope"] == "conformer_ensemble"
    # The ensemble evidence still points inside the run directory.
    assert outcome.evidence["conformer_ensemble"]["n_conformers"] == 2


def test_observed_engine_version_is_null_when_the_engine_reports_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph, obligation = _graph_and_obligation("L2", "single_point")
    monkeypatch.setattr(qc_jobs, "run_single_point", _fake_single_point(version=None))
    executor = executor_module.RealExecutor(graph=graph, config={}, run_dir=tmp_path)
    outcome = executor.execute(obligation)

    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5test-run",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_noversion",
    )
    # No "6.1.1" fallback: the observed version is null and stays null.
    assert asset["observed_engine_version"] is None
    assert asset["engine_version"] is None
    asset_file = asset_module.build_asset_file(
        run_id="v5test-run",
        profile_id=str(obligation["profile_id"]),
        graph_id=graph.get("graph_id"),
        assets=[asset],
        level=str(obligation["level"]),
        units={"energy": contracts.UNITS["energy_hartree"], "distance": contracts.UNITS["distance_angstrom"]},
    )
    contracts.write_json(tmp_path / contracts.FILE_QC_ASSET, asset_file)
    contracts.validate_qc_asset(asset_file)
    report = capi.verify_run_integrity(tmp_path)
    assert report["ok"] is True, report["errors"]
    assert any(
        item["code"] == "version_unobserved" for item in report["warnings"]
    )
