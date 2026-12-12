"""Concurrency discipline (rule C2): C-4.

C-4: while a long command handler runs, the service database holds **no**
transaction -- a second connection can take the write lock and observe the
``accepted`` operation row.  R4-1b extends the same assertion to the
asynchronous worker (``tests/test_rph_service_async.py``).  C-5 (restart
isolation) is implemented there as well.  C-3 (domain CLIs must not write a
service-held root) moved to ``tests/test_rph_service_guard.py`` in R4-1c, where
the guard and its four CLI wirings are now real (the deferred skip is gone).
"""

from __future__ import annotations

import dataclasses
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import pytest

from rph_service import commands
from rph_service.application import CommandRequest, ServiceRuntime, execute_command
from rph_service.config import ServiceConfig
from rph_service.errors import CommandError
from rph_service.identity import Actor
from rph_service.util import payload_digest

HUMAN = Actor(actor_id="human", kind="human", credential_id="cred-human", display_name="Human")


def make_command(
    command_type: str,
    aggregate_type: str,
    aggregate_id: str,
    *,
    expected_revision: int = 0,
    payload: dict | None = None,
    idempotency_key: str | None = None,
    command_id: str | None = None,
) -> CommandRequest:
    body = dict(payload or {})
    return CommandRequest(
        command_id=command_id or f"cmd_{uuid.uuid4().hex[:12]}",
        command_type=command_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        expected_revision=expected_revision,
        idempotency_key=idempotency_key or f"idem_{uuid.uuid4().hex[:12]}",
        execution_mode="dry_run",
        payload=body,
        payload_schema=f"rph.command.{command_type}.v1",
        payload_digest=payload_digest(body),
    )


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


# --------------------------------------------------------------------------
# C-4: no open transaction while a long handler runs
# --------------------------------------------------------------------------


def test_c4_long_handler_runs_without_an_open_transaction(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    observed: dict = {}
    spec = commands.COMMANDS["project.configure"]

    def blocking_handler(ctx, payload):
        # 1. the accept transaction is already committed (C-4)
        observed["in_transaction"] = runtime.db.in_transaction
        # 2. probe with an independent connection: the write lock is free
        probe = sqlite3.connect(str(runtime.config.db_path), timeout=5)
        probe.row_factory = sqlite3.Row
        try:
            probe.execute("BEGIN IMMEDIATE")
            observed["second_writer"] = True
            row = probe.execute(
                "SELECT status, revision_after FROM operations WHERE command_id = ?",
                (ctx.command.command_id,),
            ).fetchone()
            observed["status_during"] = row["status"]
            observed["revision_during"] = row["revision_after"]
            probe.execute("ROLLBACK")
        finally:
            probe.close()
        entered.set()
        assert release.wait(10), "the test never released the handler"
        return {"ok": True}

    monkeypatch.setitem(
        commands.COMMANDS, "project.configure", dataclasses.replace(spec, handler=blocking_handler)
    )
    command = make_command(
        "project.configure",
        "project",
        "p1",
        payload={"project_id": "p1", "trusted_reviewers": ["human"]},
    )
    outcome: dict = {}

    def worker() -> None:
        try:
            outcome["result"] = runtime.execute_command(command, actor=HUMAN)
        except BaseException as error:  # pragma: no cover - surfaced below
            outcome["error"] = error

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert entered.wait(10), "handler never started"
        assert observed["in_transaction"] is False
        assert observed["second_writer"] is True
        assert observed["status_during"] == "accepted"
        assert observed["revision_during"] == 1
        # The accept transaction is committed, so it is visible to another reader.
        reader = sqlite3.connect(str(runtime.config.db_path), timeout=5)
        try:
            row = reader.execute(
                "SELECT status FROM operations WHERE command_id = ?", (command.command_id,)
            ).fetchone()
            assert row[0] == "accepted"
        finally:
            reader.close()
    finally:
        release.set()
        thread.join(10)
    assert thread.is_alive() is False
    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"].status == "succeeded"
    assert runtime.db.get_operation(command.command_id)["status"] == "succeeded"


# --------------------------------------------------------------------------
# C-1 with two real threads: exactly one writer wins
# --------------------------------------------------------------------------


def test_c1_two_concurrent_writers_one_wins(runtime: ServiceRuntime) -> None:
    barrier = threading.Barrier(2)
    outcomes: list = []

    def writer(command_id: str) -> None:
        command = make_command(
            "project.create",
            "project",
            "p-race",
            payload={"title": f"writer-{command_id}"},
            command_id=command_id,
        )
        barrier.wait(10)
        try:
            outcomes.append(("ok", runtime.execute_command(command, actor=HUMAN)))
        except CommandError as error:
            outcomes.append(("error", error))

    threads = [threading.Thread(target=writer, args=(f"cmd_race_{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(15)

    assert len(outcomes) == 2
    succeeded = [item for item in outcomes if item[0] == "ok"]
    conflicts = [item for item in outcomes if item[0] == "error"]
    assert len(succeeded) == 1, outcomes
    assert len(conflicts) == 1, outcomes
    assert conflicts[0][1].code == "revision_conflict"
    assert conflicts[0][1].details["current_revision"] == 1
    project = runtime.workspace.read_project("p-race")
    assert project["title"] in ("writer-cmd_race_0", "writer-cmd_race_1")


# --------------------------------------------------------------------------
# C-2 under concurrency: same idempotency key executes the handler once
# --------------------------------------------------------------------------


def test_c2_concurrent_duplicate_executes_handler_once(
    runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    original = commands.COMMANDS["project.create"]

    def slow_counting_handler(ctx, payload):
        calls.append(ctx.command.command_id)
        time.sleep(0.15)
        assert original.handler is not None
        return original.handler(ctx, payload)

    monkeypatch.setitem(
        commands.COMMANDS,
        "project.create",
        dataclasses.replace(original, handler=slow_counting_handler),
    )
    shared = {
        "command_type": "project.create",
        "aggregate_type": "project",
        "aggregate_id": "p-idem",
        "expected_revision": 0,
        "payload": {"title": "Once"},
        "payload_schema": "rph.command.project.create.v1",
        "payload_digest": payload_digest({"title": "Once"}),
        "idempotency_key": "shared-idem-key",
    }
    barrier = threading.Barrier(2)
    outcomes: list = []

    def writer(command_id: str) -> None:
        command = make_command(
            shared["command_type"],
            shared["aggregate_type"],
            shared["aggregate_id"],
            expected_revision=0,
            payload=shared["payload"],
            idempotency_key=shared["idempotency_key"],
            command_id=command_id,
        )
        barrier.wait(10)
        try:
            outcomes.append(runtime.execute_command(command, actor=HUMAN))
        except CommandError as error:  # pragma: no cover - failure path asserted below
            outcomes.append(error)

    threads = [
        threading.Thread(target=writer, args=(f"cmd_idem_{index}",)) for index in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)

    assert len(calls) == 1, f"the handler ran {len(calls)} times"
    assert len(outcomes) == 2, outcomes
    statuses = [getattr(item, "status", "error") for item in outcomes]
    # The duplicate observes ``accepted`` while the first handler is still
    # running; if it happens to arrive after the publish commit it observes
    # ``succeeded`` instead.  Either way it must not re-run the handler.
    assert all(status in ("accepted", "succeeded") for status in statuses), outcomes
    assert "succeeded" in statuses, outcomes
    for item in outcomes:
        if getattr(item, "status", "") == "accepted":
            assert item.replayed is True
    assert runtime.workspace.read_project("p-idem")["title"] == "Once"
