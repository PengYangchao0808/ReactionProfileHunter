"""ComputePort v1 (runbook T06): negative cases and exit classes 1-5.

Companion of ``test_rph_service_compute_port.py``.  Everything here answers
with an error envelope; what matters is *which* class and that nothing is ever
faked:

* class 1 -- program error: ``error_id`` on stdout, traceback only on stderr;
* class 2 -- contract / parameter error: strict payload schema, unknown
  capability, refused ``real`` execution mode (``compute_enabled`` respected),
  bad graph, bad JSON;
* class 3 -- science validation failed, automatic retry forbidden (RPH-C
  evidence and integrity verdicts);
* class 4 -- transient: data root busy, run busy, service shutting down; a
  retry with the same ``request_id`` re-attempts;
* class 5 -- retired-writer write forbidden (``WriteForbidden``).

No real QC: ``subprocess.run`` / ``Popen`` are blocked in the whole-flow test
and every run is the deterministic dry run on a ``tmp_path`` data root.
"""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest

from rph_service import compute_port
from rph_service.application import ServiceRuntime
from rph_service.config import InstanceLock, ServiceConfig
from rph_service.compute_cli import main
from rph_service.errors import CommandError
from rph_service.identity import Actor
from rph_service.write_guard import WriteForbidden

AGENT = Actor(actor_id="agent", kind="agent", credential_id="cred-agent", display_name="Agent")
REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICE_DIR = REPO_ROOT / "rph_service"
GRAPH_FIXTURE = REPO_ROOT / "tests" / "v5_fixtures" / "planning" / "synthetic_graph.json"
#: Three obligations in the fixture graph: the fastest capability that still
#: exercises the whole dry-run path.
#:
#: Merged semantics (V5.1 chain): the RPH-C runner gates every obligation on its
#: ``depends_on`` seed, while a ComputePort submit only carries the obligations
#: of the requested job type.  A capability whose seed lives in another
#: capability can therefore never dispatch (L2 ``ts_opt`` waits on
#: ``peb_scan``), so the fixture uses L1 ``ts_opt``: it has the same three
#: ``ts_opt`` obligations with no cross-job dependency.
CAP = "qc.ts_opt@L1"
CAP_OBLIGATIONS = 3


# --------------------------------------------------------------------------
# helpers (kept local: flat test layout, no shared test package)
# --------------------------------------------------------------------------


