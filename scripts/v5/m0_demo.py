#!/usr/bin/env python3
"""V5 stage-1 M0 demo: run the four-agent pipeline end to end without QC.

The demo uses the synthetic M0 fixtures in ``tests/v5_fixtures/m0`` (small
model systems), so no research data is needed.  It executes::

    P compile -> C plan -> C run --dry-run -> F extract -> T import/fit/coverage

and prints a compact report with the artifacts written under ``--out``.

Example::

    .\\.venv\\Scripts\\python.exe scripts/v5/m0_demo.py --out .v5_local/m0_demo

Real ORCA/CREST execution is *not* attempted: the C executor is the dry-run
executor, which records contract-shaped QC assets with deterministic synthetic
evidence.  Replace it with the real executor on WSL/HPC to turn M0 into M1.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from rph_core.v5 import contracts as c  # noqa: E402
from rph_core.v5.mechanism import api as papi  # noqa: E402
from rph_core.v5.planning import api as capi  # noqa: E402
from rph_features import api as fapi  # noqa: E402
from rph_ml.api import coverage_report, fit_models, import_workbook  # noqa: E402

FIXTURES = PROJECT_ROOT / "tests" / "v5_fixtures" / "m0"

HEADER = [
    "文献来源 (DOI，原始文献)",
    "反应编号",
    "底物结构SMILES",
    "产物SMILES",
    "温度（°C）",
    "溶剂",
    "浓度",
    "试剂/条件",
    "反应时间",
    "产率",
    "dr",
]

ROWS = [
    ["10.0000/v5.demo.001", 1, "C=[N+]([O-])C.C=C", "CN1OCCC1", 75, "toluene", "0.1M", "Et3N", "o.n.", "54%（2 steps）", None],
    ["10.0000/v5.demo.002", 2, "C=[N+]([O-])C.CC=C", "CN1CCC(C)O1", 80, "toluene", "0.01M", "DBU", "16.5 h", 0.41, "1:1"],
    [None, None, "C=[N+]([O-])C.CC=C", "CN1CC(C)CO1", None, None, None, None, None, 0.28, None],
    ["10.0000/v5.demo.003", 3, "C[CH]=[N+]([O-])CC[Si](C)(C)C", "CN1C(C)CCO1", 70, "THF", "0.025M", "PPTS", "12 h", 41, None],
    ["10.0000/v5.demo.004", 4, "CC(=O)CC", "CC1CC1O", 60, "DCM", "0.1M", None, "6 h", "n.r.", None],
]

ROW_IDS = ["row_001", "row_002", "row_003", "row_004", "row_005"]
PATHWAY_BY_ROW = {
    "row_001": "pw_row_001_main",
    "row_002": "pw_row_002_main",
    "row_003": "pw_row_003_competitive_b",
    "row_004": "pw_row_004_main",
}


def _build_workbook(path: Path) -> Path:
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append([])
    sheet.append(HEADER)
    for row in ROWS:
        sheet.append(row)
    sheet.merge_cells("A3:A5")
    sheet["A3"] = "10.0000/v5.demo.002"
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)
    return path


def _bundle_tables(bundle: dict[str, Any]) -> dict[str, pd.DataFrame]:
    return {name: frame for name, frame in bundle["tables"].items()}


def run(out_dir: Path, *, fixtures: Path = FIXTURES) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"out_dir": str(out_dir)}

    # --- P: chemistry definition -----------------------------------------
    graph = papi.compile_graph(
        papi.load_candidates(fixtures / "structure_candidates.v1.json"),
        papi.load_approved_edits(fixtures / "approved_edits.v1.json"),
    )
    c.validate_reaction_graph(graph)
    papi.write_graph(graph, out_dir / "p" / c.FILE_REACTION_GRAPH)
    summary["p"] = {
        "graph_id": graph["graph_id"],
        "content_hash": papi.graph_content_hash(graph),
        "species": len(graph["species"]),
        "steps": len(graph["steps"]),
        "pathways": [pathway["pathway_id"] for pathway in graph["pathways"]],
        "unresolved": graph["review"]["unresolved"],
    }

    # --- C: plan and dry-run --------------------------------------------
    profile = capi.load_profile("L2")
    obligations = capi.plan_jobs(graph, profile)
    (out_dir / "c").mkdir(parents=True, exist_ok=True)
    (out_dir / "c" / "obligations.json").write_text(
        json.dumps(obligations, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    run_result = capi.run_pending(
        obligations,
        {"max_cores": 8, "memory_gb": 16},
        out_dir=out_dir / "c" / "run",
        graph=graph,
    )
    assets = capi.read_assets(out_dir / "c" / "run" / c.FILE_QC_ASSET)
    c.validate_qc_asset(assets)
    job_types: dict[str, int] = {}
    for asset in assets["assets"]:
        job_types[asset["job_type"]] = job_types.get(asset["job_type"], 0) + 1
    summary["c"] = {
        "profile_id": profile["profile_id"],
        "level": "L2",
        "obligations": len(obligations),
        "assets": len(assets["assets"]),
        "job_type_counts": job_types,
        "dry_run": run_result["dry_run"],
    }

    # --- F: intrinsic features ------------------------------------------
    # Pass the run directory explicitly: relative file pointers in the asset
    # index resolve against ``work_dir`` (defaulting to ``Path.cwd()`` would
    # silently point every manifest at the repository root).
    bundle = fapi.extract_features(graph, assets, work_dir=out_dir / "c" / "run")
    feature_index = fapi.write_feature_bundle(bundle, out_dir / "f")
    c.validate_features_index(feature_index)
    path_table = bundle["tables"]["path"]
    barriers = path_table[path_table["feature_id"] == "F3.delta_e_barrier_kcal"]
    pairs = bundle["tables"]["pair"]
    summary["f"] = {
        "qc_calls": bundle["qc_calls"],
        "feature_version": bundle["feature_version"],
        "species_rows": len(bundle["tables"]["species"]),
        "path_rows": len(path_table),
        "pair_rows": len(pairs),
        "barrier_ok": int((barriers["status"] == "ok").sum()),
        "barrier_missing": int((barriers["status"] == "missing").sum()),
        "competition_ok": int((pairs["status"] == "ok").sum()),
    }

    # --- T: import, fit, coverage ---------------------------------------
    workbook = _build_workbook(out_dir / "t" / "synthetic_workbook.xlsx")
    imported = import_workbook(workbook, out_dir / "t" / "import")
    observations = imported["observations"].sort_values("source_row_id").reset_index(drop=True)
    observations["source_row_id"] = ROW_IDS[: len(observations)]
    observations["pathway_id"] = observations["source_row_id"].map(PATHWAY_BY_ROW)
    fit = fit_models(observations, bundle, out_dir / "t" / "fit")
    coverage = coverage_report(observations, graph, out_dir / "t" / "coverage")
    summary["t"] = {
        "observations": len(observations),
        "n_trainable": fit["n_trainable"],
        "models": {
            model_id: metrics["mae_pp"]
            for model_id, metrics in fit["metrics"]["models"].items()
        },
        "oof_rows": fit["oof_rows_by_model"],
        "coverage": coverage["source_coverage"],
        "artifacts": sorted(path.name for path in (out_dir / "t" / "fit").iterdir()),
    }

    (out_dir / "m0_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=".v5_local/m0_demo", help="output directory")
    parser.add_argument("--fixtures", default=str(FIXTURES), help="M0 fixture directory")
    args = parser.parse_args(argv)
    summary = run(Path(args.out), fixtures=Path(args.fixtures))

    print("RPH V5 stage-1 M0 demo (dry-run, no QC)")
    print(f"  out dir      : {summary['out_dir']}")
    print(f"  P graph      : {summary['p']['graph_id']} ({summary['p']['species']} species, "
          f"{summary['p']['steps']} steps, {len(summary['p']['pathways'])} pathways)")
    print(f"  P unresolved : {[item['source_row_id'] for item in summary['p']['unresolved']]}")
    print(f"  C profile    : {summary['c']['profile_id']} / {summary['c']['level']} "
          f"({summary['c']['obligations']} obligations -> {summary['c']['assets']} assets)")
    print(f"  C job types  : {summary['c']['job_type_counts']}")
    print(f"  F features   : {summary['f']['species_rows']} species / {summary['f']['path_rows']} path / "
          f"{summary['f']['pair_rows']} pair rows, qc_calls={summary['f']['qc_calls']}")
    print(f"  F barriers   : ok={summary['f']['barrier_ok']} missing={summary['f']['barrier_missing']}, "
          f"competition ok={summary['f']['competition_ok']}")
    print(f"  T trainable  : {summary['t']['n_trainable']} observations, "
          f"MAE(pp)={ {k: round(v, 2) for k, v in summary['t']['models'].items()} }")
    print(f"  T coverage   : {summary['t']['coverage']['registered_source_rows']}"
          f"/{summary['t']['coverage']['total_source_rows']} source rows")
    print(f"  summary json : {Path(summary['out_dir']) / 'm0_summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
