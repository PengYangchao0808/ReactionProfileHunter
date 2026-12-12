"""Rule C command boundary (R4-1a): C-1, C-2, immutable fields, disabled features.

``project.create`` / ``project.configure`` run for real against a temporary RPH-E
workspace (cheap, no compute).  Planning/QC handlers are exercised through
monkeypatched V5 APIs so the tests never start a real calculation or write a run
directory outside ``tmp_path``.
"""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path

import pytest

from rph_service import commands
from rph_service.application import CommandRequest, ServiceRuntime, execute_command
from rph_service.config import ServiceConfig, load_config
from rph_service.errors import CommandError
from rph_service.events import read_events
from rph_service.identity import Actor
from rph_service.util import payload_digest

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")
AGENT = Actor(actor_id="agent", kind="agent", credential_id="cred-agent", display_name="Agent")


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


def expect_error(callable_, code: str) -> CommandError:
    with pytest.raises(CommandError) as info:
        callable_()
    assert info.value.code == code, f"expected {code}, got {info.value.code}: {info.value}"
    return info.value


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


# --------------------------------------------------------------------------
# project commands + operation log
# --------------------------------------------------------------------------


def test_project_create_records_operation_and_events(runtime: ServiceRuntime) -> None:
    result = run(runtime, make_command("project.create", "project", "p1", payload={"title": "One"}))

    assert result.status == "succeeded"
    assert result.revision == 1
    assert result.replayed is False
    assert runtime.workspace.read_project("p1")["title"] == "One"

    operation = runtime.db.get_operation(result.command_id)
    assert operation["status"] == "succeeded"
    assert operation["actor_id"] == "human"
    assert operation["expected_revision"] == 0
    events = [event.event_type for event in read_events(runtime.db)]
    assert events == ["command.accepted", "command.succeeded"]


def test_project_configure_revision_chain(runtime: ServiceRuntime) -> None:
    create = run(runtime, make_command("project.create", "project", "p1", payload={"title": "One"}))
    assert create.revision == 1

    configure = run(
        runtime,
        make_command(
            "project.configure",
            "project",
            "p1",
            expected_revision=create.revision,
            payload={"project_id": "p1", "trusted_reviewers": ["human", "human"]},
        ),
    )
    assert configure.status == "succeeded"
    assert configure.revision == 2
    assert runtime.project_config("p1")["trusted_reviewers"] == ["human"]


def test_project_configure_requires_existing_project(runtime: ServiceRuntime) -> None:
    error = expect_error(
        lambda: run(
            runtime,
            make_command("project.configure", "project", "missing", payload={"project_id": "missing"}),
        ),
        "not_found",
    )
    assert error.status == 404


# --------------------------------------------------------------------------
# C-1: two writers, stale expected_revision -> conflict, no overwrite
# --------------------------------------------------------------------------


def test_c1_stale_revision_conflicts_without_overwrite(runtime: ServiceRuntime) -> None:
    create = run(runtime, make_command("project.create", "project", "p1", payload={"title": "First"}))
    assert create.revision == 1

    good = run(
        runtime,
        make_command(
            "project.configure",
            "project",
            "p1",
            expected_revision=1,
            payload={"project_id": "p1", "trusted_reviewers": ["alice"]},
        ),
    )
    assert good.revision == 2
    config_after_winner = runtime.project_config("p1")

    # A second writer still believes the aggregate is at revision 1.
    stale = expect_error(
        lambda: run(
            runtime,
            make_command(
                "project.configure",
                "project",
                "p1",
                expected_revision=1,
                payload={"project_id": "p1", "trusted_reviewers": ["mallory"]},
            ),
        ),
        "revision_conflict",
    )
    assert stale.status == 409
    assert stale.details["current_revision"] == 2
    assert runtime.project_config("p1") == config_after_winner
    assert runtime.config.db_path.is_file()


# --------------------------------------------------------------------------
# C-2: idempotency key binding + replay
# --------------------------------------------------------------------------


