#!/usr/bin/env python3
"""Wheel-level CLI independence acceptance (gates G06/G09).

Builds the distribution wheel from this checkout, installs it into fresh
virtual environments with each declared dependency profile, and runs one
business sample per console script from a working directory that cannot see the
source checkout:

* rph-p      -- inspect a frozen reaction record (mechanism inspection artefact)
* rph-c      -- plan obligations from a frozen reaction graph
* rph-f      -- extract a feature bundle from a graph and an empty asset index
* rph-t      -- import a workbook into observations.parquet
* rph-serve  -- start the local service in an isolated data root and query /health

Then the C-3 write guard is exercised from the installed artifact for every
domain CLI: while a live service lock owns a data root, the same sample with
--out inside that root must exit 2 with forbidden_writer and create nothing;
after the lock is released the same command must succeed.

The optional [full,test] profile is installed into one more environment and
every console script is smoke-tested there to prove the pre-split complete
install still runs the original commands.

With ``--contract`` every profile additionally replays the frozen CLI contract
(``tests/fixtures/cli_contract/contract.v1.json``, the same table that
``tests/test_cli_contract_regression.py`` asserts against the checkout) against
the INSTALLED console scripts, from the same empty run directory, and compares
exit codes, stdout digests, stderr shape and created files with the golden
table.  The service profile replays only its ``--help`` / argument-failure
cases (its business sample stays the health check); ``bin/rph-flow`` and the
frozen V4 entries are checkout-only and are reported as skipped.  The contract
mode is opt-in so the default behaviour of this script is unchanged.

Usage::

    python tests/tools/wheel_cli_smoke.py [--work-dir PATH] [--keep]
                                        [--profiles core,cli-f,...]
                                        [--wheel PATH] [--skip-full]
                                        [--contract | --no-contract]
                                        [--contract-golden PATH]

Sandbox note: installed-CLI subprocesses run with ``PYTHONPATH`` cleared so
the source checkout stays invisible.  On a host where CPython honours
``os.mkdir(path, 0o700)`` inside a restricted sandbox (the 0o700 directory
problem), set ``RPH_WHEEL_SMOKE_PYCOMPAT=<directory>``: child processes then
get ``PYTHONPATH=<directory>`` instead of an empty one.  That directory must
live outside the checkout and hold no RPH package, so the isolation checks are
not weakened (``rph_core.__file__`` must still be inside the venv).

Exit code 0 = PASS, 1 = FAIL.  A JSON report is printed (and written to
<work-dir>/report.json).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
IS_WINDOWS = os.name == "nt"

#: Shared engine and golden table of the frozen CLI contract.
CONTRACT_ENGINE = TESTS / "test_cli_contract_regression_support.py"
CONTRACT_GOLDEN = TESTS / "fixtures" / "cli_contract" / "contract.v1.json"
#: Threads for the contract replay (the work is interpreter start-up).
CONTRACT_WORKERS = 6
#: Packages that must never be importable from a PYTHONPATH override.
RPH_PACKAGES = ("rph_core", "rph_e", "rph_features", "rph_ml", "rph_service")

PROFILE_SPECS: dict[str, dict[str, Any]] = {
    "core": {
        "extras": [],
        "tools": ["rph-p", "rph-c"],
        "absent_modules": ["fastapi", "pandas", "sklearn", "matplotlib"],
    },
    "cli-f": {
        "extras": ["cli-f"],
        "tools": ["rph-f"],
        "absent_modules": ["fastapi", "sklearn", "matplotlib"],
    },
    "cli-t": {
        "extras": ["cli-t"],
        "tools": ["rph-t"],
        "absent_modules": ["fastapi", "matplotlib"],
    },
    "service": {
        "extras": ["service"],
        "tools": ["rph-serve"],
        "absent_modules": [],
    },
}
DOMAIN_TOOLS = ("rph-p", "rph-c", "rph-f", "rph-t")

HOLD_LOCK_SCRIPT = """\
import sys, time
from rph_service.config import InstanceLock
lock = InstanceLock(sys.argv[1]).acquire()
print("locked", flush=True)
time.sleep(300)
"""

BLOCKED_SERVICE_GUARD_SCRIPT = """\
import sys
sys.modules["rph_service"] = None
from pathlib import Path
from rph_core.utils.service_lock import InstanceLock
from rph_core.utils.write_guard import WriteForbidden, guard_write_path
root = Path(sys.argv[1])
lock = InstanceLock(root / "service" / "service.lock").acquire()
try:
    guard_write_path(root / "runs" / "x", tool="rph-p")
