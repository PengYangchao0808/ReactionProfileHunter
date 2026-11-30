from pathlib import Path

import pytest

pytest.importorskip("rdkit")

from rph_core.steps.mechanism_classifier.s0_record import load_s0_reaction_record
from rph_core import v4_orchestrator


REPO_ROOT = Path(__file__).resolve().parents[1]
DATASET = REPO_ROOT / "data" / "reaxys_cleaned.csv"


def test_reaxys_record_maps_forming_bonds_to_product_heavy_atom_indices():
    record = load_s0_reaction_record(DATASET, "1")

    assert record.reaction_type == "4+3"
    assert record.mapped_forming_bonds == ((5, 11), (7, 8))
    assert record.forming_bonds == ((2, 14), (18, 17))


def test_rx2_uses_exact_mapped_geometry_order_for_c7_c8_bond():
    record = load_s0_reaction_record(DATASET, "2")

    assert record.mapped_forming_bonds == ((1, 11), (3, 8))
    assert record.forming_bonds == ((2, 3), (7, 6))
    # The second pair is CYLView C8-C7 (1-based), never C7-C22.
    assert tuple(index + 1 for index in record.forming_bonds[1]) == (8, 7)
    assert record.mapping_trusted is True


def test_csv_cli_passes_authoritative_s0_record_to_orchestrator(monkeypatch, tmp_path):
    captured = {}

    class FakeOrchestrator:
        def __init__(self, config_path, color=False, ui_mode=None):
            captured["config"] = config_path
            captured["color"] = color
            captured["ui_mode"] = ui_mode

        def run(self, s0_record, work_dir, stop_after):
            captured.update(
                product_smiles=s0_record.product_smiles,
                work_dir=work_dir,
                reaction_type=s0_record.reaction_type,
                stop_after=stop_after,
                s0_record=s0_record,
            )

    monkeypatch.setattr(v4_orchestrator, "V4Orchestrator", FakeOrchestrator)
    assert v4_orchestrator.main([
        "--csv", str(DATASET),
        "--rx-id", "1",
        "--output", str(tmp_path / "run"),
        "--stop-after", "s3",
    ]) == 0

    assert captured["reaction_type"] == "4+3"
    assert captured["stop_after"] == "s3"
    assert captured["s0_record"].forming_bonds == ((2, 14), (18, 17))


def test_record_driven_s0_is_written_before_s1_and_preserved_at_s1_stop(monkeypatch, tmp_path):
    record = load_s0_reaction_record(DATASET, "1")

    class FakeCensoLiteEngine:
        def __init__(self, _config, stage_dir, _molecule_name):
            self.stage_dir = stage_dir

        def run(self, _smiles):
            product_dir = self.stage_dir / "product"
            candidate_dir = product_dir / "candidates"
            candidate_dir.mkdir(parents=True)
            xyz = candidate_dir / "conf_0001.xyz"
            xyz.write_text("1\nfixture\nH 0.0 0.0 0.0\n", encoding="utf-8")
            manifest = product_dir / "manifest.json"
            manifest.write_text(
                '{"selected": "product_conf_0001", "candidates": '
                '[{"id": "product_conf_0001", "xyz": "product/candidates/conf_0001.xyz"}]}',
                encoding="utf-8",
            )
            return {"manifest": manifest, "selected_xyz": xyz, "data": __import__("json").loads(manifest.read_text())}

    monkeypatch.setattr(v4_orchestrator, "CensoLiteEngine", FakeCensoLiteEngine)
    orchestrator = object.__new__(v4_orchestrator.V4Orchestrator)
    orchestrator.config = {"step1": {"protocol": "censo_lite"}}
    # Mirror the attributes V4Orchestrator.__init__ normally sets; this test
    # builds a bare instance with object.__new__ to avoid loading the full
    # defaults.yaml and constructing the UI/reporting stack.
    orchestrator.color = False
    orchestrator.ui_mode = None
    orchestrator.resume_policy = "strict"
    orchestrator.start_from = None
    orchestrator.recompute_from = None
    orchestrator.refresh_stages = set()
    orchestrator.rerun_failed_s3 = False
    orchestrator.rescue_only = False
    orchestrator.s3_structure_ids = ()
    orchestrator.run_id = None

    result = orchestrator.run(
        record,
        tmp_path / "run",
        stop_after="s1",
    )

    s0 = __import__("json").loads((tmp_path / "run" / "S0_Mechanism" / "mechanism.json").read_text())
    assert s0["source"] == "trusted_reaction_record"
    assert s0["forming_bonds"] == [[2, 14], [18, 17]]
    assert "s0_manifest" in result
    assert result["completed_through"] == "s1"
