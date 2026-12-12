"""Tests for the 2026-12-08 L4 caliber: CREST GFN-FF generation + electronic energy.

No CREST/xTB/ORCA binary is launched: the CREST interface and the refinement
runners are replaced with deterministic stubs at the same boundaries the real
jobs use.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from rph_core.utils import qc_jobs, qc_interface
from rph_core.utils.launch_guard import mint_qc_permit
from rph_core.v5.planning.conformer import crest_generate, refine

#: Launch site of the CREST full-ensemble entry point exercised directly here.
_CREST_ENSEMBLE_SITE = "utils.qc_interface.CRESTInterface.run_conformer_ensemble"


@contextmanager
def _crest_ensemble_permit():
    """Scoped qc permit for a direct launch (the executor mints the same one)."""

    with mint_qc_permit(
        site=_CREST_ENSEMBLE_SITE,
        run_id="run-test",
        obligation_id="ob-test",
        job_key="job-test",
        attempt=1,
        execution_mode="real",
    ):
        yield


TARGET = "[CH3:1][C@H:2]([OH:3])[C@@H:4]([F:5])[CH3:6]"


def _embed(seed: int) -> tuple[tuple[str, ...], np.ndarray]:
    molecule = Chem.AddHs(Chem.MolFromSmiles(TARGET))
    if AllChem.EmbedMolecule(molecule, randomSeed=int(seed), useRandomCoords=True) != 0:
        raise AssertionError("RDKit failed to embed target")
    return (
        tuple(atom.GetSymbol() for atom in molecule.GetAtoms()),
        molecule.GetConformer().GetPositions().copy(),
    )


def _write_xyz(
    path: Path,
    symbols: tuple[str, ...],
    frames: list[tuple[np.ndarray, str]],
) -> None:
    lines: list[str] = []
    for coords, comment in frames:
        lines.append(str(len(symbols)))
        lines.append(comment)
        for symbol, xyz in zip(symbols, coords):
            lines.append(
                f"{symbol:<2s} {xyz[0]:15.10f} {xyz[1]:15.10f} {xyz[2]:15.10f}"
            )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# CREST interface: -gff full-ensemble entry point
# ---------------------------------------------------------------------------


def test_crest_interface_gff_runs_the_full_ensemble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, *, cwd=None, **_kwargs):
        calls.append(list(cmd))
        (Path(cwd) / "crest_conformers.xyz").write_text(
            "1\n-10.00000000\nH 0.0 0.0 0.0\n", encoding="utf-8"
        )
        return type(
            "Completed", (), {"returncode": 0, "stdout": "crest ok\n", "stderr": ""}
        )()

    monkeypatch.setattr(qc_interface.subprocess, "run", fake_run)
    interface = qc_interface.CRESTInterface(
        nproc=10,
        config={"executables": {"crest": {"path": "/usr/bin/false"}}},
        energy_window_kcal=10.0,
    )
    input_xyz = tmp_path / "input.xyz"
    input_xyz.write_text("1\ninput\nH 0.0 0.0 0.0\n", encoding="utf-8")
    with _crest_ensemble_permit():
        result = interface.run_conformer_ensemble(
            input_xyz, tmp_path / "crest", method="gfnff", energy_window_kcal=10
        )

    assert calls and calls[0][2] == "-gff"
    assert "-T" in calls[0] and "10" in calls[0]
    assert "--ewin" in calls[0]
    assert result["returncode"] == 0
    assert result["timed_out"] is False
    assert Path(str(result["ensemble_xyz"])).is_file()
    assert Path(str(result["crest_out"])).read_text(encoding="utf-8") == "crest ok\n"
    assert result["wall_s"] >= 0.0


def test_crest_interface_passes_charge_and_uhf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, *, cwd=None, **_kwargs):
        calls.append(list(cmd))
        (Path(cwd) / "crest_conformers.xyz").write_text(
            "1\n-10.0\nH 0.0 0.0 0.0\n", encoding="utf-8"
        )
        return type(
            "Completed", (), {"returncode": 0, "stdout": "ok\n", "stderr": ""}
        )()

    monkeypatch.setattr(qc_interface.subprocess, "run", fake_run)
    interface = qc_interface.CRESTInterface(
        nproc=1, config={"executables": {"crest": {"path": "/usr/bin/false"}}}
    )
    input_xyz = tmp_path / "input.xyz"
    input_xyz.write_text("1\ninput\nH 0.0 0.0 0.0\n", encoding="utf-8")
    with _crest_ensemble_permit():
        interface.run_conformer_ensemble(
            input_xyz, tmp_path / "run", method="gfnff", charge=-1, spin=2
        )
    command = calls[0]
    assert command[command.index("--chrg") + 1] == "-1"
    assert command[command.index("--uhf") + 1] == "1"


def test_crest_interface_timeout_keeps_partial_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run(cmd, *, cwd=None, **_kwargs):
        (Path(cwd) / "crest_conformers.xyz").write_text(
            "1\n-10.0\nH 0.0 0.0 0.0\n", encoding="utf-8"
        )
        raise qc_interface.subprocess.TimeoutExpired(
            cmd, 1, output=b"partial stdout\n", stderr=b"partial stderr\n"
        )

    monkeypatch.setattr(qc_interface.subprocess, "run", fake_run)
    interface = qc_interface.CRESTInterface(
        nproc=1,
        config={"executables": {"crest": {"path": "/usr/bin/false"}}},
    )
    interface.crest_timeout_seconds = 1
    input_xyz = tmp_path / "input.xyz"
    input_xyz.write_text("1\ninput\nH 0.0 0.0 0.0\n", encoding="utf-8")
    with _crest_ensemble_permit():
        result = interface.run_conformer_ensemble(input_xyz, tmp_path / "run")
    assert result["timed_out"] is True
    assert result["complete"] is False
    assert "partial stdout" in Path(result["crest_out"]).read_text(encoding="utf-8")
    assert "partial stderr" in Path(result["crest_err"]).read_text(encoding="utf-8")


def test_crest_interface_rejects_unknown_method(tmp_path: Path) -> None:
    interface = qc_interface.CRESTInterface(
        nproc=1, config={"executables": {"crest": {"path": "/usr/bin/false"}}}
    )
    with _crest_ensemble_permit():
        with pytest.raises(ValueError, match="unsupported CREST conformer method"):
            interface.run_conformer_ensemble(
                tmp_path / "in.xyz", tmp_path / "out", method="xtb"
            )


# ---------------------------------------------------------------------------
# CREST GFN-FF generation job: four-file contract + 6 kcal preselect
# ---------------------------------------------------------------------------


def _crest_frames() -> tuple[tuple[str, ...], list[tuple[np.ndarray, str]]]:
    symbols, coords_a = _embed(7)
    _, coords_b = _embed(11)
    _, coords_c = _embed(13)
    mirrored = coords_c.copy()
    mirrored[:, 0] *= -1.0
    # GFN-FF absolute energies: frame 1/2 inside 6 kcal, frame 3 at ~12.5 kcal.
    frames = [
        (coords_a, "-10.0000000000"),
        (coords_b, "-9.9990000000"),
        (mirrored, "-9.9800000000"),
    ]
    return symbols, frames


class _FakeCrest:
    """Stands in for ``CRESTInterface.run_conformer_ensemble``."""

    def __init__(self, **_kwargs) -> None:
        pass

    def run_conformer_ensemble(
        self,
        _input_xyz,
        output_dir,
        *,
        method,
        energy_window_kcal,
        charge=0,
        spin=1,
        timeout_seconds=None,
    ):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        symbols, frames = _crest_frames()
        _write_xyz(output_dir / "crest_conformers.xyz", symbols, frames)
        (output_dir / "crest.energies").write_text(
            "  1         0.000\n  2         0.627\n  3        12.552\n",
            encoding="utf-8",
        )
        (output_dir / "crest.out").write_text("fake crest\n", encoding="utf-8")
        return {
            "command": ["crest", "input.xyz", "-gff", "-T", "1", "--ewin", "10"],
            "wall_s": 0.5,
            "returncode": 0,
            "timed_out": False,
            "ensemble_xyz": str(output_dir / "crest_conformers.xyz"),
            "crest_out": str(output_dir / "crest.out"),
            "crest_err": None,
            "complete": True,
            "attempt": 1,
        }


def _crest_options(**overrides) -> dict:
    parameters = {
        "search_method": "gfnff",
        "ewin_kcal": 10.0,
        "preselect_window_kcal": 6.0,
        "target_accepted": 1,
        "max_atoms_exclusive": 100,
        "search_mode": None,
        "additional_flags": "",
        "seed": 7,
        "stereo": {
            "require_explicit": True,
            "rescue_global_mirror": True,
            "exclude_nitrogen_centres": True,
        },
    }
    parameters.update(overrides)
    return {"engine": "crest", "parameters": parameters}


def test_crest_generation_writes_four_files_and_preselected_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(crest_generate, "CRESTInterface", _FakeCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen", "species_id": "sp_x", "role": "active_species"},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "complete", result.error
    payload = result.extra
    for key in ("raw_xyz", "accepted_xyz", "stereo_jsonl", "generation_manifest"):
        assert Path(payload[key]).is_file(), key
    assert payload["n_frames"] == 3
    # The 12.5 kcal frame is outside the 6 kcal GFN-FF window; the mirrored one
    # is rescued by the global-mirror filter before the window is applied.
    assert payload["n_accepted"] == 2
    assert payload["evidence"]["stereo_filtered"] is True
    assert payload["evidence"]["preselect_window_kcal"] == 6.0
    assert payload["evidence"]["engine_version"] == ""

    manifest = json.loads(Path(payload["generation_manifest"]).read_text(encoding="utf-8"))
    assert manifest["complete"] is True
    assert manifest["engine"] == "crest"
    assert manifest["method_flag"] == "-gff"
    assert manifest["n_frames"] == 3
    assert manifest["n_stereo_accepted"] == 3
    assert manifest["n_accepted"] == 2
    assert manifest["n_mirrored_rescued"] == 1
    assert manifest["preselect_window_kcal"] == 6.0
    assert manifest["raw_sha256"] == payload["raw_sha256"]
    assert manifest["accepted_sha256"] == payload["accepted_sha256"]
    # relative energies are anchored to the GFN-FF minimum and recorded
    assert manifest["relative_energies_kcal"][0] == pytest.approx(0.0)
    assert manifest["relative_energies_kcal"][1] == pytest.approx(0.627, abs=1e-3)

    accepted = Path(payload["accepted_xyz"]).read_text(encoding="utf-8").splitlines()
    assert accepted[0] == str(len(_crest_frames()[0]))  # atom count of the first frame
    assert "raw_frame=0" in accepted[1]


def test_crest_generation_uses_the_runtime_resource_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 10-slot job must not launch a 20-thread search from config defaults."""

    captured: dict = {}

    class _CapturingCrest(_FakeCrest):
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(crest_generate, "CRESTInterface", _CapturingCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen"},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={"v5": {"resources": {"cores_per_worker": 20}}},
        resources={"cores_per_worker": 7},
    )
    assert result.status == "complete", result.error
    assert captured["nproc"] == 7


