"""Recompute-epoch and asset-supersede contract tests.

Pins the P4b semantics that the review flagged as missing:

* ``--recompute`` bumps a ledger epoch and salts only the selected layer's
  job key (plus its dependents, through the dependency-key fold);
* a second attempt in the same run directory retires the older ``done`` asset
  instead of letting F2 read two ensembles.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from rph_core.v5 import contracts
from rph_core.v5.planning import api
from rph_core.v5.planning import cli as cli_module

from test_v5_planning import _graph, _profile


def _keys(obligations: list[dict[str, object]]) -> dict[tuple[str, str], str]:
    return {
        (str(item["job_type"]), str(item["species_id"])): str(item["job_key"])
        for item in obligations
    }


def test_recompute_generate_rekeys_generation_and_dependents() -> None:
    graph = _graph()
    profile = _profile("L4")
    base = _keys(api.plan_jobs(graph, profile))
    bumped = _keys(
        api.plan_jobs(graph, profile, recompute="generate", recompute_epoch=1)
    )
    changed = {key for key in base if base[key] != bumped[key]}
    assert ("conformer_generate", "sp_active") in changed
    assert ("conformer_generate", "sp_product") in changed
    # Downstream jobs follow the provenance chain.
    assert ("conformer_search", "sp_active") in changed
    assert ("single_point", "sp_active") in changed


def test_recompute_search_leaves_generation_keys_untouched() -> None:
    graph = _graph()
    profile = _profile("L4")
    base = _keys(api.plan_jobs(graph, profile))
    bumped = _keys(
        api.plan_jobs(graph, profile, recompute="search", recompute_epoch=1)
    )
    for species_id in ("sp_active", "sp_product"):
        assert bumped[("conformer_generate", species_id)] == base[
            ("conformer_generate", species_id)
        ]
        assert bumped[("conformer_search", species_id)] != base[
            ("conformer_search", species_id)
        ]


def test_plan_recompute_bumps_epoch_in_ledger(tmp_path: Path) -> None:
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(_graph()), encoding="utf-8")
    out_dir = tmp_path / "plan"

    assert (
        cli_module.main(
            [
                "plan",
                "--graph",
                str(graph_path),
                "--level",
                "L4",
                "--out",
                str(out_dir),
                "--recompute",
                "generate",
            ]
        )
        == 0
    )
    ledger = out_dir / contracts.FILE_JOB_STORE
    with sqlite3.connect(ledger) as connection:
        row = connection.execute(
            "SELECT value FROM meta WHERE key = 'recompute_epoch:generate'"
        ).fetchone()
    assert row is not None and row[0] == "1"

    assert (
        cli_module.main(
            [
                "plan",
                "--graph",
                str(graph_path),
                "--level",
                "L4",
                "--out",
                str(out_dir),
                "--recompute",
                "search",
            ]
        )
        == 0
    )
    with sqlite3.connect(ledger) as connection:
        row = connection.execute(
            "SELECT value FROM meta WHERE key = 'recompute_epoch:search'"
        ).fetchone()
        generate_row = connection.execute(
            "SELECT value FROM meta WHERE key = 'recompute_epoch:generate'"
        ).fetchone()
    assert row is not None and row[0] == "1"
    # The generate epoch must survive the second, different-scope plan.
    assert generate_row is not None and generate_row[0] == "1"

    payload = json.loads((out_dir / "obligations.json").read_text(encoding="utf-8"))
    keys = {
        item["job_type"]: item["job_key"] for item in payload["obligations"]
    }
    first_payload = {
        "schema_version": payload["schema_version"],
        "graph_id": payload["graph_id"],
        "level": payload["level"],
        "profile_id": payload["profile_id"],
        "obligations": payload["obligations"],
    }
    assert first_payload["obligations"]
    assert keys["conformer_generate"]


def test_second_attempt_supersedes_older_done_asset(tmp_path: Path) -> None:
    graph = _graph()
    out_dir = tmp_path / "run"
    first = api.plan_jobs(graph, _profile("L4"))
    api.run_pending(first, {}, out_dir=out_dir, graph=graph, executor={"kind": "dry_run"})

    # Force a new CPU job key by changing a spec value; the GPU key is stable.
    changed_profile = _profile("L4")
    changed_profile["jobs"]["conformer_search"]["energy_window_kcal"] = 6.5
    second = api.plan_jobs(graph, changed_profile)
    api.run_pending(second, {}, out_dir=out_dir, graph=graph, executor={"kind": "dry_run"})

    assets = api.read_assets(out_dir / contracts.FILE_QC_ASSET)["assets"]
    search_done = [
        asset
        for asset in assets
        if asset["job_type"] == "conformer_search" and asset["status"] == "done"
    ]
    search_superseded = [
        asset
        for asset in assets
        if asset["job_type"] == "conformer_search"
        and asset["status"] == "superseded"
    ]
    assert len(search_done) == 2  # active species + product
    assert len(search_superseded) == 2
    assert all(
        asset["evidence"].get("superseded_by") for asset in search_superseded
    )
    # The old ensemble must never stay readable to F2.
    assert api.validate_assets(
        api.read_assets(out_dir / contracts.FILE_QC_ASSET), graph
    )["ok"] is True


def test_sequential_scope_recompute_keeps_generate_keys_stable() -> None:
    """GPU node plans first, CPU node plans later; the GPU keys must not move."""

    graph = _graph()
    profile = _profile("L4")
    generate_plan = api.plan_jobs(
        graph, profile, recompute_epochs={"generate": 1}
    )
    generate_keys = {
        (item["job_type"], item["species_id"]): item["job_key"]
        for item in generate_plan
    }
    both_plan = api.plan_jobs(
        graph, profile, recompute_epochs={"generate": 1, "search": 1}
    )
    both_keys = {
        (item["job_type"], item["species_id"]): item["job_key"]
        for item in both_plan
    }
    for species_id in ("sp_active", "sp_product"):
        assert both_keys[("conformer_generate", species_id)] == generate_keys[
            ("conformer_generate", species_id)
        ]
        assert both_keys[("conformer_search", species_id)] != generate_keys[
            ("conformer_search", species_id)
        ]


def test_job_store_journal_mode_is_configurable(tmp_path: Path) -> None:
    from rph_core.v5.planning.store import JobStore

    store = JobStore(tmp_path / "job_state.sqlite", journal_mode="DELETE")
    store.connect()
    try:
        row = store.connection.execute("PRAGMA journal_mode").fetchone()
        assert str(row[0]).lower() == "delete"
    finally:
        store.close()


def test_plain_plan_after_recompute_keeps_bumped_job_keys(tmp_path: Path) -> None:
    """A later plain ``plan`` must not silently un-salt the recompute epoch."""

    graph = _graph()
    base = _keys(api.plan_jobs(graph, _profile("L4")))
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(graph), encoding="utf-8")
    out_dir = tmp_path / "plan"

    assert (
        cli_module.main(
            [
                "plan",
                "--graph",
                str(graph_path),
                "--level",
                "L4",
                "--out",
                str(out_dir),
                "--recompute",
                "generate",
            ]
        )
        == 0
    )
    bumped_payload = json.loads((out_dir / "obligations.json").read_text(encoding="utf-8"))
    bumped = {
        (item["job_type"], item["species_id"]): item["job_key"]
        for item in bumped_payload["obligations"]
    }
    assert bumped[("conformer_generate", "sp_active")] != base[
        ("conformer_generate", "sp_active")
    ]

    assert (
        cli_module.main(
            [
                "plan",
                "--graph",
                str(graph_path),
                "--level",
                "L4",
                "--out",
                str(out_dir),
            ]
        )
        == 0
    )
    plain_payload = json.loads((out_dir / "obligations.json").read_text(encoding="utf-8"))
    plain = {
        (item["job_type"], item["species_id"]): item["job_key"]
        for item in plain_payload["obligations"]
    }
    assert plain == bumped


def test_gpu_job_key_changes_when_checkpoint_or_generation_config_changes(
    tmp_path: Path,
) -> None:
    """Paths alone are not identity; in-place checkpoint edits must re-key."""

    from test_v5_planning import _graph, load_config

    checkpoint = tmp_path / "avgflow_64m.pkl"
    checkpoint.write_bytes(b"checkpoint-a")
    generation = tmp_path / "gen.yaml"
    generation.write_text("n_steps: 100\n", encoding="utf-8")
    config = load_config()
    # The checkpoint only enters the job identity when the L4 generator is the
    # AvgFlow engine; the production default is CREST GFN-FF.
    config["v5"]["levels"]["L4"]["jobs"]["conformer_generate"]["engine"] = "avgflow"
    config["v5"]["avgflow"]["checkpoint"] = str(checkpoint)
    config["v5"]["avgflow"]["generation_config"] = str(generation)

    first_profile = api.load_profile("L4", config=config)
    first = _keys(api.plan_jobs(_graph(), first_profile))

    checkpoint.write_bytes(b"checkpoint-b")
    second_profile = api.load_profile("L4", config=config)
    second = _keys(api.plan_jobs(_graph(), second_profile))
    assert first[("conformer_generate", "sp_active")] != second[
        ("conformer_generate", "sp_active")
    ]

    generation.write_text("n_steps: 101\n", encoding="utf-8")
    third_profile = api.load_profile("L4", config=config)
    third = _keys(api.plan_jobs(_graph(), third_profile))
    assert second[("conformer_generate", "sp_active")] != third[
        ("conformer_generate", "sp_active")
    ]
