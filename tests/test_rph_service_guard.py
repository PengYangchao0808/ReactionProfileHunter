"""Rule-C-3 tests: domain CLIs must refuse to write a service-held data root.

Rule C1 makes ``rph-serve`` the only writer of research data; ``rph-p`` /
``rph-c`` / ``rph-f`` / ``rph-t`` may only write temporary development
directories (negative case C-3).  The guard implementation lives in the runtime
layer (:mod:`rph_core.utils.write_guard`, probe in
:mod:`rph_core.utils.service_lock`): it finds a data root by its C1
``service/service.lock`` marker and probes the OS advisory lock read-only, so a
stale lock file (service not running) does not block a CLI.  The historical
``rph_service.config`` / ``rph_service.write_guard`` import paths are
compatibility forwarders, also covered below.

The tests call the real CLI ``main`` functions in-process (and one subprocess
``bin/rph-c`` for the process boundary), with a temporary service runtime
holding the lock as the running service would.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rph_core.utils import write_guard
from rph_core.utils.service_lock import InstanceLock
from rph_core.utils.write_guard import (
    WriteForbidden,
    find_service_owner,
    guard_write_path,
)
from rph_service.application import ServiceRuntime
from rph_service.config import ServiceConfig

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


@pytest.fixture()
def service(tmp_path: Path):
    """A live service runtime owning ``<tmp>/data-root`` (C1 instance lock held)."""

    with ServiceRuntime.open(ServiceConfig(data_root=tmp_path / "data-root")) as runtime:
        yield runtime


def _namespaces(out: Path) -> list[tuple[str, list[str]]]:
    missing = str(out.parent / "does-not-exist.json")
    return [
        ("rph-c", ["plan", "--graph", missing, "--level", "L2", "--out", str(out)]),
        ("rph-p", ["map", "--candidates", missing, "--out", str(out)]),
        (
            "rph-f",
            [
                "extract",
                "--graph",
                missing,
                "--assets",
                missing,
                "--out",
                str(out),
            ],
        ),
        (
            "rph-t",
            [
                "fit",
                "--observations",
                missing,
                "--features",
                missing,
                "--out",
                str(out),
            ],
        ),
    ]


def _run_cli(tool: str, argv: list[str]) -> int:
    if tool == "rph-c":
        from rph_core.v5.planning.cli import main as cli_main
    elif tool == "rph-p":
        from rph_core.v5.mechanism.cli import main as cli_main
    elif tool == "rph-f":
        from rph_features.cli import main as cli_main
    elif tool == "rph-t":
        from rph_ml.cli import main as cli_main
    else:  # pragma: no cover - test bookkeeping
        raise AssertionError(tool)
    return int(cli_main(argv))


# --------------------------------------------------------------------------
# C-3: write to a service-held root is refused
# --------------------------------------------------------------------------


def test_c3_domain_cli_refuses_the_service_root(
    service: ServiceRuntime, tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The required C-3 case: all four domain CLIs refuse a live service root."""

    root = service.config.data_root
    for tool, argv in _namespaces(root / "runs" / "cli-output"):
        caplog.clear()
        exit_code = _run_cli(tool, argv)
        captured = capsys.readouterr()
        assert exit_code == 2, f"{tool} exit={exit_code} stderr={captured.err!r}"
        assert "forbidden_writer" in captured.err or "forbidden_writer" in caplog.text, (
            f"{tool} did not surface forbidden_writer: {captured.err!r} {caplog.text!r}"
        )
        assert not (root / "runs" / "cli-output").exists(), f"{tool} created a write target"


def test_c3_recheck_apply_refuses_the_run_directory_under_the_service_root(
    service: ServiceRuntime, capsys: pytest.CaptureFixture[str]
) -> None:
    """``recheck --apply`` rewrites the *input* run dir, so it is another write entry."""

    from rph_core.v5.planning.cli import main as rph_c_main

    run_dir = service.config.data_root / "runs" / "existing-run"
    run_dir.mkdir(parents=True, exist_ok=True)
    exit_code = rph_c_main(["recheck", "--run", str(run_dir), "--apply"])
    captured = capsys.readouterr()
    assert exit_code == 2
    assert "forbidden_writer" in captured.err
    assert list(run_dir.iterdir()) == [], "recheck --apply must not write before the guard"


# --------------------------------------------------------------------------
# development directories stay usable
# --------------------------------------------------------------------------