def _graph() -> dict:
    return json.loads(GRAPH_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture()
def runtime(tmp_path: Path):
    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as service:
        yield service


@pytest.fixture()
def graph_file(tmp_path: Path) -> Path:
    path = tmp_path / "graph.json"
    path.write_text(GRAPH_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    return path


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


def ok(envelope: dict) -> dict:
    assert envelope["ok"] is True, envelope
    assert envelope["exit_code"] == 0, envelope
    return envelope["data"]


def error_of(envelope: dict, exit_code: int, code: str) -> dict:
    assert envelope["ok"] is False, envelope
    assert envelope["exit_code"] == exit_code, envelope
    error = envelope["error"]
    assert error["code"] == code, envelope
    assert error["retryable"] is (exit_code == 4), envelope
    assert isinstance(error["message"], str) and error["message"]
    assert isinstance(error["details"], dict)
    assert sorted(error) == ["code", "details", "message", "retryable"]
    return error


def operations_of(runtime: ServiceRuntime, run_id: str) -> list[dict]:
    return runtime.db.query_all(
        "SELECT command_id, command_type, status, execution_mode, idempotency_key, error_json FROM operations"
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
    raise AssertionError(f"run {run_id!r} never reached {state!r}: {envelope}")


def load_assets(run_dir: Path) -> dict:
    return json.loads((run_dir / "qc_asset.v1.json").read_text(encoding="utf-8"))


def save_assets(run_dir: Path, payload: dict) -> None:
    (run_dir / "qc_asset.v1.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")


def run_dir_of(runtime: ServiceRuntime, outcome: dict) -> Path:
    data = outcome["data"] if "data" in outcome else outcome
    return runtime.config.data_root / data["run"]["run_dir"]


def make_token(data_root: Path, actor_id: str = "cli-agent") -> str:
    with ServiceRuntime.open(ServiceConfig(data_root=data_root), acquire_lock=False) as admin:
        _public, token = admin.identity.create_credential(kind="agent", actor_id=actor_id)
    return token


def register_run(runtime: ServiceRuntime, run_id: str, run_dir: Path, status: str = "complete") -> None:
    """Test-only: expose an existing run directory to the service run registry."""

    with runtime.db.transaction() as conn:
        runtime.db.upsert_run(
            conn,
            run_id=run_id,
            command_id="cmd_fixture",
            command_type="qc.run",
            execution_mode="dry_run",
            run_dir=str(run_dir),
            status=status,
        )


def install_blocking_run_pending(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    import rph_core.v5.planning.api as planning_api

    entered = threading.Event()
    release = threading.Event()

    def blocking(obligations, resources, **kwargs):  # noqa: ARG001
        entered.set()
        assert release.wait(20), "the test never released the executor"
        return {"status": "complete", "counts": {"done": 1, "failed": 0}}

    monkeypatch.setattr(planning_api, "run_pending", blocking)
    return entered, release


def record_executors(monkeypatch: pytest.MonkeyPatch) -> list:
    """Record every executor the service hands to RPH-C's ``run_pending``."""

    import rph_core.v5.planning.api as planning_api

    seen: list = []
    real = planning_api.run_pending

    def recording(obligations, resources, **kwargs):  # noqa: ANN001
        seen.append(kwargs.get("executor"))
        return real(obligations, resources, **kwargs)

    monkeypatch.setattr(planning_api, "run_pending", recording)
    return seen


class _SubprocessReached(RuntimeError):
    """Sentinel: the test reached a real subprocess launch."""


@pytest.fixture()
def block_real_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args: object, **kwargs: object) -> None:
        raise _SubprocessReached("test reached a real subprocess launch")

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, _blocked)


# --------------------------------------------------------------------------
# static guards of the two new service modules
# --------------------------------------------------------------------------


def test_new_service_modules_keep_the_static_guards() -> None:
    for name in ("compute_port.py", "compute_cli.py"):
        path = SERVICE_DIR / name
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        imported: set[str] = set()
        attributes: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Attribute):
                attributes.add(node.attr)
        # No process launch, no CCCP, no HTTP framework outside ``api.py``.
        assert not {item for item in imported if item.split(".")[0] in {"subprocess", "cccp", "fastapi", "starlette"}}, name
        # No environment-variable configuration (rule C5).
        assert not (attributes & {"environ", "getenv", "putenv"}), name
        # Only jobs.py may create worker threads.
        assert "threading.Thread(" not in source, name
        # Never a launch-permit signing site (the names are built by
        # concatenation so this file itself stays free of them).
        for minted in ("mint_" + "qc_permit", "mint_" + "postprocess_permit"):
            assert minted not in source, name
        # The service never imports the QC launcher layer directly.
        for forbidden in (
            "rph_core.utils.qc_jobs",
            "rph_core.utils.orca_interface",
            "rph_core.utils.qc_interface",
            "rph_core.utils.xtb_runner",
            "rph_core.utils.launch_guard",
            "rph_core.v5.planning.executor",
        ):
            assert forbidden not in source, (name, forbidden)
        assert "execute_command" in source or name == "compute_cli.py"

    # ``import rph_service`` stays version-only: the new modules are not
    # pulled in by the package __init__ (it only documents them).
    init_tree = ast.parse((SERVICE_DIR / "__init__.py").read_text(encoding="utf-8"))
    init_imports = {
        alias.name
        for node in ast.walk(init_tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module
        for node in ast.walk(init_tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert init_imports - {"__future__"} == set(), init_imports


# --------------------------------------------------------------------------
# class 2: contract / parameter errors
# --------------------------------------------------------------------------


@pytest.mark.parametrize("compute_enabled", [False, True])
def test_real_execution_mode_is_listed_but_refused(tmp_path: Path, compute_enabled: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    executors = record_executors(monkeypatch)
    config = ServiceConfig(data_root=tmp_path / "data-root", compute_enabled=compute_enabled)
    with ServiceRuntime.open(config) as runtime:
        registry = ok(call(runtime, "capabilities"))
        assert registry["execution_modes"]["refused"][0]["mode"] == "real"
        assert "real" not in registry["execution_modes"]["accepted"]

        refused = call(runtime, "submit", submit_payload(execution_mode="real"), request_id="req-real", wait_seconds=5)
        error = error_of(refused, 2, "execution_mode_refused")
        assert error["details"]["compute_enabled"] is compute_enabled
        assert error["details"]["accepted_execution_modes"] == ["offline-replay", "dry_run"]
        assert error["details"]["capability_id"] == CAP
        assert refused["request_id"] == "req-real"
        # compute_enabled=false is respected: nothing reached the executor, no
        # operation was accepted and no run directory was created -- and the
        # switch being true changes nothing, because the port has no permit path.
        assert executors == []
        assert operations_of(runtime, "req-real") == []
        assert not (runtime.config.runs_dir / "req-real").exists()

        typo = call(runtime, "submit", submit_payload(execution_mode="dry-run"), request_id="req-typo", wait_seconds=5)
        error_of(typo, 2, "invalid_request")
        assert operations_of(runtime, "req-typo") == []

        # The dry run itself only ever uses RPH-C's deterministic executor.
        ok(submit(runtime, "req-dry"))
        assert executors and all(item == {"kind": "dry_run"} for item in executors)
        assert all(row["execution_mode"] == "dry_run" for row in operations_of(runtime, "req-dry"))


def submit(runtime: ServiceRuntime, request_id: str, **extra) -> dict:
    return call(runtime, "submit", submit_payload(**extra), request_id=request_id, wait_seconds=60)


def test_payload_schema_is_strict(runtime: ServiceRuntime) -> None:
    unknown = call(runtime, "status", {"run_id": "x", "verbose": True}, request_id="x")
    error = error_of(unknown, 2, "invalid_request")
    assert "verbose" in error["message"]
    for document, code in (
        (None, "invalid_request"),
        ([], "invalid_request"),
        ({}, "invalid_request"),
        ({"command": 42}, "invalid_request"),
        ({"command": "launch"}, "unknown_command"),
        ({"command": "status", "extra": 1}, "invalid_request"),
        ({"command": "status", "payload": []}, "invalid_request"),
        ({"command": "status", "wait_seconds": -1}, "invalid_request"),
        ({"command": "status", "wait_seconds": 10_000}, "invalid_request"),
    ):
        envelope = compute_port.handle(runtime, document, actor=AGENT)
        assert error_of(envelope, 2, code), document
        assert envelope["data"] is None
    # An absolute run_dir outside the data root is refused.  The value is built
    # from the fixture root instead of a hard-coded ``C:/...`` path: on POSIX a
    # drive-letter string is a *relative* path, so it legitimately lands under
    # the data root and this case would pass.
    outside_run = str(runtime.config.data_root.resolve().parent / "outside-run")
    for payload in (
        {"capability_id": 42},
        {"capability_id": CAP, "execution_mode": "dry_run", "graph": "not-an-object"},
        {"capability_id": CAP, "execution_mode": "dry_run", "graph": {"schema_version": "reaction_graph.v1"}},
        {"capability_id": CAP, "execution_mode": "dry_run", "graph": _graph(), "job_spec": "irc"},
        {"capability_id": CAP, "execution_mode": "dry_run", "graph": _graph(), "obligations": [{"job_type": "ts_opt"}]},
        {
            "capability_id": CAP,
            "execution_mode": "dry_run",
            "graph": _graph(),
            "obligations": [{"obligation_id": "ob", "job_key": "k", "level": "L2", "profile_id": "p", "job_type": "irc", "job_spec": "irc", "role": "ts"}],
        },
        {"capability_id": CAP, "execution_mode": "dry_run", "graph": _graph(), "run_dir": outside_run},
    ):
        envelope = call(runtime, "submit", payload, request_id="req-strict", wait_seconds=5)
        assert error_of(envelope, 2, "invalid_request"), payload
    # A graph reference that does not exist is an unknown resource (404).
    envelope = call(
        runtime,
        "submit",
        {"capability_id": CAP, "execution_mode": "dry_run", "graph_path": "graphs/missing.json"},
        request_id="req-strict",
        wait_seconds=5,
    )
    error_of(envelope, 2, "not_found")
    assert compute_port.http_status_for(envelope) == 404
    assert runtime.db.query_one("SELECT COUNT(*) AS n FROM operations")["n"] == 0


def test_request_id_rules_are_enforced(runtime: ServiceRuntime) -> None:
    missing = call(runtime, "submit", submit_payload(), wait_seconds=5)
    error = error_of(missing, 2, "invalid_request")
    assert "request_id is required" in error["message"]
    unsafe = call(runtime, "status", {}, request_id="../escape")
    error_of(unsafe, 2, "invalid_request")
    mismatch = compute_port.handle(
        runtime,
        {"command": "status", "request_id": "a", "payload": {"request_id": "b"}},
        actor=AGENT,
    )
    error_of(mismatch, 2, "invalid_request")
    anonymous = compute_port.handle(runtime, {"command": "status", "request_id": "no-actor"})
    unauthenticated = error_of(anonymous, 2, "unauthenticated")
    assert "rule C3" in unauthenticated["message"]


def test_unknown_capability_and_protocol_are_contract_errors(runtime: ServiceRuntime) -> None:
    for capability_id in ("qc.bogus@L2", "qc.irc@L4", "geometry_opt@L2"):
        envelope = submit(runtime, "req-cap", capability_id=capability_id)
        error = error_of(envelope, 2, "unknown_capability")
        assert error["details"]["capability_id"] == capability_id
    error_of(submit(runtime, "req-cap", capability_id=""), 2, "invalid_request")
    envelope = submit(runtime, "req-proto", protocol_version="2.0")
    error = error_of(envelope, 2, "unsupported_protocol_version")
    assert error["details"]["supported"] == ["1.0"]
    assert compute_port.http_status_for(envelope) == 400
    assert operations_of(runtime, "req-cap") == [] and operations_of(runtime, "req-proto") == []


def test_no_planned_obligations_and_bad_graph_are_contract_errors(runtime: ServiceRuntime) -> None:
    graph = _graph()
    for pathway in graph["pathways"]:
        pathway["review_status"] = "pending"  # no approved step -> no TS / IRC obligation
    nothing = call(runtime, "submit", {"capability_id": CAP, "execution_mode": "dry_run", "graph": graph}, request_id="req-empty", wait_seconds=5)
    error = error_of(nothing, 2, "invalid_request")
    assert "plans no obligations" in error["message"]
    assert error["details"]["planned"] > 0

    broken = _graph()
    broken["steps"][0]["reactants"] = ["sp_unknown"]
    envelope = call(runtime, "submit", {"capability_id": CAP, "execution_mode": "dry_run", "graph": broken}, request_id="req-bad-graph", wait_seconds=5)
    error = error_of(envelope, 2, "invalid_request")
    assert "rejected by RPH-C" in error["message"]
    assert operations_of(runtime, "req-empty") == [] and operations_of(runtime, "req-bad-graph") == []


def test_explicit_obligations_must_match_the_capability(runtime: ServiceRuntime) -> None:
    from rph_core.v5.planning import api as planning_api
    from rph_core.v5.planning.profiles import load_profile

    # The capability is L1 ``ts_opt`` (see CAP): those obligations carry no
    # cross-job ``depends_on`` seed, so the explicit list can dispatch as-is.
    planned = [item for item in planning_api.plan_jobs(_graph(), load_profile("L1")) if item["job_type"] == "ts_opt"]
    assert len(planned) == CAP_OBLIGATIONS
    envelope = call(
        runtime,
        "submit",
        {"capability_id": CAP, "execution_mode": "dry_run", "graph": _graph(), "obligations": planned},
        request_id="req-explicit",
        wait_seconds=60,
    )
    data = ok(envelope)
    assert data["counts"]["done"] == CAP_OBLIGATIONS


# --------------------------------------------------------------------------
# class 1: program error
# --------------------------------------------------------------------------


class _SentinelProvider(compute_port.RphCProvider):
    """A second provider that must never be consulted."""

    provider_id = "sentinel"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def plan(self, graph, level):  # noqa: ANN001
        self.calls.append("plan")
        return []

    def validate(self, asset_file, graph=None):  # noqa: ANN001
        self.calls.append("validate")
        return {"ok": True, "errors": [], "warnings": []}

    def verify_integrity(self, asset_file, *, run_dir):  # noqa: ANN001
        self.calls.append("verify_integrity")
        return {"ok": True, "errors": [], "warnings": []}


class _FailingProvider(compute_port.RphCProvider):
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def plan(self, graph, level):  # noqa: ANN001
        raise self._error

    def validate(self, asset_file, graph=None):  # noqa: ANN001
        raise self._error


def test_failing_provider_never_switches_to_another_provider(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = _SentinelProvider()
    failing = _FailingProvider(RuntimeError("provider exploded"))
    monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": failing, "sentinel": sentinel})

    envelope = submit(runtime, "req-provider")
    error = error_of(envelope, 1, "internal_error")
    assert "provider exploded" in error["message"]
    assert error["details"]["provider"] == "rph-c", "the envelope names the one provider that failed"
    assert error["details"]["capability_id"] == CAP
    assert len(error["details"]["error_id"]) > 4
    assert compute_port.provider_for(CAP).provider_id == "rph-c", "routing itself is unchanged"
    assert compute_port.http_status_for(envelope) == 500
    assert sentinel.calls == [], "no fallback to another provider"
    assert operations_of(runtime, "req-provider") == [], "the failure happened before the accept transaction"

    # The read-only verdict must not turn a crashing validator into "passed".
    monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": compute_port.RphCProvider(), "sentinel": sentinel})
    ok(submit(runtime, "req-verdict"))
    monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": _FailingProvider(RuntimeError("validator exploded")), "sentinel": sentinel})
    for command in ("status", "collect"):
        envelope = call(runtime, command, {"run_id": "req-verdict"})
        error = error_of(envelope, 1, "internal_error")
        assert "validator exploded" in error["message"]
    assert sentinel.calls == []


def test_executor_failure_inside_the_job_is_a_program_error(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    import rph_core.v5.planning.api as planning_api

    def exploding(obligations, resources, **kwargs):  # noqa: ANN001
        raise RuntimeError("executor exploded")

    monkeypatch.setattr(planning_api, "run_pending", exploding)
    envelope = submit(runtime, "req-executor")
    error = error_of(envelope, 1, "internal_error")
    assert "executor exploded" in error["message"]
    assert error["details"]["cause"]["code"] == "internal_error"
    assert error["details"]["error_id"]
    assert envelope["data"]["run_id"] == "req-executor"
    rows = operations_of(runtime, "req-executor")
    assert [(row["command_type"], row["status"]) for row in rows] == [("qc.run", "failed")]
    status = ok(call(runtime, "status", {"run_id": "req-executor"}))
    assert status["state"] == "failed"


def test_program_error_prints_error_id_on_stdout_and_traceback_on_stderr(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": _FailingProvider(RuntimeError("provider exploded"))})
    code = main([
        "--json",
        "--data-root",
        str(data_root),
        f"--token={token}",
        "submit",
        "--request-id",
        "cli-crash",
        "--capability-id",
        CAP,
        "--execution-mode",
        "dry_run",
        "--graph",
        str(graph_file),
    ])
    out, err = capsys.readouterr()
    assert code == 1
    assert out.count("\n") == 1, "exactly one line on stdout, also for a program error"
    envelope = json.loads(out)
    assert envelope["exit_code"] == 1 and envelope["error"]["code"] == "internal_error"
    assert envelope["error"]["details"]["error_id"]
    assert "Traceback" not in out, "the traceback never goes to stdout"
    assert "Traceback (most recent call last)" in err, "the traceback goes to stderr"
    assert "provider exploded" in err
    assert "rph-compute submit failed: exit 1 internal_error" in err


# --------------------------------------------------------------------------
# class 3: science validation failed, automatic retry forbidden
# --------------------------------------------------------------------------


def _tamper_evidence(run_dir: Path) -> None:
    payload = load_assets(run_dir)
    ts_asset = next(item for item in payload["assets"] if item["job_type"] == "ts_opt")
    ts_asset["evidence"]["ts_mode_valid"] = False
    save_assets(run_dir, payload)


def test_resume_of_a_failed_evidence_verdict_dispatches_nothing(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    executors = record_executors(monkeypatch)
    envelope = submit(runtime, "req-failed")
    _tamper_evidence(run_dir_of(runtime, envelope))
    executors.clear()

    resume = call(runtime, "resume", {"run_id": "req-failed", "capability_id": CAP, "graph": _graph()}, request_id="req-resume", wait_seconds=60)
    error = error_of(resume, 3, "validation_failed")
    assert "ts_mode_invalid" in error["details"]["blocking_codes"]
    assert compute_port.http_status_for(resume) == 422
    assert executors == [], "nothing was dispatched for a failed verdict"
    assert operations_of(runtime, "req-resume") == [], "the refused request left no operation behind"
    assert len(operations_of(runtime, "req-failed")) == 1, "the run itself was not touched"

    replay = call(
        runtime,
        "submit",
        {"capability_id": CAP, "execution_mode": "offline-replay", "run_dir": "runs/req-failed", "run_id": "req-replay"},
        request_id="req-replay",
        wait_seconds=60,
    )
    error_of(replay, 3, "validation_failed")
    assert executors == []
    assert operations_of(runtime, "req-replay") == []

    # ``status`` keeps answering exit 0 with the failed state as data.
    status = ok(call(runtime, "status", {"run_id": "req-failed"}))
    assert status["validation_state"] == "failed"


def test_integrity_failure_is_class_3(tmp_path: Path) -> None:
    """A real asset whose recorded file hash no longer matches (rule A7)."""

    from rph_core.v5 import contracts
    from rph_core.v5.planning import assets as asset_module
    from rph_core.v5.planning import integrity

    run_dir = tmp_path / "data-root" / "runs" / "run-integrity"
    asset_id = "qc_realfixture1"
    asset_dir = run_dir / "assets" / asset_id
    asset_dir.mkdir(parents=True)
    (asset_dir / "input.xyz").write_text("3\nwater\nO 0 0 0.119\nH 0 0.763 -0.477\nH 0 -0.763 -0.477\n", encoding="utf-8")
    (asset_dir / "input.inp").write_text("! r2SCAN-3c sp\n* xyz 0 1\nO 0 0 0.12\n*\n", encoding="utf-8")
    output = asset_dir / "output.out"
    output.write_text("FINAL SINGLE POINT ENERGY -76.4\n****ORCA TERMINATED NORMALLY****\n", encoding="utf-8")

    def entry(relative: str, kind: str, role: str) -> dict:
        path = run_dir / relative
        return {
            "artifact_ref": f"{asset_id}:{path.name}",
            "kind": kind,
            "path": relative,
            "sha256": contracts.sha256_file(path),
            "size_bytes": path.stat().st_size,
            "mime_type": contracts.mime_type_for(path.name),
            "role": role,
        }

    obligation = {
        "obligation_id": "ob_integrity",
        "job_key": "abc123" * 10,
        "job_type": "single_point",
        "job_spec": "single_point",
        "level": "L2",
        "profile_id": "v5_L2_test",
        "engine": "orca",
        "engine_version": "6.1.1",
        "charge": 0,
        "multiplicity": 1,
        "job_options": {"engine": "orca", "task": "sp", "method": "r2SCAN-3c"},
    }
    input_sha = contracts.sha256_file(asset_dir / "input.xyz")
    deck_sha = contracts.sha256_file(asset_dir / "input.inp")
    asset = {
        "asset_id": asset_id,
        "job_key": obligation["job_key"],
        "obligation_id": obligation["obligation_id"],
        "run_id": "run-integrity",
        "species_id": None,
        "step_id": None,
        "pathway_id": None,
        "conformer_id": None,
        "profile_id": obligation["profile_id"],
        "level": "L2",
        "job_type": "single_point",
        "job_spec": "single_point",
        "job_spec_options": dict(obligation["job_options"]),
        "role": "complex",
        "status": "done",
        "attempt": 1,
        "execution_mode": "real",
        "synthetic": False,
        "geometry_sha256": input_sha,
        "geometry_ref": input_sha,
        "atom_order_ref": "sha256:" + "b" * 64,
        "input_digest": "sha256:" + contracts.hash_json({"input_geometry_sha256": input_sha, "input_deck_sha256": deck_sha}),
        "output_digest": "sha256:" + contracts.hash_json({"artifacts": ["log"]}),
        "input_fingerprint": integrity.input_fingerprint(obligation, input_geometry_sha256=input_sha),
        "observed_engine_version": "6.1.1",
        "engine": "orca",
        "engine_version": "6.1.1",
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "engine_reported": {"terminated_normally": True, "optimization_converged": True, "n_imaginary": 0},
        "units": {"energy": "hartree", "distance": "angstrom"},
        "files": [
            entry(f"assets/{asset_id}/input.xyz", "input_xyz", "input"),
            entry(f"assets/{asset_id}/input.inp", "input_deck", "deck"),
            entry(f"assets/{asset_id}/output.out", "log", "log"),
        ],
        "energy": {
            "value": -76.4,
            "unit": "hartree",
            "kind": "electronic_energy",
            "model_profile_ref": "v5_L2_test",
            "reference": "gas",
            "ensemble_scope": "single_conformer",
            "method": "r2SCAN-3c",
            "basis": None,
            "hartree": -76.4,
        },
        "evidence": {"natoms": 3, "synthetic": False},
        "error": None,
    }
    contracts.write_json(
        run_dir / "qc_asset.v1.json",
        asset_module.build_asset_file(
            run_id="run-integrity",
            profile_id="v5_L2_test",
            graph_id=None,
            assets=[asset],
            level="L2",
            units={"energy": "hartree", "distance": "angstrom"},
        ),
    )

    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as runtime:
        register_run(runtime, "run-integrity", run_dir)
        clean = ok(call(runtime, "collect", {"run_id": "run-integrity"}))
        assert clean["validation_state"] == "passed"
        assert clean["validation"]["integrity"]["summary"]["verified"] == 1

        with output.open("a", encoding="utf-8") as handle:
            handle.write("tampered after the fact\n")

        status = call(runtime, "status", {"run_id": "run-integrity"})
        assert status["exit_code"] == 0 and status["error"] is None
        assert status["data"]["validation_state"] == "failed"
        assert "hash_mismatch" in status["data"]["validation"]["blocking_codes"]
        assert status["data"]["validation"]["integrity"]["summary"]["failed"] == 1

        collect = call(runtime, "collect", {"run_id": "run-integrity"})
        error = error_of(collect, 3, "validation_failed")
        assert "hash_mismatch" in error["details"]["blocking_codes"]
        assert collect["data"]["artifacts"], "the failed artifacts are handed out for analysis"
        declared = next(item for item in collect["data"]["artifacts"] if item.get("asset_path", "").endswith("output.out"))
        assert declared["present"] is True
        assert declared["sha256"] == contracts.sha256_file(output) != declared["recorded_sha256"]

        resume = call(
            runtime,
            "resume",
            {"run_id": "run-integrity", "capability_id": "qc.single_point@L2", "graph": _graph()},
            request_id="req-resume-integrity",
            wait_seconds=60,
        )
        error_of(resume, 3, "validation_failed")
        assert operations_of(runtime, "run-integrity") == [], "an integrity failure forbids the automatic retry"


# --------------------------------------------------------------------------
# class 4: transient external failure
# --------------------------------------------------------------------------


def test_data_root_busy_is_class_4_for_the_cli(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "data-root"
    config = ServiceConfig(data_root=data_root)
    token = make_token(data_root)
    lock = InstanceLock(config.lock_path).acquire()
    try:
        code = main([
            "--json",
            "--data-root",
            str(data_root),
            f"--token={token}",
            "submit",
            "--request-id",
            "req-busy",
            "--capability-id",
            CAP,
            "--execution-mode",
            "dry_run",
            "--graph",
            str(graph_file),
        ])
    finally:
        lock.release()
    out, err = capsys.readouterr()
    assert code == 4
    assert out.count("\n") == 1
    envelope = json.loads(out)
    error = error_of(envelope, 4, "service_unavailable")
    assert error["details"]["reason"] == "data_root_busy"
    assert error["details"]["holder"]["pid"] == os.getpid()
    assert compute_port.http_status_for(envelope) == 503
    assert "rph-compute submit failed: exit 4 service_unavailable" in err
    # Nothing was accepted while the data root was owned elsewhere.
    with ServiceRuntime.open(config) as runtime:
        assert operations_of(runtime, "req-busy") == []


def test_read_only_commands_work_while_another_process_owns_the_data_root(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    base = ["--json", "--data-root", str(data_root), f"--token={token}"]
    assert main([*base, "submit", "--request-id", "req-owned", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)]) == 0
    capsys.readouterr()
    # A live ``rph-serve`` (any other process) owns the data root.
    lock = InstanceLock(ServiceConfig(data_root=data_root).lock_path).acquire()
    try:
        assert main([*base, "status", "--request-id", "req-owned"]) == 0
        out, err = capsys.readouterr()
        assert err == "" and json.loads(out)["data"]["state"] == "complete"
        assert main([*base, "collect", "--request-id", "req-owned"]) == 0
        out, err = capsys.readouterr()
        assert err == "" and json.loads(out)["data"]["artifact_count"] > 0
        assert main([*base, "submit", "--request-id", "req-owned-2", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)]) == 4
    finally:
        lock.release()


def test_shutting_down_service_answers_503_and_the_same_request_id_is_reattempted(runtime: ServiceRuntime) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from rph_service.api import create_app

    _public, token = runtime.identity.create_credential(kind="agent", actor_id="http-agent")
    # The job manager refuses new jobs while the service is shutting down.
    runtime.jobs._closing = True  # noqa: SLF001 - simulates the shutdown admission refusal
    try:
        client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False, headers={"Authorization": f"Bearer {token}"})
        with client:
            response = client.post("/api/rph/v1/compute", json={"command": "submit", "request_id": "http-busy", "payload": submit_payload()})
    finally:
        runtime.jobs._closing = False  # noqa: SLF001
    assert response.status_code == 503, response.text
    envelope = response.json()
    error = error_of(envelope, 4, "service_unavailable")
    assert error["details"]["reason"] == "admission_refused:service_lifecycle"
    assert error["details"]["cause"]["limit"] == "service_lifecycle"
    rows = operations_of(runtime, "http-busy")
    assert [(row["idempotency_key"], row["status"]) for row in rows] == [("compute:http-busy:submit:0", "failed")]

    # A transient failure is the one recorded outcome that is re-attempted
    # under the same request_id (nothing was computed).
    retry = ok(call(runtime, "submit", submit_payload(), request_id="http-busy", wait_seconds=60))
    assert retry["attempt"] == 1 and retry["replayed"] is False
    assert retry["state"] == "complete"
    keys = [row["idempotency_key"] for row in operations_of(runtime, "http-busy")]
    assert keys == ["compute:http-busy:submit:0", "compute:http-busy:submit:1"]
    again = ok(call(runtime, "submit", submit_payload(), request_id="http-busy", wait_seconds=60))
    assert again["replayed"] is True and again["attempt"] == 1
    assert len(operations_of(runtime, "http-busy")) == 2


def test_submit_into_a_busy_run_is_class_4(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, release = install_blocking_run_pending(monkeypatch)
    try:
        pending = call(runtime, "submit", submit_payload(), request_id="req-a", wait_seconds=0.2)
        assert ok(pending)["pending"] is True
        assert entered.wait(10)
        busy = call(
            runtime,
            "submit",
            submit_payload(run_id="req-a", reaction_id="other"),
            request_id="req-b",
            wait_seconds=5,
        )
        error = error_of(busy, 4, "service_unavailable")
        assert error["details"]["reason"] == "run_busy"
        assert error["details"]["run_id"] == "req-a"
        assert len(operations_of(runtime, "req-a")) == 1, "the refused request recorded nothing"
    finally:
        release.set()
    ok(wait_for_state(runtime, "req-a", "complete"))
    retry = ok(call(runtime, "submit", submit_payload(run_id="req-a", reaction_id="other"), request_id="req-b", wait_seconds=60))
    assert retry["state"] == "complete" and retry["attempt"] == 0, "nothing was recorded, so the retry starts clean"
    assert [(row["status"]) for row in operations_of(runtime, "req-a")] == ["succeeded", "succeeded"]


# --------------------------------------------------------------------------
# class 5: retired-writer write forbidden
# --------------------------------------------------------------------------


def test_write_forbidden_is_class_5(tmp_path: Path, graph_file: Path, runtime: ServiceRuntime, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from rph_service.api import create_app

    forbidden = WriteForbidden(
        runtime.config.runs_dir / "req-writer",
        runtime.config.data_root,
        tool="rph-c",
        holder={"pid": os.getpid()},
    )
    monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": _FailingProvider(forbidden)})

    envelope = submit(runtime, "req-writer")
    error = error_of(envelope, 5, "write_forbidden")
    assert error["details"]["tool"] == "rph-c"
    assert error["details"]["holder"] == {"pid": os.getpid()}
    assert error["details"]["path"].endswith("req-writer")
    assert compute_port.http_status_for(envelope) == 410
    assert operations_of(runtime, "req-writer") == []

    # The same mapping holds on the HTTP surface ...
    _public, token = runtime.identity.create_credential(kind="agent", actor_id="http-agent")
    client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False, headers={"Authorization": f"Bearer {token}"})
    with client:
        response = client.post("/api/rph/v1/compute", json={"command": "submit", "request_id": "req-writer-http", "payload": submit_payload()})
    assert response.status_code == 410, response.text
    assert response.json()["exit_code"] == 5 and response.json()["error"]["code"] == "write_forbidden"

    # ... and in the CLI process (the domain CLIs keep their historical 2).
    data_root = tmp_path / "other-root"
    token = make_token(data_root)
    code = main([
        "--json",
        "--data-root",
        str(data_root),
        f"--token={token}",
        "submit",
        "--request-id",
        "cli-writer",
        "--capability-id",
        CAP,
        "--execution-mode",
        "dry_run",
        "--graph",
        str(graph_file),
    ])
    out, err = capsys.readouterr()
    assert code == 5
    assert json.loads(out)["exit_code"] == 5
    assert "rph-compute submit failed: exit 5 write_forbidden" in err
    assert "refused a retired-writer write" in err, "the governance violation is recorded on stderr"


# --------------------------------------------------------------------------
# CLI contract errors, credential, read-only side effects
# --------------------------------------------------------------------------


def test_cli_contract_errors_are_exit_2(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    base = ["--json", "--data-root", str(data_root), f"--token={token}"]
    bad_payload = tmp_path / "payload.json"
    bad_payload.write_text("{not json", encoding="utf-8")

    cases = [
        ([*base, "submit", "--request-id", "x1", "--payload", str(bad_payload)], "invalid_request"),
        ([*base, "submit", "--request-id", "x2", "--capability-id", "qc.nope@L2", "--execution-mode", "dry_run", "--graph", str(graph_file)], "unknown_capability"),
        ([*base, "submit", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)], "invalid_request"),
        ([*base, "submit", "--request-id", "x3", "--capability-id", CAP, "--execution-mode", "real", "--graph", str(graph_file)], "execution_mode_refused"),
        ([*base, "submit", "--request-id", "x4", "--graph", str(graph_file), "--payload", str(graph_file)], "invalid_request"),
        ([*base, "teleport"], "invalid_request"),
        ([*base, "status", "--request-id", "missing-run"], "not_found"),
        ([*base, "submit"], "invalid_request"),
    ]
    codes: list[str] = []
    for argv, expected_code in cases:
        assert main(argv) == 2, argv
        out, err = capsys.readouterr()
        assert out.count("\n") == 1, argv
        envelope = json.loads(out)
        assert envelope["exit_code"] == 2 and envelope["ok"] is False, argv
        assert "Traceback" not in err and "Traceback" not in out
        assert "rph-compute" in err, "a failure is logged on stderr"
        codes.append(envelope["error"]["code"])
    assert codes == [expected for _argv, expected in cases]
    with ServiceRuntime.open(ServiceConfig(data_root=data_root)) as runtime:
        assert runtime.db.query_one("SELECT COUNT(*) AS n FROM operations")["n"] == 0


def test_cli_requires_a_credential(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    submit_args = ["submit", "--request-id", "x", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)]
    assert main(["--json", "--data-root", str(data_root), *submit_args]) == 2
    out, _err = capsys.readouterr()
    assert json.loads(out)["error"]["code"] == "unauthenticated"
    assert main(["--json", "--data-root", str(data_root), "--token=not-a-real-token", *submit_args]) == 2
    out, _err = capsys.readouterr()
    assert json.loads(out)["error"]["code"] == "unauthenticated"
    with ServiceRuntime.open(ServiceConfig(data_root=data_root)) as runtime:
        assert operations_of(runtime, "x") == [], "no subject is fabricated (rule C3)"


def test_read_only_cli_commands_never_create_a_data_root(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "nowhere"
    assert main(["--json", "--data-root", str(data_root), "status", "--request-id", "x"]) == 2
    out, err = capsys.readouterr()
    assert json.loads(out)["error"]["code"] == "not_found"
    assert not data_root.exists(), "a read-only command must not create a data root"


def test_invalid_submit_never_creates_or_locks_a_data_root(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_root = tmp_path / "fresh-root"
    assert main([
        "--json",
        "--data-root",
        str(data_root),
        "--token=anything",
        "submit",
        "--capability-id",
        CAP,
        "--execution-mode",
        "dry_run",
        "--graph",
        str(graph_file),
    ]) == 2
    out, err = capsys.readouterr()
    error = json.loads(out)["error"]
    assert error["code"] == "invalid_request" and "--request-id" in error["message"]
    assert not data_root.exists(), "an invalid invocation must not create a data root"


def test_cli_wait_timeout_requests_a_cooperative_cancellation(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    _entered, release = install_blocking_run_pending(monkeypatch)
    timer = threading.Timer(1.5, release.set)
    timer.start()
    try:
        code = main([
            "--json",
            "--data-root",
            str(data_root),
            f"--token={token}",
            "submit",
            "--request-id",
            "req-timeout",
            "--capability-id",
            CAP,
            "--execution-mode",
            "dry_run",
            "--graph",
            str(graph_file),
            "--timeout",
            "0.3",
        ])
    finally:
        release.set()
        timer.cancel()
    out, err = capsys.readouterr()
    assert code == 0
    envelope = json.loads(out)
    data = envelope["data"]
    assert data["timed_out"] is True and data["pending"] is False
    assert data["state"] == "cancelled"
    assert data["cancel_requested"] is True and data["cancel_requested_at"]
    assert data["outcome_error"]["code"] == "cancelled"
    # Only the obligation in flight finished; the rest was never dispatched.
    assert data["outcome_error"]["completed"] == 1
    assert data["outcome_error"]["total"] == CAP_OBLIGATIONS


# --------------------------------------------------------------------------
# no subprocess, ever
# --------------------------------------------------------------------------


def test_no_command_launches_a_subprocess(tmp_path: Path, graph_file: Path, capsys: pytest.CaptureFixture[str], block_real_subprocess: None) -> None:
    data_root = tmp_path / "data-root"
    token = make_token(data_root)
    base = ["--json", "--data-root", str(data_root), f"--token={token}"]
    replay_payload = tmp_path / "replay-payload.json"
    replay_payload.write_text(
        json.dumps({"capability_id": CAP, "execution_mode": "offline-replay", "run_dir": "runs/req-np"}),
        encoding="utf-8",
    )
    flow = [
        ["--json", "capabilities"],
        [*base, "submit", "--request-id", "req-np", "--capability-id", CAP, "--execution-mode", "dry_run", "--graph", str(graph_file)],
        [*base, "status", "--request-id", "req-np", "--recheck"],
        [*base, "collect", "--request-id", "req-np"],
        [*base, "cancel", "--request-id", "req-np-stop", "--run-id", "req-np"],
        [*base, "resume", "--request-id", "req-np-resume", "--run-id", "req-np", "--capability-id", CAP, "--graph", str(graph_file)],
        [*base, "submit", "--request-id", "req-np-replay", "--payload", str(replay_payload)],
    ]
    for argv in flow:
        assert main(argv) == 0, argv
        out, err = capsys.readouterr()
        assert err == "", argv
        envelope = json.loads(out)
        assert envelope["ok"] is True and envelope["exit_code"] == 0, argv
        if envelope["command"] != "capabilities":
            assert envelope["data"]["provider"] == "rph-c"
    replay = envelope["data"]
    assert replay["counts"]["reused"] == CAP_OBLIGATIONS and replay["counts"]["executed"] == 0


# --------------------------------------------------------------------------
# the frozen command x exit-class matrix: every specified cell is reachable
# --------------------------------------------------------------------------


def _seed(runtime: ServiceRuntime) -> None:
    ok(call(runtime, "submit", submit_payload(), request_id="seed", wait_seconds=60))


def _resume_request(runtime: ServiceRuntime, request_id: str) -> dict:
    return call(
        runtime,
        "resume",
        {"run_id": "seed", "capability_id": CAP, "graph": _graph()},
        request_id=request_id,
        wait_seconds=60,
    )


def _cell_ok(command: str):
    def scenario(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> dict:
        if command in ("status", "collect", "cancel", "resume"):
            _seed(runtime)
        if command == "capabilities":
            return compute_port.handle(None, {"command": "capabilities"})
        if command == "status":
            return call(runtime, "status", {"run_id": "seed"})
        if command == "collect":
            return call(runtime, "collect", {"run_id": "seed"})
        if command == "cancel":
            return call(runtime, "cancel", {"run_id": "seed"}, request_id="stop")
        if command == "resume":
            return _resume_request(runtime, "resume-ok")
        return submit(runtime, "submit-ok")

    return scenario


def _cell_program_error(command: str):
    def scenario(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> dict:
        if command == "capabilities":
            def broken() -> None:
                raise RuntimeError("registry unreadable")

            monkeypatch.setattr(compute_port, "_registry", broken)
            return compute_port.handle(None, {"command": "capabilities"})
        if command in ("status", "collect"):
            _seed(runtime)
            monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": _FailingProvider(RuntimeError("validator down"))})
            return call(runtime, command, {"run_id": "seed"})
        if command in ("submit", "resume"):
            if command == "resume":
                _seed(runtime)
            monkeypatch.setattr(compute_port, "PROVIDERS", {"rph-c": _FailingProvider(RuntimeError("provider down"))})
            return _resume_request(runtime, "resume-crash") if command == "resume" else submit(runtime, "submit-crash")

        def boundary_down(*args: object, **kwargs: object) -> None:
            raise RuntimeError("command boundary down")

        _seed(runtime)
        monkeypatch.setattr(compute_port, "execute_command", boundary_down)
        return call(runtime, "cancel", {"run_id": "seed"}, request_id="stop")

    return scenario


def _cell_contract(command: str):
    def scenario(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> dict:
        return call(runtime, command, {"no_such_field": True}, request_id="contract", wait_seconds=5)

    return scenario


def _cell_validation(command: str):
    def scenario(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> dict:
        _seed(runtime)
        _tamper_evidence(runtime.config.runs_dir / "seed")
        if command == "collect":
            return call(runtime, "collect", {"run_id": "seed"})
        if command == "resume":
            return _resume_request(runtime, "resume-refused")
        return call(
            runtime,
            "submit",
            {"capability_id": CAP, "execution_mode": "offline-replay", "run_dir": "runs/seed"},
            request_id="replay-refused",
            wait_seconds=60,
        )

    return scenario


def _cell_transient(command: str):
    def scenario(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> dict:
        if command in ("status", "collect"):
            def locked(*args: object, **kwargs: object) -> None:
                raise sqlite3.OperationalError("database is locked")

            monkeypatch.setattr(runtime.db, "query_all", locked)
            return call(runtime, command, {"run_id": "seed"})

        if command in ("resume", "cancel"):
            _seed(runtime)

        def refusing(*args: object, **kwargs: object) -> None:
            raise CommandError(
                "resource_limit",
                "the service is shutting down and no longer accepts jobs",
                details={"limit": "service_lifecycle"},
            )

        monkeypatch.setattr(compute_port, "execute_command", refusing)
        if command == "resume":
            return _resume_request(runtime, "resume-busy")
        if command == "cancel":
            return call(runtime, "cancel", {"run_id": "seed"}, request_id="stop")
        return submit(runtime, "submit-busy")

    return scenario


def _cell_write_forbidden(command: str):
    def scenario(runtime: ServiceRuntime, monkeypatch: pytest.MonkeyPatch) -> dict:
        if command in ("resume", "cancel"):
            _seed(runtime)

        def forbidden(*args: object, **kwargs: object) -> None:
            raise WriteForbidden(runtime.config.runs_dir / "x", runtime.config.data_root, tool="rph-c", holder={"pid": 1})

        monkeypatch.setattr(compute_port, "execute_command", forbidden)
        if command == "resume":
            return _resume_request(runtime, "resume-forbidden")
        if command == "cancel":
            return call(runtime, "cancel", {"run_id": "seed"}, request_id="stop")
        return submit(runtime, "submit-forbidden")

    return scenario


_CELL_SCENARIOS = {
    0: _cell_ok,
    1: _cell_program_error,
    2: _cell_contract,
    3: _cell_validation,
    4: _cell_transient,
    5: _cell_write_forbidden,
}


@pytest.mark.parametrize(
    ("command", "exit_code"),
    [(command, code) for command, row in compute_port.EXIT_TABLE.items() for code in row],
    ids=lambda value: str(value),
)
def test_every_specified_command_x_exit_class_cell_is_reachable(
    runtime: ServiceRuntime,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    exit_code: int,
) -> None:
    """Each cell of the frozen table is produced by the port with that exit class."""

    envelope = _CELL_SCENARIOS[exit_code](command)(runtime, monkeypatch)
    assert envelope["command"] == command
    assert envelope["exit_code"] == exit_code
    assert envelope["ok"] is (exit_code == 0)
    assert envelope["schema_version"] == "rph.compute.envelope.v1"
    if exit_code == 0:
        assert envelope["error"] is None and envelope["data"] is not None
        return
    error = envelope["error"]
    assert error["retryable"] is (exit_code == 4)
    assert {
        1: "internal_error",
        3: "validation_failed",
        4: "service_unavailable",
        5: "write_forbidden",
    }.get(exit_code, error["code"]) == error["code"]
    if exit_code == 2:
        assert error["code"] == "invalid_request"
    if exit_code == 1:
        assert error["details"]["error_id"]