def test_crest_generation_malformed_ensemble_is_a_typed_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A garbage crest_conformers.xyz must not escape as a raw StereoError."""

    class _BadCrest(_FakeCrest):
        def run_conformer_ensemble(self, _input_xyz, output_dir, **_kwargs):
            output_dir = Path(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "crest_conformers.xyz").write_text(
                "not an xyz file\n", encoding="utf-8"
            )
            (output_dir / "crest.out").write_text("boom\n", encoding="utf-8")
            return {
                "command": ["crest", "input.xyz", "-gff"],
                "wall_s": 0.1,
                "returncode": 0,
                "timed_out": False,
                "complete": True,
                "attempt": 1,
                "ensemble_xyz": str(output_dir / "crest_conformers.xyz"),
                "crest_out": str(output_dir / "crest.out"),
                "crest_err": None,
            }

    monkeypatch.setattr(crest_generate, "CRESTInterface", _BadCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen"},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "failed"
    assert result.failure_type == "crest_ensemble_unreadable"
    assert "could not be parsed" in (result.error or "")


def test_crest_generation_caps_threads_at_the_runtime_allocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict = {}

    class _CapturingCrest(_FakeCrest):
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(crest_generate, "CRESTInterface", _CapturingCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen"},
        options=_crest_options(nproc=20),
        directory=tmp_path / "gen",
        config={},
        resources={"cores_per_worker": 10},
    )
    assert result.status == "complete", result.error
    assert captured["nproc"] == 10


def test_crest_generation_passes_charge_and_spin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict = {}

    class _ChargeCrest(_FakeCrest):
        def run_conformer_ensemble(self, _input, output_dir, **kwargs):
            seen.update(kwargs)
            return super().run_conformer_ensemble(_input, output_dir, **kwargs)

    monkeypatch.setattr(crest_generate, "CRESTInterface", _ChargeCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": -1, "multiplicity": 2},
        obligation={"obligation_id": "ob_gen", "charge": -1, "multiplicity": 2},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "complete", result.error
    assert seen["charge"] == -1
    assert seen["spin"] == 2
    manifest = json.loads(Path(result.extra["generation_manifest"]).read_text(encoding="utf-8"))
    assert manifest["charge"] == -1
    assert manifest["multiplicity"] == 2


def test_crest_generation_incomplete_search_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _PartialCrest(_FakeCrest):
        def run_conformer_ensemble(self, _input, output_dir, **kwargs):
            payload = super().run_conformer_ensemble(_input, output_dir, **kwargs)
            payload["complete"] = False
            payload["returncode"] = -9
            return payload

    monkeypatch.setattr(crest_generate, "CRESTInterface", _PartialCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen"},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "failed"
    assert result.failure_type == "crest_search_incomplete"
    # The partial ensemble stays on disk as a diagnostic, never as a done asset.
    assert not (tmp_path / "gen" / "generation_manifest.json").exists()
    assert list((tmp_path / "gen" / "crest").glob("attempt_*"))


def test_crest_generation_relative_only_energies_are_not_published_as_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _RelativeCrest(_FakeCrest):
        def run_conformer_ensemble(self, _input, output_dir, **kwargs):
            payload = super().run_conformer_ensemble(_input, output_dir, **kwargs)
            path = Path(payload["ensemble_xyz"])
            text = path.read_text(encoding="utf-8").splitlines()
            # Replace only the per-frame comment lines with unparsable labels.
            cursor = 0
            while cursor < len(text):
                natoms = int(text[cursor])
                text[cursor + 1] = "frame"
                cursor += 2 + natoms
            path.write_text("\n".join(text) + "\n", encoding="utf-8")
            return payload

    monkeypatch.setattr(crest_generate, "CRESTInterface", _RelativeCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen"},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "complete", result.error
    manifest = json.loads(Path(result.extra["generation_manifest"]).read_text(encoding="utf-8"))
    assert manifest["energies_hartree"] is None
    assert manifest["energy_source"] == "crest.energies_relative"
    assert manifest["relative_energies_kcal"][0] == pytest.approx(0.0)
    assert manifest["n_accepted"] == 2


def test_preselection_window_anchors_on_the_stereo_valid_minimum() -> None:
    class _Decision:
        def __init__(self, index: int) -> None:
            self.frame_index = index

    # Frame 0 (rejected by stereo) is 4 kcal below the valid frames; a window
    # anchored on the raw minimum would discard the whole valid ensemble.
    accepted = [_Decision(1), _Decision(2)]
    relative = [0.0, 4.0, 5.0]
    selected, reference = crest_generate._select_in_window(accepted, relative, 2.0)
    assert reference == pytest.approx(4.0)
    assert [item.frame_index for item in selected] == [1, 2]

    empty, none = crest_generate._select_in_window([], relative, 2.0)
    assert empty == [] and none is None


def test_generator_manifest_carries_crest_provenance_for_refine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rph_core.v5.planning.conformer import refine

    monkeypatch.setattr(crest_generate, "CRESTInterface", _FakeCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen", "depends_on": []},
        options=_crest_options(),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "complete", result.error
    generator = refine._load_upstream_manifest(
        Path(result.extra["accepted_xyz"]),
        {"depends_on": ["ob_gen"]},
        prefiltered=True,
    )
    assert generator["engine"] == "crest"
    assert generator["device"] == "cpu"
    assert generator["n_seeds_raw"] == 3
    assert generator["n_stereo_accepted"] == 3
    assert generator["n_accepted"] == 2
    assert generator["raw_gate_stage"] == "cpu"


def test_crest_generation_low_yield_fails_loud_and_keeps_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(crest_generate, "CRESTInterface", _FakeCrest)
    result = qc_jobs.run_conformer_generate(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        obligation={"obligation_id": "ob_gen"},
        options=_crest_options(target_accepted=5),
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "failed"
    assert result.failure_type == "low_stereo_yield"
    manifest_path = tmp_path / "gen" / "generation_manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["complete"] is False
    assert manifest["n_accepted"] == 2
    assert manifest["target_accepted"] == 5


def test_unknown_generation_engine_fails_loud(tmp_path: Path) -> None:
    result = qc_jobs.run_conformer_generate(
        species={},
        obligation={},
        options={"engine": "crestgpu"},
        directory=tmp_path / "gen",
        config={},
    )
    assert result.status == "failed"
    assert result.failure_type == "unsupported_engine"


# ---------------------------------------------------------------------------
# Refinement: electronic_energy_only caliber
# ---------------------------------------------------------------------------


def _raw_workspace(tmp_path: Path) -> Path:
    symbols, coords_a = _embed(7)
    _, coords_b = _embed(11)
    raw = tmp_path / "gen" / "raw.xyz"
    raw.parent.mkdir(parents=True, exist_ok=True)
    _write_xyz(raw, symbols, [(coords_a, "gfnff 0"), (coords_b, "gfnff 1")])
    (raw.parent / "generation_manifest.json").write_text(
        json.dumps(
            {
                "engine": "crest",
                "symbols": list(symbols),
                "natoms": len(symbols),
                "n_frames": 2,
                "raw_sha256": "sha256:" + __import__("hashlib").sha256(
                    raw.read_bytes()
                ).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    return raw


def _electronic_options() -> dict:
    return {
        "parameters": {
            "stereo": {
                "require_explicit": True,
                "rescue_global_mirror": True,
                "exclude_nitrogen_centres": True,
                "post_opt_check": True,
                "min_accepted": 1,
                "low_yield_ceiling": 10,
            },
            "relaxation": {
                "opt_level": "tight",
                "retry_cycles": 500,
                "per_conformer_timeout_seconds": 60,
                "max_failure_fraction": 0.5,
                "workers": 1,
            },
            "retention": {
                "energy_window_kcal": 6.0,
                # Two ETKDG conformers of this small target align to 0.46 A,
                # so the production 0.5 A threshold would merge them; the test
                # keeps them apart to exercise the energy ordering.
                "rmsd_threshold_A": 0.01,
                "max_retained": 1000,
                "min_retained": 1,
            },
            "selection": {"basis": "E_GFN2_electronic"},
            "thermochemistry": {"enabled": False},
        },
        "energy_window_kcal": 6.0,
        "retention_rule": "electronic_energy_only",
        "deduplicate": True,
    }


def _patch_relaxation(monkeypatch: pytest.MonkeyPatch, frames: list[np.ndarray]) -> None:
    def fake_relaxation(accepted, **_kwargs):
        results = [
            {
                "conf_id": f"conf_{index:04d}",
                "status": "ok",
                "energy_hartree": -100.0 + index * 1.0e-5,
                "coords": np.asarray(frames[index % len(frames)], dtype=float),
                "symbols": tuple(accepted[index].symbols),
                "converged": True,
                "attempts": 1,
                "error": None,
                "output_file": None,
            }
            for index in range(len(accepted))
        ]
        return {
            "results": results,
            "n_total": len(results),
            "n_ok": len(results),
            "n_failed": 0,
            "failure_fraction": 0.0,
            "ok": True,
            "wall_s": 0.1,
        }

    def must_not_run(*_args, **_kwargs):
        raise AssertionError("electronic_energy_only must not launch the thermo layer")

    monkeypatch.setattr(refine, "_run_relaxation", fake_relaxation)
    monkeypatch.setattr(refine, "_hf3c_runner", must_not_run)
    monkeypatch.setattr(refine, "_mrrho_runner", must_not_run)


def _count_xyz_frames(path: Path) -> int:
    lines = path.read_text(encoding="utf-8").splitlines()
    cursor = 0
    frames = 0
    while cursor < len(lines):
        if not lines[cursor].strip():
            cursor += 1
            continue
        natoms = int(lines[cursor])
        cursor += 2 + natoms
        frames += 1
    return frames


def test_electronic_caliber_skips_thermo_and_ranks_by_gfn2_energy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols, coords_a = _embed(7)
    _, coords_b = _embed(11)
    raw = _raw_workspace(tmp_path)
    _patch_relaxation(monkeypatch, [coords_a, coords_b])

    result = qc_jobs.run_conformer_search(
        species={"mapped_smiles": TARGET, "charge": 0, "multiplicity": 1},
        raw_ensemble=raw,
        obligation={
            "obligation_id": "ob_cpu",
            "depends_on": ["ob_gen"],
            "charge": 0,
            "multiplicity": 1,
        },
        options=_electronic_options(),
        directory=tmp_path / "cpu",
        config={"resources": {"nproc": 1}, "executables": {}},
        resources={"total_cores": 1},
    )
    assert result.status == "complete", result.error
    payload = result.extra
    assert payload["thermo_json"] is None
    assert _count_xyz_frames(Path(payload["conformers_xyz"])) == 2
    assert _count_xyz_frames(Path(payload["best_conformer"])) == 1

    energies = Path(payload["conformers_energies"]).read_text(encoding="utf-8").splitlines()
    assert float(energies[0].split()[0]) == pytest.approx(0.0, abs=1e-6)

    evidence = payload["evidence"]
    ensemble = evidence["conformer_ensemble"]
    assert ensemble["retention_rule"] == "electronic_energy_only"
    assert ensemble["energy_basis"] == "gfn2_electronic"
    assert ensemble["selection_basis"] == "E_GFN2_electronic"
    assert ensemble["energy_method"] == "GFN2-xTB"
    assert ensemble["n_conformers"] == 2
    assert ensemble["thermo_scope_actual"] is None
    assert evidence["thermo_status"] == "skipped"
    assert evidence["thermochemistry"]["enabled"] is False
    assert evidence["energy_source"].startswith("GFN2-xTB optimized electronic energy")

    # best_conformer must be the *lowest* GFN2 energy frame (conf_0000).
    best_first = Path(payload["best_conformer"]).read_text(encoding="utf-8").splitlines()
    assert "E=-100.0000000000" in best_first[1]
    log = Path(payload["log"]).read_text(encoding="utf-8")
    assert "retention_rule: electronic_energy_only" in log
    assert "thermo: skipped" in log


def test_free_energy_caliber_still_requires_thermochemistry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _raw_workspace(tmp_path)
    options = _electronic_options()
    options["retention_rule"] = "free_energy_only"
    result = qc_jobs.run_conformer_search(
        species={"mapped_smiles": TARGET},
        raw_ensemble=raw,
        obligation={"obligation_id": "ob_cpu"},
        options=options,
        directory=tmp_path / "cpu",
        config={},
        resources={},
    )
    assert result.status == "failed"
    assert result.failure_type == "thermochemistry_disabled"


def test_unknown_retention_rule_fails_loud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _raw_workspace(tmp_path)
    options = _electronic_options()
    options["retention_rule"] = "enthalpy_only"
    result = qc_jobs.run_conformer_search(
        species={"mapped_smiles": TARGET},
        raw_ensemble=raw,
        obligation={"obligation_id": "ob_cpu"},
        options=options,
        directory=tmp_path / "cpu",
        config={},
        resources={},
    )
    assert result.status == "failed"
    assert result.failure_type == "unsupported_retention_rule"
