"""Asynchronous command execution, run queries and C-5 attempt isolation (R4-1b).

Covers the acceptance criteria of task R4-1b:

* long commands (``qc.run`` real/dry-run, ``qc.resume``, ``qc.cancel``,
  ``qc.recheck``, ``features.extract``, ``fields.request``, ``ml.fit``,
  ``ml.evaluate``) return ``accepted`` immediately and publish progress through
  ``job.progress`` events over SSE (section 10.5);
* the worker runs **outside** any database transaction (C-4 extension), and a
  control command (``qc.cancel``) is never queued behind the job it cancels;
* cancellation is cooperative: the in-flight obligation finishes, no further
  obligation is dispatched and nothing is killed;
* rule C-5 restart isolation: startup recovery records unfinished commands
  ``failed/interrupted`` and never re-executes them; a resumed run reuses the
  finished obligations from the R3-4 job ledger / asset file instead of
  recomputing them; a second process on the same data root is refused while a
  job runs;
* ``GET /runs/{id}`` / ``GET /runs/{id}/logs/{oid}`` return attempt-directory
  metadata and bounded text previews -- never binary or large file bytes; the
  ``energy-profile`` endpoint is a read-only reaction -> run projection (R4-1d)
  that reports ``not_found`` with a reason code when no artifact exists;
* the three simple upper bounds (job count, cores, runtime) refuse admission
  with ``resource_limit``.

All planning/QC/ML/F calls are monkeypatched or the deterministic dry-run
executor: no real ORCA/xTB/CREST binary is started, no real QC launch occurs.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest

from rph_service import events as events_module
from rph_service.application import CommandRequest, ServiceRuntime, execute_command
from rph_service.config import DataRootBusy, ServiceConfig
from rph_service.errors import CommandError
from rph_service.identity import Actor
from rph_service.jobs import JOB_PROGRESS_EVENT
from rph_service.util import payload_digest

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")
AGENT = Actor(actor_id="agent", kind="agent", credential_id="cred-agent", display_name="Agent")

REPO_ROOT = Path(__file__).resolve().parents[1]
GRAPH_FIXTURE = REPO_ROOT / "tests" / "v5_fixtures" / "planning" / "synthetic_graph.json"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def make_command(
    command_type: str,
    aggregate_type: str,
    aggregate_id: str,
    *,
    expected_revision: int = 0,
    payload: dict | None = None,
    idempotency_key: str | None = None,
    command_id: str | None = None,
    execution_mode: str = "dry_run",
) -> CommandRequest:
    body = dict(payload or {})
    return CommandRequest(
        command_id=command_id or f"cmd_{uuid.uuid4().hex[:12]}",
        command_type=command_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        expected_revision=expected_revision,
        idempotency_key=idempotency_key or f"idem_{uuid.uuid4().hex[:12]}",
        execution_mode=execution_mode,
        payload=body,
        payload_schema=f"rph.command.{command_type}.v1",
        payload_digest=payload_digest(body),
    )


def run(runtime: ServiceRuntime, command: CommandRequest, *, actor: Actor = HUMAN):
    return execute_command(command, runtime=runtime, actor=actor)


def wait_for_operation(
    runtime: ServiceRuntime,
    command_id: str,
    *,
    timeout: float = 25.0,
    statuses: tuple[str, ...] = ("succeeded", "failed"),
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = runtime.db.get_operation(command_id)
        if row is not None and row["status"] in statuses:
            return row
        time.sleep(0.02)
    row = runtime.db.get_operation(command_id)
    raise AssertionError(f"command {command_id} did not reach {statuses} in {timeout}s: {row}")


def operation_error(row: dict) -> dict:
    return json.loads(row["error_json"] or "{}")


def job_events(runtime: ServiceRuntime, run_id: str) -> list:
    return events_module.read_events(runtime.db, stream=f"job:{run_id}")


def progress_stages(records: list) -> list[str]:
    return [str(record.payload.get("stage")) for record in records if record.event_type == JOB_PROGRESS_EVENT]


def install_fake_planning(
    monkeypatch: pytest.MonkeyPatch,
    *,
    obligations: list[dict],
    run_pending=None,
    resources: dict | None = None,
) -> dict:
    """Patch the V5 planning API at its public module (no real planning/compute)."""

    import rph_core.v5.planning.api as planning_api

    seen: dict = {"run_pending_calls": 0, "obligations": obligations}

    monkeypatch.setattr(planning_api, "load_profile", lambda level, config=None: {"level": level})
    monkeypatch.setattr(
        planning_api, "plan_jobs", lambda graph, profile: [dict(item) for item in obligations]
    )
    monkeypatch.setattr(
        planning_api,
        "resolve_resources",
        lambda resources=None, config=None: dict(
            resources if resources is not None else {"effective_workers": 1, "cores_per_worker": 1}
        ),
    )

    def default_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        seen["run_pending_calls"] += 1
        return {
            "status": "complete",
            "counts": {
                "obligations": len(call_obligations),
                "done": len(call_obligations),
                "failed": 0,
                "skipped": 0,
                "reused": 0,
                "executed": len(call_obligations),
            },
        }

    monkeypatch.setattr(planning_api, "run_pending", run_pending or default_run_pending)
    return seen


def qc_payload(*, obligations: list[dict] | None = None, reaction_id: str | None = None) -> dict:
    payload: dict = {"graph": {"reactions": []}, "profile": "L2"}
    if obligations is not None:
        payload["obligations"] = obligations
    if reaction_id is not None:
        payload["reaction_id"] = reaction_id
    return payload


def obligation(obligation_id: str, job_type: str = "geometry_opt") -> dict:
    return {
        "obligation_id": obligation_id,
        "job_key": f"key-{obligation_id}",
        "job_type": job_type,
        "level": "L2",
        "profile_id": "v5_L2_test",
        "job_spec": job_type,
        "role": "product",
    }


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


# --------------------------------------------------------------------------
# registry invariants (the task card's asynchronous command list)
# --------------------------------------------------------------------------


def test_async_command_registry_invariants() -> None:
    from rph_service.commands import COMMANDS
    from rph_service.jobs import COMPUTE_LANE, CONTROL_LANE

    expected_async = {
        "qc.run",
        "qc.resume",
        "qc.cancel",
        "qc.recheck",
        "features.extract",
        "fields.request",
        "ml.fit",
        "ml.evaluate",
    }
    for command_type in expected_async:
        spec = COMMANDS[command_type]
        assert spec.async_mode is True, command_type
        assert spec.job_runner is not None, command_type
        assert spec.handler is None, command_type
        assert spec.lane in (COMPUTE_LANE, CONTROL_LANE), command_type
    assert COMMANDS["qc.cancel"].lane == CONTROL_LANE
    assert COMMANDS["qc.run"].validate_payload is not None
    assert COMMANDS["qc.run"].registers_run is True
    assert COMMANDS["qc.resume"].registers_run is True
    # Synchronous commands keep a plain handler and no job runner.
    for command_type in ("project.create", "qc.plan", "literature.patch"):
        spec = COMMANDS[command_type]
        assert spec.async_mode is False
        assert spec.handler is not None
        assert spec.job_runner is None


# --------------------------------------------------------------------------
# accepted + job.progress events
# --------------------------------------------------------------------------


def test_qc_run_is_accepted_immediately_and_publishes_progress(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = install_fake_planning(
        monkeypatch, obligations=[obligation("ob1"), obligation("ob2")]
    )
    command = make_command(
        "qc.run", "run", "run-progress", payload=qc_payload(obligations=[obligation("ob1"), obligation("ob2")])
    )
    result = run(runtime, command, actor=AGENT)

    # The caller gets ``accepted`` before the handler has done its work (10.5).
    assert result.status == "accepted"
    assert result.result["job_id"] == command.command_id
    assert result.event_seq is not None
    assert "job.progress" in result.result["note"]

    row = wait_for_operation(runtime, command.command_id)
    assert row["status"] == "succeeded"
    assert seen["run_pending_calls"] == 2

    records = job_events(runtime, "run-progress")
    stages = progress_stages(records)
    for expected in ("planning", "planned", "obligation_done", "completed"):
        assert expected in stages, stages
    assert stages.count("obligation_done") == 2
    planned = next(record for record in records if record.payload.get("stage") == "planned")
    assert planned.payload["total"] == 2
    completed = next(record for record in records if record.payload.get("stage") == "completed")
    assert completed.payload["counts"]["done"] == 2
    assert completed.payload["run_id"] == "run-progress"

    # The command lifecycle events live on the run stream; the run registry row
    # exists for the read model.
    run_stream = [record.event_type for record in events_module.read_events(runtime.db, stream="run:run-progress")]
    assert run_stream == ["command.accepted", "command.succeeded"]
    run_row = runtime.db.get_run("run-progress")
    assert run_row is not None and run_row["status"] == "complete"
    assert json.loads(run_row["summary_json"])["counts"]["done"] == 2

    # Replaying the same command id does not start a second job.
    replay = run(runtime, command, actor=AGENT)
    assert replay.replayed is True
    assert replay.status == "succeeded"


def test_async_worker_runs_without_an_open_transaction(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-4 extension: the long asynchronous handler never holds a transaction."""

    entered = threading.Event()
    release = threading.Event()
    observed: dict = {}

    def blocking_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        observed["in_transaction"] = runtime.db.in_transaction
        probe = sqlite3.connect(str(runtime.config.db_path), timeout=5)
        probe.row_factory = sqlite3.Row
        try:
            probe.execute("BEGIN IMMEDIATE")
            observed["second_writer"] = True
            observed["status_during"] = probe.execute(
                "SELECT status FROM operations WHERE command_id = ?",
                (observed["command_id"],),
            ).fetchone()["status"]
            probe.execute("ROLLBACK")
        finally:
            probe.close()
        entered.set()
        assert release.wait(15), "the test never released the handler"
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    install_fake_planning(
        monkeypatch, obligations=[obligation("ob1")], run_pending=blocking_run_pending
    )
    command = make_command("qc.run", "run", "run-c4", payload=qc_payload(obligations=[obligation("ob1")]))
    observed["command_id"] = command.command_id
    result = run(runtime, command)
    assert result.status == "accepted"
    try:
        assert entered.wait(15), "the async worker never started"
        assert observed["in_transaction"] is False
        assert observed["second_writer"] is True
        assert observed["status_during"] == "running"
    finally:
        release.set()
    row = wait_for_operation(runtime, command.command_id)
    assert row["status"] == "succeeded"


