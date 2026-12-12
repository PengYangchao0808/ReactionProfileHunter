"""ComputePort v1 (runbook T06): protocol, happy paths and idempotency.

The six compute commands (``capabilities`` / ``status`` / ``collect`` /
``submit`` / ``resume`` / ``cancel``) are exercised in-process through the one
public function the CLI and the HTTP route share
(:func:`rph_service.compute_port.handle`) and through ``rph_service.compute_cli.main``.

No real QC: every run is RPH-C's deterministic dry run on the synthetic
fixture graph (``tests/v5_fixtures/planning/synthetic_graph.json``) inside a
``tmp_path`` data root.  Negative cases and exit classes 1-5 live in
``test_rph_service_compute_port_negative.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from rph_service import compute_port
from rph_service.application import CommandRequest, ServiceRuntime, execute_command
from rph_service.config import ServiceConfig
from rph_service.compute_cli import main
from rph_service.compute_port import ComputePortError
from rph_service.identity import Actor
from rph_service.util import payload_digest

AGENT = Actor(actor_id="agent", kind="agent", credential_id="cred-agent", display_name="Agent")
REPO_ROOT = Path(__file__).resolve().parents[1]
GRAPH_FIXTURE = REPO_ROOT / "tests" / "v5_fixtures" / "planning" / "synthetic_graph.json"

#: Three obligations in the fixture graph: the fastest capability that still
#: exercises the whole dry-run path.
#:
#: Merged semantics (V5.1 chain): the RPH-C runner gates every obligation on its
#: ``depends_on`` seed, while a ComputePort submit only carries the obligations
#: of the requested job type.  A capability whose seed lives in another
#: capability can therefore never dispatch (L2 ``ts_opt`` waits on
#: ``peb_scan``), so the fixture uses L1 ``ts_opt``: it has the same three
#: ``ts_opt`` obligations with no cross-job dependency.  The level expectations
#: below follow it (L1).
CAP = "qc.ts_opt@L1"
CAP_OBLIGATIONS = 3


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _graph() -> dict:
    return json.loads(GRAPH_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


def call(runtime: ServiceRuntime, command: str, payload: dict | None = None, request_id: str | None = None, **kwargs) -> dict:
    document: dict = {"command": command}
    if request_id is not None:
        document["request_id"] = request_id
    if payload is not None:
        document["payload"] = payload
    return compute_port.handle(runtime, document, actor=AGENT, **kwargs)


def submit_payload(**extra) -> dict:
    payload = {"capability_id": CAP, "execution_mode": "dry_run", "graph": _graph()}
    payload.update(extra)
    return payload


def submit(runtime: ServiceRuntime, request_id: str, **extra) -> dict:
    return call(runtime, "submit", submit_payload(**extra), request_id=request_id, wait_seconds=60)


def ok(envelope: dict) -> dict:
    assert envelope["ok"] is True, envelope
    assert envelope["exit_code"] == 0, envelope
    assert envelope["error"] is None, envelope
    return envelope["data"]


def run_dir_of(runtime: ServiceRuntime, outcome: dict) -> Path:
    """Run directory of a submit envelope *or* of its ``data`` document."""

    data = outcome["data"] if "data" in outcome else outcome
    relative = data["run"]["run_dir"]
    return runtime.config.data_root / relative


def attempts_of(run_dir: Path) -> list[tuple]:
    connection = sqlite3.connect(str(run_dir / "job_state.sqlite"))
    try:
        return connection.execute(
            "SELECT job_key, attempt_no, status FROM job_attempts ORDER BY attempt_id"
        ).fetchall()
    finally:
        connection.close()


def load_assets(run_dir: Path) -> dict:
    return json.loads((run_dir / "qc_asset.v1.json").read_text(encoding="utf-8"))


def save_assets(run_dir: Path, payload: dict) -> None:
    (run_dir / "qc_asset.v1.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def operations_of(runtime: ServiceRuntime, run_id: str) -> list[dict]:
    return runtime.db.query_all(
        "SELECT command_id, command_type, status, idempotency_key FROM operations"
        " WHERE aggregate_type = 'run' AND aggregate_id = ? ORDER BY rowid",
        (run_id,),
    )


def wait_for_state(runtime: ServiceRuntime, run_id: str, state: str, *, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    envelope: dict = {}
    while time.monotonic() < deadline:
        envelope = call(runtime, "status", {"run_id": run_id}, request_id="poll")
        if envelope["data"]["state"] == state:
            return envelope
        time.sleep(0.05)
    raise AssertionError(f"run {run_id!r} never reached {state!r}: {envelope['data']['state']}")


def install_blocking_run_pending(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Block the dry-run executor inside its first obligation (no process is started)."""

    import rph_core.v5.planning.api as planning_api

    entered = threading.Event()
    release = threading.Event()

    def blocking(obligations, resources, **kwargs):  # noqa: ARG001
        entered.set()
        assert release.wait(20), "the test never released the executor"
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    monkeypatch.setattr(planning_api, "run_pending", blocking)
    return entered, release


# --------------------------------------------------------------------------
# frozen tables
# --------------------------------------------------------------------------


#: The frozen exit-code table of the protocol, mirrored literally from
#: ``rph_service.compute_port`` (command x exit class -> meaning).
_WRITE_ROW = {
    0: "request accepted or finished; the run state is in data",
    1: "unexpected exception",
    2: "bad payload, unknown capability, refused execution mode, request conflict, nothing planned",
    3: "the target run failed validation before anything was dispatched",
    4: "data root busy, run busy, admission refused, revision race, database locked",
    5: "retired-writer write forbidden",
}
_EXPECTED_EXIT_TABLE = {
    "capabilities": {
        0: "registry returned",
        1: "unexpected exception",
        2: "bad request document, unknown command, unsupported protocol version, unknown capability",
    },
    "status": {
        0: "run state returned; validation_state is data (exit 0 never means the science passed)",
        1: "unexpected exception",
        2: "bad payload or unknown run",
        4: "service state unavailable (database locked)",
    },
    "collect": {
        0: "artifact references returned; validation passed or was not evaluated",
        1: "unexpected exception",
        2: "bad payload or unknown run",
        3: "RPH-C evidence / integrity / recheck verdict failed",
        4: "service state unavailable (database locked)",
    },
    "submit": _WRITE_ROW,
    "resume": dict(_WRITE_ROW),
    "cancel": {
        0: "cancellation request recorded (or nothing was running); "
        "cancel_requested is distinct from the cancelled state",
        1: "unexpected exception",
        2: "bad payload, unknown run, request conflict",
        4: "data root busy, database locked",
        5: "retired-writer write forbidden",
    },
}
_EXPECTED_EXIT_CODES = {
    0: "the command was handled; the computation and science outcome are in data "
    "(exit 0 never means the computation or the science passed)",
    1: "program error: unexpected exception; keep the logs and do not retry automatically",
    2: "contract or parameter error: fix the request (bad JSON, unknown command or "
    "capability, schema violation, request conflict, refused execution mode, unknown run)",
    3: "science validation failed and an automatic retry is forbidden (the RPH-C "
    "evidence / integrity / recheck verdict)",
    4: "transient external failure: a retry with the same request_id may succeed "
    "(data root busy, database locked, admission refused, revision race)",
    5: "retired-writer write forbidden (rph_core.utils.write_guard.WriteForbidden)",
}