def test_c2_same_key_different_payload_conflicts(runtime: ServiceRuntime) -> None:
    first = run(
        runtime,
        make_command(
            "project.create", "project", "p1", payload={"title": "A"}, idempotency_key="same-key"
        ),
    )
    assert first.status == "succeeded"

    conflict = expect_error(
        lambda: run(
            runtime,
            make_command(
                "project.create", "project", "p1", payload={"title": "B"}, idempotency_key="same-key"
            ),
        ),
        "idempotency_conflict",
    )
    assert conflict.status == 409
    # The conflicting retry never executed: the project still has the first title.
    assert runtime.workspace.read_project("p1")["title"] == "A"


def test_c2_same_key_same_payload_replays_without_reexecution(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []
    original = commands.COMMANDS["project.create"]

    def counting_handler(ctx, payload):
        calls.append(dict(payload))
        assert original.handler is not None
        return original.handler(ctx, payload)

    monkeypatch.setitem(
        commands.COMMANDS, "project.create", dataclasses.replace(original, handler=counting_handler)
    )

    first = run(
        runtime,
        make_command(
            "project.create",
            "project",
            "p1",
            payload={"title": "Only once"},
            idempotency_key="replay-key",
            command_id="cmd_first",
        ),
    )
    assert first.status == "succeeded"
    assert len(calls) == 1

    replay = run(
        runtime,
        make_command(
            "project.create",
            "project",
            "p1",
            payload={"title": "Only once"},
            idempotency_key="replay-key",
            command_id="cmd_retry",
        ),
    )
    assert replay.replayed is True
    assert replay.status == "succeeded"
    assert replay.event_seq == first.event_seq
    assert replay.result == first.result
    assert len(calls) == 1, "an idempotent replay must not re-run the handler"

    # A retry that reuses the original command_id is also a replay, not a rerun.
    same_command = run(
        runtime,
        make_command(
            "project.create",
            "project",
            "p1",
            payload={"title": "Only once"},
            idempotency_key="replay-key",
            command_id="cmd_first",
        ),
    )
    assert same_command.replayed is True
    assert len(calls) == 1
    assert runtime.workspace.read_project("p1")["title"] == "Only once"


def test_failed_command_is_recorded_and_replayed_without_reexecution(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    original = commands.COMMANDS["project.create"]

    def failing_handler(ctx, payload):
        calls.append(ctx.command.command_id)
        raise CommandError("not_found", "simulated missing project")

    monkeypatch.setitem(
        commands.COMMANDS, "project.create", dataclasses.replace(original, handler=failing_handler)
    )
    command = make_command(
        "project.create",
        "project",
        "p-failure",
        payload={"title": "Doomed"},
        idempotency_key="failure-key",
    )
    error = expect_error(lambda: run(runtime, command), "not_found")
    assert error.status == 404
    assert len(calls) == 1

    operation = runtime.db.get_operation(command.command_id)
    assert operation["status"] == "failed"
    assert "simulated missing project" in operation["error_json"]
    event_types = [event.event_type for event in read_events(runtime.db)]
    assert event_types == ["command.accepted", "command.failed"]

    # The same idempotency key observes the recorded failure and never re-runs.
    replay_error = expect_error(
        lambda: run(
            runtime,
            make_command(
                "project.create",
                "project",
                "p-failure",
                payload={"title": "Doomed"},
                idempotency_key="failure-key",
                command_id="cmd_failure_retry",
            ),
        ),
        "not_found",
    )
    assert "simulated missing project" in replay_error.message
    assert len(calls) == 1


def test_immutable_field_rejects_changed_content_for_same_command_id(runtime: ServiceRuntime) -> None:
    run(
        runtime,
        make_command(
            "project.create", "project", "p1", payload={"title": "A"}, command_id="cmd_fixed"
        ),
    )
    error = expect_error(
        lambda: run(
            runtime,
            make_command(
                "project.create",
                "project",
                "p1",
                payload={"title": "B"},
                command_id="cmd_fixed",
            ),
        ),
        "immutable_field",
    )
    assert error.status == 422
    assert "payload_digest" in error.details["immutable_fields"]


def test_payload_digest_mismatch_is_rejected() -> None:
    payload = {"title": "A"}
    with pytest.raises(CommandError) as info:
        CommandRequest.from_mapping(
            {
                "command_id": "cmd_x",
                "command_type": "project.create",
                "aggregate_type": "project",
                "aggregate_id": "p1",
                "expected_revision": 0,
                "idempotency_key": "idem_x",
                "execution_mode": "dry_run",
                "payload": payload,
                "payload_schema": "rph.command.project.create.v1",
                "payload_digest": "0" * 64,
            }
        )
    assert info.value.code == "invalid_payload"
    assert info.value.status == 400


def test_from_mapping_ignores_body_actor() -> None:
    request = CommandRequest.from_mapping(
        {
            "command_id": "cmd_x",
            "command_type": "project.create",
            "aggregate_type": "project",
            "aggregate_id": "p1",
            "expected_revision": 0,
            "idempotency_key": "idem_x",
            "execution_mode": "dry_run",
            "payload": {"title": "A"},
            "actor": {"actor_id": "claimed-human", "kind": "human"},
        }
    )
    assert not hasattr(request, "actor")


# --------------------------------------------------------------------------
# disabled features: never a fake success (risk R5)
# --------------------------------------------------------------------------


def test_unknown_command_is_disabled_feature(runtime: ServiceRuntime) -> None:
    error = expect_error(
        lambda: run(runtime, make_command("not.a.command", "project", "p1")),
        "disabled_feature",
    )
    assert error.status == 403


def test_commands_outside_the_r4_1b_wiring_stay_disabled(runtime: ServiceRuntime) -> None:
    # R4-1b wires the long operations as asynchronous jobs; the remaining
    # registered-but-unwired commands must still fail loudly (no fake success).
    coverage = expect_error(
        lambda: run(runtime, make_command("ml.coverage", "project", "p1")),
        "disabled_feature",
    )
    assert "R4-1b" in coverage.message

    ingest = expect_error(
        lambda: run(runtime, make_command("literature.import", "paper", "p1/paper1")),
        "disabled_feature",
    )
    assert "ingest.prepare" in ingest.message and "ingest.publish" in ingest.message


# --------------------------------------------------------------------------
# real execution gate (rule C5 / C-8) -- the config file is the only switch
# --------------------------------------------------------------------------


def test_real_execution_disabled_by_default_config(runtime: ServiceRuntime) -> None:
    error = expect_error(
        lambda: run(
            runtime,
            make_command(
                "project.create", "project", "p1", payload={"title": "x"}, execution_mode="real"
            ),
        ),
        "disabled_feature",
    )
    assert "compute_enabled=false" in error.message


def test_environment_variables_do_not_enable_compute(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RPH_SERVICE_COMPUTE_ENABLED", "1")
    monkeypatch.setenv("RPH_COMPUTE_ENABLED", "1")
    monkeypatch.setenv("COMPUTE_ENABLED", "true")
    config = load_config(data_root=tmp_path / "root-env")
    assert config.compute_enabled is False


def test_compute_enabled_allows_real_qc_run_submission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config switch (rule C5) is what admits a real asynchronous qc.run.

    ``qc.run`` is asynchronous since R4-1b: with ``compute_enabled=True`` the
    command is accepted (HTTP 202) and the V5 real executor keeps the rule-A4
    gate; the actual dispatch is covered by ``tests/test_rph_service_async.py``.
    """

    import rph_core.v5.planning.api as planning_api

    config = ServiceConfig(data_root=tmp_path / "data-root-real", compute_enabled=True)
    calls: list = []

    def fake_run_pending(obligations, resources, **kwargs):  # noqa: ARG001
        calls.append(len(obligations))
        return {"status": "complete", "counts": {"done": len(obligations), "failed": 0}}

    monkeypatch.setattr(planning_api, "load_profile", lambda level, config=None: {"level": level})
    monkeypatch.setattr(planning_api, "plan_jobs", lambda graph, profile: [])
    monkeypatch.setattr(planning_api, "resolve_resources", lambda resources=None, config=None: {})
    monkeypatch.setattr(planning_api, "run_pending", fake_run_pending)
    with ServiceRuntime.open(config) as runtime:
        result = run(
            runtime,
            make_command(
                "qc.run",
                "run",
                "r1",
                payload={"graph": {"reactions": []}, "profile": "L2"},
                execution_mode="real",
            ),
        )
        assert result.status == "accepted"
        _wait_for_command(runtime, result.command_id)
        assert calls == []


def _wait_for_command(runtime: ServiceRuntime, command_id: str, timeout: float = 10.0) -> dict:
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        row = runtime.db.get_operation(command_id)
        if row is not None and row["status"] in ("succeeded", "failed"):
            return row
        time.sleep(0.02)
    raise AssertionError(f"command {command_id} did not finish within {timeout}s")


# --------------------------------------------------------------------------
# planning/QC/feature wrappers (monkeypatched: no real computation)
# --------------------------------------------------------------------------


def test_qc_plan_wraps_planning_api(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rph_core.v5.planning.api as planning_api

    monkeypatch.setattr(planning_api, "load_profile", lambda level, config=None: {"level": level})
    monkeypatch.setattr(
        planning_api,
        "plan_jobs",
        lambda graph, profile: [{"obligation_id": "ob1", "level": profile["level"]}],
    )
    result = run(
        runtime,
        make_command(
            "qc.plan",
            "run",
            "r1",
            payload={"graph": {"reactions": []}, "profile": "L2"},
        ),
        actor=AGENT,
    )
    assert result.status == "succeeded"
    assert result.result["profile"] == "L2"
    assert result.result["obligation_count"] == 1
    assert result.result["obligations"][0]["level"] == "L2"


def test_qc_run_rejects_paths_outside_data_root(runtime: ServiceRuntime) -> None:
    # Build the outside path from the fixture root: a hard-coded ``C:/...``
    # string is only absolute on Windows, while on POSIX it is relative and
    # legitimately resolves under the data root.
    outside = str(runtime.config.data_root.resolve().parent / "rph-run-outside")
    error = expect_error(
        lambda: run(
            runtime,
            make_command(
                "qc.run",
                "run",
                "r1",
                payload={
                    "graph": {"reactions": []},
                    "profile": "L2",
                    "obligations": [],
                    "out_dir": outside,
                },
            ),
        ),
        "invalid_payload",
    )
    assert "data root" in error.message


# --------------------------------------------------------------------------
# literature pass-through: human decisions cannot be smuggled through patch
# --------------------------------------------------------------------------


def test_literature_commands_are_passthrough_and_reject_smuggled_verdicts(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rph_e.review.commands as review_commands

    calls: list[dict] = []

    def fake_apply(workspace, command, *, claims, actor):
        calls.append({"command": command, "actor": actor})
        return {"event": {"event_id": "evt_fake", "next_version": 2}, "seq": 9}

    monkeypatch.setattr(review_commands, "apply_review_command", fake_apply)
    base_payload = {
        "project_id": "p1",
        "paper_id": "paper1",
        "reaction_id": "rxn1",
        "client_op_id": "op1",
        "claim_id": "clm1",
        "expected_version": 1,
        "operation": {"kind": "edit", "field": "description", "value": "x"},
    }
    command = make_command(
        "literature.patch",
        "paper",
        "p1/paper1",
        expected_revision=1,
        payload=base_payload,
    )
    result = run(runtime, command, actor=AGENT)
    assert result.status == "succeeded"
    assert result.result["event_id"] == "evt_fake"
    assert calls[0]["actor"] == {"actor_id": "agent", "display_name": "Agent"}
    assert calls[0]["command"]["reaction_id"] == "rxn1"

    # An agent must not smuggle a verify decision through literature.patch.
    smuggled = dict(base_payload)
    smuggled["client_op_id"] = "op2"
    smuggled["operation"] = {"kind": "verify"}
    error = expect_error(
        lambda: run(
            runtime,
            make_command(
                "literature.patch",
                "paper",
                "p1/paper1",
                expected_revision=1,
                payload=smuggled,
            ),
            actor=AGENT,
        ),
        "invalid_payload",
    )
    assert "literature.verify" in error.message
    assert len(calls) == 1
