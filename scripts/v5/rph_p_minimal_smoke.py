#!/usr/bin/env python
"""End-to-end smoke run of the RPH-P Minimal V1.0 pipeline.

Runs the frozen Wave-0 fixtures through all six tools, checks the early
acceptance items and (optionally) projects the audited graphs into the legacy
``reaction_graph.v1`` planning format.  Engineering smoke only: it proves the
wiring, not the chemistry of any real observation.

Usage::

    .\\.venv\\Scripts\\python.exe scripts/v5/rph_p_minimal_smoke.py \\
        [--out .v5_local/rph-p-minimal/smoke] [--level L3]

Exit codes: 0 all checks passed, 3 one or more checks failed/not available.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from rph_core.v5 import contracts  # noqa: E402
from rph_core.v5.mechanism.minimal import api, compat, models  # noqa: E402

FIXTURES = REPO_ROOT / "tests" / "rph_p_fixtures"


class Checks:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def check(self, name: str, function: Callable[[], Any]) -> Any:
        try:
            detail = function()
        except Exception as exc:  # noqa: BLE001 - report every failure, never abort the smoke run
            self.rows.append({"check": name, "status": "FAIL", "detail": f"{type(exc).__name__}: {exc}"})
            return None
        self.rows.append({"check": name, "status": "PASS", "detail": _short(detail)})
        return detail

    def skip(self, name: str, reason: str) -> None:
        self.rows.append({"check": name, "status": "SKIP", "detail": reason})

    def failed(self) -> int:
        return sum(1 for row in self.rows if row["status"] == "FAIL")


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text[:300]


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def project_and_plan(graph: dict[str, Any], level: str) -> dict[str, Any]:
    from rph_core.v5.planning import api as planning

    legacy = compat.project_reaction_graph(graph)
    profile = planning.load_profile(level)
    obligations = planning.plan_jobs(legacy, profile)
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    peb_jobs = [item for item in obligations if item["job_type"] == "peb_scan"]
    return {
        "graph_id": legacy["graph_id"],
        "pathways": len(legacy["pathways"]),
        "ts_jobs": len(ts_jobs),
        "distinct_ts_keys": len({item["job_key"] for item in ts_jobs}),
        "peb_jobs": len(peb_jobs),
        "obligations": len(obligations),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=".v5_local/rph-p-minimal/smoke")
    parser.add_argument("--level", default="L3")
    args = parser.parse_args(argv)
    out_dir = (REPO_ROOT / args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    checks = Checks()
    summary: dict[str, Any] = {"out": str(out_dir), "level": args.level}

    direct_predict = load("record_direct_predict.json")
    direct_explain = load("record_direct_explain.json")
    condensation_explain = load("record_condensation_explain.json")
    runs: dict[str, dict[str, Any]] = {}

    # -- baseline contract imports -----------------------------------------
    checks.check("contract imports", lambda: f"{models.RULE_SET_VERSION}")

    def run_record(record: dict[str, Any], name: str) -> str:
        runs[name] = api.run_record(
            record, mode=record.get("mode", "predict"), out_dir=out_dir / name
        )
        return _run(runs[name])

    checks.check(
        "direct PREDICT full pipeline", lambda: run_record(direct_predict, "direct_predict")
    )
    checks.check(
        "direct EXPLAIN full pipeline", lambda: run_record(direct_explain, "direct_explain")
    )
    checks.check(
        "condensation EXPLAIN full pipeline",
        lambda: run_record(condensation_explain, "condensation_explain"),
    )

    if "direct_predict" in runs and "direct_explain" in runs:
        checks.check(
            "PREDICT/EXPLAIN enumerate the same core chemistry",
            lambda: _same_core(runs["direct_predict"], runs["direct_explain"]),
        )
        checks.check(
            "two attack paths -> two independent TS work orders",
            lambda: _plan(runs["direct_explain"], args.level),
        )
        checks.check(
            "audited graph projects for computation",
            lambda: _project(runs["direct_explain"]),
        )

    if "condensation_explain" in runs:
        checks.check(
            "in-situ condensation reaches an audited core mapping",
            lambda: _condensation(runs["condensation_explain"]),
        )

    summary["checks"] = checks.rows
    summary["failed"] = checks.failed()
    (out_dir / "smoke_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for row in checks.rows:
        print(f"[{row['status']}] {row['check']}: {row['detail']}")
    print(f"\n{len(checks.rows) - checks.failed()}/{len(checks.rows)} checks passed -> {out_dir / 'smoke_summary.json'}")
    return 0 if checks.failed() == 0 else 3


def _run(result: dict[str, Any]) -> str:
    artifacts = result["artifacts"]
    core = artifacts["core_graph"]
    completed = artifacts["completed_graph"]
    return (
        f"status={result['status']} core={core['status']} paths={len(core['pathways'])} "
        f"products={len({path['product_species_id'] for path in core['pathways']})} "
        f"steps={len(core['steps'])} valid={result['validation']['valid']} "
        f"dissipation_edges={len(artifacts['dissipation']['edges'])}"
    )


def _same_core(predict_run: dict[str, Any], explain_run: dict[str, Any]) -> str:
    predict_core = predict_run["artifacts"]["core_graph"]
    explain_core = explain_run["artifacts"]["core_graph"]
    if predict_core["core_graph_hash"] != explain_core["core_graph_hash"]:
        raise AssertionError(
            "PREDICT and EXPLAIN core graphs differ: "
            f"{predict_core['core_graph_hash']} != {explain_core['core_graph_hash']}"
        )
    if {p["path_id"] for p in predict_core["pathways"]} != {
        p["path_id"] for p in explain_core["pathways"]
    }:
        raise AssertionError("PREDICT/EXPLAIN path id sets differ")
    matches = [
        (path.get("evidence") or {}).get("match") for path in explain_core["pathways"]
    ]
    return f"core_graph_hash={predict_core['core_graph_hash'][:19]} paths={len(predict_core['pathways'])} evidence={matches}"


def _plan(explain_run: dict[str, Any], level: str) -> str:
    graph = explain_run["artifacts"]["core_graph"]
    detail = project_and_plan(graph, level)
    if detail["distinct_ts_keys"] != 2 or detail["ts_jobs"] != 2:
        raise AssertionError(f"expected 2 independent TS jobs, got {detail}")
    return json.dumps(detail, ensure_ascii=False)


def _project(explain_run: dict[str, Any]) -> str:
    graph = explain_run["artifacts"]["completed_graph"]
    legacy = compat.project_reaction_graph(graph)
    contracts.validate_reaction_graph(legacy)
    return f"legacy graph {legacy['graph_id']} paths={len(legacy['pathways'])}"


def _condensation(run: dict[str, Any]) -> str:
    artifacts = run["artifacts"]
    candidates = artifacts["species_candidates"]
    core = artifacts["core_graph"]
    role = candidates.get("role_assignments") or {}
    active = role.get("active_species") or []
    recovered = candidates.get("recovery") or {}
    fixture = load("core_graph_direct_nitrone.json")
    fixture_active = next(
        item["species_id"] for item in fixture["species"] if item["role"] == "active_species"
    )
    if fixture_active not in active:
        raise AssertionError(
            f"recovered active species {active} does not contain the fixture nitrone {fixture_active}"
        )
    if core["status"] != "READY" or not run["validation"]["valid"]:
        raise AssertionError(
            f"core status={core['status']} valid={run['validation']['valid']} "
            f"diagnostics={[d.get('code') for d in core.get('diagnostics', [])]}"
        )
    return (
        f"recovery={recovered.get('rule_id')} product={core['pathways'][0]['product_species_id']} "
        f"paths={len(core['pathways'])}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
