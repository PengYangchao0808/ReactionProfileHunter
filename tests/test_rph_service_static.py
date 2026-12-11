"""Static and infrastructure guardrails for the service package (R4-1a).

* the package must stay importable without an HTTP framework, and only
  ``rph_service/api.py`` may import FastAPI/Starlette;
* no ``cccp`` dependency, no ``subprocess`` launch site, no environment-variable
  configuration (rule C5 / D-6);
* the C1 instance lock really refuses a second writer, and the C6 Windows/WSL
  boundary check works on both platform branches;
* ``bin/rph-serve --help`` runs, and ``requirements.txt`` records the new deps.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rph_service.config import (
    DataRootBusy,
    InstanceLock,
    ServiceConfig,
    ServiceConfigError,
    default_data_root,
    load_config,
    validate_data_root_side,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICE_DIR = REPO_ROOT / "rph_service"
PYTHON = sys.executable


def _service_modules() -> list[Path]:
    return sorted(path for path in SERVICE_DIR.glob("*.py"))


# --------------------------------------------------------------------------
# static scans
# --------------------------------------------------------------------------


def test_service_package_has_no_cccp_or_subprocess() -> None:
    offenders: list[str] = []
    for path in _service_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "cccp" or alias.name.startswith("cccp."):
                        offenders.append(f"{path.name}: import {alias.name}")
                    if alias.name == "subprocess":
                        offenders.append(f"{path.name}: import subprocess")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module == "cccp" or node.module.startswith("cccp."):
                    offenders.append(f"{path.name}: from {node.module}")
                if node.module == "subprocess":
                    offenders.append(f"{path.name}: from subprocess")
    assert not offenders, offenders


def test_no_environment_variable_configuration() -> None:
    offenders: list[str] = []
    for path in _service_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv", "putenv"):
                offenders.append(f"{path.name}: os.{node.attr}")
    assert not offenders, offenders


def test_only_the_api_module_imports_the_http_framework() -> None:
    importers: set[str] = set()
    for path in _service_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(name == "fastapi" or name.startswith("fastapi.") for name in names):
                importers.add(path.name)
            if any(name == "starlette" or name.startswith("starlette.") for name in names):
                importers.add(path.name)
    assert importers == {"api.py"}, importers


def test_package_import_does_not_pull_in_the_http_framework() -> None:
    script = (
        "import sys; import rph_service; "
        "assert 'fastapi' not in sys.modules, [name for name in sys.modules if name.startswith('fastapi')]; "
        "assert 'starlette' not in sys.modules; "
        "print('framework-free import ok')"
    )
    completed = subprocess.run(
        [PYTHON, "-c", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "framework-free import ok" in completed.stdout


def test_requirements_recorded_the_new_dependencies() -> None:
    text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    section = text.split("R4-1 local service")[-1]
    for dependency in ("fastapi", "uvicorn", "httpx"):
        assert dependency in section, dependency


# --------------------------------------------------------------------------
# C1: one instance owns the data root
# --------------------------------------------------------------------------


def test_instance_lock_refuses_a_second_writer(tmp_path: Path) -> None:
    lock_path = tmp_path / "service" / "service.lock"
    first = InstanceLock(lock_path).acquire()
    try:
        assert first.held is True
        holder = first.read_holder()
        assert holder is not None and holder["pid"] == os.getpid()
        with pytest.raises(DataRootBusy) as info:
            InstanceLock(lock_path).acquire()
        assert "already owned" in str(info.value)
    finally:
        first.release()
    assert first.held is False
    # After release a new instance may own the root.
    second = InstanceLock(lock_path).acquire()
    second.release()


def test_service_runtime_refuses_a_second_instance(tmp_path: Path) -> None:
    from rph_service.application import ServiceRuntime

    config = ServiceConfig(data_root=tmp_path / "data-root")
    with ServiceRuntime.open(config):
        with pytest.raises(DataRootBusy):
            ServiceRuntime.open(config)


def test_admin_runtime_can_open_without_the_instance_lock(tmp_path: Path) -> None:
    from rph_service.application import ServiceRuntime

    config = ServiceConfig(data_root=tmp_path / "data-root")
    with ServiceRuntime.open(config):
        # Credential administration is a short admin command, not a second writer.
        with ServiceRuntime.open(config, acquire_lock=False) as admin:
            assert admin.identity.list_credentials() == []


# --------------------------------------------------------------------------
# C6: Windows/WSL data-root boundary
# --------------------------------------------------------------------------


def test_wsl_share_data_root_is_rejected_on_windows() -> None:
    with pytest.raises(ServiceConfigError):
        validate_data_root_side(Path(r"\\wsl$\Ubuntu\home\user\rph"), platform="win32")
    with pytest.raises(ServiceConfigError):
        validate_data_root_side(Path(r"\\wsl.localhost\Ubuntu\home\user\rph"), platform="win32")


def test_drvfs_data_root_is_rejected_on_linux() -> None:
    with pytest.raises(ServiceConfigError):
        validate_data_root_side(Path("/mnt/c/research/rph"), platform="linux")


def test_native_data_roots_are_accepted() -> None:
    validate_data_root_side(Path("C:/research/rph"), platform="win32")
    validate_data_root_side(Path("/home/user/research/rph"), platform="linux")


# --------------------------------------------------------------------------
# configuration: file-based, never environment-based
# --------------------------------------------------------------------------


def test_config_file_is_loaded_and_relative_paths_resolve_next_to_it(tmp_path: Path) -> None:
    config_file = tmp_path / "service.toml"
    config_file.write_text(
        "[service]\n"
        'data_root = "data"\n'
        "port = 8799\n"
        "compute_enabled = false\n"
        "[service.limits]\n"
        "",
        encoding="utf-8",
    )
    # limits is not nested in this minimal v0 schema: unknown keys must fail loudly.
    with pytest.raises(ServiceConfigError):
        load_config(config_path=config_file)

    config_file.write_text(
        "[service]\n"
        'data_root = "data"\n'
        "port = 8799\n"
        "compute_enabled = false\n"
        "max_workers = 2\n",
        encoding="utf-8",
    )
    config = load_config(config_path=config_file)
    assert config.data_root == (tmp_path / "data").resolve()
    assert config.port == 8799
    assert config.compute_enabled is False
    assert config.limits()["max_workers"] == 2


def test_unknown_config_keys_are_rejected(tmp_path: Path) -> None:
    config_file = tmp_path / "service.toml"
    config_file.write_text("[service]\nenable_compute_please = true\n", encoding="utf-8")
    with pytest.raises(ServiceConfigError):
        load_config(config_path=config_file)


def test_environment_variables_never_change_the_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("RPH_SERVICE_DATA_ROOT", str(tmp_path / "hijacked"))
    monkeypatch.setenv("RPH_SERVICE_PORT", "9999")
    monkeypatch.setenv("RPH_COMPUTE_ENABLED", "1")
    config = load_config()
    assert config.compute_enabled is False
    assert config.data_root != tmp_path / "hijacked"
    assert config.port != 9999


def test_default_data_root_follows_the_plan_layout() -> None:
    root = default_data_root()
    assert root.parts[-2:] == ("research-data", "rph")
    assert root.is_absolute()


def test_service_only_binds_loopback() -> None:
    with pytest.raises(ServiceConfigError):
        ServiceConfig(data_root=Path("C:/tmp/rph-service"), host="0.0.0.0")


# --------------------------------------------------------------------------
# bin/rph-serve entry point
# --------------------------------------------------------------------------


def test_bin_rph_serve_help_runs() -> None:
    completed = subprocess.run(
        [PYTHON, str(REPO_ROOT / "bin" / "rph-serve"), "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "serve" in completed.stdout
    assert "credential" in completed.stdout
    assert "command" in completed.stdout


def test_bin_rph_serve_command_submit_help_runs() -> None:
    completed = subprocess.run(
        [PYTHON, str(REPO_ROOT / "bin" / "rph-serve"), "command", "submit", "--help"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--file" in completed.stdout


def test_bin_rph_serve_credential_create_prints_token_once(tmp_path: Path) -> None:
    data_root = tmp_path / "data-root"
    completed = subprocess.run(
        [
            PYTHON,
            str(REPO_ROOT / "bin" / "rph-serve"),
            "credential",
            "create",
            "--kind",
            "agent",
            "--actor-id",
            "cli-agent",
            "--data-root",
            str(data_root),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr
    assert "token" in completed.stdout
    # The database stores a hash and the printed token never reaches disk.
    from rph_service.store import ServiceDB

    db = ServiceDB.open(data_root / "service" / "state.sqlite")
    try:
        row = db.query_one("SELECT token_sha256 FROM credentials WHERE actor_id = 'cli-agent'")
    finally:
        db.close()
    assert row is not None and len(row["token_sha256"]) == 64


# --------------------------------------------------------------------------
# R4-1b async layer: no new compute entry, no launch-guard bypass
# --------------------------------------------------------------------------

#: The service must never import the V4/V5 QC launcher layer directly or mint a
#: launch permit.  Real dispatch goes through the V5 public planning API
#: (``run_pending(executor={"kind": "qc"})``), where ``RealExecutor`` owns the
#: rule-A4 gate and ``launch_guard`` owns the permit.
_FORBIDDEN_COMPUTE_IMPORTS = frozenset(
    {
        "rph_core.utils.qc_jobs",
        "rph_core.utils.orca_interface",
        "rph_core.utils.qc_interface",
        "rph_core.utils.xtb_runner",
        "rph_core.utils.isostat_runner",
        "rph_core.utils.multiwfn_runner",
        "rph_core.utils.launch_guard",
        "rph_core.v5.planning.executor",
    }
)

#: Calling these anywhere outside ``launch_guard`` itself would be a bypass.
_FORBIDDEN_PERMIT_CALLS = ("mint_qc_permit", "mint_postprocess_permit")


def _imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_service_does_not_import_the_qc_launcher_layer() -> None:
    offenders: list[str] = []
    for path in _service_modules():
        for name in _imported_modules(path):
            if name in _FORBIDDEN_COMPUTE_IMPORTS:
                offenders.append(f"{path.name}: import {name}")
    assert not offenders, offenders


def test_service_never_mints_launch_permits() -> None:
    offenders: list[str] = []
    for path in _service_modules():
        text = path.read_text(encoding="utf-8")
        for token in _FORBIDDEN_PERMIT_CALLS:
            if token in text:
                offenders.append(f"{path.name}: {token}")
    assert not offenders, offenders


def test_service_module_layout_covers_the_async_layer() -> None:
    modules = {path.name for path in _service_modules()}
    assert {"jobs.py", "runs.py", "application.py", "store.py"} <= modules
    # ``jobs.py`` is the worker layer: only it may create the job threads.
    jobs_source = (SERVICE_DIR / "jobs.py").read_text(encoding="utf-8")
    assert "threading.Thread(" in jobs_source
    for name in modules - {"jobs.py"}:
        source = (SERVICE_DIR / name).read_text(encoding="utf-8")
        assert "threading.Thread(" not in source, f"{name} must not spawn worker threads"


# --------------------------------------------------------------------------
# R4-1c: ingest saga module + C-3 guard wiring (static evidence)
# --------------------------------------------------------------------------

#: The four domain CLIs that rule C-3 constrains.
DOMAIN_CLI_FILES = (
    "rph_core/v5/planning/cli.py",  # rph-c
    "rph_core/v5/mechanism/cli.py",  # rph-p
    "rph_features/cli.py",  # rph-f
    "rph_ml/cli.py",  # rph-t
)


def test_ingest_saga_modules_and_commands_exist() -> None:
    modules = {path.name for path in _service_modules()}
    assert {"ingest.py", "write_guard.py"} <= modules
    from rph_service.commands import COMMANDS

    for command_type in ("ingest.prepare", "ingest.verify", "ingest.publish"):
        spec = COMMANDS[command_type]
        assert spec.aggregate_type == "ingest"
        assert spec.handler is not None and spec.async_mode is False


def test_service_ingest_never_writes_into_the_workspace_projection_files() -> None:
    """The saga writes content-addressed objects, never journal/projection files."""

    source = (SERVICE_DIR / "ingest.py").read_text(encoding="utf-8")
    for forbidden in ("review_log.jsonl", "paper.json", "reactions.json"):
        assert forbidden not in source, forbidden
    # Identity comes from the byte digest, and the story is explicitly documented.
    assert "declared_sha256" in source
    runtime_guard = REPO_ROOT / "rph_core" / "utils" / "write_guard.py"
    assert "forbidden_writer" in runtime_guard.read_text(encoding="utf-8")


def test_domain_clis_wire_the_shared_write_guard() -> None:
    """The four domain CLIs import the guard from the runtime layer (not service)."""

    for relative in DOMAIN_CLI_FILES:
        source = (REPO_ROOT / relative).read_text(encoding="utf-8")
        assert "from rph_core.utils.write_guard import" in source, relative
        assert "guard_cli_writes(" in source, relative
        assert "WriteForbidden" in source, relative
        assert "rph_service" not in source, relative


def test_write_guard_module_has_no_process_or_thread_side_effects() -> None:
    runtime_dir = REPO_ROOT / "rph_core" / "utils"
    for name in ("write_guard.py", "service_lock.py"):
        source = (runtime_dir / name).read_text(encoding="utf-8")
        for forbidden in ("threading.Thread(", "subprocess", "os.environ", "Popen"):
            assert forbidden not in source, f"{name}: {forbidden}"
    # The service-side module is a pure forwarder: no second implementation.
    shim = (SERVICE_DIR / "write_guard.py").read_text(encoding="utf-8")
    assert "from rph_core.utils.write_guard import" in shim
    assert "class WriteForbidden" not in shim
    assert "def guard_write_path" not in shim


# --------------------------------------------------------------------------
# R4-1c: configurable ACP static mount (off by default)
# --------------------------------------------------------------------------


def test_static_mount_is_off_by_default(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from rph_service.api import create_app
    from rph_service.application import ServiceRuntime

    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as runtime:
        assert runtime.config.static_root is None
        client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False)
        assert client.get("/").status_code == 404
        # The API prefix is unchanged and health stays reachable.
        health = client.get("/api/rph/v1/health")
        assert health.status_code == 200 and health.json()["status"] == "ok"


def test_static_mount_serves_the_acp_build_without_moving_the_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from rph_service.api import create_app
    from rph_service.application import ServiceRuntime

    build = tmp_path / "acp-build"
    (build / "assets").mkdir(parents=True)
    (build / "index.html").write_text(
        "<!doctype html><html><head><title>ACP integration build</title></head>"
        "<body><div id='app'></div></body></html>",
        encoding="utf-8",
    )
    (build / "assets" / "app.js").write_text("window.ACP_BUILD = 1;\n", encoding="utf-8")
    config = ServiceConfig(data_root=tmp_path / "data-root", static_root=build)
    with ServiceRuntime.open(config) as runtime:
        client = TestClient(create_app(runtime=runtime), raise_server_exceptions=False)
        index = client.get("/")
        assert index.status_code == 200, index.text
        assert "ACP integration build" in index.text
        script = client.get("/assets/app.js")
        assert script.status_code == 200
        assert "window.ACP_BUILD" in script.text
        # API routes keep precedence over the mounted build.
        assert client.get("/api/rph/v1/health").status_code == 200
        assert client.get("/api/rph/v1/projects").status_code == 401


def test_static_root_from_the_config_file_resolves_next_to_the_file(tmp_path: Path) -> None:
    config_file = tmp_path / "service.toml"
    config_file.write_text('[service]\nstatic_root = "acp-static"\n', encoding="utf-8")
    config = load_config(config_path=config_file)
    assert config.static_root is not None
    assert config.static_root.is_absolute()
    assert config.static_root == tmp_path / "acp-static"


def test_rph_serve_check_reports_the_static_mount(tmp_path: Path) -> None:
    build = tmp_path / "acp-build"
    build.mkdir()
    completed = subprocess.run(
        [
            PYTHON,
            str(REPO_ROOT / "bin" / "rph-serve"),
            "check",
            "--data-root",
            str(tmp_path / "data-root"),
            "--static-root",
            str(build),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr
    assert "static_root" in completed.stdout
    assert str(build) in completed.stdout
