"""Frozen old CLI contract: arguments, exit codes and failure paths of every ruled entry.

The golden table ``tests/fixtures/cli_contract/contract.v1.json`` was frozen on
2026-12-10 by running each case against the frozen preimage tree **and** the live
tree from an empty working directory and asserting that the two records were
equal (contract digests, strict digests, created files; the live tree was run
twice to prove determinism).  The engine that digests CLI output is shared with
``tests/tools/wheel_cli_smoke.py --contract``, which replays the same table
against the installed console scripts.

What is replayed here (checkout form, ``python bin/<entry> ...``):

* ``rph-p`` / ``rph-c`` / ``rph-f`` / ``rph-t`` -- no arguments, ``--help``,
  every subcommand ``--help``, one synthetic business sample, a missing required
  argument, an unknown subcommand, a nonexistent input, a malformed input, and a
  data root owned by a live ``rph-serve`` lock;
* ``rph-c run`` -- the dry-run executor (``--real`` is never passed), frozen
  since 2026-12-11: the per-process ``run_id`` is redacted by the engine and
  the case chains ``rph-c/plan-sample`` in the same ``{RUN}`` to obtain its
  obligations (review-cli finding 2; the re-freeze is recorded in the golden's
  ``deliberate_changes``);
* ``rph-serve`` -- ``--help``, every subcommand ``--help`` and argument failures
  only; ``serve`` is never started (the port of every case that names it is kept
  bound by the replayer);
* ``bin/rph-flow`` -- help, a deterministic ``dry-run``, argument failures,
  the forbidden-writer refusal and the two ``--force`` + invalid-input cases
  (inputs are validated before the output directory is prepared);
* ``bin/rph_run`` / ``bin/rph_watch`` (frozen V4 entries) -- ``--help`` and
  argument errors only; no real QC is ever reached.

Every case is one ``subprocess`` started with ``sys.executable`` from a
directory outside the repository.  The environment variables of the test
brief are passed down explicitly (``PYTHONPATH`` carries the sandbox shim and
``TEMP``/``TMP`` the ASCII scratch directory); the ``bin/`` wrappers put the
checkout on ``sys.path`` themselves.  The whole table replays once per module in
a small thread pool (about 15 s); each parametrised test then only reads its
record.

A failing test means the CLI contract changed.  If the change is intended,
re-freeze the table (see the report ``_scratch/refactor_20261210b/reports/
cli-closure.md``) and review the diff; never edit a digest by hand.
"""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

TESTS = Path(__file__).resolve().parent
REPO_ROOT = TESTS.parent
#: The five environment variables every child process receives explicitly.
BRIEF_VARIABLES = ("PYTHONPATH", "PYTHONNOUSERSITE", "PYTHONIOENCODING", "TEMP", "TMP")
#: Console scripts registered after the 2026-12-10 freeze.  They are new work,
#: not part of the old-contract A/B (there is no preimage to compare against);
#: freeze their ``--help`` / read-only cases once their CLI has settled.
NOT_FROZEN_ENTRIES = {
    "rph-compute": "ComputePort command line (runbook T06), registered 2026-12-10 after the freeze",
}
#: Argument-error kinds; the frozen V4 entries are replayed with nothing else.
ARGUMENT_ERROR_KINDS = {
    "noargs",
    "help",
    "missing-arg",
    "unknown-subcommand",
    "unknown-argument",
    "invalid-choice",
    "invalid-combination",
    "invalid-value",
    "invalid-number",
}