# --------------------------------------------------------------------------
# real qc.run wiring (config switch + A4-gated V5 executor; QC itself mocked)
# --------------------------------------------------------------------------


def test_real_qc_run_dispatches_through_the_v5_qc_executor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``qc.run`` real is accepted and calls the V5 API with ``executor={"kind":"qc"}``.

    The real launch path (``RealExecutor`` -> rule-A4 gate -> launch permits)
    stays untouched; this test only asserts the service hands the request to the
    sanctioned V5 API with the real executor kind (the dispatch itself is
    covered by the R3-3/R3-4 executor tests).
    """

    import rph_core.v5.planning.api as planning_api

    seen: dict = {}

    monkeypatch.setattr(planning_api, "load_profile", lambda level, config=None: {"level": level})
    monkeypatch.setattr(planning_api, "plan_jobs", lambda graph, profile: [obligation("ob1")])
    monkeypatch.setattr(
        planning_api,
        "resolve_resources",
        lambda resources=None, config=None: {"effective_workers": 1, "cores_per_worker": 1},
    )

    def fake_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        seen["executor"] = kwargs.get("executor")
        seen["config"] = kwargs.get("config")
        seen["out_dir"] = Path(kwargs["out_dir"])
        seen["obligation_id"] = call_obligations[0]["obligation_id"]
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    monkeypatch.setattr(planning_api, "run_pending", fake_run_pending)
    config = ServiceConfig(data_root=tmp_path / "data-root-real", compute_enabled=True)
    with ServiceRuntime.open(config) as runtime:
        command = make_command(
            "qc.run",
            "run",
            "run-real",
            payload=qc_payload(obligations=[obligation("ob1")], reaction_id="rx-real"),
            execution_mode="real",
        )
        accepted = run(runtime, command, actor=AGENT)
        assert accepted.status == "accepted"
        row = wait_for_operation(runtime, command.command_id)
        assert row["status"] == "succeeded", operation_error(row)
        assert seen["executor"] == {"kind": "qc"}
        assert isinstance(seen["config"], dict)  # loaded once from defaults.yaml
        assert seen["obligation_id"] == "ob1"
        run_row = runtime.db.get_run("run-real")
        assert run_row["execution_mode"] == "real"
        assert runtime.db.get_run("run-real")["reaction_id"] == "rx-real"
        assert json.loads(row["result_json"])["executor"] == "qc"


def test_real_qc_run_stays_disabled_when_compute_is_off(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule C5 / C-8: compute_enabled=false is checked before acceptance (403)."""

    install_fake_planning(monkeypatch, obligations=[obligation("ob1")])
    command = make_command(
        "qc.run",
        "run",
        "run-real-off",
        payload=qc_payload(obligations=[obligation("ob1")]),
        execution_mode="real",
    )
    with pytest.raises(CommandError) as info:
        run(runtime, command)
    assert info.value.code == "disabled_feature"
    assert info.value.status == 403
    assert "compute_enabled=false" in info.value.message
    assert runtime.db.get_operation(command.command_id) is None