except WriteForbidden as exc:
    assert exc.code == "forbidden_writer", exc.code
    print("guard-ok-without-service")
else:
    raise SystemExit("guard allowed a write while the service lock was held")
finally:
    lock.release()
"""

#: Holds the C1 instance lock in a child of the profile venv for the frozen
#: forbidden-writer cases (``rph_core`` is installed by every profile).
CONTRACT_LOCK_SCRIPT = """\
import sys, time
from rph_core.utils.service_lock import InstanceLock
lock = InstanceLock(sys.argv[1]).acquire()
print("locked", flush=True)
time.sleep(600)
"""


class Failure(RuntimeError):
    """One acceptance check failed (collected in the report)."""


def _tail(text: str, limit: int = 2500) -> str:
    text = text or ""
    return text if len(text) <= limit else "..." + text[-limit:]


def _pycompat_dir() -> str | None:
    """``RPH_WHEEL_SMOKE_PYCOMPAT`` validated to keep the source invisible."""

    value = os.environ.get("RPH_WHEEL_SMOKE_PYCOMPAT")
    if not value:
        return None
    path = Path(value).resolve()
    _require(path.is_dir(), f"RPH_WHEEL_SMOKE_PYCOMPAT is not a directory: {path}")
    _require(
        path != ROOT and ROOT not in path.parents,
        f"RPH_WHEEL_SMOKE_PYCOMPAT must be outside the checkout: {path}",
    )
    leaked = [name for name in RPH_PACKAGES if (path / name).exists()]
    _require(
        not leaked,
        f"RPH_WHEEL_SMOKE_PYCOMPAT holds RPH packages {leaked}; the source must stay invisible",
    )
    return str(path)


def _clean_env(cache_dir: Path | None = None) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}
    }
    pycompat = _pycompat_dir()
    if pycompat is not None:
        # Opt-in for hosts where a restricted sandbox locks itself out of the
        # 0o700 directories that tempfile creates: the children get the shim
        # directory instead of an empty PYTHONPATH.  It lives outside the
        # checkout, so the source stays invisible.
        env["PYTHONPATH"] = pycompat
    env["PYTHONNOUSERSITE"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if cache_dir is not None:
        # A fresh ASCII cache dir: the user-level pip cache on this host is
        # multi-gigabyte and lives under a non-ASCII profile path, where pip's
        # HTTP-cache writes become pathologically slow.  The cache still lets
        # later profiles reuse the wheels the first profile downloaded.
        cache_dir.mkdir(parents=True, exist_ok=True)
        env["PIP_CACHE_DIR"] = str(cache_dir)
    return env


def _run(
    argv: list[str],
    *,
    cwd: Path,
    timeout: int = 1800,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(cwd),
        env=env or _clean_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


def _bin_dir(venv: Path) -> Path:
    return venv / ("Scripts" if IS_WINDOWS else "bin")


def _venv_python(venv: Path) -> Path:
    return _bin_dir(venv) / ("python.exe" if IS_WINDOWS else "python")


def _tool_exe(venv: Path, tool: str) -> Path:
    suffix = ".exe" if IS_WINDOWS else ""
    return _bin_dir(venv) / (tool + suffix)


def _make_venv(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pycompat = _pycompat_dir()
    if pycompat is None:
        result = _run([sys.executable, "-m", "venv", str(path)], cwd=path.parent)
        _require(result.returncode == 0, f"venv creation failed: {_tail(result.stderr)}")
    else:
        # ``python -m venv`` strips PYTHONPATH before it bootstraps pip, so the
        # shim would not reach that interpreter step.  Build the environment
        # without pip and bootstrap pip with the shim still on the path; the
        # resulting environment is the same.
        result = _run([sys.executable, "-m", "venv", "--without-pip", str(path)], cwd=path.parent)
        _require(result.returncode == 0, f"venv creation failed: {_tail(result.stderr)}")
    python = _venv_python(path)
    _require(python.is_file(), f"venv python missing: {python}")
    if pycompat is not None:
        bootstrap = _run([str(python), "-m", "ensurepip", "--upgrade", "--default-pip"], cwd=path.parent)
        _require(bootstrap.returncode == 0, f"pip bootstrap failed: {_tail(bootstrap.stderr)}")
    return python


def _pip_install(python: Path, specs: list[str], *, cwd: Path, cache_dir: Path) -> None:
    result = _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            *(
                # Sandbox opt-in: nothing may be built inside a profile venv,
                # because pip's isolated build hook runs without the shim on
                # this host and locks itself out of its 0o700 temp directory.
                ["--only-binary=:all:"]
                if _pycompat_dir() is not None
                else []
            ),
            *specs,
        ],
        cwd=cwd,
        timeout=2400,
        env=_clean_env(cache_dir=cache_dir),
    )
    if result.returncode != 0:
        raise Failure(f"pip install {specs} failed: {_tail(result.stdout + result.stderr)}")


def _build_wheel(work: Path) -> Path:
    dist = work / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    result = _run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            str(ROOT),
            "--no-deps",
            "--wheel-dir",
            str(dist),
            "--disable-pip-version-check",
        ],
        cwd=work,
        timeout=1800,
    )
    if result.returncode != 0:
        raise Failure(
            "wheel build from the checkout failed -- the default in-tree build writes build\\ and "
            "*.egg-info inside the repository and runs pip's isolated build hook; a restricted "
            "sandbox denies the former and drops the pycompat shim from the latter. Build the wheel "
            "from a byte-identical snapshot OUTSIDE the checkout and pass it with --wheel PATH: "
            "tools/snapshot_buildroot.ps1 -Destination <scratch>/buildroot/RPH, then from that "
            "directory `python -m pip wheel . --no-deps --no-build-isolation -w <dist>` with a "
            "setuptools venv. This script never falls back to another wheel on its own.\n"
            f"  pip output tail: {_tail(result.stdout + result.stderr, 1200)}"
        )
    wheels = sorted(dist.glob("reaction_profile_hunter-*.whl"))
    _require(bool(wheels), "wheel build produced no reaction_profile_hunter wheel")
    return wheels[-1]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stage_samples(work: Path) -> Path:
    stage = work / "samples"
    stage.mkdir(parents=True, exist_ok=True)
    shutil.copy2(TESTS / "rph_p_fixtures" / "record_direct_predict.json", stage / "record_direct_predict.json")
    shutil.copy2(TESTS / "v5_fixtures" / "planning" / "synthetic_graph.json", stage / "synthetic_graph.json")
    shutil.copy2(ROOT / "config" / "defaults.yaml", stage / "defaults.yaml")
    empty_assets = {
        "schema_version": "qc_asset.v1",
        "run_id": "run-wheel-smoke",
        "profile_id": "v5_L2_r2scan3c_irc_v1",
        "assets": [],
    }
    (stage / "empty_assets.json").write_text(json.dumps(empty_assets), encoding="utf-8")
    _write_workbook(stage / "labels.xlsx")
    return stage


def _write_workbook(path: Path) -> None:
    try:
        from openpyxl import Workbook
    except ImportError as error:  # pragma: no cover - environment problem
        raise Failure(f"openpyxl is required to stage the rph-t sample workbook: {error}") from None
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    sheet.append([])
    # Header names are the import contract (rph_ml.workbook); they are Chinese
    # column titles, so the smoke workbook must reproduce them exactly.
    sheet.append(
        [
            "文章、来源 (DOI，原始文献)",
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
    )
    for row in (
        ("10.0000/wheel-smoke", 1, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", 0.41, None),
        ("10.0000/wheel-smoke", 2, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", "50-60%", None),
    ):
        sheet.append(list(row))
    workbook.save(path)


def _sample_argv(tool: str, stage: Path, out_base: Path) -> list[str]:
    if tool == "rph-p":
        return [
            "rph-p",
            "inspect",
            str(stage / "record_direct_predict.json"),
            "--mode",
            "predict",
            "--out",
            str(out_base / "p"),
            "--json",
        ]
    if tool == "rph-c":
        return [
            "rph-c",
            "plan",
            "--graph",
            str(stage / "synthetic_graph.json"),
            "--level",
            "L2",
            "--out",
            str(out_base / "c"),
            "--config",
            str(stage / "defaults.yaml"),
            "--json",
        ]
    if tool == "rph-f":
        return [
            "rph-f",
            "extract",
            "--graph",
            str(stage / "synthetic_graph.json"),
            "--assets",
            str(stage / "empty_assets.json"),
            "--out",
            str(out_base / "f"),
            "--json",
        ]
    if tool == "rph-t":
        return [
            "rph-t",
            "import-workbook",
            "--workbook",
            str(stage / "labels.xlsx"),
            "--out",
            str(out_base / "t"),
            "--json",
        ]
    raise Failure(f"no business sample for {tool}")


def _validate_sample(tool: str, out_base: Path) -> dict[str, Any]:
    if tool == "rph-p":
        artifact = out_base / "p" / "inspection.json"
        _require(artifact.is_file(), f"rph-p did not write {artifact}")
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        _require(payload.get("status") == "READY", f"rph-p inspection status={payload.get('status')!r}")
        return {"artifact": str(artifact), "status": payload["status"]}
    if tool == "rph-c":
        artifact = out_base / "c" / "obligations.json"
        _require(artifact.is_file(), f"rph-c did not write {artifact}")
        payload = json.loads(artifact.read_text(encoding="utf-8"))
        obligations = payload.get("obligations") or []
        _require(len(obligations) > 0, "rph-c plan produced no obligations")
        return {"artifact": str(artifact), "obligations": len(obligations)}
    if tool == "rph-f":
        artifact = out_base / "f" / "species_features.parquet"
        _require(artifact.is_file(), f"rph-f did not write {artifact}")
        _require((out_base / "f" / "features.v1.json").is_file(), "rph-f did not write features.v1.json")
        return {"artifact": str(artifact)}
    if tool == "rph-t":
        artifact = out_base / "t" / "observations.parquet"
        _require(artifact.is_file(), f"rph-t did not write {artifact}")
        return {"artifact": str(artifact)}
    raise Failure(f"no validator for {tool}")


def _run_console(
    venv: Path,
    tool: str,
    argv: list[str],
    *,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    exe = _tool_exe(venv, tool)
    _require(exe.is_file(), f"console script missing after install: {exe}")
    return _run([str(exe), *argv[1:]], cwd=cwd, timeout=600)


def _check_isolation(python: Path, absent: list[str], *, cwd: Path) -> dict[str, Any]:
    if not absent:
        return {"absent": [], "ok": True}
    script = (
        "import importlib.util as u, json, sys\n"
        "absent = json.loads(sys.argv[1])\n"
        "present = [name for name in absent if u.find_spec(name) is not None]\n"
        "assert not present, present\n"
        "print('isolation-ok')\n"
    )
    result = _run([str(python), "-c", script, json.dumps(absent)], cwd=cwd)
    _require(result.returncode == 0, f"dependency isolation failed: {_tail(result.stderr)}")
    return {"absent": absent, "ok": True}


def _check_installed_from_wheel(python: Path, *, cwd: Path, venv: Path) -> dict[str, Any]:
    """``rph_core`` must be imported from *venv*, the environment that received the wheel.

    The venv is passed in explicitly (absolute): a wheel file carries no
    information about where it was installed.  Deriving the root from the
    wheel's directory (``wheel.parent.parent``) made the "inside the venv" half
    of this isolation proof true only for the author's directory layout and
    reported ``wheel import check failed`` for every profile as soon as
    ``--wheel`` pointed somewhere else (review-cli finding F4).
    """

    script = (
        "import json, os, pathlib, sys, sysconfig\n"
        "import rph_core, rph_service\n"
        "import rph_core.utils.write_guard as guard\n"
        "from importlib.metadata import version\n"
        "venv = pathlib.Path(sys.argv[1]).resolve()\n"
        "checkout = pathlib.Path(sys.argv[2]).resolve()\n"
        "purelib = pathlib.Path(sysconfig.get_paths()['purelib']).resolve()\n"
        "module_path = pathlib.Path(rph_core.__file__).resolve()\n"
        "assert checkout not in module_path.parents, ('imported from the source checkout', module_path)\n"
        "assert venv in module_path.parents, ('imported from outside the venv', venv, module_path)\n"
        "assert module_path.parent == purelib / 'rph_core', ('not installed in site-packages', purelib, module_path)\n"
        "same = lambda a, b: os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))\n"
        "assert same(sys.prefix, venv), ('interpreter is not the venv', sys.prefix, venv)\n"
        "print(json.dumps({'version': version('reaction-profile-hunter'),\n"
        "                  'module': str(module_path),\n"
        "                  'guard': str(pathlib.Path(guard.__file__).resolve())}))\n"
    )
    result = _run([str(python), "-c", script, str(venv.resolve()), str(ROOT)], cwd=cwd)
    _require(result.returncode == 0, f"wheel import check failed: {_tail(result.stderr)}")
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    _require(payload["guard"].endswith("write_guard.py"), payload["guard"])
    return payload


def _run_samples(
    venv: Path,
    tools: list[str],
    stage: Path,
    *,
    cwd: Path,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for tool in tools:
        out_base = cwd / "out" / tool
        argv = _sample_argv(tool, stage, out_base)
        completed = _run_console(venv, tool, argv, cwd=cwd)
        _require(
            completed.returncode == 0,
            f"{tool} sample exit={completed.returncode} stdout={_tail(completed.stdout)} stderr={_tail(completed.stderr)}",
        )
        results[tool] = {
            "exit": completed.returncode,
            "output": _validate_sample(tool, out_base),
            "stdout_head": completed.stdout.strip().splitlines()[:1],
        }
    return results


def _run_service_sample(venv: Path, cwd: Path, *, data_root: Path) -> dict[str, Any]:
    python = _venv_python(venv)
    port = _free_port()
    argv = [
        str(_tool_exe(venv, "rph-serve")),
        "serve",
        "--data-root",
        str(data_root),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    process = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=_clean_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.monotonic() + 60
        health: dict[str, Any] | None = None
        last_error = ""
        url = f"http://127.0.0.1:{port}/api/rph/v1/health"
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise Failure(f"rph-serve exited early: {_tail(process.stderr.read() if process.stderr else '')}")
            try:
                with urllib.request.urlopen(url, timeout=2) as response:
                    health = json.loads(response.read().decode("utf-8"))
                    _require(response.status == 200, f"health status {response.status}")
                    break
            except (urllib.error.URLError, ConnectionError, TimeoutError, json.JSONDecodeError) as error:
                last_error = str(error)
                time.sleep(0.5)
        _require(health is not None, f"rph-serve health endpoint never answered: {last_error}")
        _require(isinstance(health, dict) and health.get("status") == "ok", f"unexpected health payload: {health}")
        return {"port": port, "health": health, "data_root": str(data_root)}
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()
            process.wait(timeout=15)


def _run_write_guard(
    venv: Path,
    tools: list[str],
    stage: Path,
    work: Path,
    *,
    cwd: Path,
) -> dict[str, Any]:
    python = _venv_python(venv)
    results: dict[str, Any] = {}
    for tool in tools:
        root = work / "guard" / tool
        lock_dir = root / "service"
        lock_dir.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen(
            [str(python), "-c", HOLD_LOCK_SCRIPT, str(lock_dir / "service.lock")],
            cwd=str(cwd),
            env=_clean_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not (lock_dir / "service.lock").is_file():
                if holder.poll() is not None:
                    raise Failure(f"lock holder exited: {_tail(holder.stderr.read() if holder.stderr else '')}")
                time.sleep(0.05)
            _require((lock_dir / "service.lock").is_file(), "lock holder did not create service.lock")
            time.sleep(0.2)
            protected_out = root / "runs"
            blocked = _run_console(venv, tool, _sample_argv(tool, stage, protected_out), cwd=cwd)
            combined = (blocked.stdout or "") + (blocked.stderr or "")
            _require(
                blocked.returncode == 2,
                f"{tool} should exit 2 on a service-owned root, got {blocked.returncode}: {_tail(combined)}",
            )
            _require("forbidden_writer" in combined, f"{tool} did not surface forbidden_writer: {_tail(combined)}")
            _require(not protected_out.exists(), f"{tool} created {protected_out} before the guard refused")
        finally:
            holder.kill()
            holder.wait(timeout=20)
        time.sleep(0.3)
        released_out = root / "after-release"
        allowed = _run_console(venv, tool, _sample_argv(tool, stage, released_out), cwd=cwd)
        _require(
            allowed.returncode == 0,
            f"{tool} should succeed after the lock is released, got {allowed.returncode}: "
            f"{_tail(allowed.stdout + allowed.stderr)}",
        )
        _validate_sample(tool, released_out)
        results[tool] = {"blocked_exit": 2, "forbidden_writer": True, "after_release_exit": 0}
    return results


def _run_blocked_service_guard(venv: Path, work: Path, *, cwd: Path) -> dict[str, Any]:
    python = _venv_python(venv)
    root = work / "guard" / "blocked-service"
    (root / "service").mkdir(parents=True, exist_ok=True)
    result = _run([str(python), "-c", BLOCKED_SERVICE_GUARD_SCRIPT, str(root)], cwd=cwd)
    _require(result.returncode == 0, f"guard without rph_service failed: {_tail(result.stderr)}")
    _require("guard-ok-without-service" in result.stdout, "guard without rph_service did not report success")
    return {"blocked_service_import": True, "refused": True}


# -- frozen CLI contract (opt-in) ---------------------------------------------


def _load_contract(golden: Path) -> tuple[Any, dict[str, Any]]:
    """The shared contract engine (loaded by path) and the golden table."""

    _require(CONTRACT_ENGINE.is_file(), f"contract engine missing: {CONTRACT_ENGINE}")
    _require(golden.is_file(), f"golden contract missing: {golden}")
    spec = importlib.util.spec_from_file_location("rph_cli_contract_engine", CONTRACT_ENGINE)
    engine = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = engine
    spec.loader.exec_module(engine)
    return engine, engine.load_contract(golden)


@contextmanager
def _held_lock(python: Path, lock_path: Path, *, cwd: Path):
    """Hold ``service.lock`` from a child process until the block ends."""

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [str(python), "-c", CONTRACT_LOCK_SCRIPT, str(lock_path)],
        cwd=str(cwd),
        env=_clean_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        # The holder prints "locked" only after acquire() returned, so the OS
        # lock is certainly held when the CLI under test starts.
        confirmed: queue.Queue[str] = queue.Queue()

        def _read() -> None:
            confirmed.put(holder.stdout.readline() if holder.stdout else "")

        threading.Thread(target=_read, daemon=True).start()
        try:
            line = confirmed.get(timeout=180)
        except queue.Empty:  # pragma: no cover - the holder never answered
            line = ""
        if line.strip() != "locked":
            _require(
                False,
                f"contract lock holder did not confirm: {_tail((holder.stderr.read() if holder.stderr else '') or line)}",
            )
        yield
    finally:
        holder.kill()
        holder.wait(timeout=30)


def _run_contract(
    venv: Path,
    tools: list[str],
    stage: Path,
    work: Path,
    *,
    cwd: Path,
    engine: Any,
    contract: dict[str, Any],
    golden: Path,
) -> dict[str, Any]:
    """Replay the applicable frozen cases against the installed console scripts."""

    python = _venv_python(venv)
    replay, skipped = engine.applicable(contract, tools, "wheel")
    expectations = {case.id: expect for case, expect in engine.frozen_cases(contract)}
    contract_work = work / "contract"
    if contract_work.exists():
        shutil.rmtree(contract_work)  # every case needs a new empty run directory
    contract_work.mkdir(parents=True)

    def launcher(entry: str) -> list[str]:
        exe = _tool_exe(venv, entry)
        _require(exe.is_file(), f"console script missing after install: {exe}")
        return [str(exe)]

    replayer = engine.Replayer(
        launcher=launcher,
        stage=stage,
        work=contract_work,
        env=_clean_env(),
        roots={"<REPO>": [ROOT], "<VENV>": [venv]},
        lock=lambda root: _held_lock(python, root / "service" / "service.lock", cwd=cwd),
    )
    started = time.monotonic()
    records = engine.replay_all(replayer, replay, workers=CONTRACT_WORKERS)
    failed = []
    for case in replay:
        record = records[case.id]
        problems = engine.compare(expectations[case.id], record)
        if problems:
            failed.append({"id": case.id, "problems": problems, "seconds": record["seconds"]})
    return {
        "golden": str(golden),
        "golden_sha256": _sha256(golden) if golden.is_file() else None,
        "cases": len(replay),
        "passed": len(replay) - len(failed),
        "failed": failed,
        "skipped": skipped,
        "seconds": round(time.monotonic() - started, 1),
    }


def _install_profile(
    work: Path,
    wheel: Path,
    name: str,
    extras: list[str],
) -> Path:
    venv = work / "venvs" / name
    if venv.exists():
        shutil.rmtree(venv)
    python = _make_venv(venv)
    spec = str(wheel) + ("[" + ",".join(extras) + "]" if extras else "")
    _pip_install(python, [spec], cwd=work, cache_dir=work / "pip-cache")
    return venv


def _profile_report(
    work: Path,
    wheel: Path,
    stage: Path,
    name: str,
    spec: dict[str, Any],
    *,
    full: bool,
    contract: tuple[Any, dict[str, Any]] | None = None,
    golden: Path = CONTRACT_GOLDEN,
) -> dict[str, Any]:
    extras = list(spec["extras"])
    venv = _install_profile(work, wheel, name, extras)
    python = _venv_python(venv)
    cwd = work / "run" / name
    cwd.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"extras": extras, "venv": str(venv)}
    report["installed"] = _check_installed_from_wheel(python, cwd=cwd, venv=venv)
    report["isolation"] = _check_isolation(python, list(spec["absent_modules"]), cwd=cwd)
    domain_tools = [tool for tool in spec["tools"] if tool in DOMAIN_TOOLS]
    report["samples"] = _run_samples(venv, domain_tools, stage, cwd=cwd)
    if "rph-serve" in spec["tools"]:
        report["service"] = _run_service_sample(venv, cwd, data_root=work / "run" / "serve-data")
    if not full:
        guard_tools = [tool for tool in spec["tools"] if tool in DOMAIN_TOOLS]
        if guard_tools:
            report["write_guard"] = _run_write_guard(venv, guard_tools, stage, work / "guard" / name, cwd=cwd)
        if "rph-c" in guard_tools:
            report["guard_without_service"] = _run_blocked_service_guard(venv, work / "guard" / name, cwd=cwd)
    if contract is not None:
        engine, table = contract
        try:
            report["contract"] = _run_contract(
                venv,
                list(spec["tools"]),
                stage,
                work / "contract" / name,
                cwd=cwd,
                engine=engine,
                contract=table,
                golden=golden,
            )
        except Failure as error:  # keep the results collected so far
            report["contract"] = {"error": str(error), "cases": 0, "passed": 0, "failed": [], "skipped": []}
    return report


def _contract_failures(profile: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """Failure records for a profile whose frozen cases changed."""

    block = profile.get("contract")
    if not block:
        return []
    if block.get("error"):
        return [{"profile": name, "error": f"contract replay failed: {block['error']}"}]
    if not block.get("failed"):
        return []
    detail = "; ".join(
        f"{item['id']}: " + " | ".join(str(problem).splitlines()[-1].strip() for problem in item["problems"])
        for item in block["failed"]
    )
    return [
        {
            "profile": name,
            "error": f"contract: {len(block['failed'])} of {block['cases']} frozen cases changed ({detail})",
        }
    ]


def _full_profile_report(
    work: Path,
    wheel: Path,
    stage: Path,
    *,
    contract: tuple[Any, dict[str, Any]] | None = None,
    golden: Path = CONTRACT_GOLDEN,
) -> dict[str, Any]:
    venv = _install_profile(work, wheel, "full", ["full", "test"])
    python = _venv_python(venv)
    cwd = work / "run" / "full"
    cwd.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"extras": ["full", "test"], "venv": str(venv)}
    help_results: dict[str, int] = {}
    for tool in ("rph-p", "rph-c", "rph-f", "rph-t", "rph-serve"):
        completed = _run_console(venv, tool, [tool, "--help"], cwd=cwd)
        help_results[tool] = completed.returncode
        _require(completed.returncode == 0, f"full install: {tool} --help exit={completed.returncode}")
    _require(all(code == 0 for code in help_results.values()), help_results)
    report["help_exit_codes"] = help_results
    report["samples"] = _run_samples(venv, ["rph-p", "rph-c", "rph-f", "rph-t"], stage, cwd=cwd)
    report["installed"] = _check_installed_from_wheel(python, cwd=cwd, venv=venv)
    if contract is not None:
        engine, table = contract
        try:
            report["contract"] = _run_contract(
                venv,
                ["rph-p", "rph-c", "rph-f", "rph-t", "rph-serve"],
                stage,
                work / "contract" / "full",
                cwd=cwd,
                engine=engine,
                contract=table,
                golden=golden,
            )
        except Failure as error:  # keep the results collected so far
            report["contract"] = {"error": str(error), "cases": 0, "passed": 0, "failed": [], "skipped": []}
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--work-dir",
        default=None,
        help="persistent work directory (default: a fresh temp directory)",
    )
    parser.add_argument("--keep", action="store_true", help="keep the work directory after the run")
    parser.add_argument(
        "--profiles",
        default="core,cli-f,cli-t,service",
        help="comma separated install profiles to verify",
    )
    parser.add_argument("--wheel", default=None, help="use an existing wheel instead of building one")
    parser.add_argument("--skip-full", action="store_true", help="skip the legacy [full] install check")
    parser.add_argument(
        "--contract",
        dest="contract",
        action="store_true",
        help="also replay the frozen CLI contract against the installed console scripts of every profile",
    )
    parser.add_argument(
        "--no-contract",
        dest="contract",
        action="store_false",
        help="do not replay the frozen CLI contract (the default)",
    )
    parser.add_argument(
        "--contract-golden",
        default=None,
        help="frozen contract file to compare with (default: tests/fixtures/cli_contract/contract.v1.json)",
    )
    parser.set_defaults(contract=False)
    args = parser.parse_args(argv)

    started = time.monotonic()
    work = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="rph-wheel-smoke-"))
    work.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"work_dir": str(work), "profiles": {}, "failures": []}
    exit_code = 0
    try:
        wheel = Path(args.wheel) if args.wheel else _build_wheel(work)
        report["wheel"] = {"path": str(wheel), "sha256": _sha256(wheel), "size_bytes": wheel.stat().st_size}
        stage = _stage_samples(work)
        contract_bundle: tuple[Any, dict[str, Any]] | None = None
        golden = Path(args.contract_golden) if args.contract_golden else CONTRACT_GOLDEN
        if args.contract:
            # The golden table is shared with tests/test_cli_contract_regression.py.
            contract_bundle = _load_contract(golden)
            contract_bundle[0].stage_samples(stage, TESTS, ROOT)
            report["contract"] = {
                "golden": str(golden),
                "golden_sha256": _sha256(golden),
                "engine": CONTRACT_ENGINE.relative_to(ROOT).as_posix(),
                "cases_in_table": len(contract_bundle[1]["cases"]),
                "pycompat": _pycompat_dir(),
            }
        names = [name.strip() for name in args.profiles.split(",") if name.strip()]
        for name in names:
            if name not in PROFILE_SPECS:
                raise Failure(f"unknown profile {name!r}; known: {sorted(PROFILE_SPECS)}")
            print(f"[wheel-smoke] profile {name} ...", flush=True)
            try:
                profile = _profile_report(
                    work,
                    wheel,
                    stage,
                    name,
                    PROFILE_SPECS[name],
                    full=False,
                    contract=contract_bundle,
                    golden=golden,
                )
                report["profiles"][name] = profile
                if "contract" in profile:
                    block = profile["contract"]
                    print(
                        f"[wheel-smoke] contract {name}: {block.get('passed')}/{block.get('cases')} frozen cases "
                        f"unchanged, {len(block.get('skipped', []))} skipped",
                        flush=True,
                    )
                report["failures"].extend(_contract_failures(profile, name))
            except Failure as error:
                report["failures"].append({"profile": name, "error": str(error)})
                print(f"[wheel-smoke] FAIL {name}: {error}", flush=True)
        if not args.skip_full:
            print("[wheel-smoke] profile full (legacy complete install) ...", flush=True)
            try:
                profile = _full_profile_report(work, wheel, stage, contract=contract_bundle, golden=golden)
                report["profiles"]["full"] = profile
                if "contract" in profile:
                    block = profile["contract"]
                    print(
                        f"[wheel-smoke] contract full: {block.get('passed')}/{block.get('cases')} frozen cases "
                        f"unchanged, {len(block.get('skipped', []))} skipped",
                        flush=True,
                    )
                report["failures"].extend(_contract_failures(profile, "full"))
            except Failure as error:
                report["failures"].append({"profile": "full", "error": str(error)})
                print(f"[wheel-smoke] FAIL full: {error}", flush=True)
    except Failure as error:
        report["failures"].append({"profile": "setup", "error": str(error)})
        print(f"[wheel-smoke] FAIL setup: {error}", flush=True)
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - started, 1)
        (work / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2), flush=True)
        if not args.keep and args.work_dir is None:
            shutil.rmtree(work, ignore_errors=True)
    if report["failures"]:
        exit_code = 1
    print(f"[wheel-smoke] {'PASS' if exit_code == 0 else 'FAIL'}", flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