def test_exit_tables_are_frozen() -> None:
    assert list(compute_port.COMMANDS) == ["capabilities", "collect", "status", "submit", "resume", "cancel"]
    assert dict(compute_port.EXIT_CODES) == _EXPECTED_EXIT_CODES
    assert {name: dict(row) for name, row in compute_port.EXIT_TABLE.items()} == _EXPECTED_EXIT_TABLE
    # Class 3 is specified for collect / submit / resume only: ``status`` never
    # fails on a science verdict (query success is not a science pass).
    assert 3 not in compute_port.EXIT_TABLE["status"]
    assert 3 not in compute_port.EXIT_TABLE["cancel"]
    assert 3 not in compute_port.EXIT_TABLE["capabilities"]
    # Class 5 is specified for the write commands only.
    assert {name for name, row in compute_port.EXIT_TABLE.items() if 5 in row} == {"submit", "resume", "cancel"}
    assert {name for name, row in compute_port.EXIT_TABLE.items() if 4 in row} == set(compute_port.COMMANDS) - {"capabilities"}
    for name, row in compute_port.EXIT_TABLE.items():
        assert 0 in row and 1 in row and 2 in row, name
        assert set(row) <= {0, 1, 2, 3, 4, 5}, name
    # The registry publishes the same exit-code table to clients.
    published = compute_port.capabilities_document()["exit_codes"]
    assert published == {str(code): text for code, text in _EXPECTED_EXIT_CODES.items()}


def test_http_status_table_and_function() -> None:
    expected_table = {
        "0": 200,
        "1": 500,
        "2": {"default": 400, "request_conflict": 409, "unauthenticated": 401, "forbidden_actor": 403, "not_found": 404},
        "3": 422,
        "4": 503,
        "5": 410,
    }
    assert {key: (dict(value) if isinstance(value, dict) else value) for key, value in compute_port.HTTP_STATUS_TABLE.items()} == expected_table

    def envelope(exit_code: int, code: str | None = None) -> dict:
        error = None if code is None else {"code": code, "message": "m", "retryable": False, "details": {}}
        return {"schema_version": "rph.compute.envelope.v1", "command": "submit", "ok": code is None, "exit_code": exit_code, "error": error, "request_id": "r", "data": None}

    assert compute_port.http_status_for(envelope(0)) == 200
    assert compute_port.http_status_for(envelope(1, "internal_error")) == 500
    assert compute_port.http_status_for(envelope(2, "invalid_request")) == 400
    assert compute_port.http_status_for(envelope(2, "unknown_capability")) == 400
    assert compute_port.http_status_for(envelope(2, "request_conflict")) == 409
    assert compute_port.http_status_for(envelope(2, "unauthenticated")) == 401
    assert compute_port.http_status_for(envelope(2, "forbidden_actor")) == 403
    assert compute_port.http_status_for(envelope(2, "not_found")) == 404
    assert compute_port.http_status_for(envelope(3, "validation_failed")) == 422
    assert compute_port.http_status_for(envelope(4, "service_unavailable")) == 503
    assert compute_port.http_status_for(envelope(5, "write_forbidden")) == 410


# --------------------------------------------------------------------------
# capabilities / registry / static routing
# --------------------------------------------------------------------------


def test_capabilities_need_no_data_root_and_have_no_side_effects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    envelope = compute_port.handle(None, {"command": "capabilities"})
    data = ok(envelope)
    again = ok(compute_port.handle(None, {"command": "capabilities"}))
    assert data == again, "the registry is a pure declaration"
    assert list(tmp_path.iterdir()) == [], "capabilities must not create anything"

    assert envelope["schema_version"] == "rph.compute.envelope.v1"
    assert sorted(envelope) == ["command", "data", "error", "exit_code", "ok", "request_id", "schema_version"]
    assert envelope["request_id"].startswith("req_")
    assert data["schema_version"] == "rph.compute.capabilities.v1"
    assert data["protocol_version"] == "1.0"
    assert data["provider"] == "rph-c"
    assert data["digest_algorithm"] == "sha256-canonical-json-v1"
    assert len(data["protocol_sha256"]) == 64
    assert data["protocol_sha256"] == compute_port.protocol_sha256()
    assert data["execution_modes"] == {
        "accepted": ["offline-replay", "dry_run"],
        "refused": [{"mode": "real", "reason": compute_port.REAL_MODE_REFUSAL}],
    }
    assert [item["command"] for item in data["commands"]] == list(compute_port.COMMANDS)
    assert {name for name, spec in compute_port.COMMAND_SPECS.items() if spec["writes"]} == {"submit", "resume", "cancel"}
    assert sorted(data["exit_codes"]) == ["0", "1", "2", "3", "4", "5"]
    # Derived from the planning profiles: merging main's V5.1 default made L3's
    # edge job ``path_scan`` instead of ``peb_scan`` (``qc.peb_scan@L2`` stays),
    # so the registry grew from 16 to 17 entries.
    assert data["capability_count"] == len(data["capabilities"]) == 17

    for capability in data["capabilities"]:
        assert capability["schema_version"] == "rph.compute.capability.v1"
        assert capability["protocol_version"] == "1.0"
        assert capability["provider"] == "rph-c"
        assert compute_port.parse_capability_id(capability["capability_id"]) == (
            capability["job_type"],
            capability["level"],
        )
        assert capability["job_specs"], capability
        assert set(capability["job_specs"]) == set(capability["job_spec_options"])
        assert capability["execution_modes"]["accepted"] == ["offline-replay", "dry_run"]
        assert capability["execution_modes"]["refused"] == ["real"]
        assert isinstance(capability["required_evidence"], dict)
        assert isinstance(capability["expected_artifacts"], list)

    # One entry can be fetched; a well-formed but undeclared id is refused.
    single = ok(compute_port.handle(None, {"command": "capabilities", "payload": {"capability_id": CAP}}))
    assert single["capability_count"] == 1
    assert single["capabilities"][0]["capability_id"] == CAP
    refused = compute_port.handle(None, {"command": "capabilities", "payload": {"capability_id": "qc.irc@L4"}})
    assert refused["exit_code"] == 2
    assert refused["error"]["code"] == "unknown_capability"


def test_capability_registry_is_derived_from_the_planning_profiles() -> None:
    from rph_core.v5 import contracts
    from rph_core.v5.planning.profiles import EXPECTED_ARTIFACTS, load_profile

    expected: set[str] = set()
    for level in contracts.LEVELS:
        profile = load_profile(level)
        for spec_name in profile["required_job_types"]:
            job_type = "single_point" if spec_name == "single_point_bridge" else spec_name
            expected.add(f"qc.{job_type}@{level}")
    declared = {item.capability_id for item in compute_port.declared_capabilities()}
    assert declared == expected
    assert declared == {item["capability_id"] for item in compute_port.capabilities_document()["capabilities"]}

    # The static universe is the cross product of the V5 levels and job types.
    assert set(contracts.JOB_TYPES) == set(EXPECTED_ARTIFACTS)
    assert compute_port.capability_universe() == {
        f"qc.{job_type}@{level}" for level in contracts.LEVELS for job_type in contracts.JOB_TYPES
    }
    # V5.1 added ``path_scan`` to the job types (L3 edge seed), so it is 4 x 9.
    assert len(compute_port.capability_universe()) == 4 * 9
    assert declared <= compute_port.capability_universe()

    capability = compute_port.declared_capability("qc.single_point@L2")
    assert capability is not None
    assert capability.job_specs == ("single_point", "single_point_bridge")
    assert capability.required_evidence == {"energy_unit": "hartree"}
    assert capability.profile_id == load_profile("L2")["profile_id"]