# --------------------------------------------------------------------------
# SSE progress streaming
# --------------------------------------------------------------------------
    def slightly_slow_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        time.sleep(0.03)
        return {"status": "complete", "counts": {"done": len(call_obligations), "failed": 0}}

    install_fake_planning(
        monkeypatch, obligations=[obligation("ob1")], run_pending=slightly_slow_run_pending
    )
    command = make_command("qc.run", "run", "run-sse", payload=qc_payload(obligations=[obligation("ob1")]))
    run_id = command.aggregate_id

    async def scenario() -> list[str]:
        loop = asyncio.get_running_loop()
        runtime.bus.bind_loop(loop)
        head = events_module.head_seq(runtime.db)
        frames: list[str] = []

        async def listener() -> None:
            generator = events_module.sse_stream(
                runtime.db,
                runtime.bus,
                after_seq=head,
                stream=f"job:{run_id}",
                follow=True,
                keepalive_seconds=0,
                poll_seconds=0.02,
            )
            try:
                async for frame in generator:
                    frames.append(frame)
                    if "event: job.progress" in frame and '"stage":"completed"' in frame:
                        break
            finally:
                await generator.aclose()

        async def fire() -> None:
            await asyncio.sleep(0.05)
            await asyncio.to_thread(run, runtime, command)

        try:
            await asyncio.wait_for(asyncio.gather(listener(), fire()), timeout=20)
        finally:
            runtime.bus.unbind_loop()
        return frames

    frames = asyncio.run(scenario())
    assert any("event: job.progress" in frame for frame in frames)
    payloads = [
        json.loads(frame.split("data: ", 1)[1])
        for frame in frames
        if "event: job.progress" in frame
    ]
    stages = [payload.get("payload", {}).get("stage") for payload in payloads]
    assert "running" in stages and "completed" in stages, stages
    assert all(payload["stream"] == f"job:{run_id}" for payload in payloads)


# --------------------------------------------------------------------------
# cancellation (cooperative, control lane)
# --------------------------------------------------------------------------


