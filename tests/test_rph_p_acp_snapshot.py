"""Contract tests for the ``rphp.acp-snapshot.v1`` export.

The real RPH-P batch under ``.v5_local`` is a local research artifact and is not
committed, so the real-data assertions skip when it is absent.  The synthetic
tests build a valid Minimal V1.0 batch from the frozen fixtures and run without
any network or QC binaries.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from rph_core.v5 import contracts
from rph_core.v5.mechanism import cli
from rph_core.v5.mechanism.minimal import acp_snapshot
from rph_core.v5.mechanism.minimal import api as minimal_api

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"
REAL_BATCH = REPO_ROOT / ".v5_local" / "rph-p-minimal" / "real_batch"
REAL_GEOMETRIES = (
    REPO_ROOT / ".v5_local" / "rph-p-minimal" / "reverify-0689c7c-23b1" / "geometry_check"
)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

STATUSES = {"READY", "REVIEW_REQUIRED", "UNSUPPORTED"}
ROLES = {"reactant", "product", "intermediate", "observed_product"}
COMPARISONS = {"match", "connectivity", "mismatch", "unknown"}


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_explain_batch(batch: Path, records: list[dict]) -> None:
    """Materialise a real ``rph-p run --mode explain`` batch from records."""

    batch.mkdir(parents=True, exist_ok=True)
    rows = []
    for record in records:
        record_id = str(record["record_id"])
        result = minimal_api.run_record(record, mode="explain", out_dir=batch / record_id)
        rows.append({"record_id": record_id, "status": result["status"], "paths": 0})
    (batch / "run_summary.json").write_text(
        json.dumps(
            {
                "command": "run",
                "mode": "explain",
                "records": len(rows),
                "ready": sum(1 for row in rows if row["status"] == "READY"),
                "failures": sum(1 for row in rows if row["status"] != "READY"),
                "output": str(batch),
                "rows": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _reactant_species(batch: Path, record_id: str) -> list[str]:
    core = json.loads((batch / record_id / "core_graph.json").read_text(encoding="utf-8"))
    ids: list[str] = []
    for step in core.get("steps") or []:
        for species_id in step.get("reactants") or []:
            if species_id not in ids:
                ids.append(species_id)
    return ids


def _write_geometry(root: Path, record_id: str, species_id: str) -> Path:
    path = root / record_id / "work" / "geometry" / "species" / species_id / "start.xyz"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("1\nsynthetic initial guess\nH 0.000000 0.000000 0.000000\n", encoding="utf-8")
    return path


def _write_broken_batch(root: Path, *, record_id: str = "broken_001", summary_record_id: str | None = None) -> Path:
    """A batch whose only record has an inspection artifact and no core graph."""

    root.mkdir(parents=True, exist_ok=True)
    record_dir = root / record_id
    record_dir.mkdir(parents=True, exist_ok=True)
    (record_dir / "inspection.json").write_text(
        json.dumps(
            {
                "schema_version": "rph_p_inspection.v1",
                "record_id": record_id,
                "mode": "explain",
                "status": "UNSUPPORTED",
                "diagnostics": [
                    {
                        "code": "NO_COMPATIBLE_RULE",
                        "severity": "error",
                        "message": "no registered transform rule matches",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / "run_summary.json").write_text(
        json.dumps(
            {
                "command": "run",
                "mode": "explain",
                "records": 1,
                "rows": [{"record_id": summary_record_id or record_id, "status": "UNSUPPORTED"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return root


def _iter_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


# ---------------------------------------------------------------------------
# synthetic batch: schema, observations, geometry pointers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def synthetic_snapshot(tmp_path_factory) -> dict:
    base = tmp_path_factory.mktemp("acp_synthetic")
    batch = base / "batch"
    record_a = _load_fixture("record_direct_explain.json")
    record_a["record_id"] = "synth_explain_a"
    record_b = _load_fixture("record_direct_explain.json")
    record_b["record_id"] = "synth_explain_b"
    # Same connectivity, different ring stereo: must stay a distinct identity and
    # must only be related to the generated product through ``comparison``.
    record_b["observed"]["product_smiles"] = "CN1OCC[C@H]1c1ccccc1"
    _run_explain_batch(batch, [record_a, record_b])

    reactants = _reactant_species(batch, "synth_explain_a")
    assert reactants, "the direct fixture must enumerate a reactant"
    geometry_root = base / "geometry_check"
    _write_geometry(geometry_root, "synth_explain_a", reactants[0])

    out = base / "snapshot"
    snapshot = acp_snapshot.export_snapshot(
        batch, out, geometry_root=geometry_root
    )
    return {"snapshot": snapshot, "out": out, "batch": batch, "geometry_root": geometry_root, "reactant": reactants[0]}


def test_synthetic_snapshot_is_contract_shaped(synthetic_snapshot) -> None:
    snapshot = synthetic_snapshot["snapshot"]
    assert snapshot["schema"] == "rphp.acp-snapshot.v1"
    assert snapshot["generator"]["name"] == "rph-p"
    assert snapshot["source"]["mode"] == "explain"
    assert snapshot["batch"]["records"] == 2
    assert snapshot["batch"]["systems"] == 1
    system = snapshot["systems"][0]
    assert system["status"] == "READY"
    assert system["records"] == ["synth_explain_a", "synth_explain_b"]
    assert system["system_id"] == "synth_explain_a"
    assert system["dft"] == {"status": "not_connected", "label": "DFT 结果尚未接入"}
    assert system["reference_state"]["hash"]
    assert system["paths"], "READY system must expose enumerated pathways"
    assert all(path["status"] in STATUSES for path in system["paths"])


def test_synthetic_observed_product_never_merged(synthetic_snapshot) -> None:
    snapshot = synthetic_snapshot["snapshot"]
    system = snapshot["systems"][0]
    observed = [item for item in system["species"] if item["role"] == "observed_product"]
    products = [item for item in system["species"] if item["role"] == "product"]
    assert products, "a READY system has a generated product"
    assert len(system["observations"]) == 2, "each explain record keeps its own observation"
    # Record A's observation matches the generated product identity, so it shares
    # that product sphere; record B is a connectivity-only stereoisomer and must
    # remain a separate observed_product species.
    assert len(observed) == 1
    observed_ids = {item["id"] for item in observed}
    assert observed_ids.isdisjoint({item["id"] for item in products})
    comparisons = [observation["comparison"] for observation in system["observations"]]
    assert "connectivity" in comparisons
    assert "match" in comparisons
    for observation in system["observations"]:
        assert observation["comparison"] in COMPARISONS
        assert observation["product_species_refs"][0] in {
            item["id"] for item in system["species"]
        }


def test_synthetic_initial_guess_is_geometry_not_conformer(synthetic_snapshot) -> None:
    snapshot = synthetic_snapshot["snapshot"]
    out = synthetic_snapshot["out"]
    system = snapshot["systems"][0]
    geometries = system["geometries"]
    assert len(geometries) == 1
    geometry = geometries[0]
    assert geometry["kind"] == "initial_guess"
    assert geometry["owner"] in {item["id"] for item in system["species"]}
    assert geometry["conformer_id"] is None
    assert geometry["status"] == "available"
    copied = out / geometry["xyz_file"]
    assert copied.is_file()
    assert _sha256(copied) == geometry["geometry_sha256"]
    assert geometry["geometry_sha256"] in snapshot["source"]["digests"].values()
    for species in system["species"]:
        assert species["metadata"]["key_conformers"] == []
        assert species["metadata"]["conformer_status"] == "not_registered"
        assert species["metadata"]["dft"]["status"] == "not_connected"
    owner = next(species for species in system["species"] if species["id"] == geometry["owner"])
    assert owner["metadata"]["initial_guess_geometries"] == [
        {
            "geometry_ref": geometry["xyz_file"],
            "label": "初猜几何",
            "source": "RPH-P initial_guess",
            "status": "available",
        }
    ]


def test_synthetic_snapshot_has_no_rendering_assets(synthetic_snapshot) -> None:
    out = synthetic_snapshot["out"]
    suffixes = {path.suffix.lower() for path in _iter_files(out)}
    assert suffixes <= {".json", ".xyz"}, suffixes


def test_export_is_atomic_and_repeatable(synthetic_snapshot) -> None:
    out = synthetic_snapshot["out"]
    first = (out / "snapshot.json").read_bytes()
    snapshot = acp_snapshot.export_snapshot(
        synthetic_snapshot["batch"], out, geometry_root=synthetic_snapshot["geometry_root"]
    )
    second = (out / "snapshot.json").read_bytes()
    assert json.loads(first)["systems"] == json.loads(second)["systems"]
    assert not list(out.glob("*.tmp"))
    assert snapshot["batch"]["records"] == 2


# ---------------------------------------------------------------------------
# tolerant / defensive behaviour
# ---------------------------------------------------------------------------


def test_unreadable_record_fields_become_empty(tmp_path) -> None:
    batch = _write_broken_batch(tmp_path / "batch")
    out = tmp_path / "out"
    snapshot = acp_snapshot.export_snapshot(batch, out)
    assert snapshot["batch"] == {"records": 1, "systems": 1, "families": {"unknown": 1}}
    system = snapshot["systems"][0]
    assert system["status"] == "UNSUPPORTED"
    assert system["species"] == []
    assert system["steps"] == []
    assert system["paths"] == []
    assert system["observations"] == []
    assert system["geometries"] == []
    assert system["denominators"] == []
    assert system["reference_state"] == {"hash": None, "label": None}
    assert [(item["code"], item["severity"], item["record"]) for item in system["diagnostics"]] == [
        ("NO_COMPATIBLE_RULE", "error", "broken_001")
    ]


def test_unsafe_record_id_is_rejected(tmp_path) -> None:
    batch = _write_broken_batch(tmp_path / "batch", summary_record_id="../escape")
    with pytest.raises(ValueError, match="unsafe record id"):
        acp_snapshot.export_snapshot(batch, tmp_path / "out")


def test_output_inside_source_is_rejected(tmp_path) -> None:
    batch = _write_broken_batch(tmp_path / "batch")
    with pytest.raises(ValueError, match="must not be inside"):
        acp_snapshot.export_snapshot(batch, batch / "snapshot")
    geometry_root = tmp_path / "geometry_root"
    geometry_root.mkdir()
    with pytest.raises(ValueError, match="must not be inside"):
        acp_snapshot.export_snapshot(batch, geometry_root / "nested", geometry_root=geometry_root)


def test_wrong_batch_mode_is_rejected(tmp_path) -> None:
    batch = _write_broken_batch(tmp_path / "batch")
    summary = json.loads((batch / "run_summary.json").read_text(encoding="utf-8"))
    summary["mode"] = "predict"
    (batch / "run_summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="expected an explain batch"):
        acp_snapshot.export_snapshot(batch, tmp_path / "out")


def test_missing_batch_is_rejected(tmp_path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        acp_snapshot.export_snapshot(tmp_path / "missing", tmp_path / "out")


def test_cli_export_acp_exit_codes(tmp_path, capsys) -> None:
    batch = _write_broken_batch(tmp_path / "batch")
    out = tmp_path / "out"
    assert cli.main(["export-acp", "--batch", str(batch), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "1 records -> 1 systems" in printed
    assert (out / "snapshot.json").is_file()
    assert cli.main(["export-acp", "--batch", str(tmp_path / "missing"), "--out", str(out)]) == 2


def test_cli_help_lists_export_acp() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        ["export-acp", "--batch", "batch", "--predict-batch", "predict", "--out", "out"]
    )
    assert args.batch == Path("batch")
    assert args.predict_batch == Path("predict")
    assert args.out == Path("out")
    assert args.handler is not None


# ---------------------------------------------------------------------------
# real .v5_local batch (31 records -> 30 systems)
# ---------------------------------------------------------------------------


requires_real_batch = pytest.mark.skipif(
    not REAL_BATCH.is_dir(),
    reason="real .v5_local RPH-P batch is a local research artifact and is absent",
)


@pytest.fixture(scope="module")
def real_snapshot(tmp_path_factory):
    out = tmp_path_factory.mktemp("acp_real")
    geometry_root = REAL_GEOMETRIES if REAL_GEOMETRIES.is_dir() else None
    snapshot = acp_snapshot.export_snapshot(REAL_BATCH, out, geometry_root=geometry_root)
    return {"snapshot": snapshot, "out": out, "geometry_root": geometry_root}


@requires_real_batch
def test_real_batch_records_and_systems(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    assert snapshot["batch"]["records"] == 31
    assert snapshot["batch"]["systems"] == 30
    assert snapshot["batch"]["families"] == {"nitrone": 18, "oxyallyl_4_3": 12}
    statuses = [system["status"] for system in snapshot["systems"]]
    assert statuses.count("READY") == 10
    assert statuses.count("REVIEW_REQUIRED") == 1
    assert statuses.count("UNSUPPORTED") == 19
    assert snapshot["source"]["batch_dir"].endswith("real_batch")
    assert snapshot["source"]["mode"] == "explain"
    assert len(snapshot["source"]["digests"]) > 150
    assert snapshot["source"]["digests"]["run_summary.json"] == _sha256(REAL_BATCH / "run_summary.json")
    assert all(len(digest) == 64 for digest in snapshot["source"]["digests"].values())


@requires_real_batch
def test_real_batch_schema_and_no_rendering(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    out = real_snapshot["out"]
    required_system = {
        "system_id",
        "records",
        "family",
        "status",
        "reference_state",
        "species",
        "steps",
        "paths",
        "observations",
        "geometries",
        "dft",
        "diagnostics",
        "denominators",
    }
    required_species = {
        "id",
        "role",
        "name",
        "smiles",
        "canonical_isomeric_smiles",
        "formula",
        "charge",
        "multiplicity",
        "identity_kind",
        "metadata",
    }
    for system in snapshot["systems"]:
        assert required_system <= set(system)
        assert system["status"] in STATUSES
        assert system["family"] in {"nitrone", "oxyallyl_4_3"}
        assert system["dft"] == {"status": "not_connected", "label": "DFT 结果尚未接入"}
        for species in system["species"]:
            assert required_species <= set(species)
            assert species["role"] in ROLES
            assert species["identity_kind"] == "molecule_identity"
            assert species["canonical_isomeric_smiles"]
            assert species["metadata"]["key_conformers"] == []
            assert species["metadata"]["conformer_status"] == "not_registered"
    suffixes = {path.suffix.lower() for path in _iter_files(out)}
    assert suffixes <= {".json", ".xyz"}, suffixes
    assert not any(path.suffix.lower() in {".html", ".svg", ".png"} for path in _iter_files(out))


@requires_real_batch
def test_real_nitrone_031_mismatch_and_minus_two_hydrogen(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    system = next(item for item in snapshot["systems"] if item["system_id"] == "real_nitrone_031")
    assert system["status"] == "REVIEW_REQUIRED"
    assert system["records"] == ["real_nitrone_031"]
    diagnostics = {(item["code"], item["severity"]) for item in system["diagnostics"]}
    assert ("PRODUCT_MISMATCH", "warning") in diagnostics
    assert ("ELEMENT_DIFFERENCE", "error") in diagnostics
    assert all(item["record"] == "real_nitrone_031" for item in system["diagnostics"])
    assert all(item["pointer"] for item in system["diagnostics"])
    observed = next(item for item in system["species"] if item["role"] == "observed_product")
    products = [item for item in system["species"] if item["role"] == "product"]
    assert observed["formula"] == "C17H26BrNO3S2"
    assert products and all(item["formula"] == "C17H28BrNO3S2" for item in products)
    assert system["observations"][0]["comparison"] == "mismatch"


@requires_real_batch
def test_real_032_033_share_one_system_with_denominator_conflict(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    shared = [item for item in snapshot["systems"] if "real_nitrone_033" in item["records"]]
    assert len(shared) == 1
    system = shared[0]
    assert system["records"] == ["real_nitrone_032", "real_nitrone_033"]
    denominator = next(item for item in system["denominators"] if item["id"] == "den_7ebe89af7bc0")
    assert denominator["conflict"] is True
    assert len(denominator["members"]) == 4
    assert set(denominator["members"]) <= {path["id"] for path in system["paths"]}
    assert len(system["observations"]) == 2
    observed = [item for item in system["species"] if item["role"] == "observed_product"]
    assert len(observed) == 2
    assert len({item["canonical_isomeric_smiles"] for item in observed}) == 2


@requires_real_batch
def test_real_oxyallyl_001_has_no_fabricated_reaction_edges(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    system = next(item for item in snapshot["systems"] if item["system_id"] == "real_oxyallyl_001")
    assert system["status"] == "UNSUPPORTED"
    assert system["steps"] == []
    assert system["paths"] == []
    assert system["family"] == "oxyallyl_4_3"
    assert {item["role"] for item in system["species"]} <= {"reactant", "observed_product"}
    assert system["observations"][0]["comparison"] == "unknown"
    assert system["diagnostics"]


@requires_real_batch
def test_real_identity_boundary_keeps_stereoisomers_apart(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    system = next(item for item in snapshot["systems"] if item["system_id"] == "real_nitrone_001")
    observed = next(item for item in system["species"] if item["role"] == "observed_product")
    product = next(item for item in system["species"] if item["role"] == "product")
    assert observed["id"] != product["id"]
    assert observed["canonical_isomeric_smiles"] != product["canonical_isomeric_smiles"]
    assert observed["formula"] == product["formula"]
    assert system["observations"][0]["comparison"] == "connectivity"
    assert system["observations"][0]["product_species_refs"] == [observed["id"]]


@requires_real_batch
def test_real_initial_guess_geometries_are_not_conformers(real_snapshot) -> None:
    snapshot = real_snapshot["snapshot"]
    geometry_root = real_snapshot["geometry_root"]
    geometries = [geometry for system in snapshot["systems"] for geometry in system["geometries"]]
    if geometry_root is None:
        assert geometries == []
        return
    assert len(geometries) == 11
    for geometry in geometries:
        assert geometry["kind"] == "initial_guess"
        assert geometry["conformer_id"] is None
        assert geometry["evidence_kind"] == "real"
        copied = real_snapshot["out"] / geometry["xyz_file"]
        assert copied.is_file()
        assert _sha256(copied) == geometry["geometry_sha256"]
        record = geometry["provenance"]["record"]
        source = (
            geometry_root
            / record
            / "work"
            / "geometry"
            / "species"
            / geometry["owner"]
            / "start.xyz"
        )
        assert source.is_file()
        assert _sha256(source) == geometry["geometry_sha256"]
    for system in snapshot["systems"]:
        for species in system["species"]:
            assert species["metadata"]["key_conformers"] == []
            for reference in species["metadata"]["initial_guess_geometries"]:
                assert reference["geometry_ref"].startswith("geometries/")
                assert reference["label"] == "初猜几何"