def test_static_routing_is_one_provider_and_unknown_is_a_contract_error() -> None:
    routes = compute_port.static_routes()
    assert set(routes.values()) == {"rph-c"}
    assert set(routes) == {(cap_id, "1.0") for cap_id in compute_port.capability_universe()}
    assert len(compute_port.PROVIDERS) == 1
    for capability in compute_port.declared_capabilities():
        provider = compute_port.provider_for(capability.capability_id, "1.0")
        assert provider is compute_port.provider_for(capability.capability_id)
        assert provider.provider_id == "rph-c"

    for unknown in ("qc.bogus@L2", "qc.geometry_opt@L9", "geometry_opt", "", None):
        with pytest.raises(ComputePortError) as info:
            compute_port.provider_for(unknown)  # type: ignore[arg-type]
        assert info.value.code == "unknown_capability"
        assert info.value.exit_code == 2
    with pytest.raises(ComputePortError) as info:
        compute_port.provider_for(CAP, "0.9")
    assert info.value.code == "unsupported_protocol_version"
    assert info.value.exit_code == 2


def test_canonical_digest_is_sha256_over_sorted_key_json() -> None:
    assert compute_port.canonical_digest({"b": 1, "a": 2}) == compute_port.canonical_digest({"a": 2, "b": 1})
    assert compute_port.canonical_digest({"a": 2, "b": 1}) == hashlib.sha256(b'{"a":2,"b":1}').hexdigest()
    assert compute_port.canonical_digest({"a": 2, "b": 1}) == payload_digest({"b": 1, "a": 2})


# --------------------------------------------------------------------------
# submit: static routing + execute_command + idempotency
# --------------------------------------------------------------------------


