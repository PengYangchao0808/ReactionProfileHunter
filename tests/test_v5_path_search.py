"""L2 edge seed: product-driven reverse SE-GSM with a PEB fallback.

The tests cover three layers:

* planning -- the default L2 profile plans ``path_scan`` while a frozen
  pre-V5.1 config (no ``edge_jobs`` key) keeps planning ``peb_scan``;
* the pyGSM interface -- a stub executable exercises the success, timeout,
  non-zero-exit, missing-output and atom-order failure paths without launching
  a real string search;
* the executor -- a successful GSM candidate seeds OptTS, while an unavailable
  or unsupported backend records the explicit reason and falls back to PEB.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Sequence

import pytest

from rph_core.utils import qc_jobs
from rph_core.utils.config_loader import load_config
from rph_core.utils.gsm_interface import run_reverse_se_gsm
from rph_core.utils.launch_guard import mint_qc_permit
from rph_core.utils.qc_models import GsmSearchSpec, QCJobResult
from rph_core.v5 import contracts
from rph_core.v5.mechanism import api as papi
from rph_core.v5.planning import api as capi
from rph_core.v5.planning import executor as executor_module

FIXTURES = Path(__file__).resolve().parent / "v5_fixtures" / "m0"

#: Launch site of the pyGSM subprocess boundary exercised directly here; the
#: real executor mints the same ``qc`` permit while it dispatches path_scan.
_GSM_PROCESS_SITE = "utils.gsm_interface._run_process"


@contextmanager
def _gsm_permit():
    """Scoped qc permit for a direct pyGSM launch (D-5)."""

    with mint_qc_permit(
        site=_GSM_PROCESS_SITE,
        run_id="run-test",
        obligation_id="ob-test",
        job_key="job-test",
        attempt=1,
        execution_mode="real",
    ):
        yield


def _graph() -> dict[str, Any]:
    candidates = json.loads(
        (FIXTURES / "structure_candidates.v1.json").read_text(encoding="utf-8")
    )
    edits = json.loads((FIXTURES / "approved_edits.v1.json").read_text(encoding="utf-8"))
    return papi.compile_graph(candidates, edits, "[3+2]")


def _profile(config: dict[str, Any] | None = None) -> dict[str, Any]:
    return capi.load_profile("L2", config=config or load_config())


def _path_config() -> dict[str, Any]:
    """L2 with the reverse SE-GSM edge seed explicitly enabled (opt-in)."""

    config = load_config()
    config["v5"]["levels"]["L2"]["edge_jobs"] = ["path_scan"]
    return config


def _path_profile() -> dict[str, Any]:
    return _profile(_path_config())


def _legacy_config() -> dict[str, Any]:
    """The pre-V5.1 per-row config shape: no ``edge_jobs`` key on any level."""

    config = load_config()
    for level in ("L2", "L3"):
        config["v5"]["levels"][level].pop("edge_jobs", None)
    return config


def _obligation(obligations: Sequence[dict[str, Any]], job_type: str) -> dict[str, Any]:
    obligation = dict(next(item for item in obligations if item["job_type"] == job_type))
    # Rule A4 (branch): a real dispatch refuses an unresolved electronic state.
    # The planner leaves both fields ``None`` when the graph does not pin them,
    # so state the closed-shell ground state explicitly here.
    if obligation.get("charge") is None:
        obligation["charge"] = 0
    if obligation.get("multiplicity") is None:
        obligation["multiplicity"] = 1
    return obligation


# ---------------------------------------------------------------------------
# Planning / backward compatibility
# ---------------------------------------------------------------------------


def test_default_l3_plans_reverse_se_gsm_and_keeps_peb_as_fallback() -> None:
    profile = capi.load_profile("L3", config=load_config())
    assert profile["job_plan"]["edge_jobs"] == ["path_scan"]
    path_spec = profile["jobs"]["path_scan"]
    parameters = path_spec["parameters"]
    assert path_spec["engine"] == "pygsm"
    assert parameters["backend"] == "pygsm"
    assert parameters["method"] == "GFN2-xTB"
    assert parameters["num_nodes"] == 12
    assert parameters["fallback_engine"] == "peb"
    assert parameters["direction"] == "product_to_reactants"
    # The PEB job spec is copied into the path job so the fallback protocol is
    # part of the job identity, not an ambient config lookup.
    assert parameters["peb_fallback"]["task"] == "scan"
    assert parameters["peb_fallback"]["method"] == "GFN2-xTB"
    assert parameters["peb_fallback"]["stretch_end_angstrom"] == 3.4

    obligations = capi.plan_jobs(_graph(), profile)
    path_obligation = _obligation(obligations, "path_scan")
    assert path_obligation["job_spec"] == "path_scan"
    assert path_obligation["engine"] == "pygsm"
    assert path_obligation["level"] == "L3"
    assert path_obligation["expected_evidence"]["candidate_only"] is True
    assert path_obligation["expected_evidence"]["validated_ts"] is False
    ts_opt = _obligation(obligations, "ts_opt")
    by_id = {item["obligation_id"]: item for item in obligations}
    assert {by_id[dep]["job_type"] for dep in ts_opt["depends_on"]} == {"path_scan"}
    # The L3 PEB spec is still declared as the fallback and enters the key.
    assert parameters["peb_fallback"]["stretch_end_angstrom"] == 3.4


def test_default_l2_plans_peb_scan_and_path_scan_is_opt_in() -> None:
    """L2 keeps the historical PEB edge seed; the reverse SE-GSM is opt-in."""

    default_profile = _profile()
    assert default_profile["job_plan"]["edge_jobs"] == ["peb_scan"]
    default_obligations = capi.plan_jobs(_graph(), default_profile)
    assert not any(item["job_type"] == "path_scan" for item in default_obligations)
    ts_opt = _obligation(default_obligations, "ts_opt")
    by_id = {item["obligation_id"]: item for item in default_obligations}
    assert {by_id[dep]["job_type"] for dep in ts_opt["depends_on"]} == {"peb_scan"}

    opted_in = _path_profile()
    assert opted_in["job_plan"]["edge_jobs"] == ["path_scan"]
    path_obligations = capi.plan_jobs(_graph(), opted_in)
    assert any(item["job_type"] == "path_scan" for item in path_obligations)
    ts_opt = _obligation(path_obligations, "ts_opt")
    by_id = {item["obligation_id"]: item for item in path_obligations}
    assert {by_id[dep]["job_type"] for dep in ts_opt["depends_on"]} == {"path_scan"}


def test_frozen_pre_v51_config_still_plans_peb_scan() -> None:
    """An old ``run_config.yaml`` must keep its protocol when re-planned.

    This is the in-flight-computation guarantee: the switch is opt-in per level
    through ``edge_jobs``, so a frozen config without that key plans exactly
    the same ``peb_scan`` obligations it planned before.
    """

    config = _legacy_config()
    for level in ("L2", "L3"):
        profile = capi.load_profile(level, config=config)
        assert profile["job_plan"]["edge_jobs"] == ["peb_scan"]
        obligations = capi.plan_jobs(_graph(), profile)
        assert any(item["job_type"] == "peb_scan" for item in obligations)
        assert not any(item["job_type"] == "path_scan" for item in obligations)
        ts_opt = _obligation(obligations, "ts_opt")
        by_id = {item["obligation_id"]: item for item in obligations}
        assert {by_id[dep]["job_type"] for dep in ts_opt["depends_on"]} == {"peb_scan"}


def test_edge_jobs_can_be_emptied_to_inherit_the_prior_ts() -> None:
    config = load_config()
    config["v5"]["levels"]["L2"]["edge_jobs"] = []
    profile = _profile(config)
    assert profile["job_plan"]["edge_jobs"] == []
    obligations = capi.plan_jobs(_graph(), profile)
    assert not any(item["job_type"] in {"path_scan", "peb_scan"} for item in obligations)
    ts_opt = _obligation(obligations, "ts_opt")
    assert ts_opt["depends_on"] == []


def test_edge_jobs_name_is_validated_at_profile_build_time() -> None:
    config = load_config()
    config["v5"]["levels"]["L2"]["edge_jobs"] = ["not_a_job"]
    with pytest.raises(Exception, match="edge_jobs"):
        _profile(config)


def test_pathway_block_is_required_and_validated_at_profile_build() -> None:
    config = load_config()
    config["v5"].pop("pathway")
    with pytest.raises(Exception, match="v5.pathway"):
        _profile(config)

    for path, value, message in (
        (("gsm", "backend"), "pes2ts", "backend"),
        (("fallback",), "pes2ts", "fallback"),
        (("direction",), "forward", "direction"),
    ):
        config = load_config()
        target = config["v5"]["pathway"]
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        with pytest.raises(Exception, match=message):
            _profile(config)


def test_search_recompute_rekeys_the_path_edge_without_touching_minima() -> None:
    base = capi.plan_jobs(_graph(), _path_profile())
    bumped = capi.plan_jobs(_graph(), _path_profile(), recompute_epochs={"search": 1})

    def key(obligations: Sequence[dict[str, Any]], job_type: str) -> str:
        return next(item["job_key"] for item in obligations if item["job_type"] == job_type)

    assert key(base, "path_scan") != key(bumped, "path_scan")
    assert key(base, "ts_opt") != key(bumped, "ts_opt")
    assert key(base, "geometry_opt") == key(bumped, "geometry_opt")
    assert key(base, "single_point") == key(bumped, "single_point")


def test_path_search_budget_is_part_of_the_job_key() -> None:
    base = capi.plan_jobs(_graph(), _path_profile())
    config = _path_config()
    config["v5"]["levels"]["L2"]["jobs"]["path_scan"]["parameters"]["num_nodes"] = 16
    changed = capi.plan_jobs(_graph(), _profile(config))
    base_key = _obligation(base, "path_scan")["job_key"]
    changed_key = _obligation(changed, "path_scan")["job_key"]
    assert base_key != changed_key
    # The species/reference jobs must keep their identity: only the edge seed
    # protocol changed.
    assert _obligation(base, "geometry_opt")["job_key"] == _obligation(
        changed, "geometry_opt"
    )["job_key"]


# ---------------------------------------------------------------------------
# pyGSM interface (stub executable, never a real string search)
# ---------------------------------------------------------------------------

_STUB = '''#!/usr/bin/env python3
"""Minimal pyGSM stand-in for the interface contract tests."""

from pathlib import Path
import json
import sys
import time

ARGV = sys.argv[1:]
ALLOWED = {
    "-xyzfile", "-isomers", "-mode", "-package", "-xTB_Hamiltonian",
    "-coordinate_type", "-charge", "-multiplicity", "-ID", "-num_nodes",
    "-max_gsm_iters", "-max_opt_steps", "-nproc", "-mp_cores",
    "-reactant_geom_fixed", "-xyz_output_format", "-only_climb",
}
unknown = [item for item in ARGV if item.startswith("-") and item not in ALLOWED]
if unknown:
    raise SystemExit(f"stub: unknown flags {unknown}")


def flag_value(name):
    try:
        return ARGV[ARGV.index(name) + 1]
    except (ValueError, IndexError):
        raise SystemExit(f"stub: missing flag {name}")

for name, expected in {
    "-xyzfile": "product.xyz",
    "-isomers": "isomers.txt",
    "-mode": "SE_GSM",
    "-package": "xTB_lot",
    "-xTB_Hamiltonian": "GFN2-xTB",
    "-coordinate_type": "DLC",
    "-charge": "0",
    "-multiplicity": "1",
    "-num_nodes": "12",
    "-max_gsm_iters": "20",
    "-max_opt_steps": "8",
    "-xyz_output_format": "multixyz",
}.items():
    if flag_value(name) != expected:
        raise SystemExit(f"stub: {name}={flag_value(name)!r} != {expected!r}")
for required in ("-reactant_geom_fixed", "-only_climb"):
    if required not in ARGV:
        raise SystemExit(f"stub: missing {required}")
Path("argv.json").write_text(json.dumps(ARGV))

mode = "ok"
mode_file = Path("stub_mode.txt")
if mode_file.is_file():
    mode = mode_file.read_text().strip() or "ok"
if mode == "sleep":
    time.sleep(30)

def read_frames(path):
    lines = Path(path).read_text().splitlines()
    frames = []
    index = 0
    while index < len(lines):
        n = int(lines[index])
        symbols, coords = [], []
        for line in lines[index + 2:index + 2 + n]:
            fields = line.split()
            symbols.append(fields[0])
            coords.append(tuple(float(value) for value in fields[1:4]))
        frames.append((symbols, coords))
        index += n + 2
    return frames

if mode == "fail":
    print("stub: deliberate failure")
    raise SystemExit(3)

symbols, start = read_frames("product.xyz")[0]
drive_line = Path("isomers.txt").read_text().splitlines()[0].split()
operation, first, second = drive_line[0], int(drive_line[1]), int(drive_line[2])
delta = -1.0 if operation == "ADD" else 1.0
end = [list(coords) for coords in start]
end[second - 1][0] += delta
mid = [list(coords) for coords in start]
mid[second - 1][0] += delta / 2.0
if mode == "stall":
    end = [list(coords) for coords in start]

if mode == "order":
    symbols = list(reversed(symbols))

def write_xyz(path, frames):
    with Path(path).open("w") as handle:
        for frame_symbols, coords in frames:
            handle.write(f"{len(coords)}\\nstub\\n")
            for symbol, coord in zip(frame_symbols, coords):
                handle.write(f"{symbol} {coord[0]:.8f} {coord[1]:.8f} {coord[2]:.8f}\\n")

if mode == "no_ts":
    write_xyz("opt_converged_000.xyz", [(symbols, start), (symbols, mid), (symbols, end)])
else:
    write_xyz("TSnode_0.xyz", [(symbols, list(mid))])
    write_xyz("opt_converged_000.xyz", [(symbols, start), (symbols, mid), (symbols, end)])
Path("gsm.log").write_text("Total number of gradient calls: 42\\n")
'''


def _write_stub(path: Path) -> Path:
    path.write_text(_STUB, encoding="utf-8")
    path.chmod(0o755)
    return path


def _two_atom_product(directory: Path) -> tuple[Path, list[str], list[tuple[str, int, int]]]:
    directory.mkdir(parents=True, exist_ok=True)
    product = directory / "product.xyz"
    product.write_text(
        "2\nproduct\nC 0.000000 0.000000 0.000000\nC 1.500000 0.000000 0.000000\n",
        encoding="utf-8",
    )
    return product, ["C", "C"], [("BREAK", 1, 2)]


def _run_stub(
    tmp_path: Path,
    *,
    mode: str,
    timeout: int = 30,
    expected_symbols: Sequence[str] = ("C", "C"),
) -> QCJobResult:
    work = tmp_path / f"work_{mode}"
    product, symbols, driving = _two_atom_product(work)
    gsm_dir = work / "gsm"
    gsm_dir.mkdir(parents=True, exist_ok=True)
    (gsm_dir / "stub_mode.txt").write_text(mode, encoding="utf-8")
    stub = _write_stub(tmp_path / "gsm_stub.py")
    spec = GsmSearchSpec(
        executable=str(stub),
        timeout=timeout,
        threads=1,
        max_gradient_calls=100,
    )
    with _gsm_permit():
        return run_reverse_se_gsm(
            product_xyz=product,
            driving_coordinates=driving,
            expected_symbols=list(expected_symbols),
            directory=gsm_dir,
            spec=spec,
            config={},
        )


def test_gsm_interface_returns_a_candidate_ts_and_path(tmp_path: Path) -> None:
    result = _run_stub(tmp_path, mode="ok")
    assert result.status == "complete"
    assert result.failure_type is None
    assert result.output_xyz is not None and Path(result.output_xyz).is_file()
    extra = dict(result.extra or {})
    assert extra["validated_ts"] is False
    assert extra["backend"] == "pygsm"
    assert extra["gradient_calls"] == 42
    assert extra["gradient_calls_source"] == "parsed_from_gsm_log"
    assert len(extra["path_frames"]) == 3
    assert extra["drive_distances"][0]["progress_angstrom"] == pytest.approx(1.0, abs=1e-6)
    assert extra["validation_status"] == "candidate_only"
    manifest = json.loads(Path(extra["path_manifest"]).read_text(encoding="utf-8"))
    assert manifest["validated_ts"] is False
    assert manifest["status"] == "candidate_only"
    assert manifest["driving_coordinates"] == [
        {"op": "BREAK", "indices_1based": [1, 2]}
    ]
    assert manifest["executable"] == str(tmp_path / "gsm_stub.py")
    assert manifest["executable_sha256"]
    # The stub validates the argv contract itself; read back what it received.
    argv = json.loads((Path(result.input_xyz).parent / "argv.json").read_text())
    for name, expected in {
        "-mode": "SE_GSM",
        "-package": "xTB_lot",
        "-xTB_Hamiltonian": "GFN2-xTB",
        "-coordinate_type": "DLC",
        "-num_nodes": "12",
        "-max_gsm_iters": "20",
        "-max_opt_steps": "8",
        "-xyz_output_format": "multixyz",
    }.items():
        assert argv[argv.index(name) + 1] == expected
    assert "-reactant_geom_fixed" in argv and "-only_climb" in argv


def test_gsm_interface_reports_stalled_paths(tmp_path: Path) -> None:
    result = _run_stub(tmp_path, mode="stall")
    assert result.status == "failed"
    assert result.failure_type == "gsm_path_incomplete"
    assert "did_not_progress" in str(result.error)
    # The output files and manifest are preserved for diagnostics.
    assert result.extra and Path(result.extra["path_manifest"]).is_file()


def test_gsm_interface_reports_timeout_and_missing_output(tmp_path: Path) -> None:
    timed_out = _run_stub(tmp_path, mode="sleep", timeout=1)
    assert timed_out.status == "failed"
    assert timed_out.failure_type == "gsm_timeout"
    missing = _run_stub(tmp_path, mode="no_ts")
    assert missing.status == "failed"
    assert missing.failure_type == "gsm_output_missing"
    failed = _run_stub(tmp_path, mode="fail")
    assert failed.status == "failed"
    assert failed.failure_type == "gsm_nonzero_exit"


def test_gsm_interface_rejects_an_atom_order_mismatch(tmp_path: Path) -> None:
    result = _run_stub(tmp_path, mode="ok", expected_symbols=("C", "O"))
    assert result.status == "failed"
    assert result.failure_type == "gsm_input_invalid"
    assert "atom_order" in str(result.error)


def test_gsm_interface_reports_a_missing_executable(tmp_path: Path) -> None:
    product, symbols, driving = _two_atom_product(tmp_path)
    result = run_reverse_se_gsm(
        product_xyz=product,
        driving_coordinates=driving,
        expected_symbols=symbols,
        directory=tmp_path / "gsm",
        spec=GsmSearchSpec(executable=str(tmp_path / "no_such_gsm"), timeout=30),
        config={},
    )
    assert result.status == "failed"
    assert result.failure_type == "gsm_unavailable"
    assert "gsm_unavailable" in str(result.error)


def test_path_scan_real_asset_keeps_the_candidate_path_files(tmp_path: Path) -> None:
    from rph_core.v5.planning import assets as asset_module

    graph = _graph()
    profile = _path_profile()
    obligation = _obligation(capi.plan_jobs(graph, profile), "path_scan")
    product, _symbols, _driving = _two_atom_product(tmp_path)
    ts_seed = tmp_path / "ts_seed.xyz"
    ts_seed.write_text(
        "2\nseed\nC 0.000000 0.000000 0.000000\nC 2.200000 0.000000 0.000000\n",
        encoding="utf-8",
    )
    path_xyz = tmp_path / "path.xyz"
    path_xyz.write_text(
        "2\nframe\nC 0.000000 0.000000 0.000000\nC 1.500000 0.000000 0.000000\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "path_manifest.json"
    manifest.write_text(json.dumps({"validated_ts": False}), encoding="utf-8")
    log = tmp_path / "gsm.log"
    log.write_text("done\n", encoding="utf-8")
    outcome = executor_module.JobOutcome(
        status="done",
        job_type="path_scan",
        level="L2",
        obligation_id=str(obligation["obligation_id"]),
        input_geometry=product,
        result_geometry=ts_seed,
        output_file=log,
        extra_files={"path.xyz": path_xyz, "path_manifest.json": manifest},
        evidence={
            "path_search_engine": "reverse_se_gsm",
            "path_candidate_only": True,
            "validated_ts": False,
        },
    )
    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5-test",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path / "run",
        asset_id="qc_pathscan_test",
    )
    payload = asset_module.build_asset_file(
        run_id="v5-test",
        profile_id=str(profile["profile_id"]),
        graph_id=str(graph.get("graph_id")),
        assets=[asset],
        level="L2",
        units=dict(profile["units"]),
    )
    contracts.validate_qc_asset(payload)
    opt_files = [entry for entry in asset["files"] if entry["kind"] == "opt_xyz"]
    assert opt_files and opt_files[0]["role"] == "ts_seed"
    assert any(entry["kind"] == "path_xyz" for entry in asset["files"])
    assert any(entry["kind"] == "path_manifest" for entry in asset["files"])
    # The role/kind vocabulary must match the dry-run contract in profiles.py.
    assert asset["evidence"]["validated_ts"] is False
    assert asset["engine_actual"] == "pygsm"


# ---------------------------------------------------------------------------
# Executor: GSM success, fallback, and unsupported-spin recording
# ---------------------------------------------------------------------------


def _write_seed_and_path(
    product_xyz: Path,
    output_dir: Path,
    *,
    expected_symbols: Sequence[str],
) -> tuple[Path, list[Path]]:
    symbols, coords = executor_module._read_xyz(Path(product_xyz))
    assert symbols == list(expected_symbols)
    output_dir.mkdir(parents=True, exist_ok=True)
    ts_seed = output_dir / "TSnode_0.xyz"
    executor_module._write_xyz(symbols, coords, ts_seed, "stub TS")
    frames: list[Path] = []
    for index in range(3):
        frame = output_dir / f"stub_path_{index:03d}.xyz"
        moved = [list(point) for point in coords]
        moved[1][0] = float(moved[1][0]) + 2.0 * index
        executor_module._write_xyz(symbols, moved, frame, f"stub frame {index}")
        frames.append(frame)
    return ts_seed, frames


def _executor(graph: dict[str, Any], tmp_path: Path) -> executor_module.RealExecutor:
    return executor_module.RealExecutor(
        graph=graph,
        config=load_config(),
        run_dir=tmp_path,
    )


def test_executor_publishes_a_gsm_candidate_as_the_ts_seed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    executor = _executor(graph, tmp_path)
    obligation = _obligation(capi.plan_jobs(graph, _path_profile()), "path_scan")
    captured: dict[str, Any] = {}

    def fake_gsm(
        spec: GsmSearchSpec,
        product_xyz: Path,
        driving_coordinates: Sequence[tuple[str, int, int]],
        expected_symbols: Sequence[str],
        output_dir: Path,
        config: Any,
        *,
        step_id: str = "",
    ) -> QCJobResult:
        captured["spec"] = spec
        captured["driving"] = list(driving_coordinates)
        seed, frames = _write_seed_and_path(
            Path(product_xyz), Path(output_dir), expected_symbols=expected_symbols
        )
        manifest = Path(output_dir) / "path_manifest.json"
        manifest.write_text(json.dumps({"validated_ts": False}), encoding="utf-8")
        log = Path(output_dir) / "gsm.log"
        log.write_text("done\n", encoding="utf-8")
        return QCJobResult(
            status="complete",
            input_xyz=Path(product_xyz),
            output_xyz=seed,
            output_file=log,
            extra={
                "ts_seed": str(seed),
                "path_frames": [str(item) for item in frames],
                "path_xyz": str(frames[-1]),
                "path_manifest": str(manifest),
                "product_sha256": "sha256:stub",
                "drive_distances": [
                    {
                        "op": "BREAK",
                        "indices_1based": [1, 5],
                        "start_angstrom": 1.5,
                        "end_angstrom": 4.5,
                        "progress_angstrom": 3.0,
                    }
                ],
                "gradient_calls": 42,
                "gradient_calls_source": "parsed_from_gsm_log",
                "path_nodes": 3,
                "convergence_status": "converged",
                "validation_status": "candidate_only",
                "backend": "pygsm",
                "wall_seconds": 1.0,
            },
        )

    monkeypatch.setattr(qc_jobs, "run_gsm_search", fake_gsm)
    outcome = executor.execute(obligation)

    assert outcome.status == "done", outcome.error
    assert outcome.job_type == "path_scan"
    evidence = outcome.evidence
    assert evidence["path_search_engine"] == "reverse_se_gsm"
    assert evidence["path_search_backend"] == "pygsm"
    assert evidence["validated_ts"] is False
    assert evidence["path_candidate_only"] is True
    assert evidence["gradient_calls"] == 42
    assert evidence["ts_seed"]["policy"] == "gsm_climbing_image"
    assert outcome.result_geometry is not None
    assert outcome.result_geometry.name == "ts_seed.xyz"
    assert outcome.result_geometry.is_file()
    # OptTS consumes this candidate through the dependency cache.
    assert executor.outputs_by_obligation[obligation["obligation_id"]] == outcome.result_geometry
    assert executor.scan_frames[obligation["step_id"]]
    ts_opt = _obligation(capi.plan_jobs(graph, _path_profile()), "ts_opt")
    discovered = executor._discover_scan_frames(ts_opt)
    assert len(discovered) == 3
    assert [path.name for path in discovered] == [
        "path.000.xyz",
        "path.001.xyz",
        "path.002.xyz",
    ]
    # The reverse BREAK drives were built from the graph's form edits, and the
    # indices are pyGSM's 1-based XYZ indices (two forming bonds in the fixture).
    assert captured["spec"].charge == 0
    assert captured["spec"].multiplicity == 1
    assert len(captured["driving"]) == 2
    assert {item[0] for item in captured["driving"]} == {"BREAK"}
    assert all(1 <= item[1] <= 20 and 1 <= item[2] <= 20 for item in captured["driving"])


def _fake_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    def scan(spec, input_xyz, output_dir, config, subprocess_callback=None):
        input_xyz = Path(input_xyz)
        output_dir = Path(output_dir)
        frames_dir = output_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        symbols, coords = executor_module._read_xyz(input_xyz)
        pair = (int(spec.coordinates[0].atoms[0]), int(spec.coordinates[0].atoms[1]))
        frames = []
        energies = []
        for index in range(13):
            moved = [list(point) for point in coords]
            moved[pair[1]][0] = float(moved[pair[1]][0]) + 0.1 * index
            frame = frames_dir / f"scan.{index:03d}.xyz"
            executor_module._write_xyz(symbols, moved, frame, f"scan {index}")
            frames.append(frame)
            energies.append(0.1 * index if index < 6 else 0.6 - 0.05 * (index - 6))
        return QCJobResult(
            status="complete",
            input_xyz=input_xyz,
            extra={"frames": [str(item) for item in frames], "energies_hartree": energies},
        )

    monkeypatch.setattr(qc_jobs, "run_surface_scan", scan)


def test_executor_falls_back_to_peb_when_gsm_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    executor = _executor(graph, tmp_path)
    obligation = _obligation(capi.plan_jobs(graph, _path_profile()), "path_scan")

    def unavailable(*args: Any, **kwargs: Any) -> QCJobResult:
        return QCJobResult(
            status="failed",
            input_xyz=Path(args[1]),
            error="gsm_unavailable: no executable",
            failure_type="gsm_unavailable",
            extra={"backend": "pygsm", "validated_ts": False},
        )

    monkeypatch.setattr(qc_jobs, "run_gsm_search", unavailable)
    _fake_scan(monkeypatch)
    outcome = executor.execute(obligation)

    assert outcome.status == "done", outcome.error
    evidence = outcome.evidence
    assert evidence["path_search_fallback"] is True
    assert evidence["path_search_primary_reason"] == "gsm_unavailable"
    assert evidence["path_search_backend"] == "pygsm"
    assert evidence["scan_kind"] == "relaxed_bond_scan"
    assert evidence["validated_ts"] is False
    assert evidence["path_search_actual"] == "peb"
    assert evidence["engine_actual"] == "peb"
    assert evidence["ts_seed"]["geometry"].endswith("ts_seed.xyz")

    asset = executor_module.build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id="v5-test",
        attempt=1,
        outcome=outcome,
        out_dir=tmp_path,
        asset_id="qc_fallback_test",
    )
    assert asset["engine"] == "pygsm"  # the planned primary engine
    assert asset["engine_actual"] == "peb"  # the tool that actually ran
    assert asset["evidence"]["path_search_fallback"] is True


def test_executor_records_open_shell_as_gsm_unsupported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    # Make the product a doublet: the first-generation pyGSM xTB backend is
    # closed-shell only, so the executor must fall back, not call it a failure.
    for species in graph["species"]:
        if species["species_id"] == "sp_r1_product":
            species["multiplicity"] = 2
    # The compiled fixture carries a content hash; changing a species is a
    # deliberate invalid edit for this test, so let the planner re-hash it.
    graph.pop("content_hash", None)
    executor = _executor(graph, tmp_path)
    obligation = _obligation(capi.plan_jobs(graph, _path_profile()), "path_scan")
    called = {"gsm": False}

    def must_not_run(*args: Any, **kwargs: Any) -> QCJobResult:
        called["gsm"] = True
        raise AssertionError("pyGSM must not be launched for an open-shell product")

    monkeypatch.setattr(qc_jobs, "run_gsm_search", must_not_run)
    _fake_scan(monkeypatch)
    outcome = executor.execute(obligation)

    assert outcome.status == "done", outcome.error
    assert called["gsm"] is False
    evidence = outcome.evidence
    assert evidence["path_search_primary_reason"] == "gsm_unsupported_spin"
    assert evidence["path_search_fallback"] is True


def test_executor_records_open_shell_reactants_as_gsm_unsupported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    # Doublet + singlet -> singlet product: the product-only gate would pass,
    # but the step is open-shell and pyGSM's xTB backend must not run it.
    for species in graph["species"]:
        if species["species_id"] == "sp_r1_ethene":
            species["multiplicity"] = 2
    graph.pop("content_hash", None)
    executor = _executor(graph, tmp_path)
    obligation = _obligation(capi.plan_jobs(graph, _path_profile()), "path_scan")
    called = {"gsm": False}

    def must_not_run(*args: Any, **kwargs: Any) -> QCJobResult:
        called["gsm"] = True
        raise AssertionError("pyGSM must not be launched for an open-shell step")

    monkeypatch.setattr(qc_jobs, "run_gsm_search", must_not_run)
    _fake_scan(monkeypatch)
    outcome = executor.execute(obligation)

    assert outcome.status == "done", outcome.error
    assert called["gsm"] is False
    assert outcome.evidence["path_search_primary_reason"] == "gsm_unsupported_spin"
    assert outcome.evidence["path_search_fallback"] is True


# ---------------------------------------------------------------------------
# TS retry: invalid reverse-SE-GSM seed -> PEB scan + calc_all OptTS
# ---------------------------------------------------------------------------


def test_defaults_enable_the_peb_calcall_ts_retry() -> None:
    retry = load_config()["v5"]["planning"]["ts_retry"]
    assert retry["on_invalid_path_seed"] is True
    assert retry["calcall"]["initial_hessian"] == "calculate"
    assert retry["calcall"]["recalc_hessian"] == 1
    assert retry["calcall"]["max_cycles"] == 100


def _ts_retry_obligation(step_id: str = "") -> dict[str, Any]:
    return {
        "obligation_id": "ts_retry_test",
        "job_type": "ts_opt",
        "level": "L3",
        "step_id": step_id,
        "charge": 0,
        "multiplicity": 1,
        "depends_on": ["dep:path_scan"],
        "job_options": {"engine": "orca", "task": "opt_ts", "method": "XTB2"},
    }


def _fake_ts_retry_methods(
    executor: executor_module.RealExecutor,
    seed: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_execute(obligation, base, directory, *, seed_source, **overrides):
        calls.append({"seed_source": seed_source, **overrides})
        if seed_source == "peb_scan_calcall":
            return executor_module.JobOutcome(
                status="done",
                job_type="ts_opt",
                level="L3",
                obligation_id="ts_retry_test",
                input_geometry=base,
                result_geometry=base,
                energy_hartree=-81.27027,
                frequencies_cm1=(-331.78,),
                converged=True,
            )
        return executor_module.JobOutcome(
            status="failed",
            job_type="ts_opt",
            level="L3",
            obligation_id="ts_retry_test",
            input_geometry=base,
            result_geometry=base,
            frequencies_cm1=(-7.0, 5.0),
            error="expected exactly one imaginary mode, got 2",
        )

    def fake_peb(obligation, *, job_type="peb_scan", options_override=None, extra_evidence=None):
        return executor_module.JobOutcome(
            status="done",
            job_type="peb_scan",
            level="L3",
            obligation_id=str(obligation["obligation_id"]),
            input_geometry=seed,
            result_geometry=seed,
            energy_hartree=-81.28,
        )

    monkeypatch.setattr(executor, "_execute_ts_opt", fake_execute)
    monkeypatch.setattr(executor, "_run_peb_scan", fake_peb)
    executor.outputs_by_obligation["dep:path_scan"] = seed
    executor.job_types_by_obligation["dep:path_scan"] = "path_scan"
    return calls


def test_invalid_gsm_seed_retries_from_the_peb_peak_with_calcall(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    executor = _executor(_graph(), tmp_path)
    seed = tmp_path / "gsm_seed.xyz"
    executor_module._write_xyz(["C", "C"], [(0.0, 0.0, 0.0), (1.5, 0.0, 0.0)], seed, "gsm seed")
    calls = _fake_ts_retry_methods(executor, seed, monkeypatch)

    outcome = executor._run_ts_opt(_ts_retry_obligation())

    assert outcome.status == "done"
    fallback = outcome.evidence["ts_seed_fallback"]
    assert fallback["policy"] == "gsm_invalid_peb_calcall"
    assert fallback["selected"] == "peb_scan_calcall"
    retry_call = calls[-1]
    assert retry_call["seed_source"] == "peb_scan_calcall"
    assert retry_call["initial_hessian"] == "calculate"
    assert retry_call["recalc_hessian"] == 1
    assert retry_call["max_cycles"] == 100
    assert retry_call["trust"] == -0.1
    assert retry_call["max_step"] == 0.1
    assert retry_call["step"] == "prfo"
    assert retry_call["hess_min_ev"] == 0.01


def test_ts_retry_stays_off_for_a_config_without_the_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = load_config()
    config["v5"]["planning"].pop("ts_retry", None)
    executor = executor_module.RealExecutor(graph=_graph(), config=config, run_dir=tmp_path)
    seed = tmp_path / "gsm_seed.xyz"
    executor_module._write_xyz(["C", "C"], [(0.0, 0.0, 0.0), (1.5, 0.0, 0.0)], seed, "gsm seed")
    calls = _fake_ts_retry_methods(executor, seed, monkeypatch)

    outcome = executor._run_ts_opt(_ts_retry_obligation())

    assert outcome.status == "failed"
    assert not any(call["seed_source"] == "peb_scan_calcall" for call in calls)
    assert "peb_calcall" not in outcome.evidence["ts_seed_fallback"]["policy"]


def test_ts_retry_is_skipped_when_the_path_seed_was_already_a_peb_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph()
    step_id = graph["steps"][0]["step_id"]
    executor = _executor(graph, tmp_path)
    seed = tmp_path / "gsm_seed.xyz"
    executor_module._write_xyz(["C", "C"], [(0.0, 0.0, 0.0), (1.5, 0.0, 0.0)], seed, "gsm seed")
    calls = _fake_ts_retry_methods(executor, seed, monkeypatch)
    executor.path_search_actual[step_id] = "peb"

    outcome = executor._run_ts_opt(_ts_retry_obligation(step_id=step_id))

    assert outcome.status == "failed"
    assert not any(call["seed_source"] == "peb_scan_calcall" for call in calls)


def test_gsm_command_keeps_node_threads_and_pool_cores_separate() -> None:
    from rph_core.utils.gsm_interface import GsmSearchSpec, _command

    command = _command("/bin/gsm", GsmSearchSpec(threads=10, mp_cores=1))
    assert command[command.index("-nproc") + 1] == "10"
    assert command[command.index("-mp_cores") + 1] == "1"


def test_gsm_zero_threads_resolves_to_the_requested_core_count() -> None:
    from rph_core.v5.planning.executor import _gsm_threads

    assert _gsm_threads({"threads": 0}, {"cores_per_worker": 10}) == 10
    assert _gsm_threads({}, {"cores_per_worker": 10}) == 10
    # A stale plan cannot oversubscribe the node.
    assert _gsm_threads({"threads": 20}, {"cores_per_worker": 10}) == 10
    # An explicit positive value below the allocation is honoured.
    assert _gsm_threads({"threads": 4}, {"cores_per_worker": 10}) == 4