def _load_engine():
    """The pytest-free engine, loaded by path (flat layout, no package)."""

    path = TESTS / "test_cli_contract_regression_support.py"
    spec = importlib.util.spec_from_file_location("rph_cli_contract_engine", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


engine = _load_engine()
GOLDEN = engine.contract_path(TESTS)
CONTRACT: dict[str, Any] = engine.load_contract(GOLDEN)
FROZEN: list[tuple[engine.Case, dict[str, Any]]] = engine.frozen_cases(CONTRACT)
BY_ID: dict[str, tuple[engine.Case, dict[str, Any]]] = {case.id: (case, expect) for case, expect in FROZEN}
IDS: list[str] = [case.id for case, _expect in FROZEN]
ZERO_SIDE_EFFECT_IDS: list[str] = [case.id for case, expect in FROZEN if expect["zero_side_effects"]]
FORBIDDEN_IDS: list[str] = [case.id for case, _expect in FROZEN if case.kind.startswith("forbidden-writer")]


def _child_env() -> dict[str, str]:
    """Inherited environment plus the brief variables, each passed explicitly."""

    env = dict(os.environ)
    for name in BRIEF_VARIABLES:
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


def _workers() -> int:
    override = os.environ.get("RPH_CLI_CONTRACT_WORKERS", "")
    if override.isdigit() and int(override) > 0:
        return int(override)
    return min(6, max(1, os.cpu_count() or 1))


def _triage_hint() -> str:
    """What a reader should look at first when a digest changed."""

    changed = engine.changed_cli_files(CONTRACT, REPO_ROOT)
    notes = []
    if changed:
        notes.append(f"CLI files changed since the freeze: {changed} (re-freeze and review the diff)")
    else:
        notes.append("no frozen CLI file changed since the freeze (interpreter or dependency effect?)")
    frozen_python = CONTRACT.get("frozen_with", {}).get("python")
    if frozen_python and frozen_python != platform.python_version():
        notes.append(f"frozen on Python {frozen_python}, replayed on {platform.python_version()}")
    return "; ".join(notes)


def _failure_message(case: engine.Case, expect: dict[str, Any], record: dict[str, Any], problems: list[str]) -> str:
    return "\n".join(
        [
            f"{case.id}: the checkout CLI no longer matches the frozen contract",
            f"  argv template : {list(case.argv)}",
            f"  command       : {record['_raw']['command']}",
            *[f"  - {problem}" for problem in problems],
            f"  frozen        : exit={expect['exit']} creates={expect['creates']}",
            f"  actual        : exit={record['exit']} creates={record['creates']}",
            f"  noise dropped : stdout={record['stdout'].get('noise_lines', 0)} stderr={record['stderr'].get('noise_lines', 0)}"
            " (dependency lines; never part of a digest)",
            f"  hint          : {_triage_hint()}",
            f"  golden        : {GOLDEN}",
        ]
    )


@pytest.fixture(scope="module")
def replayed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """Replay the whole frozen table once against the checkout ``bin/`` scripts."""

    work = tmp_path_factory.mktemp("cli-contract")
    stage = work / "stage"
    engine.stage_samples(stage, TESTS, REPO_ROOT)
    replayer = engine.Replayer(
        launcher=lambda entry: [sys.executable, str(REPO_ROOT / "bin" / entry)],
        stage=stage,
        work=work / "runs",
        env=_child_env(),
        roots={"<REPO>": [REPO_ROOT]},
    )
    return engine.replay_all(replayer, [case for case, _expect in FROZEN], workers=_workers())


# ---------------------------------------------------------------------------
# the table itself
# ---------------------------------------------------------------------------


def test_golden_table_matches_the_case_definitions() -> None:
    assert engine.run_table_drift(CONTRACT, engine.build_cases()) == []


def test_golden_header_records_the_repo_head_and_the_preimage_manifest() -> None:
    assert CONTRACT["schema"] == engine.CONTRACT_SCHEMA
    head = CONTRACT["repo"]["head"]
    assert len(head) == 40 and all(character in "0123456789abcdef" for character in head)
    preimage = CONTRACT["preimage"]
    assert len(preimage["manifest_sha256"]) == 64
    assert preimage["git_head"] == head, "the freeze must compare the preimage of the recorded HEAD"
    assert CONTRACT["cli_files_identical_to_preimage"] is True
    assert CONTRACT["ab"]["equal"] is True
    assert CONTRACT["ab"]["determinism_repeat_equal"] is True
    assert CONTRACT["ab"]["absolute_path_leaks"] == {}


def test_every_console_script_has_frozen_wheel_cases_and_the_rest_is_checkout_only() -> None:
    wheel_entries = {case.entry for case, _expect in FROZEN if "wheel" in case.applies}
    assert wheel_entries == {"rph-p", "rph-c", "rph-f", "rph-t", "rph-serve"}
    for case, _expect in FROZEN:
        if case.entry in engine.CHECKOUT_ONLY_ENTRIES:
            assert case.applies == ("checkout",), case.id


def test_every_declared_console_script_is_frozen_or_explicitly_deferred() -> None:
    """``pyproject.toml [project.scripts]`` versus the frozen table.

    A console script that is neither frozen nor listed in ``NOT_FROZEN_ENTRIES``
    fails here, so a new entry can never appear silently.
    """

    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = set(data["project"]["scripts"])
    frozen = {case.entry for case, _expect in FROZEN if "wheel" in case.applies}
    assert frozen <= declared, sorted(frozen - declared)
    assert declared - frozen == set(NOT_FROZEN_ENTRIES), sorted(declared - frozen)
    assert not set(NOT_FROZEN_ENTRIES) & frozen


def test_every_entry_has_help_and_failure_cases_and_never_a_real_compute_flag() -> None:
    kinds_by_entry: dict[str, set[str]] = {}
    for case, _expect in FROZEN:
        kinds_by_entry.setdefault(case.entry, set()).add(case.kind)
        lowered = [token.lower() for token in case.argv]
        assert "--real" not in lowered, case.id
        assert "--execute" not in lowered, case.id
        if case.entry == "rph_watch":
            # --watch loops until the stages are terminal; it may only appear in
            # the case where argparse exits first for the missing --output.
            assert "--watch" not in lowered or (case.kind == "missing-arg" and "--output" not in lowered)
        if case.entry == "rph-serve" and "serve" in case.argv:
            # serve is never started: --help exits in argparse, argparse rejects
            # the port, or the replayer keeps {PORT} bound so nothing can listen.
            assert "--help" in case.argv or engine.PORT in case.argv or "not-a-port" in case.argv, case.id
    for entry in ("rph-p", "rph-c", "rph-f", "rph-t"):
        kinds = kinds_by_entry[entry]
        assert {"noargs", "help", "missing-arg", "unknown-subcommand", "missing-file", "malformed-input"} <= kinds
        assert any(kind.startswith("forbidden-writer") for kind in kinds), entry
        assert any(kind.endswith("-sample") for kind in kinds), entry
    for entry in ("rph_run", "rph_watch"):
        assert kinds_by_entry[entry] <= ARGUMENT_ERROR_KINDS, (entry, kinds_by_entry[entry])
        assert "help" in kinds_by_entry[entry]


def test_excluded_cases_are_recorded_with_a_reason() -> None:
    """Any case left outside the gate must be listed with a reason -- today there is none.

    ``rph-c/run-dry-run-sample`` was the single exclusion of the 2026-12-10
    freeze (its per-process ``run_id`` made it non-deterministic).  Since
    2026-12-11 the engine redacts the run id and the case is frozen
    (review-cli finding 2), so the list must stay empty.
    """

    for item in CONTRACT.get("excluded", []):
        assert item["id"] not in BY_ID, item["id"]
        assert item["reason"].strip()
    assert CONTRACT.get("excluded", []) == []
    assert engine.run_table_drift(CONTRACT, engine.build_cases()) == []


def test_rph_c_run_dry_run_sample_freezes_exit_stderr_and_created_files(replayed: dict[str, dict[str, Any]]) -> None:
    """Review-cli finding 2 (R-2): the dry-run ``rph-c run`` is part of the gate.

    While the case was excluded, a change of its exit code, of its stderr or of
    the files it creates was invisible to this module.
    """

    case, expect = BY_ID["rph-c/run-dry-run-sample"]
    assert case.requires == "rph-c/plan-sample", case.requires
    assert case.applies == ("checkout", "wheel")
    assert "--real" not in case.argv
    assert expect["exit"] == 0, expect
    assert expect["stdout"]["kind"] == "json", expect
    assert expect["stderr"]["kind"] == "empty" and expect["stderr"]["sha256"] == engine.EMPTY_SHA256, expect
    assert expect["creates"], "the dry run writes its run directory"
    assert all(path.startswith("{RUN}/run/") for path in expect["creates"]), expect["creates"]
    assert {"job_state.sqlite", "qc_asset.v1.json", "run_manifest.v1.json"} <= {
        path.rsplit("/", 1)[-1] for path in expect["creates"]
    }, expect["creates"]
    record = replayed[case.id]
    problems = engine.compare(expect, record)
    assert not problems, _failure_message(case, expect, record, problems)
    summary = json.loads(record["_raw"]["stdout"])
    assert summary["dry_run"] is True and summary["executor"] == "dry_run", summary
    assert summary["status"] == "complete", summary
    assert summary["counts"]["done"] == len(summary["obligations"]) == 42, summary["counts"]
    # the redaction is really exercised: every process prints its own run id
    assert re.fullmatch(engine._RUN_ID, summary["run_id"]), summary["run_id"]
    assert "<RUN_ID>" in record["_raw"]["stdout_contract"]
    # only the run step's own files are side effects; the chained plan step is the before state
    assert "{RUN}/plan/obligations.json" not in record["creates"]
    assert (Path(record["_paths"]["run"]) / "plan" / "obligations.json").is_file()


def test_every_chained_case_names_a_frozen_prerequisite_replayable_in_the_same_form() -> None:
    for case, _expect in FROZEN:
        if case.requires is None:
            continue
        assert case.requires in BY_ID, (case.id, case.requires)
        prerequisite, _prerequisite_expect = BY_ID[case.requires]
        assert prerequisite.entry == case.entry, case.id
        assert set(case.applies) <= set(prerequisite.applies), case.id
    assert [case.id for case, _expect in FROZEN if case.requires is not None] == ["rph-c/run-dry-run-sample"]


# ---------------------------------------------------------------------------
# the frozen contract, case by case
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case_id", IDS)
def test_frozen_exit_code_and_output_digests(case_id: str, replayed: dict[str, dict[str, Any]]) -> None:
    case, expect = BY_ID[case_id]
    record = replayed[case_id]
    problems = engine.compare(expect, record)
    assert not problems, _failure_message(case, expect, record, problems)


@pytest.mark.parametrize("case_id", ZERO_SIDE_EFFECT_IDS)
def test_frozen_zero_side_effects(case_id: str, replayed: dict[str, dict[str, Any]]) -> None:
    """A case that froze ``creates: []`` must leave only its seeded before state behind."""

    case, _expect = BY_ID[case_id]
    record = replayed[case_id]
    run_dir = Path(record["_paths"]["run"])
    assert record["creates"] == [], (case_id, record["creates"])
    leftovers = sorted(path.relative_to(run_dir).as_posix() for path in run_dir.rglob("*"))
    expected = sorted(_seeded_entries(case))
    assert leftovers == expected, f"{case_id} left {leftovers} behind in its run directory"


def _seeded_entries(case: engine.Case) -> set[str]:
    """The seeded before state as ``Replayer`` leftovers are listed (no trailing '/')."""

    entries: set[str] = set()
    for relative in case.seed:
        entries.add(relative)
        for parent in Path(relative).parents:
            if parent.as_posix() != ".":
                entries.add(parent.as_posix())
    return entries


@pytest.mark.parametrize("case_id", FORBIDDEN_IDS)
def test_frozen_forbidden_writer_is_exit_2_and_writes_nothing(case_id: str, replayed: dict[str, dict[str, Any]]) -> None:
    """Rule C-3 from a separate process: a live service lock refuses the write."""

    case, _expect = BY_ID[case_id]
    record = replayed[case_id]
    assert record["exit"] == 2, (case_id, record["exit"], record["_raw"]["stderr"][-400:])
    streams = record["stdout"]["tokens"] + record["stderr"]["tokens"]
    assert "forbidden_writer" in streams, (case_id, streams)
    locked = Path(record["_paths"]["locked"])
    assert (locked / "service" / "service.lock").is_file(), "the service lock was never created"
    for token in case.argv:
        if token.startswith(engine.LOCKED + "/"):
            target = locked.joinpath(*token[len(engine.LOCKED) + 1:].split("/"))
            assert not target.exists(), f"{case_id} created {target} although the data root is service-owned"
    assert not (locked / "runs").exists(), case_id


# ---------------------------------------------------------------------------
# the engine (pure functions; no subprocess)
# ---------------------------------------------------------------------------


def _normaliser() -> engine.Normaliser:
    return engine.Normaliser({"<RUN>": [r"E:\contract\run"], "<HOME>": ["/home/someone"]})


def test_normaliser_replaces_roots_in_every_separator_style() -> None:
    normaliser = _normaliser()
    for text in (
        r"E:\contract\run\out\inspection.json",
        "E:/contract/run/out/inspection.json",
        '"E:\\\\contract\\\\run\\\\out\\\\inspection.json"',
        r"'e:\CONTRACT\run\out\inspection.json'",
    ):
        assert normaliser.string(text) in {
            "<RUN>/out/inspection.json",
            '"<RUN>/out/inspection.json"',
            "'<RUN>/out/inspection.json'",
        }, (text, normaliser.string(text))
    assert normaliser.string("/home/someone/.cache/x") == "<HOME>/.cache/x"
    assert normaliser.string("unrelated E:\\other\\path stays") == "unrelated E:\\other\\path stays"


def test_normaliser_masks_the_service_pid() -> None:
    assert _normaliser().string("(rph-serve pid=4242)") == "(rph-serve pid=<PID>)"
    assert _normaliser().string("pid=1 pid=999999") == "pid=<PID> pid=<PID>"


def test_tracebacks_are_reduced_to_their_final_exception_line() -> None:
    lines = [
        "before",
        "Traceback (most recent call last):",
        '  File "E:\\x\\cli.py", line 9, in main',
        "    raise ValueError('boom')",
        "          ^^^^^^^^^^^^^^^^",
        "ValueError: boom",
        "ERROR rph_x.cli: reported afterwards",
    ]
    assert engine.collapse_tracebacks(lines) == [
        "before",
        "Traceback (most recent call last): ValueError: boom",
        "ERROR rph_x.cli: reported afterwards",
    ]
    chained = [
        "Traceback (most recent call last):",
        '  File "x", line 1, in a',
        "KeyError: 'k'",
        "",
        "During handling of the above exception, another exception occurred:",
        "",
        "Traceback (most recent call last):",
        '  File "y", line 2, in b',
        "RuntimeError: second",
    ]
    assert engine.collapse_tracebacks(chained) == [
        "Traceback (most recent call last): KeyError: 'k'",
        "",
        "During handling of the above exception, another exception occurred:",
        "",
        "Traceback (most recent call last): RuntimeError: second",
    ]


def test_dependency_noise_is_dropped_but_cli_lines_survive() -> None:
    text = "\n".join(
        [
            "[10:15:36] WARNING: could not number RCODE",  # RDKit log line
            r"C:\venv\Lib\site-packages\rdkit\chem\rdmolops.py:12: DeprecationWarning: foo is deprecated",
            "rdkit/chem/rdmolops.py:12: UserWarning: bar",  # warnings module, relative path
            "ERROR rph_features.cli: contract error: reaction graph has schema_version=None",
        ]
    )
    dropped = engine.Normaliser({}).contract_text(text, drop_noise=True)
    assert "contract error" in dropped
    assert "could not number RCODE" not in dropped
    assert "foo is deprecated" not in dropped
    assert "UserWarning" not in dropped
    assert "could not number RCODE" in engine.Normaliser({}).contract_text(text)  # strict form keeps it
    assert "foo is deprecated" in engine.Normaliser({}).contract_text(text)


def test_noise_filter_never_drops_a_cli_owned_line() -> None:
    """Review-cli finding F3 (R-3): a CLI line that mentions a warning, a clock time or a date is contract.

    The 2026-12-10 filter dropped every *line* containing ``Warning``, ``HH:MM:SS`` or ``YYYY-MM-DD``,
    so ``rph-c: Warning: ...`` printed next to a contract error was invisible.
    Only the two anchored dependency formats are noise (previous test).
    """

    normaliser = engine.Normaliser({})
    owned = [
        "rph-c: Warning: contract file not found: obligations.json",
        "WARNING rph_core.utils.x: deprecated option used at 12:00:00",
        "ERROR rph_c.cli: run started 2026-12-11 08:00:00",
        "DeprecationWarning: a bare warning line has no dependency prefix and stays visible",
    ]
    for line in owned:
        assert normaliser.contract_text(line, drop_noise=True) == normaliser.contract_text(line), line
    assert normaliser.stream("\n".join(owned))["noise_lines"] == 0
    # a dependency line next to a CLI line: only the dependency line goes
    mixed = normaliser.stream("[10:15:36] WARNING: could not number RCODE\n" + owned[0] + "\n")
    assert mixed["kind"] == "text"
    assert mixed["sha256"] == normaliser.stream(owned[0])["sha256"]
    assert mixed["noise_lines"] == 1
    assert normaliser.contract_text("[10:15:36] WARNING: could not number RCODE\n" + owned[0], drop_noise=True) == (
        "rph-c: Warning: contract file not found: obligations.json"
    )


def test_stream_kind_follows_the_noise_filtered_text() -> None:
    """Review-cli finding F3 (R-3): ``kind`` and ``sha256`` describe the same text.

    ``kind`` used to be read from the raw stream and the digest from the filtered
    text, so a dependency warning on an otherwise empty stderr was reported as
    ``kind empty -> text`` although both digests were identical.
    """

    normaliser = engine.Normaliser({})
    noise_only = normaliser.stream("[10:15:36] WARNING: could not number RCODE\n")
    assert noise_only["kind"] == "empty"
    assert noise_only["sha256"] == engine.EMPTY_SHA256
    assert noise_only["strict_sha256"] != engine.EMPTY_SHA256  # the strict form keeps the noise
    assert noise_only["tokens"] == [] and noise_only["noise_lines"] == 1
    assert engine.encode_stream(noise_only) == "-"
    assert engine.compare(engine.decode_stream("-"), noise_only) == []
    whitespace = normaliser.stream("  \r\n\x0c\n")
    assert whitespace["kind"] == "empty" and whitespace["sha256"] == engine.EMPTY_SHA256
    assert normaliser.stream('{"a": 1}')["kind"] == "json"


def test_normaliser_masks_the_per_process_run_id() -> None:
    """Review-cli finding 2 (R-2): ``rph-c run`` echoes a run id that is unique per process."""

    normaliser = _normaliser()
    assert normaliser.string('"run_id": "v5-20261211T140953Z-916ad6"') == '"run_id": "<RUN_ID>"'
    assert normaliser.string("run v5-20261210T165238Z-867d7d done") == "run <RUN_ID> done"
    # identities that merely look similar stay part of the contract
    assert normaliser.string("v5-20261211T140953Z-916ad") == "v5-20261211T140953Z-916ad"
    assert normaliser.string("rg_v5_planning_fixture v5_L2_r2scan3c_irc_v1") == "rg_v5_planning_fixture v5_L2_r2scan3c_irc_v1"
    first = normaliser.stream('{"run_id": "v5-20261211T140953Z-916ad6", "status": "complete"}')
    second = normaliser.stream('{"run_id": "v5-20261210T165238Z-867d7d", "status": "complete"}')
    assert first["kind"] == second["kind"] == "json"
    assert first["sha256"] == second["sha256"]
    # like a PID, the run id is an identity in both forms: the strict digest (the
    # A/B digest of a freeze) does not see it either
    assert first["strict_sha256"] == second["strict_sha256"]


def test_json_is_compared_as_data_not_as_text() -> None:
    normaliser = engine.Normaliser({})
    first = normaliser.stream('{\n  "a": 1,\n  "b": [1, 2]\n}')
    second = normaliser.stream('{"b":[1,2],"a":1}')
    third = normaliser.stream('{"b":[1,3],"a":1}')
    assert first["kind"] == "json"
    assert first["sha256"] == second["sha256"] != third["sha256"]
    assert first["strict_sha256"] != second["strict_sha256"]
    assert normaliser.stream("  \r\n")["kind"] == "empty"
    assert normaliser.stream("usage: rph-p [-h]\n")["tokens"] == ["usage"]


def test_the_synthetic_workbook_is_byte_stable_and_readable(tmp_path: Path) -> None:
    pytest.importorskip("openpyxl")
    first, second = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    engine.write_deterministic_workbook(first)
    engine.write_deterministic_workbook(second)
    assert engine.sha256_file(first) == engine.sha256_file(second)
    from openpyxl import load_workbook

    rows = list(load_workbook(str(first), data_only=True).active.iter_rows(values_only=True))
    assert rows[1] == engine.WORKBOOK_HEADER
    assert [row[1] for row in rows[2:]] == [1, 2]


def test_side_effects_keep_files_and_empty_directories_only() -> None:
    created = ["{RUN}/out/", "{RUN}/out/a.json", "{RUN}/empty/", "{RUN}/x/y/", "{RUN}/x/y/z/", "{RUN}/flow/"]
    assert engine.side_effects(created) == [
        "{RUN}/out/a.json",
        "{RUN}/empty/",
        "{RUN}/x/y/z/",
        "{RUN}/flow/",
    ]


def test_created_entries_are_listed_relative_to_their_root(tmp_path: Path) -> None:
    (tmp_path / "d" / "f.txt").parent.mkdir(parents=True)
    (tmp_path / "d" / "f.txt").write_text("x", encoding="utf-8")
    assert engine.list_entries(tmp_path) == {"d/", "d/f.txt"}


def test_the_golden_file_is_transfer_safe_ascii_and_round_trips() -> None:
    text = GOLDEN.read_text(encoding="utf-8")
    assert text.isascii()
    assert engine.render_contract(CONTRACT) == text, "the golden file was hand-edited; re-freeze it instead"
    for line in text.splitlines():
        if line.startswith('  {"id":"'):
            item = json.loads(line.strip().rstrip(","))
            case, expect = engine.decode_case(item)
            assert case.id == item["id"] and expect["exit"] == item["exit"]