def test_submit_dry_run_goes_through_execute_command(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[CommandRequest] = []
    real = compute_port.execute_command

    def spy(command, **kwargs):  # noqa: ANN001
        seen.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(compute_port, "execute_command", spy)

    envelope = submit(runtime, "req-1", reaction_id="rx-1")
    data = ok(envelope)
    assert envelope["command"] == "submit"
    assert envelope["request_id"] == "req-1"

    assert len(seen) == 1, "one submit is exactly one command through execute_command"
    document = seen[0]
    assert document.command_type == "qc.run"
    assert document.aggregate_type == "run"
    assert document.aggregate_id == "req-1"
    assert document.execution_mode == "dry_run", "the port never submits real to the service"
    assert document.payload_schema == "rph.compute.request.v1"
    assert document.expected_revision == 0
    assert document.payload_digest == payload_digest(document.payload)
    assert document.payload["profile"] == "L1"
    assert document.payload["out_dir"] == "runs/req-1"
    assert document.payload["reaction_id"] == "rx-1"
    assert len(document.payload["obligations"]) == CAP_OBLIGATIONS
    assert {item["job_type"] for item in document.payload["obligations"]} == {"ts_opt"}
    recorded = document.payload["compute_port"]
    assert recorded["request_id"] == "req-1"
    assert recorded["capability_id"] == CAP
    assert recorded["execution_mode"] == "dry_run"
    assert recorded["payload_digest"] == data["request"]["payload_digest"]

    assert data["schema_version"] == "rph.compute.submission.v1"
    assert data["provider"] == "rph-c"
    assert data["capability_id"] == CAP
    assert (data["level"], data["job_type"]) == ("L1", "ts_opt")
    assert data["execution_mode"] == "dry_run"
    assert data["service_command"] == "qc.run"
    assert data["state"] == "complete"
    assert data["pending"] is False and data["timed_out"] is False
    assert data["replayed"] is False and data["attempt"] == 0
    assert data["counts"]["done"] == CAP_OBLIGATIONS and data["counts"]["executed"] == CAP_OBLIGATIONS
    assert data["run"]["status"] == "complete"
    assert data["run"]["counts"]["done"] == CAP_OBLIGATIONS
    assert data["run"]["job_types"] == ["ts_opt"]
    assert data["run"]["assets"]["total"] == CAP_OBLIGATIONS
    assert data["cancel_requested"] is False and data["cancel_requested_at"] is None
    assert data["validation_state"] == "passed"
    assert data["validation"]["evidence"]["ok"] is True
    assert data["validation"]["integrity"]["ok"] is True
    assert data["poll"] is None
    assert data["request"]["digest_algorithm"] == "sha256-canonical-json-v1"

    # The request identity is recorded in the existing operation log.
    rows = operations_of(runtime, "req-1")
    assert [(row["command_type"], row["status"], row["idempotency_key"]) for row in rows] == [
        ("qc.run", "succeeded", "compute:req-1:submit:0")
    ]
    run_dir = run_dir_of(runtime, envelope)
    assert (run_dir / "qc_asset.v1.json").is_file()
    assert len(attempts_of(run_dir)) == CAP_OBLIGATIONS


def test_dependent_capability_submits_its_seed_closure(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    """(b) A capability whose seed lives in another job type must dispatch.

    ``qc.ts_opt@L2`` names the TS jobs, but every L2 ``ts_opt`` depends on its
    own scan/member jobs.  The runner's dependency gate resolves a seed only
    from a done asset or from the same batch, so the submit carries the upstream
    closure of the selected job type -- in planner order -- instead of the bare
    job type (which used to complete with zero dispatched jobs).
    """

    seen: list[CommandRequest] = []
    real = compute_port.execute_command

    def spy(command, **kwargs):  # noqa: ANN001
        seen.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(compute_port, "execute_command", spy)
    envelope = call(
        runtime,
        "submit",
        {"capability_id": "qc.ts_opt@L2", "execution_mode": "dry_run", "graph": _graph()},
        request_id="req-closure",
        wait_seconds=120,
    )
    data = ok(envelope)
    obligations = seen[0].payload["obligations"]
    types = {item["job_type"] for item in obligations}
    selected = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert selected, "the named capability's own jobs stay in the batch"
    assert types - {"ts_opt"}, "the seed closure is part of the batch"
    # Planner (topological) order is preserved, so every dependency precedes its
    # dependent in the batch.
    position = {item["obligation_id"]: index for index, item in enumerate(obligations)}
    for index, item in enumerate(obligations):
        for dependency in item.get("depends_on") or []:
            if dependency in position:
                assert position[dependency] < index, item["obligation_id"]

    assert data["state"] == "complete"
    assert data["counts"]["done"] == len(obligations) > len(selected)
    run_dir = run_dir_of(runtime, envelope)
    assets = load_assets(run_dir)["assets"]
    ts_assets = [asset for asset in assets if asset["job_type"] == "ts_opt"]
    assert ts_assets and all(asset["status"] == "done" for asset in ts_assets)
    seed_assets = [asset for asset in assets if asset["job_type"] in (types - {"ts_opt"})]
    assert seed_assets and all(asset["status"] == "done" for asset in seed_assets)


def test_explicit_obligations_are_never_expanded(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller-supplied obligation list is a literal instruction (no closure).

    ``payload.obligations`` is the escape hatch for a caller that already knows
    its batch; silently adding seeds would change the request identity and run
    jobs the caller did not name.  The cost is visible: a bare TS list waits on
    its missing seeds instead of pretending to compute.
    """

    from rph_core.v5.planning import api as planning_api
    from rph_core.v5.planning.profiles import load_profile

    planned = [
        item
        for item in planning_api.plan_jobs(_graph(), load_profile("L2"))
        if item["job_type"] == "ts_opt"
    ]
    assert planned
    seen: list[CommandRequest] = []
    real = compute_port.execute_command

    def spy(command, **kwargs):  # noqa: ANN001
        seen.append(command)
        return real(command, **kwargs)

    monkeypatch.setattr(compute_port, "execute_command", spy)
    envelope = call(
        runtime,
        "submit",
        {
            "capability_id": "qc.ts_opt@L2",
            "execution_mode": "dry_run",
            "graph": _graph(),
            "obligations": planned,
        },
        request_id="req-literal",
        wait_seconds=120,
    )
    ok(envelope)
    obligations = seen[0].payload["obligations"]
    assert [item["obligation_id"] for item in obligations] == [item["obligation_id"] for item in planned]
    assert {item["job_type"] for item in obligations} == {"ts_opt"}


def test_same_request_same_payload_replays_without_reexecuting(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    import rph_core.v5.planning.api as planning_api

    calls: list[int] = []
    real = planning_api.run_pending

    def counting(obligations, resources, **kwargs):  # noqa: ANN001
        calls.append(len(obligations))
        return real(obligations, resources, **kwargs)

    monkeypatch.setattr(planning_api, "run_pending", counting)

    first = ok(submit(runtime, "req-replay"))
    assert calls == [1, 1, 1]
    again = submit(runtime, "req-replay")
    data = ok(again)
    assert data["replayed"] is True
    assert data["command"]["command_id"] == first["command"]["command_id"]
    assert data["command"]["attempt"] == 0
    assert data["request"] == first["request"]
    assert data["counts"] == first["counts"]
    assert calls == [1, 1, 1], "a replay must not reach the executor again"
    assert len(operations_of(runtime, "req-replay")) == 1

    # The key order of the payload is irrelevant: the digest is canonical.
    reordered = compute_port.handle(
        runtime,
        {
            "command": "submit",
            "request_id": "req-replay",
            "payload": {"graph": _graph(), "execution_mode": "dry_run", "capability_id": CAP},
        },
        actor=AGENT,
        wait_seconds=60,
    )
    assert ok(reordered)["replayed"] is True


def test_same_request_different_payload_is_a_conflict(runtime: ServiceRuntime) -> None:
    ok(submit(runtime, "req-conflict"))
    before = len(operations_of(runtime, "req-conflict"))

    changed = submit(runtime, "req-conflict", reaction_id="another-reaction")
    assert changed["ok"] is False
    assert changed["exit_code"] == 2
    assert changed["error"]["code"] == "request_conflict"
    assert changed["error"]["retryable"] is False
    assert changed["error"]["details"]["request_id"] == "req-conflict"
    assert changed["error"]["details"]["command"] == "submit"
    assert compute_port.http_status_for(changed) == 409
    assert len(operations_of(runtime, "req-conflict")) == before, "a conflicting retry executes nothing"

    other = call(runtime, "submit", {"capability_id": "qc.irc@L2", "execution_mode": "dry_run", "graph": _graph()}, request_id="req-conflict", wait_seconds=60)
    assert other["exit_code"] == 2 and other["error"]["code"] == "request_conflict"
    assert len(operations_of(runtime, "req-conflict")) == before


# --------------------------------------------------------------------------
# resume / offline replay
# --------------------------------------------------------------------------


def test_resume_never_repeats_a_done_attempt(runtime: ServiceRuntime) -> None:
    first = ok(submit(runtime, "req-resume"))
    run_dir = run_dir_of(runtime, first)
    recorded = attempts_of(run_dir)
    assert len(recorded) == CAP_OBLIGATIONS
    assert {status for _key, _attempt, status in recorded} == {"done"}
    asset_bytes = (run_dir / "qc_asset.v1.json").read_bytes()

    envelope = call(
        runtime,
        "resume",
        {"run_id": "req-resume", "capability_id": CAP, "graph": _graph()},
        request_id="req-resume-2",
        wait_seconds=60,
    )
    data = ok(envelope)
    assert data["service_command"] == "qc.resume"
    assert data["state"] == "complete"
    assert data["counts"]["reused"] == CAP_OBLIGATIONS
    assert data["counts"]["executed"] == 0
    assert data["result"]["resume"] is True
    # The fixture run directory keeps its done attempts: no new attempt row.
    assert attempts_of(run_dir) == recorded
    assert (run_dir / "qc_asset.v1.json").read_bytes() == asset_bytes, "done assets are not rewritten"
    assert [(row["command_type"], row["status"]) for row in operations_of(runtime, "req-resume")] == [
        ("qc.run", "succeeded"),
        ("qc.resume", "succeeded"),
    ]


def test_offline_replay_replays_an_existing_run_directory(runtime: ServiceRuntime) -> None:
    source = ok(submit(runtime, "req-source"))
    source_dir = run_dir_of(runtime, source)
    recorded = attempts_of(source_dir)

    replay = call(
        runtime,
        "submit",
        {"capability_id": CAP, "execution_mode": "offline-replay", "run_dir": "runs/req-source", "run_id": "req-replay"},
        request_id="req-replay",
        wait_seconds=60,
    )
    data = ok(replay)
    assert data["service_command"] == "qc.resume"
    assert data["execution_mode"] == "offline-replay"
    assert data["state"] == "complete"
    assert data["counts"]["reused"] == CAP_OBLIGATIONS
    assert data["counts"]["executed"] == 0
    assert data["run"]["run_id"] == "req-replay"
    assert data["run"]["run_dir"] == "runs/req-source", "the existing directory is replayed in place"
    assert attempts_of(source_dir) == recorded

    missing = submit(runtime, "req-replay-missing", execution_mode="offline-replay")
    assert missing["exit_code"] == 2 and missing["error"]["code"] == "invalid_request"
    absent = submit(runtime, "req-replay-absent", execution_mode="offline-replay", run_dir="runs/does-not-exist")
    assert absent["exit_code"] == 2 and absent["error"]["code"] == "not_found"
    for request_id in ("req-replay-missing", "req-replay-absent"):
        assert operations_of(runtime, request_id) == []


# --------------------------------------------------------------------------
# status / collect
# --------------------------------------------------------------------------


def test_status_of_a_run_started_outside_the_port(runtime: ServiceRuntime) -> None:
    body = {"graph": _graph(), "profile": "L4", "reaction_id": "rx"}
    request = CommandRequest(
        command_id="cmd_external",
        command_type="qc.run",
        aggregate_type="run",
        aggregate_id="run-external",
        expected_revision=0,
        idempotency_key="idem_external",
        execution_mode="dry_run",
        payload=body,
        payload_schema="rph.command.qc.run.v1",
        payload_digest=payload_digest(body),
    )
    assert execute_command(request, runtime=runtime, actor=AGENT).status == "accepted"
    status = ok(wait_for_state(runtime, "run-external", "complete"))
    assert status["state"] == "complete"
    assert status["commands"][0]["command_type"] == "qc.run"
    assert "command" not in status["commands"][0], "not a ComputePort request: no port command is invented"
    assert status["validation_state"] == "passed"
    assert status["read_only"] is True


def test_status_exit_zero_while_validation_state_is_failed(runtime: ServiceRuntime) -> None:
    envelope = submit(runtime, "req-tampered")
    run_dir = run_dir_of(runtime, envelope)
    payload = load_assets(run_dir)
    ts_asset = next(item for item in payload["assets"] if item["job_type"] == "ts_opt")
    ts_asset["evidence"]["ts_mode_valid"] = False  # a science failure of the recorded evidence
    save_assets(run_dir, payload)

    status = call(runtime, "status", {"run_id": "req-tampered"})
    assert status["ok"] is True
    assert status["exit_code"] == 0, "query success is not a science pass"
    assert status["error"] is None
    assert compute_port.http_status_for(status) == 200
    assert status["data"]["state"] == "complete"
    assert status["data"]["validation_state"] == "failed"
    assert "ts_mode_invalid" in status["data"]["validation"]["blocking_codes"]
    assert status["data"]["validation"]["evidence"]["ok"] is False
    assert status["data"]["validation"]["integrity"]["ok"] is True

    # ``collect`` hands the failed assets out for analysis, but as class 3.
    collect = call(runtime, "collect", {"run_id": "req-tampered"})
    assert collect["ok"] is False
    assert collect["exit_code"] == 3
    assert collect["error"]["code"] == "validation_failed"
    assert collect["error"]["retryable"] is False
    assert compute_port.http_status_for(collect) == 422
    assert collect["data"]["artifacts"], "references are still returned for analysis"
    assert collect["data"]["validation_state"] == "failed"


def test_collect_passes_artifacts_by_reference_only(runtime: ServiceRuntime) -> None:
    envelope = submit(runtime, "req-collect")
    run_dir = run_dir_of(runtime, envelope)
    big = b"\x00\x01RPH-ARTIFACT-MARKER" * 150_000  # ~3.6 MB, binary, unmistakable
    (run_dir / "large.bin").write_bytes(big)
    (run_dir / "sub").mkdir()
    (run_dir / "sub" / "not-listed.txt").write_text("nested", encoding="utf-8")

    collect = ok(call(runtime, "collect", {"run_id": "req-collect"}))
    assert collect["schema_version"] == "rph.compute.collection.v1"
    assert collect["content_included"] is False
    assert collect["truncated"] is False
    artifacts = collect["artifacts"]
    assert collect["artifact_count"] == len(artifacts)
    for artifact in artifacts:
        assert {"artifact_id", "relative_path", "sha256"} <= set(artifact)
        assert not artifact["relative_path"].startswith(("/", "\\")) and ".." not in artifact["relative_path"]
    by_path = {item["relative_path"]: item for item in artifacts}
    large = by_path["runs/req-collect/large.bin"]
    assert large["sha256"] == hashlib.sha256(big).hexdigest()
    assert large["size_bytes"] == len(big)
    assert large["artifact_id"] == "run:req-collect:large.bin"
    assert "runs/req-collect/sub/not-listed.txt" not in by_path, "no recursive scan of undeclared files"
    assert "runs/req-collect/qc_asset.v1.json" in by_path

    # Declared but absent (synthetic) files report a null hash, never a made-up one.
    declared = [item for item in artifacts if item["source"] == "asset"]
    assert declared
    absent = [item for item in declared if not item["present"]]
    assert absent and all(item["sha256"] is None and item["recorded_sha256"] for item in absent)
    present = [item for item in declared if item["present"]]
    assert present and all(item["sha256"] == item["recorded_sha256"] for item in present)
    assert {item["job_type"] for item in declared} == {"ts_opt"}

    text = json.dumps(collect)
    assert "RPH-ARTIFACT-MARKER" not in text
    assert "\\u0000" not in text
    assert len(text) < 60_000, "references only: the envelope stays small"

    # Filters and the bound.
    asset_id = declared[0]["asset_id"]
    only = ok(call(runtime, "collect", {"run_id": "req-collect", "asset_id": asset_id}))
    assert {item["asset_id"] for item in only["artifacts"]} == {asset_id}
    assert all(item["source"] == "asset" for item in only["artifacts"])
    bounded = ok(call(runtime, "collect", {"run_id": "req-collect", "max_artifacts": 3}))
    assert len(bounded["artifacts"]) == 3 and bounded["truncated"] is True


def test_recheck_verdict_is_part_of_the_validation_state(runtime: ServiceRuntime) -> None:
    # Merged dependency chain (V5.1): ``qc.irc@L2`` cannot dispatch on its own
    # because IRC waits on the frequency job of the same level, so the seed run
    # is the full L2 profile submitted through the service boundary -- the same
    # shape as a campaign run.  The port's status/collect/replay surface is what
    # this test exercises.
    body = {"graph": _graph(), "profile": "L2", "reaction_id": "rx-recheck"}
    request = CommandRequest(
        command_id="cmd_recheck_seed",
        command_type="qc.run",
        aggregate_type="run",
        aggregate_id="req-recheck",
        expected_revision=0,
        idempotency_key="idem_recheck_seed",
        execution_mode="dry_run",
        payload=body,
        payload_schema="rph.command.qc.run.v1",
        payload_digest=payload_digest(body),
    )
    assert execute_command(request, runtime=runtime, actor=AGENT).status == "accepted"
    ok(wait_for_state(runtime, "req-recheck", "complete"))
    assert (runtime.config.runs_dir / "req-recheck" / "qc_asset.v1.json").is_file()
    run_dir = runtime.config.runs_dir / "req-recheck"
    status = ok(call(runtime, "status", {"run_id": "req-recheck", "recheck": True}))
    assert status["validation_state"] == "passed"
    assert status["validation"]["recheck"]["status"] == "nothing_to_recheck"
    assert status["validation"]["recheck"]["apply"] is False
    plain = ok(call(runtime, "status", {"run_id": "req-recheck"}))
    assert plain["validation"]["recheck"] is None, "the recheck is opt-in"

    # Preserve an unrecoverable failed IRC attempt: recheck is the designated
    # remedy and it finds nothing -> validation failed, automatic retry forbidden.
    failed_dir = runtime.config.runs_dir / "run-irc-failed"
    shutil.copytree(run_dir, failed_dir)
    payload = load_assets(failed_dir)
    irc = next(item for item in payload["assets"] if item["job_type"] == "irc")
    irc["status"] = "failed"
    irc["files"] = []
    irc["energy"] = None
    irc["evidence"] = {"error": "ORCA aborted (fixture)"}
    save_assets(failed_dir, payload)
    with runtime.db.transaction() as conn:
        runtime.db.upsert_run(
            conn,
            run_id="run-irc-failed",
            command_id="cmd_fixture",
            command_type="qc.run",
            execution_mode="dry_run",
            run_dir=str(failed_dir),
            status="partial_failure",
        )

    without = ok(call(runtime, "status", {"run_id": "run-irc-failed"}))
    assert without["validation_state"] == "passed", "evidence + integrity alone do not see the failed attempt"
    rechecked = call(runtime, "status", {"run_id": "run-irc-failed", "recheck": True})
    assert rechecked["exit_code"] == 0 and rechecked["error"] is None
    with_recheck = rechecked["data"]
    assert with_recheck["validation_state"] == "failed"
    assert with_recheck["validation"]["recheck"]["status"] == "no_recoverable_irc_asset"
    assert "irc_unrecoverable" in with_recheck["validation"]["blocking_codes"]
    collect = call(runtime, "collect", {"run_id": "run-irc-failed", "recheck": True})
    assert collect["exit_code"] == 3
    resume = call(
        runtime,
        "resume",
        {"run_id": "run-irc-failed", "capability_id": "qc.irc@L2", "graph": _graph()},
        request_id="req-resume-refused",
        wait_seconds=60,
    )
    assert resume["exit_code"] == 3 and resume["error"]["code"] == "validation_failed"
    assert operations_of(runtime, "run-irc-failed") == [], "nothing was dispatched for a failed verdict"


# --------------------------------------------------------------------------
# cancel: cooperative, cancel_requested != cancelled
# --------------------------------------------------------------------------


def test_cancel_is_cooperative_and_cancel_requested_is_not_cancelled(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release = install_blocking_run_pending(monkeypatch)
    try:
        pending = call(runtime, "submit", submit_payload(), request_id="req-cancel", wait_seconds=0.3)
        data = ok(pending)
        assert data["pending"] is True and data["state"] == "running"
        assert data["poll"] == {"command": "status", "payload": {"run_id": "req-cancel"}}
        assert entered.wait(10), "the dry-run executor never started"

        cancel = call(runtime, "cancel", {"run_id": "req-cancel", "reason": "operator asked"}, request_id="req-stop")
        cancelled = ok(cancel)
        submit_command_id = data["command"]["command_id"]
        assert cancelled["schema_version"] == "rph.compute.cancellation.v1"
        assert cancelled["requested"] is True
        assert cancelled["cancelled_commands"] == [submit_command_id]
        assert cancelled["cancel_requested"] is True
        assert cancelled["cancel_requested_at"], "the request time is exposed separately"
        assert cancelled["state"] == "running", "a cancel request is not a cancellation"
        assert cancelled["in_flight_may_complete"] is True
        assert cancelled["replayed"] is False and cancelled["attempt"] == 0
        assert "nothing is killed" in cancelled["note"]
        assert "was killed" not in json.dumps(cancel) and "been killed" not in json.dumps(cancel)

        status = ok(call(runtime, "status", {"run_id": "req-cancel"}))
        assert status["cancel_requested"] is True
        assert status["cancel_requested_at"] == cancelled["cancel_requested_at"]
        assert status["state"] == "running"
    finally:
        release.set()

    done = ok(wait_for_state(runtime, "req-cancel", "cancelled"))
    assert done["cancel_requested"] is True
    assert done["cancel_requested_at"], "the request stays visible after the job ended"
    assert done["state"] == "cancelled"
    assert done["execution"]["status"] == "failed"
    assert [item["command"] for item in done["commands"]] == ["submit", "cancel"]

    # Same request + same payload replays the recorded cancellation outcome.
    replay = ok(call(runtime, "cancel", {"run_id": "req-cancel", "reason": "operator asked"}, request_id="req-stop"))
    assert replay["replayed"] is True
    assert replay["cancelled_commands"] == [submit_command_id]
    # Same request + different payload is a conflict.
    conflict = call(runtime, "cancel", {"run_id": "req-cancel", "reason": "another reason"}, request_id="req-stop")
    assert conflict["exit_code"] == 2 and conflict["error"]["code"] == "request_conflict"


def test_cancel_when_nothing_runs_is_a_recorded_no_op(runtime: ServiceRuntime) -> None:
    ok(submit(runtime, "req-idle"))
    envelope = ok(call(runtime, "cancel", {"run_id": "req-idle"}, request_id="req-stop-idle"))
    assert envelope["requested"] is False
    assert envelope["cancelled_commands"] == []
    assert envelope["cancel_requested"] is False
    assert envelope["cancel_requested_at"] is None
    assert envelope["state"] == "complete"
    assert [(row["command_type"], row["status"]) for row in operations_of(runtime, "req-idle")] == [
        ("qc.run", "succeeded"),
        ("qc.cancel", "succeeded"),
    ]


def test_status_and_collect_never_write(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ok(submit(runtime, "req-read-only"))
    root = runtime.config.data_root

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("a read-only command tried to write")

    monkeypatch.setattr(runtime.db, "transaction", forbidden)
    monkeypatch.setattr(runtime, "execute_command", forbidden)
    monkeypatch.setattr(compute_port, "execute_command", forbidden)
    before = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
    ok(call(runtime, "status", {"run_id": "req-read-only", "recheck": True}))
    ok(call(runtime, "collect", {"run_id": "req-read-only"}))
    after = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
    assert after == before, "status / collect leave the data root untouched"


def test_unknown_run_is_not_found(runtime: ServiceRuntime) -> None:
    for command, payload in (
        ("status", {}),
        ("collect", {}),
        ("cancel", {}),
        ("resume", {"capability_id": CAP, "graph": _graph()}),
    ):
        envelope = call(runtime, command, payload, request_id="missing", wait_seconds=5)
        assert envelope["ok"] is False, command
        assert envelope["exit_code"] == 2, command
        assert envelope["error"]["code"] == "not_found", command
        assert compute_port.http_status_for(envelope) == 404


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def make_token(data_root: Path, actor_id: str = "cli-agent") -> str:
    with ServiceRuntime.open(ServiceConfig(data_root=data_root), acquire_lock=False) as admin:
        _public, token = admin.identity.create_credential(kind="agent", actor_id=actor_id)
    return token


def test_cli_capabilities_json_is_one_line_with_clean_stderr(capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["--json", "capabilities"]) == 0
    out, err = capsys.readouterr()
    assert err == "", "a successful --json invocation writes nothing to stderr"
    assert out.count("\n") == 1 and out.endswith("\n"), "exactly one line on stdout"
    envelope = json.loads(out)
    assert envelope["ok"] is True and envelope["exit_code"] == 0
    assert envelope["command"] == "capabilities"
    assert envelope["data"]["capability_count"] == 17
    assert list(tmp_path.iterdir()) == [], "capabilities creates no data root"

    # ``--json`` is accepted after the subcommand as well.
    assert main(["capabilities", "--json", "--capability-id", CAP]) == 0
    out, err = capsys.readouterr()
    assert err == "" and out.count("\n") == 1
    assert json.loads(out)["data"]["capabilities"][0]["capability_id"] == CAP


def test_cli_human_output_without_json(capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["capabilities"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert out.startswith("rph-compute capabilities")
    assert CAP in out and "exit 0" in out
    assert not out.lstrip().startswith("{"), "human-readable text, not JSON"


def test_cli_full_flow_json_single_line_and_clean_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    graph_file = tmp_path / "graph.json"
    graph_file.write_text(GRAPH_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    # ``--token=<value>``: a URL-safe token may start with "-".
    base = ["--json", "--data-root", str(data_root), f"--token={token}"]

    assert main([*base, "submit", "--request-id", "cli-1", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)]) == 0
    out, err = capsys.readouterr()
    assert err == "", err
    assert out.count("\n") == 1
    submit_envelope = json.loads(out)
    assert submit_envelope["ok"] is True and submit_envelope["data"]["state"] == "complete"

    assert main([*base, "status", "--request-id", "cli-1"]) == 0
    out, err = capsys.readouterr()
    assert err == "" and out.count("\n") == 1
    assert json.loads(out)["data"]["validation_state"] == "passed"

    assert main([*base, "collect", "--request-id", "cli-1"]) == 0
    out, err = capsys.readouterr()
    assert err == "" and out.count("\n") == 1
    assert json.loads(out)["data"]["content_included"] is False

    assert main([*base, "resume", "--request-id", "cli-2", "--run-id", "cli-1", "--capability-id", CAP, "--graph", str(graph_file)]) == 0
    out, err = capsys.readouterr()
    assert err == "" and out.count("\n") == 1
    assert json.loads(out)["data"]["counts"]["reused"] == CAP_OBLIGATIONS

    # A replay of the very first request is flagged, never re-executed.
    assert main([*base, "submit", "--request-id", "cli-1", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)]) == 0
    out, err = capsys.readouterr()
    assert err == "" and out.count("\n") == 1
    assert json.loads(out)["data"]["replayed"] is True


def test_module_entry_point_prints_one_json_line() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "rph_service.compute_cli", "--json", "capabilities"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    assert completed.stdout.count("\n") == 1
    envelope = json.loads(completed.stdout)
    assert envelope["command"] == "capabilities" and envelope["ok"] is True


# --------------------------------------------------------------------------
# HTTP surface
# --------------------------------------------------------------------------


pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service.api import create_app  # noqa: E402


def client_for(runtime: ServiceRuntime, token: str) -> TestClient:
    return TestClient(
        create_app(runtime=runtime),
        raise_server_exceptions=False,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_http_route_returns_the_same_envelope(runtime: ServiceRuntime) -> None:
    _public, token = runtime.identity.create_credential(kind="agent", actor_id="http-agent")
    with client_for(runtime, token) as client:
        # GET capabilities and POST capabilities answer the same document.
        get = client.get("/api/rph/v1/compute/capabilities")
        assert get.status_code == 200
        get_body = get.json()
        assert get_body["command"] == "capabilities" and get_body["ok"] is True
        post = client.post("/api/rph/v1/compute", json={"command": "capabilities"})
        assert post.status_code == 200
        assert post.json()["data"] == get_body["data"]
        assert post.json()["data"] == compute_port.capabilities_document()

        # submit through HTTP: handled -> 200 with the full outcome.
        submitted = client.post(
            "/api/rph/v1/compute",
            json={"command": "submit", "request_id": "http-1", "payload": submit_payload()},
        )
        assert submitted.status_code == 200, submitted.text
        body = submitted.json()
        assert body["ok"] is True and body["exit_code"] == 0
        assert body["data"]["state"] == "complete"

        # Same request + same payload replays; different payload is 409.
        replay = client.post("/api/rph/v1/compute", json={"command": "submit", "request_id": "http-1", "payload": submit_payload()})
        assert replay.status_code == 200 and replay.json()["data"]["replayed"] is True
        conflict = client.post("/api/rph/v1/compute", json={"command": "submit", "request_id": "http-1", "payload": submit_payload(reaction_id="changed")})
        assert conflict.status_code == 409
        assert conflict.json()["exit_code"] == 2 and conflict.json()["error"]["code"] == "request_conflict"

        status = client.post("/api/rph/v1/compute", json={"command": "status", "request_id": "http-1"})
        assert status.status_code == 200
        assert status.json()["data"]["state"] == "complete"

        unknown = client.post("/api/rph/v1/compute", json={"command": "status", "payload": {"run_id": "nope"}})
        assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "not_found"

        refused = client.post("/api/rph/v1/compute", json={"command": "submit", "request_id": "http-real", "payload": submit_payload(execution_mode="real")})
        assert refused.status_code == 400
        assert refused.json()["error"]["code"] == "execution_mode_refused"

        # A malformed document is reported in the ComputePort envelope too.
        broken = client.post("/api/rph/v1/compute", content="{not json", headers={"Content-Type": "application/json"})
        assert broken.status_code == 400
        assert broken.json()["error"]["code"] == "invalid_request"
        assert broken.json()["command"] is None
        bad_command = client.post("/api/rph/v1/compute", json={"command": "launch"})
        assert bad_command.status_code == 400 and bad_command.json()["error"]["code"] == "unknown_command"

        # A failed validation is 422 with the structured error.
        run_dir = runtime.config.data_root / "runs" / "http-1"
        payload = load_assets(run_dir)
        next(item for item in payload["assets"] if item["job_type"] == "ts_opt")["evidence"]["ts_mode_valid"] = False
        save_assets(run_dir, payload)
        collect = client.post("/api/rph/v1/compute", json={"command": "collect", "request_id": "http-1"})
        assert collect.status_code == 422, collect.text
        assert collect.json()["exit_code"] == 3 and collect.json()["error"]["code"] == "validation_failed"
        assert collect.json()["data"]["artifacts"]

    # No credential: 401, in the same envelope.
    with TestClient(create_app(runtime=runtime), raise_server_exceptions=False) as anonymous:
        response = anonymous.post("/api/rph/v1/compute", json={"command": "capabilities"})
        assert response.status_code == 401
        assert response.json()["schema_version"] == "rph.compute.envelope.v1"
        assert response.json()["error"]["code"] == "unauthenticated"
        assert anonymous.get("/api/rph/v1/compute/capabilities").status_code == 401


def test_compute_routes_take_precedence_over_the_static_mount(tmp_path: Path) -> None:
    build = tmp_path / "acp-build"
    build.mkdir()
    (build / "index.html").write_text("<!doctype html><title>static</title>", encoding="utf-8")
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root", static_root=build)) as runtime:
        _public, token = runtime.identity.create_credential(kind="agent", actor_id="http-agent")
        with TestClient(
            create_app(runtime=runtime),
            raise_server_exceptions=False,
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            assert client.get("/").status_code == 200 and "static" in client.get("/").text
            response = client.get("/api/rph/v1/compute/capabilities")
            assert response.status_code == 200, response.text
            assert response.json()["schema_version"] == "rph.compute.envelope.v1"
            assert response.json()["data"]["provider"] == "rph-c"
            posted = client.post("/api/rph/v1/compute", json={"command": "status", "payload": {"run_id": "nope"}})
            assert posted.status_code == 404 and posted.json()["error"]["code"] == "not_found"


def test_http_pending_submit_reports_poll_hint(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    _public, token = runtime.identity.create_credential(kind="agent", actor_id="http-agent")
    entered, release = install_blocking_run_pending(monkeypatch)
    try:
        with client_for(runtime, token) as client:
            response = client.post(
                "/api/rph/v1/compute",
                json={"command": "submit", "request_id": "http-pending", "payload": submit_payload(), "wait_seconds": 0},
            )
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            assert data["pending"] is True and data["state"] == "running"
            assert data["poll"]["command"] == "status"
            assert entered.wait(10)
            status = client.post("/api/rph/v1/compute", json={"command": "status", "payload": {"run_id": "http-pending"}})
            assert status.json()["data"]["state"] == "running"
    finally:
        release.set()
    state = None
    with client_for(runtime, token) as client:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            state = client.post("/api/rph/v1/compute", json={"command": "status", "payload": {"run_id": "http-pending"}}).json()["data"]["state"]
            if state == "complete":
                break
            time.sleep(0.05)
        assert state == "complete"


# --------------------------------------------------------------------------
# review regressions (F1 / F2 / F4) -- added 2026-12-10 with the fixes
# --------------------------------------------------------------------------


def test_replay_of_a_cancelled_submit_answers_the_recorded_outcome(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review F1: a recorded terminal failure is replayed, not re-classified.

    Before the fix ``_execute_mutation`` re-raised the recorded ``CommandError``
    (``cancelled``) and ``_translate_command_error`` turned the unknown code into
    exit class 2 with ``data: null``.  The module contract ("same request + same
    payload -> the recorded outcome is returned with ``replayed: true``") makes
    class 0 the legal answer, with the recorded failure still in ``data``.
    """

    import rph_core.v5.planning.api as planning_api

    entered, release = install_blocking_run_pending(monkeypatch)
    try:
        pending = call(runtime, "submit", submit_payload(), request_id="req-replay-cancelled", wait_seconds=0.3)
        submitted = ok(pending)
        assert submitted["pending"] is True and submitted["state"] == "running"
        assert entered.wait(10), "the dry-run executor never started"
        submit_command_id = submitted["command"]["command_id"]
        cancel = ok(call(runtime, "cancel", {"run_id": "req-replay-cancelled", "reason": "operator asked"}, request_id="req-replay-cancelled-stop"))
        assert cancel["requested"] is True and cancel["state"] == "running"
    finally:
        release.set()

    terminal = ok(wait_for_state(runtime, "req-replay-cancelled", "cancelled"))
    assert terminal["state"] == "cancelled"
    assert terminal["execution"]["status"] == "failed"
    assert [item["command"] for item in terminal["commands"]] == ["submit", "cancel"]
    recorded = operations_of(runtime, "req-replay-cancelled")
    assert [(row["command_type"], row["status"]) for row in recorded] == [("qc.run", "failed"), ("qc.cancel", "succeeded")]
    stored = runtime.db.query_one("SELECT status, error_json FROM operations WHERE command_id = ?", (submit_command_id,))
    assert stored is not None and stored["status"] == "failed"
    recorded_error = json.loads(stored["error_json"])
    assert recorded_error["code"] == "cancelled"

    def must_not_execute(*args: object, **kwargs: object) -> None:
        raise AssertionError("the replay reached the executor")

    monkeypatch.setattr(planning_api, "run_pending", must_not_execute)

    replay = call(runtime, "submit", submit_payload(), request_id="req-replay-cancelled", wait_seconds=60)
    assert replay["ok"] is True, replay
    assert replay["exit_code"] == 0, replay
    assert replay["error"] is None
    assert compute_port.http_status_for(replay) == 200
    data = replay["data"]
    assert data["replayed"] is True
    assert data["state"] == "cancelled"
    assert data["pending"] is False and data["timed_out"] is False
    assert data["command"]["status"] == "failed"
    assert data["command"]["command_id"] == submit_command_id
    assert data["command"]["attempt"] == 0, "a replay is not a re-attempt"
    # The recorded failure is still visible -- and unchanged -- instead of being
    # turned into a protocol error.
    assert data["outcome_error"] == recorded_error, "the replay answers the recorded outcome"
    status = ok(call(runtime, "status", {"run_id": "req-replay-cancelled"}))
    assert status["state"] == "cancelled"
    assert status["execution"]["status"] == "failed"
    assert status["cancel_requested"] is True
    # A replay records nothing new.
    assert operations_of(runtime, "req-replay-cancelled") == recorded


def _completed_compute(*argv: str) -> subprocess.CompletedProcess[str]:
    """Run one real ``rph-compute`` process from the checkout root (no data root access)."""

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, *argv], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=180, env=env)


def _assert_usage_error_envelope(completed: subprocess.CompletedProcess[str]) -> dict:
    """Every assertion F2 makes about a real-process ``--json`` usage error."""

    assert completed.returncode == 2, (completed.returncode, completed.stdout, completed.stderr)
    stdout = completed.stdout
    assert stdout.count("\n") == 1, f"stdout must be exactly one line, got {stdout!r}"
    assert stdout.endswith("\n") and stdout[:-1].strip(), stdout
    assert "\n" not in stdout[:-1], "stdout carries nothing but the envelope line"
    envelope = json.loads(stdout)  # the whole line is one JSON object
    assert sorted(envelope) == ["command", "data", "error", "exit_code", "ok", "request_id", "schema_version"], envelope
    assert envelope["schema_version"] == "rph.compute.envelope.v1"
    assert envelope["command"] is None, "a usage error has no parsed command"
    assert envelope["request_id"] is None
    assert envelope["ok"] is False and envelope["exit_code"] == 2
    assert envelope["data"] is None
    assert envelope["error"]["code"] == "invalid_request"
    assert envelope["error"]["retryable"] is False
    assert "definitely-not-a-command" in envelope["error"]["message"]
    return envelope


def test_json_usage_error_in_a_real_process_is_one_envelope_line() -> None:
    """Review F2: ``--json`` + a usage error is the one-line envelope in a real process.

    Every real entry point (``python -m``, ``bin/rph-compute``, the console
    script) calls ``main()`` without ``argv``.  Before the fix the JSON mode of a
    usage error was derived from that ``None`` argument instead of ``sys.argv``,
    so a machine client got three lines of human text on stdout; the in-process
    test that passes ``argv`` as a list could not see it.
    """

    module = _completed_compute("-m", "rph_service.compute_cli", "--json", "definitely-not-a-command")
    envelope = _assert_usage_error_envelope(module)
    assert "Traceback" not in module.stdout

    wrapper = REPO_ROOT / "bin" / "rph-compute"
    assert wrapper.is_file()
    completed = _completed_compute(str(wrapper), "--json", "definitely-not-a-command")
    wrapper_envelope = _assert_usage_error_envelope(completed)
    assert wrapper_envelope == envelope, "both entry points answer the same envelope"
    assert completed.stdout == module.stdout


def _tree(root: Path) -> list[str]:
    """Every entry under ``root`` (files and directories), as relative posix paths."""

    if not root.exists():
        return []
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))