def test_qc_cancel_is_cooperative_and_not_queued_behind_the_job(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        calls.append(str(call_obligations[0].get("obligation_id")))
        if len(calls) == 1:
            entered.set()
            assert release.wait(15), "the test never released the handler"
        return {"status": "complete", "counts": {"done": len(call_obligations), "failed": 0}}

    obligations = [obligation("ob1"), obligation("ob2"), obligation("ob3")]
    install_fake_planning(monkeypatch, obligations=obligations, run_pending=blocking_run_pending)
    run_command = make_command(
        "qc.run", "run", "run-cancel", payload=qc_payload(obligations=obligations)
    )
    accepted = run(runtime, run_command)
    assert accepted.status == "accepted"
    assert entered.wait(15), "the async worker never started"

    cancel_command = make_command(
        "qc.cancel",
        "run",
        "run-cancel",
        expected_revision=1,
        payload={"reason": "test cancellation"},
    )
    cancel_result = run(runtime, cancel_command)
    assert cancel_result.status == "accepted"
    # The control lane must complete while the compute job is still blocked.
    cancel_row = wait_for_operation(runtime, cancel_command.command_id, timeout=15)
    assert cancel_row["status"] == "succeeded"
    cancel_value = json.loads(cancel_row["result_json"])
    assert cancel_value["cancel_requested"] is True
    assert run_command.command_id in cancel_value["cancelled_commands"]

    release.set()
    failed_row = wait_for_operation(runtime, run_command.command_id)
    assert failed_row["status"] == "failed"
    assert operation_error(failed_row)["code"] == "cancelled"
    assert calls == ["ob1"], calls
    assert runtime.db.get_run("run-cancel")["status"] == "cancelled"
    cancelled = [record for record in job_events(runtime, "run-cancel") if record.payload.get("stage") == "cancelled"]
    assert cancelled and cancelled[-1].payload["completed"] == 1

    # No stale cancellation row is left behind for the next run.
    assert runtime.db.get_cancellation(run_command.command_id) is None


# --------------------------------------------------------------------------
# C-5: restart recovery / idempotency / attempt isolation
# --------------------------------------------------------------------------


def test_c5_restart_recovery_records_interrupted_without_recomputing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = ServiceConfig(data_root=tmp_path / "data-root-c5")
    counter = {"calls": 0}

    def counting_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        counter["calls"] += 1
        return {"status": "complete", "counts": {"done": len(call_obligations), "failed": 0}}

    install_fake_planning(
        monkeypatch,
        obligations=[obligation("ob1")],
        run_pending=counting_run_pending,
    )

    request = make_command(
        "qc.run",
        "run",
        "run-interrupted",
        payload=qc_payload(obligations=[obligation("ob1")]),
        command_id="cmd_interrupted",
        idempotency_key="idem_interrupted",
    )
    run_dir = config.runs_dir / "run-interrupted"
    run_dir.mkdir(parents=True, exist_ok=True)

    first = ServiceRuntime.open(config)
    try:
        # Fabricate exactly the persisted state a hard crash leaves behind: the
        # accept transaction committed, the worker flipped the operation to
        # ``running`` and then the process died.
        with first.db.transaction() as conn:
            first.db.set_revision(conn, "run", "run-interrupted", 1, request.command_id)
            first.db.insert_operation(conn, command=request, actor=HUMAN, status="accepted", revision_after=1)
            first.db.mark_operation_running(conn, request.command_id)
            first.db.upsert_run(
                conn,
                run_id="run-interrupted",
                command_id=request.command_id,
                command_type="qc.run",
                execution_mode="dry_run",
                run_dir=str(run_dir),
                status="running",
                reaction_id="rx-c5",
            )
    finally:
        first.close()

    second = ServiceRuntime.open(config)
    try:
        assert second.recovery is not None
        interrupted = second.recovery["interrupted_commands"]
        assert [item["command_id"] for item in interrupted] == [request.command_id]

        row = second.db.get_operation(request.command_id)
        assert row["status"] == "failed"
        assert operation_error(row)["code"] == "interrupted"
        assert second.db.get_run("run-interrupted")["status"] == "interrupted"
        recovered_events = [
            record
            for record in events_module.read_events(second.db)
            if record.payload.get("recovered")
        ]
        assert len(recovered_events) == 1
        assert recovered_events[0].event_type == "command.failed"

        # Rule C-5: resubmitting the same command observes the interrupted
        # outcome and never re-executes the job (monkeypatched counter stays 0).
        with pytest.raises(CommandError) as info:
            run(second, request)
        assert info.value.code == "interrupted"
        assert counter["calls"] == 0

        # A *new* command may run again -- recovery only prevents duplicate work.
        retry = make_command(
            "qc.run",
            "run",
            "run-interrupted",
            expected_revision=1,
            payload=qc_payload(obligations=[obligation("ob1")]),
        )
        accepted = run(second, retry)
        assert accepted.status == "accepted"
        wait_for_operation(second, retry.command_id)
        assert counter["calls"] == 1
    finally:
        second.close()


def test_c5_resume_after_restart_reuses_done_obligations(tmp_path: Path) -> None:
    """A resumed run after a restart reuses the job ledger / asset file (no recompute)."""

    graph = json.loads(GRAPH_FIXTURE.read_text(encoding="utf-8"))
    payload = {"graph": graph, "profile": "L4", "reaction_id": "rx-resume", "project_id": "p-resume"}
    config = ServiceConfig(data_root=tmp_path / "data-root-resume")

    first = ServiceRuntime.open(config)
    try:
        command = make_command("qc.run", "run", "run-resume", payload=payload)
        result = run(first, command)
        assert result.status == "accepted"
        row = wait_for_operation(first, command.command_id, timeout=60)
        assert row["status"] == "succeeded"
        first_result = json.loads(row["result_json"])
        assert first_result["executor"] == "dry_run"
        assert first_result["counts"]["executed"] > 0
        assert first_result["counts"]["reused"] == 0
        run_dir = Path(first_result["out_dir"])
        assert run_dir.is_relative_to(config.data_root)
        asset_bytes = (run_dir / "qc_asset.v1.json").read_bytes()
        assert (run_dir / "job_state.sqlite").is_file()
    finally:
        first.close()

    second = ServiceRuntime.open(config)
    try:
        resume = make_command(
            "qc.resume", "run", "run-resume", expected_revision=1, payload=payload
        )
        accepted = run(second, resume)
        assert accepted.status == "accepted"
        row = wait_for_operation(second, resume.command_id, timeout=60)
        assert row["status"] == "succeeded"
        resumed = json.loads(row["result_json"])
        assert resumed["resume"] is True
        assert resumed["counts"]["executed"] == 0, resumed
        assert resumed["counts"]["reused"] == first_result["counts"]["done"], resumed
        assert resumed["status"] == "complete"
        # The deterministic dry-run assets were not rewritten.
        assert (run_dir / "qc_asset.v1.json").read_bytes() == asset_bytes
        assert second.db.get_run("run-resume")["status"] == "complete"
        # A no-recompute resume still publishes progress (planning -> completed).
        stages = progress_stages(job_events(second, "run-resume"))
        assert "planned" in stages and "completed" in stages
    finally:
        second.close()


def test_second_process_on_the_same_data_root_is_refused_while_a_job_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()

    def blocking_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        entered.set()
        assert release.wait(15), "the test never released the handler"
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    install_fake_planning(
        monkeypatch, obligations=[obligation("ob1")], run_pending=blocking_run_pending
    )
    config = ServiceConfig(data_root=tmp_path / "data-root-single")
    first = ServiceRuntime.open(config)
    try:
        command = make_command("qc.run", "run", "run-single", payload=qc_payload(obligations=[obligation("ob1")]))
        accepted = run(first, command)
        assert accepted.status == "accepted"
        assert entered.wait(15), "the async worker never started"
        with pytest.raises(DataRootBusy):
            ServiceRuntime.open(config)
    finally:
        release.set()
        wait_for_operation(first, command.command_id)
        first.close()


# --------------------------------------------------------------------------
# run queries / attempt-directory logs / energy profile placeholder
# --------------------------------------------------------------------------


pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from rph_service.api import create_app  # noqa: E402


def login(runtime: ServiceRuntime, client: TestClient) -> None:
    bootstrap = runtime.identity.bootstrap_human()
    response = client.post("/api/rph/v1/session/link", json={"nonce": bootstrap["link"]["nonce"]})
    assert response.status_code == 200, response.text


def poll_command(client: TestClient, command_id: str, *, timeout: float = 25.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/rph/v1/commands/{command_id}")
        assert response.status_code == 200, response.text
        value = response.json()["value"]
        if value["status"] in ("succeeded", "failed"):
            return value
        time.sleep(0.02)
    raise AssertionError(f"command {command_id} did not finish in {timeout}s")


def start_fake_run(
    runtime: ServiceRuntime,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run_id: str,
    reaction_id: str,
    obligation_id: str = "ob1",
) -> dict:
    def fake_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        # Write the two read-model artifacts the real runner also writes, so the
        # query endpoints have a manifest to project (metadata only either way).
        out_dir = Path(kwargs["out_dir"])
        (out_dir / "qc_asset.v1.json").write_text(
            json.dumps({"schema_version": "qc_asset.v1", "run_id": run_id, "assets": []}),
            encoding="utf-8",
        )
        (out_dir / "run_manifest.v1.json").write_text(
            json.dumps(
                {
                    "schema_version": "run_manifest.v1",
                    "run_id": run_id,
                    "status": "complete",
                    "executor": "dry_run",
                    "counts": {"obligations": 1, "done": 1, "failed": 0},
                    "obligations": [
                        {
                            "obligation_id": obligation_id,
                            "job_type": "geometry_opt",
                            "status": "done",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return {
            "status": "complete",
            "counts": {"obligations": 1, "done": 1, "failed": 0},
        }

    install_fake_planning(
        monkeypatch,
        obligations=[obligation(obligation_id)],
        run_pending=fake_run_pending,
    )
    command = make_command(
        "qc.run",
        "run",
        run_id,
        payload=qc_payload(obligations=[obligation(obligation_id)], reaction_id=reaction_id),
    )
    response = client.post("/api/rph/v1/commands", json=command.to_dict())
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["value"]["status"] == "accepted"
    assert body["value"]["result"]["job_id"] == command.command_id
    polled = poll_command(client, command.command_id)
    assert polled["status"] == "succeeded"
    assert polled["result"]["run_id"] == run_id
    return polled


def seed_attempt_directories(run_dir: Path, obligation_id: str = "ob1") -> None:
    job_dir = run_dir / "work" / "jobs" / obligation_id
    attempt_1 = job_dir / "attempt-1"
    attempt_2 = job_dir / "attempt-2"
    attempt_1.mkdir(parents=True)
    attempt_2.mkdir(parents=True)
    (attempt_1 / "orca.out").write_text("attempt one\n", encoding="utf-8")
    (attempt_2 / "orca.out").write_text(
        "attempt two latest\nORCA TERMINATED NORMALLY\n", encoding="utf-8"
    )
    (attempt_2 / "traj.xyz").write_text("3\nframe\nC 0 0 0\n", encoding="utf-8")
    (attempt_2 / "large.out").write_text("y" * 12_000, encoding="utf-8")
    (attempt_2 / "output.bin").write_bytes(b"\x00\x01\x02binary" * 2048)


def test_run_and_attempt_log_queries_never_return_binary_or_large_bytes(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False)
    with client:
        login(runtime, client)
        polled = start_fake_run(
            runtime, client, monkeypatch, run_id="run-logs", reaction_id="rx-logs"
        )
        run_dir = Path(polled["result"]["out_dir"])
        seed_attempt_directories(run_dir)

        # -- GET /reactions/{rid}/runs ------------------------------------
        response = client.get("/api/rph/v1/reactions/rx-logs/runs")
        assert response.status_code == 200, response.text
        runs = response.json()["value"]
        assert [item["run_id"] for item in runs] == ["run-logs"]
        assert runs[0]["reaction_id"] == "rx-logs"
        assert runs[0]["status"] == "complete"
        assert runs[0]["summary"]["counts"]["done"] == 1

        # -- GET /runs/{run_id} -------------------------------------------
        response = client.get("/api/rph/v1/runs/run-logs")
        assert response.status_code == 200, response.text
        detail = response.json()["value"]
        assert detail["run_id"] == "run-logs"
        assert detail["execution_mode"] == "dry_run"
        assert detail["manifest"]["run_id"] == "run-logs"
        assert detail["manifest"]["counts"]["done"] == 1
        assert detail["attempts"] == [
            {"obligation_id": "ob1", "attempts": 2, "legacy_layout": False}
        ]
        artifact_names = {item["name"] for item in detail["artifacts"]}
        assert "qc_asset.v1.json" in artifact_names
        assert "run_manifest.v1.json" in artifact_names
        # Metadata only: the response never embeds an artifact payload.
        assert "binary" not in json.dumps(detail["artifacts"])

        # -- GET /runs/{run_id}/logs/{obligation_id} ----------------------
        response = client.get("/api/rph/v1/runs/run-logs/logs/ob1")
        assert response.status_code == 200, response.text
        logs = response.json()["value"]
        assert logs["latest_attempt"] == 2
        assert [item["attempt"] for item in logs["attempts"]] == [2, 1]
        latest = logs["attempts"][0]
        assert latest["layout"] == "attempt"
        assert latest["directory"] == "work/jobs/ob1/attempt-2"
        files = {item["name"]: item for item in latest["files"]}
        assert "attempt two latest" in files["orca.out"]["content"]
        assert files["orca.out"]["content_truncated"] is False
        # Binary artifacts report metadata only -- no bytes, no preview.
        assert files["output.bin"]["binary"] is True
        assert files["output.bin"]["content"] is None
        assert files["output.bin"]["size_bytes"] == len(b"\x00\x01\x02binary" * 2048)
        # Large text is truncated to the bounded preview.
        assert files["large.out"]["content_truncated"] is True
        assert len(files["large.out"]["content"]) <= logs["preview_bytes"]
        assert "y" * 5000 not in response.text
        assert response.text.count("y") < 6000
        assert "\\u0000" not in response.text
        assert len(response.content) < 40_000

        # An unknown obligation / run is a clean 404 envelope.
        missing = client.get("/api/rph/v1/runs/run-logs/logs/ob-does-not-exist")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "not_found"
        missing_run = client.get("/api/rph/v1/runs/run-does-not-exist")
        assert missing_run.status_code == 404

        # -- energy profile: R4-1d reaction -> run projection; the fake run has
        # no energy_profile.v1 artifact, so it is a clean 404 with a reason code.
        profile = client.get("/api/rph/v1/reactions/rx-logs/energy-profile")
        assert profile.status_code == 404, profile.text
        error = profile.json()["error"]
        assert error["code"] == "not_found"
        assert error["reason_code"] == "energy_profile_missing"
        assert error["read_only"] is True
        assert error["dto_version"] == "rph.projection.v1"
        assert [run["run_id"] for run in error["runs"]] == ["run-logs"]
        assert error["deferred"], "missing artifacts always carry a deferral marker"
        assert "energy_profile.v1" in error["message"]


def test_run_logs_reject_unsafe_obligation_ids(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rph_service.runs import run_logs

    install_fake_planning(monkeypatch, obligations=[obligation("ob1")])
    command = make_command("qc.run", "run", "run-unsafe", payload=qc_payload())
    run(runtime, command)
    wait_for_operation(runtime, command.command_id)
    for unsafe in ("..", "../escape", "a/b", "a\\b", ""):
        with pytest.raises(CommandError) as info:
            run_logs(runtime, "run-unsafe", unsafe)
        assert info.value.code == "invalid_payload", unsafe


def test_async_api_accepts_with_202_and_event_stream_has_progress(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False)
    with client:
        login(runtime, client)
        install_fake_planning(
            monkeypatch,
            obligations=[obligation("ob1")],
            run_pending=lambda call_obligations, call_resources, **kwargs: {  # noqa: ARG005
                "status": "complete",
                "counts": {"done": 1, "failed": 0},
            },
        )
        command = make_command("qc.run", "run", "run-http", payload=qc_payload())
        response = client.post("/api/rph/v1/commands", json=command.to_dict())
        assert response.status_code == 202, response.text
        assert response.json()["value"]["status"] == "accepted"
        poll_command(client, command.command_id)

        events = client.get("/api/rph/v1/events?stream=job:run-http&follow=false")
        assert events.status_code == 200
        frames = events.text
        assert "event: job.progress" in frames
        assert '"stage":"completed"' in frames
        assert '"run_id":"run-http"' in frames


# --------------------------------------------------------------------------
# resource limits (section 10.2: job count / cores / runtime)
# --------------------------------------------------------------------------


def test_resource_limit_job_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entered = threading.Event()
    release = threading.Event()

    def blocking_run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        entered.set()
        assert release.wait(15), "the test never released the handler"
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    install_fake_planning(
        monkeypatch, obligations=[obligation("ob1")], run_pending=blocking_run_pending
    )
    config = ServiceConfig(data_root=tmp_path / "data-root-workers", max_workers=1)
    with ServiceRuntime.open(config) as runtime:
        first = make_command("qc.run", "run", "run-w1", payload=qc_payload())
        assert run(runtime, first).status == "accepted"
        assert entered.wait(15)
        try:
            second = make_command("qc.run", "run", "run-w2", payload=qc_payload())
            with pytest.raises(CommandError) as info:
                run(runtime, second)
            assert info.value.code == "resource_limit"
            assert info.value.status == 429
            assert info.value.details["limit"] == "max_workers"
            # The refused submission is recorded failed (no ghost accepted job).
            refused = runtime.db.get_operation(second.command_id)
            assert refused["status"] == "failed"
        finally:
            release.set()
            wait_for_operation(runtime, first.command_id)


def test_resource_limit_cores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import rph_core.v5.planning.api as planning_api

    monkeypatch.setattr(planning_api, "load_profile", lambda level, config=None: {"level": level})
    monkeypatch.setattr(planning_api, "plan_jobs", lambda graph, profile: [obligation("ob1")])
    monkeypatch.setattr(
        planning_api,
        "resolve_resources",
        lambda resources=None, config=None: {"effective_workers": 1, "cores_per_worker": 8},
    )
    monkeypatch.setattr(
        planning_api,
        "run_pending",
        lambda obligations, resources, **kwargs: {"status": "complete", "counts": {"done": 1}},
    )
    config = ServiceConfig(data_root=tmp_path / "data-root-cores", max_cores=2)
    with ServiceRuntime.open(config) as runtime:
        command = make_command("qc.run", "run", "run-cores", payload=qc_payload())
        with pytest.raises(CommandError) as info:
            run(runtime, command)
        assert info.value.code == "resource_limit"
        assert info.value.details["limit"] == "max_cores"
        assert info.value.details["requested"] == 8
        assert info.value.details["configured"] == 2


def test_resource_limit_runtime_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def run_pending(call_obligations, call_resources, **kwargs):  # noqa: ARG001
        calls.append(str(call_obligations[0].get("obligation_id")))
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    install_fake_planning(
        monkeypatch,
        obligations=[obligation("ob1"), obligation("ob2")],
        run_pending=run_pending,
    )
    config = ServiceConfig(data_root=tmp_path / "data-root-budget", max_runtime_seconds=1)
    with ServiceRuntime.open(config) as runtime:
        ticks = [0.0, 0.0, 5.0]
        runtime.jobs.clock = lambda: ticks.pop(0) if ticks else 5.0
        command = make_command(
            "qc.run",
            "run",
            "run-budget",
            payload=qc_payload(obligations=[obligation("ob1"), obligation("ob2")]),
        )
        assert run(runtime, command).status == "accepted"
        row = wait_for_operation(runtime, command.command_id)
        assert row["status"] == "failed"
        error = operation_error(row)
        assert error["code"] == "resource_limit"
        assert error["limit"] == "max_runtime_seconds"
        assert error["configured"] == 1
        # Only the first obligation was dispatched; the budget stopped the batch.
        assert calls == ["ob1"], calls
        assert runtime.db.get_run("run-budget")["status"] == "failed"


# --------------------------------------------------------------------------
# features / fields / ML asynchronous commands
# --------------------------------------------------------------------------


def test_features_extract_is_an_async_job(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rph_features.api as features_api

    calls: list[int] = []

    def fake_extract(graph, asset_index, specs=None, *, work_dir=None):  # noqa: ARG001
        calls.append(1)
        return {"schema_version": "features.v1", "feature_pack": "intrinsic"}

    monkeypatch.setattr(features_api, "extract_features", fake_extract)
    command = make_command(
        "features.extract", "run", "run-features", payload={"graph": {"reactions": []}}
    )
    accepted = run(runtime, command)
    assert accepted.status == "accepted"
    row = wait_for_operation(runtime, command.command_id)
    assert row["status"] == "succeeded"
    result = json.loads(row["result_json"])
    assert result["bundle"]["schema_version"] == "features.v1"
    assert calls == [1]
    stages = progress_stages(job_events(runtime, "run-features"))
    assert "extracting" in stages and "completed" in stages


def test_fields_request_is_accepted_then_fails_with_disabled_feature(
    runtime: ServiceRuntime,
) -> None:
    command = make_command(
        "fields.request",
        "reaction",
        "rx-fields",
        payload={"reaction_id": "rx-fields"},
    )
    accepted = run(runtime, command)
    assert accepted.status == "accepted"
    row = wait_for_operation(runtime, command.command_id)
    assert row["status"] == "failed"
    error = operation_error(row)
    assert error["code"] == "disabled_feature"
    text = error["message"] + json.dumps(error)
    assert "R3-5" in text or "R4-3" in text
    stages = progress_stages(job_events(runtime, "rx-fields"))
    assert "checking_capability" in stages


def test_ml_fit_and_evaluate_are_async_jobs(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service wiring for ``ml.fit`` / ``ml.evaluate`` (ML itself is stubbed).

    The ML computation belongs to the T workstream and is covered by its own
    tests; this test only asserts that the service accepts the command, resolves
    the data-root paths, runs the job asynchronously and publishes the outcome.
    A stub ``rph_ml.api`` module is installed so the R4-1b wiring check does not
    couple to the cross-workstream ``rph_ml/**`` refactor that R3-5 is doing in
    parallel (the worktree package is not a stable dependency mid-round).
    """

    import sys
    import types

    calls: list[str] = []

    def fake_fit(observations, features, out_dir, **kwargs):  # noqa: ARG001
        calls.append("fit")
        return {"status": "ok", "n_trainable": 3, "artifacts": {}}

    def fake_evaluate(observations, features, out_dir, **kwargs):  # noqa: ARG001
        calls.append("evaluate")
        return {"status": "ok", "n_trainable": 3}

    ml_api = types.ModuleType("rph_ml.api")
    ml_api.fit_models = fake_fit  # type: ignore[attr-defined]
    ml_api.evaluate = fake_evaluate  # type: ignore[attr-defined]
    ml_package = types.ModuleType("rph_ml")
    ml_package.api = ml_api  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rph_ml", ml_package)
    monkeypatch.setitem(sys.modules, "rph_ml.api", ml_api)

    observations = runtime.config.data_root / "ml" / "observations.parquet"
    observations.parent.mkdir(parents=True, exist_ok=True)
    observations.write_bytes(b"placeholder")

    fit = make_command(
        "ml.fit",
        "project",
        "p-ml",
        payload={"observations": str(observations.relative_to(runtime.config.data_root))},
    )
    assert run(runtime, fit).status == "accepted"
    row = wait_for_operation(runtime, fit.command_id)
    assert row["status"] == "succeeded"
    assert json.loads(row["result_json"])["result"]["status"] == "ok"
    out_dir = Path(json.loads(row["result_json"])["out_dir"])
    assert out_dir.is_relative_to(runtime.config.data_root)

    evaluate = make_command(
        "ml.evaluate",
        "project",
        "p-ml",
        expected_revision=1,
        payload={
            "observations": str(observations),
            "out_dir": str(out_dir),
        },
    )
    assert run(runtime, evaluate).status == "accepted"
    row = wait_for_operation(runtime, evaluate.command_id)
    assert row["status"] == "succeeded"
    assert json.loads(row["result_json"])["result"]["status"] == "ok"
    assert calls == ["fit", "evaluate"]

    # A missing observations file is rejected *before* acceptance (fail fast).
    missing = make_command(
        "ml.fit", "project", "p-ml", payload={"observations": "ml/does-not-exist.parquet"}
    )
    with pytest.raises(CommandError) as info:
        run(runtime, missing)
    assert info.value.code == "invalid_payload"


def test_async_payload_validation_happens_before_accept(runtime: ServiceRuntime) -> None:
    # No graph -> synchronous 400, no operation row is written.
    command = make_command("qc.run", "run", "run-bad", payload={"profile": "L2"})
    with pytest.raises(CommandError) as info:
        run(runtime, command)
    assert info.value.code == "invalid_payload"
    assert runtime.db.get_operation(command.command_id) is None


# --------------------------------------------------------------------------
# qc.recheck stays a read-only asynchronous job
# --------------------------------------------------------------------------


def test_qc_recheck_is_an_async_read_only_job(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rph_core.v5.planning.recheck as recheck_module

    seen: dict = {}

    def fake_recheck(run_dir, *, obligation=None, apply=False, graph_path=None):  # noqa: ARG001
        seen.update(run_dir=str(run_dir), obligation=obligation, apply=apply)
        return {"schema_version": "irc_recheck.v1", "status": "not_recoverable"}

    monkeypatch.setattr(recheck_module, "recheck_run", fake_recheck)
    run_dir = runtime.config.runs_dir / "run-recheck"
    run_dir.mkdir(parents=True, exist_ok=True)
    command = make_command(
        "qc.recheck", "run", "run-recheck", payload={"run_dir": str(run_dir)}
    )
    accepted = run(runtime, command)
    assert accepted.status == "accepted"
    row = wait_for_operation(runtime, command.command_id)
    assert row["status"] == "succeeded"
    assert json.loads(row["result_json"])["report"]["status"] == "not_recoverable"
    assert seen["apply"] is False
    assert Path(seen["run_dir"]) == run_dir