def test_c3_temporary_development_directory_is_allowed(
    service: ServiceRuntime, tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    for tool, argv in _namespaces(tmp_path / "dev-scratch" / "out"):
        caplog.clear()
        exit_code = _run_cli(tool, argv)
        captured = capsys.readouterr()
        combined = captured.err + caplog.text
        assert exit_code == 2, (tool, exit_code, combined)
        # The guard passed: the failure is the deliberately missing input file.
        assert "forbidden_writer" not in combined, (tool, combined)
        assert not (tmp_path / "dev-scratch" / "out").exists()


def test_c3_a_stale_lock_file_does_not_block_a_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """A crash leaves the lock file behind; with no live owner, writes are allowed."""

    data_root = tmp_path / "stale-root"
    lock = InstanceLock(data_root / "service" / "service.lock").acquire()
    lock.release()  # the service process is gone, the marker file remains
    assert lock.path.is_file()
    out = data_root / "dev-output"
    result = subprocess.run(
        [PYTHON, str(REPO_ROOT / "bin" / "rph-c"), "plan", "--graph", str(tmp_path / "missing.json"),
         "--level", "L2", "--out", str(out)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=180,
    )
    combined = result.stderr + result.stdout
    assert result.returncode == 2, (result.returncode, combined)
    assert "forbidden_writer" not in combined, combined


# --------------------------------------------------------------------------
# the guard itself
# --------------------------------------------------------------------------


def test_guard_finds_the_owner_and_reports_the_service_pid(
    service: ServiceRuntime, tmp_path: Path
) -> None:
    root = service.config.data_root
    for target in (
        root / "runs" / "nested" / "run-1" / "obligations.json",
        root / "workspace" / "projects" / "p1" / "paper.json",
        root,
    ):
        owner = find_service_owner(target)
        assert owner is not None, target
        found_root, holder = owner
        assert Path(found_root).resolve() == root.resolve()
        assert holder is not None and holder["pid"] == os.getpid()
        with pytest.raises(WriteForbidden) as info:
            guard_write_path(target, tool="rph-c")
        assert info.value.code == "forbidden_writer"
        assert str(root) in str(info.value) or str(root.resolve()) in str(info.value)
    assert find_service_owner(tmp_path / "somewhere-else" / "out") is None


def _lock_header(lock_path: Path) -> bytes:
    # Unbuffered read of the diagnostic header only: a buffered read would ask
    # for a chunk overlapping the locked byte at offset 4096 (see InstanceLock).
    with lock_path.open("rb", buffering=0) as handle:
        return handle.read(1024)


def test_guard_probe_never_rewrites_the_lock_file(service: ServiceRuntime) -> None:
    lock_path = service.config.lock_path
    before = _lock_header(lock_path)
    with pytest.raises(WriteForbidden):
        guard_write_path(service.config.data_root / "runs" / "x", tool="rph-f")
    assert _lock_header(lock_path) == before


def test_guard_handles_missing_parent_directories(tmp_path: Path) -> None:
    # Nested, not-yet-created output directories resolve without touching disk.
    assert find_service_owner(tmp_path / "a" / "b" / "c" / "out.json") is None
    guard_write_path(tmp_path / "a" / "b" / "c" / "out.json", tool="rph-p")
    assert not (tmp_path / "a").exists()


def test_guard_reads_paths_from_a_parsed_namespace() -> None:
    args = argparse.Namespace(out=Path("relative-out"), output=None, run="run-dir", json=True)
    assert [path for _, path in write_guard.iter_output_paths(args)] == [Path("relative-out")]

# --------------------------------------------------------------------------
# runtime layer is canonical; the service import paths only forward
# --------------------------------------------------------------------------


def test_historical_service_import_paths_are_pure_forwarders() -> None:
    import rph_core.utils.service_lock as canonical_lock
    import rph_core.utils.write_guard as canonical_guard
    import rph_service.config as service_config
    import rph_service.write_guard as service_guard

    assert service_guard.WriteForbidden is canonical_guard.WriteForbidden
    assert service_guard.FORBIDDEN_WRITER == canonical_guard.FORBIDDEN_WRITER
    assert service_config.InstanceLock is canonical_lock.InstanceLock
    assert service_config.lock_is_held is canonical_lock.lock_is_held
    assert service_config.DataRootBusy is canonical_lock.DataRootBusy
    # The forwarder owns no implementation of its own.
    source = Path(service_guard.__file__).read_text(encoding="utf-8")
    assert "from rph_core.utils.write_guard import" in source
    assert "class WriteForbidden" not in source
    assert "def guard_write_path" not in source


def test_guard_works_with_the_service_package_unavailable(tmp_path: Path) -> None:
    """The CLI guard must not depend on importing rph_service (rule C-3 layering).

    A domain CLI environment may omit the service (or its Web extras).  Blocking
    the whole rph_service package must not turn the write check into a pass.
    """

    script = (
        "import sys\n"
        "sys.modules['rph_service'] = None\n"
        "from pathlib import Path\n"
        "from rph_core.utils.service_lock import InstanceLock\n"
        "from rph_core.utils.write_guard import WriteForbidden, guard_write_path\n"
        "root = Path(sys.argv[1])\n"
        "lock = InstanceLock(root / 'service' / 'service.lock').acquire()\n"
        "try:\n"
        "    guard_write_path(root / 'runs' / 'x', tool='rph-p')\n"
        "except WriteForbidden as exc:\n"
        "    assert exc.code == 'forbidden_writer', exc.code\n"
        "    print('refused-without-service')\n"
        "else:\n"
        "    raise SystemExit('guard allowed a write while the service root was held')\n"
        "finally:\n"
        "    lock.release()\n"
    )
    result = subprocess.run(
        [PYTHON, "-c", script, str(tmp_path / "root")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert "refused-without-service" in result.stdout