def test_write_command_without_a_valid_credential_leaves_the_data_root_untouched(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review F4: a write command never creates/locks a data root it cannot authenticate.

    Documented behaviour (``compute_cli`` module docstring): the credential is
    checked first, and a data root without service state is refused **without
    being created** -- so a rejected ``submit`` must not even leave the empty
    service skeleton.  For a root that *does* already hold service state, the
    lock-free runtime used to verify the credential must not write to it and the
    instance lock must stay unowned.
    """

    from rph_service.config import lock_is_held

    submit_args = ["submit", "--request-id", "req-f4", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(GRAPH_FIXTURE)]

    # (a) a non-existent root is refused and never created.
    absent = tmp_path / "absent-root"
    assert main(["--json", "--data-root", str(absent), "--token=not-a-real-token", *submit_args]) == 2
    out, err = capsys.readouterr()
    envelope = json.loads(out)
    assert envelope["ok"] is False and envelope["exit_code"] == 2
    assert envelope["error"]["code"] == "not_found", "a root without service state is refused before authentication"
    assert "no service state" in envelope["error"]["message"]
    assert not absent.exists(), "a refused write command must not create the data root"
    # ... the same holds when no token is offered at all.
    assert main(["--json", "--data-root", str(absent), *submit_args]) == 2
    out, err = capsys.readouterr()
    assert json.loads(out)["error"]["code"] == "not_found"
    assert not absent.exists()

    # (b) an existing but empty directory stays empty.
    empty = tmp_path / "empty-root"
    empty.mkdir()
    before = _tree(empty)
    assert before == []
    assert main(["--json", "--data-root", str(empty), "--token=not-a-real-token", *submit_args]) == 2
    out, err = capsys.readouterr()
    assert json.loads(out)["error"]["code"] == "not_found"
    after = _tree(empty)
    assert after == before, f"the refused command created {sorted(set(after) - set(before))}"
    assert not (empty / "service").exists() and not (empty / "runs").exists()

    # (c) a root with service state is readable (credential check only): a bad or
    # missing token must not take the instance lock or write anything.
    state_root = tmp_path / "state-root"
    make_token(state_root)
    before = _tree(state_root)
    assert (state_root / "service" / "state.sqlite").is_file(), "the fixture root has service state"
    assert "service/service.lock" not in before

    assert main(["--json", "--data-root", str(state_root), "--token=not-a-real-token", *submit_args]) == 2
    out, err = capsys.readouterr()
    envelope = json.loads(out)
    assert envelope["exit_code"] == 2 and envelope["error"]["code"] == "unauthenticated"
    assert _tree(state_root) == before, "a rejected credential wrote into the data root"
    assert not (state_root / "service" / "service.lock").exists(), "the instance lock was taken before authentication"
    assert lock_is_held(state_root / "service" / "service.lock") is False

    assert main(["--json", "--data-root", str(state_root), *submit_args]) == 2
    out, err = capsys.readouterr()
    assert json.loads(out)["error"]["code"] == "unauthenticated"
    assert _tree(state_root) == before

    # Control: the very same invocation succeeds with a real credential, so the
    # two refusals above were the credential and not the payload.
    token = make_token(state_root)
    assert main(["--json", "--data-root", str(state_root), f"--token={token}", *submit_args]) == 0
    out, err = capsys.readouterr()
    assert err == "", err
    assert json.loads(out)["data"]["state"] == "complete"


def test_failure_envelope_without_a_command_matches_the_reconciled_contract() -> None:
    """The reconciled ``cli_envelope.v1`` accepts the signalled ``command: null``."""

    from acp_contracts.models import CliEnvelope

    assert compute_port.ENVELOPE_SCHEMA == "rph.compute.envelope.v1"
    envelope = compute_port.failure_envelope(None, None, compute_port._invalid("usage"))
    assert sorted(envelope) == ["command", "data", "error", "exit_code", "ok", "request_id", "schema_version"]
    assert envelope["schema_version"] == "rph.compute.envelope.v1"
    assert envelope["command"] is None
    assert envelope["request_id"] is None
    assert envelope["ok"] is False and envelope["exit_code"] == 2
    assert envelope["data"] is None
    assert envelope["error"]["code"] == "invalid_request"

    model = CliEnvelope.model_validate(envelope)
    assert model.schema_version == "rph.compute.envelope.v1"
    assert model.command is None
    assert model.request_id is None
    assert model.ok is False and model.exit_code == 2
    assert model.error is not None and model.error.code == "invalid_request"
    assert model.error.retryable is False
