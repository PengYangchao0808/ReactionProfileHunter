"""Shared engine of the frozen CLI contract (``tests/fixtures/cli_contract/contract.v1.json``).

This module is pytest-free and is loaded **by path** (``importlib``), never as a
package, by the three consumers that must digest CLI output in exactly the same
way:

* ``tests/test_cli_contract_regression.py`` -- replays the frozen table against
  the checkout ``bin/`` scripts (``subprocess`` + ``sys.executable``, cwd
  outside the repository);
* ``tests/tools/wheel_cli_smoke.py --contract`` -- replays the applicable cases
  against the *installed* console scripts of each dependency profile;
* the one-shot freeze that produced the golden file by running every case
  against the frozen preimage tree and against the live tree (A/B) and
  asserting that the two records are equal.

What one case freezes (one line of the golden file)
---------------------------------------------------

``id`` / ``args`` / ``applies``
    The command line as a template.  ``{RUN}`` is the empty directory the CLI
    runs in, ``{STAGE}`` the synthetic sample directory, ``{LOCKED}`` a data
    root owned by a live ``rph-serve`` lock and ``{PORT}`` a TCP port the
    replayer keeps bound (so no case can ever start or reach a service).
    ``applies`` says where the case is replayed: ``checkout`` (the ``bin/``
    script) and/or ``wheel`` (the installed console script).
``exit``
    The process exit code.
``stdout``
    ``kind`` (``json`` / ``text`` / ``empty``) and ``sha256`` of the semantic
    form: JSON is parsed and compared as data, text is compared with all
    whitespace collapsed (so terminal width cannot change the digest).
``stderr``
    Error-class ``tokens`` (``forbidden_writer``, ``usage``, ...) and ``sha256``
    of the CLI-owned text: absolute paths, PIDs and tracebacks are normalised
    and dependency warning lines are dropped -- RDKit's ``[HH:MM:SS] ...`` log
    lines and the ``warnings`` module's ``file.py:LINE: ...Warning: ...`` lines.
    The patterns are anchored to those two formats, so a CLI-owned line is never
    dropped, whatever it says (``rph-c: Warning: ...`` survives).  The ``kind``
    of a stream follows the same noise-filtered text as its digest: a stream
    that holds nothing but dependency noise is ``empty``.
``run_id``
    A per-process run id (``v5-<UTC stamp>-<random hex>``, unique per process)
    is replaced by ``<RUN_ID>`` in every stream, exactly like a PID.
``creates``
    Every file (and every *empty* directory) the case created below ``{RUN}``,
    ``{STAGE}`` or ``{LOCKED}``.  An empty list is the frozen promise "zero
    side effects"; it is asserted as such by the regression.
``seed`` / ``seed_unchanged``
    ``seed`` lists files written below ``{RUN}`` *before* the CLI starts (a
    previous run of the command); ``seed_unchanged`` freezes that every seeded
    file still exists with the same sha256 afterwards.  Both are encoded only
    for seeded cases.
``requires``
    A chained case first runs the named case in the same ``{RUN}`` (sample
    chaining: the plan step that writes the obligations a later ``run`` reads).
    The prerequisite's own record is not compared; it is frozen as its own case.

``CONTRACT_ENCODING`` documents the compact on-disk form; ``decode_case``
turns a golden line back into a :class:`Case` plus its expectation.

The module is collected by pytest because its file name matches ``test_*.py``;
it deliberately defines no tests (they live in
``test_cli_contract_regression.py``).

Synthetic samples only: nothing here reads ``.v5_local`` or ``data/``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, ContextManager, Iterable, Mapping, Sequence

__all__ = [
    "CHECKOUT_ONLY_ENTRIES",
    "CONTRACT_DIRNAME",
    "CONTRACT_ENCODING",
    "CONTRACT_FILENAME",
    "CONTRACT_SCHEMA",
    "EMPTY_SHA256",
    "ENTRIES",
    "Case",
    "Normaliser",
    "Replayer",
    "applicable",
    "build_cases",
    "canonical_json",
    "cases_by_id",
    "cases_by_kind",
    "changed_cli_files",
    "child_env",
    "collapse_tracebacks",
    "compare",
    "contract_path",
    "decode_case",
    "default_roots",
    "digest",
    "encode_case",
    "encode_stream",
    "expect_of",
    "frozen_cases",
    "inprocess_lock",
    "input_fingerprints",
    "leaked_absolute_paths",
    "list_entries",
    "load_contract",
    "replay_all",
    "render_contract",
    "run_table_drift",
    "sample",
    "sha256_file",
    "side_effects",
    "stage_samples",
    "tokens",
    "write_deterministic_workbook",
]

CONTRACT_SCHEMA = "rph.cli_contract.v1"
CONTRACT_FILENAME = "contract.v1.json"
CONTRACT_DIRNAME = "cli_contract"

#: Every entry of the ruling (checkout form).  The first five are also the
#: console scripts of ``pyproject.toml`` ``[project.scripts]``.
ENTRIES = (
    "rph-p",
    "rph-c",
    "rph-f",
    "rph-t",
    "rph-serve",
    "rph-flow",
    "rph_run",
    "rph_watch",
)
#: Not exported as console scripts: ``rph-flow`` is a checkout-only composition
#: script, ``rph_run`` / ``rph_watch`` are the frozen V4 entries.
CHECKOUT_ONLY_ENTRIES = ("rph-flow", "rph_run", "rph_watch")

RUN = "{RUN}"
STAGE = "{STAGE}"
LOCKED = "{LOCKED}"
PORT = "{PORT}"
PATH_PLACEHOLDERS = (RUN, STAGE, LOCKED)

_UNKNOWN_SUBCOMMAND = "no-such-subcommand"
_RX_ID = "RPH-CLI-CONTRACT"

WORKBOOK_HEADER = (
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
)
WORKBOOK_ROWS = (
    ("10.0000/cli-contract", 1, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", 0.41, None),
    ("10.0000/cli-contract", 2, "CC=O", "CCO", 60, "THF", "0.1M", "A", "12 h", "50-60%", None),
)
#: Fixed stamps so two runs of the sample factory produce byte-identical files
#: (openpyxl otherwise embeds the wall clock in ``docProps/core.xml`` and in the
#: ZIP entry headers, and ``rph-t`` echoes the workbook sha256 on stdout).
WORKBOOK_EPOCH = (1980, 1, 1, 0, 0, 0)
WORKBOOK_STAMP = "1980-01-01T00:00:00Z"

SAMPLES = {
    "record": "record_direct_predict.json",
    "graph": "synthetic_graph.json",
    "assets": "empty_assets.json",
    "workbook": "labels.xlsx",
    "defaults": "defaults.yaml",
    "bad_graph": "bad_graph.json",
    "malformed": "malformed.json",
    "array": "array.json",
    "not_workbook": "not_workbook.txt",
    "missing": "does-not-exist.json",
    "missing_run": "does-not-exist-run",
}
#: Copied inputs: ("tests" | "config", path below that directory).
SAMPLE_SOURCES = {
    "record": ("tests", ("rph_p_fixtures", "record_direct_predict.json")),
    "graph": ("tests", ("v5_fixtures", "planning", "synthetic_graph.json")),
    "defaults": ("config", ("defaults.yaml",)),
}


def sample_source(name: str, tests_dir: Path, repo_root: Path) -> Path:
    """Where a copied input comes from (never ``.v5_local`` or ``data/``)."""

    base, relative = SAMPLE_SOURCES[name]
    return (Path(tests_dir) if base == "tests" else Path(repo_root) / base).joinpath(*relative)


def sample(name: str) -> str:
    """``{STAGE}/<file>`` for a synthetic sample (or a name that never exists)."""

    return f"{STAGE}/{SAMPLES[name]}"


# ---------------------------------------------------------------------------
# case table
# ---------------------------------------------------------------------------


class Case:
    """One frozen CLI invocation.

    A plain slotted class (not ``@dataclass``): this module is loaded by path
    and is not registered in ``sys.modules``, which ``dataclasses`` requires
    under postponed annotations.
    """

    __slots__ = ("id", "entry", "kind", "argv", "applies", "note", "seed", "requires")

    def __init__(
        self,
        *,
        id: str,
        entry: str,
        kind: str,
        argv: Sequence[str],
        applies: Sequence[str] = ("checkout", "wheel"),
        note: str = "",
        seed: Sequence[str] = (),
        requires: str | None = None,
    ) -> None:
        #: ``<entry>/<kind>``
        self.id = id
        self.entry = entry
        self.kind = kind
        self.argv = tuple(argv)
        #: where the case can be replayed: ``checkout`` (``bin/`` script) and/or
        #: ``wheel`` (installed console script).
        self.applies = tuple(applies)
        self.note = note
        #: Files (below ``{RUN}``, "/"-separated) written before the CLI starts:
        #: a previous run that the case must neither remove nor alter.
        self.seed = tuple(seed)
        #: id of a case that runs first in the same ``{RUN}`` (sample chaining);
        #: its own record is not compared.
        self.requires = requires

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"Case({self.id!r}, argv={list(self.argv)!r})"

    def to_json(self) -> dict[str, Any]:
        """The definition part as stored in the golden file (no expectations)."""

        payload: dict[str, Any] = {
            "id": self.id,
            "args": list(self.argv[1:]),
            "applies": list(self.applies),
        }
        if self.requires is not None:
            payload["requires"] = self.requires
        if self.seed:
            payload["seed"] = list(self.seed)
        if self.note:
            payload["note"] = self.note
        return payload


#: Deterministic content of a seeded file.
SEED_NOTE = "seeded by the frozen CLI contract regression"


def seed_content(relative: str) -> str:
    """Content of the seeded file *relative* (JSON-looking for .json, text otherwise)."""

    if relative.endswith(".json"):
        return json.dumps({"seed": SEED_NOTE, "path": relative}, sort_keys=True) + "\n"
    return f"{SEED_NOTE}: {relative}\n"


def build_cases() -> list[Case]:
    """The frozen case table: every entry x {no args, help, subcommand help,
    business sample, missing required argument, unknown subcommand, nonexistent
    input, malformed input, service-locked data root}."""

    cases: list[Case] = []

    def add(
        entry: str,
        kind: str,
        *argv: str,
        applies: Sequence[str] = ("checkout", "wheel"),
        note: str = "",
        seed: Sequence[str] = (),
        requires: str | None = None,
    ) -> None:
        cases.append(
            Case(
                id=f"{entry}/{kind}",
                entry=entry,
                kind=kind,
                argv=(entry, *argv),
                applies=applies,
                note=note,
                seed=seed,
                requires=requires,
            )
        )

    # -- rph-p: mechanism / S0 ------------------------------------------------
    add("rph-p", "noargs")
    add("rph-p", "help", "--help")
    for sub in ("map", "compile", "inspect", "transform", "identify", "dissipation", "validate", "run", "export-acp"):
        add("rph-p", f"help-{sub}", sub, "--help")
    add("rph-p", "inspect-sample", "inspect", sample("record"), "--mode", "predict", "--out", f"{RUN}/out", "--json")
    add("rph-p", "missing-arg", "map", "--candidates", sample("missing"))
    add("rph-p", "unknown-subcommand", _UNKNOWN_SUBCOMMAND)
    add("rph-p", "missing-file", "inspect", sample("missing"), "--mode", "predict", "--out", f"{RUN}/out", "--json")
    add("rph-p", "malformed-input", "inspect", sample("malformed"), "--mode", "predict", "--out", f"{RUN}/out", "--json")
    add(
        "rph-p",
        "forbidden-writer",
        "inspect",
        sample("record"),
        "--mode",
        "predict",
        "--out",
        f"{LOCKED}/runs/rph-p-out",
        "--json",
    )

    # -- rph-c: planning / execution -------------------------------------------
    add("rph-c", "noargs")
    add("rph-c", "help", "--help")
    for sub in ("plan", "run", "resume", "recheck"):
        add("rph-c", f"help-{sub}", sub, "--help")
    add(
        "rph-c",
        "plan-sample",
        "plan",
        "--graph",
        sample("graph"),
        "--level",
        "L2",
        "--out",
        f"{RUN}/plan",
        "--config",
        sample("defaults"),
        "--json",
    )
    add(
        "rph-c",
        "plan-sample-default-config",
        "plan",
        "--graph",
        sample("graph"),
        "--level",
        "L2",
        "--out",
        f"{RUN}/plan",
        "--json",
        applies=("checkout",),
        note="checkout-only: without --config the checkout's config/defaults.yaml is resolved "
        "relative to the source tree, which an installed CLI cannot see",
    )
    add(
        "rph-c",
        "run-dry-run-sample",
        "run",
        "--graph",
        sample("graph"),
        "--obligations",
        f"{RUN}/plan/obligations.json",
        "--out",
        f"{RUN}/run",
        "--config",
        sample("defaults"),
        "--json",
        requires="rph-c/plan-sample",
        note="dry-run executor (the default); --real is never passed; the per-process run_id is redacted "
        "by the engine before the stdout digest is taken",
    )
    add("rph-c", "missing-arg", "plan", "--graph", sample("graph"), "--out", f"{RUN}/plan")
    add("rph-c", "unknown-subcommand", _UNKNOWN_SUBCOMMAND)
    add("rph-c", "invalid-choice", "plan", "--graph", sample("graph"), "--level", "L9", "--out", f"{RUN}/plan")
    add(
        "rph-c",
        "missing-file",
        "plan",
        "--graph",
        sample("missing"),
        "--level",
        "L2",
        "--out",
        f"{RUN}/plan",
        "--config",
        sample("defaults"),
        "--json",
    )
    for kind, name in (("malformed-input", "bad_graph"), ("malformed-json", "malformed")):
        add(
            "rph-c",
            kind,
            "plan",
            "--graph",
            sample(name),
            "--level",
            "L2",
            "--out",
            f"{RUN}/plan",
            "--config",
            sample("defaults"),
            "--json",
        )
    add(
        "rph-c",
        "forbidden-writer",
        "plan",
        "--graph",
        sample("graph"),
        "--level",
        "L2",
        "--out",
        f"{LOCKED}/runs/rph-c-out",
        "--config",
        sample("defaults"),
        "--json",
    )
    add("rph-c", "forbidden-writer-recheck-apply", "recheck", "--run", f"{LOCKED}/runs/existing-run", "--apply")

    # -- rph-f: intrinsic features ---------------------------------------------
    add("rph-f", "noargs")
    add("rph-f", "help", "--help")
    for sub in ("extract", "profile", "fields", "descriptor"):
        add("rph-f", f"help-{sub}", sub, "--help")
    add(
        "rph-f",
        "extract-sample",
        "extract",
        "--graph",
        sample("graph"),
        "--assets",
        sample("assets"),
        "--out",
        f"{RUN}/out",
        "--json",
    )
    add("rph-f", "missing-arg", "extract", "--graph", sample("graph"), "--out", f"{RUN}/out")
    add("rph-f", "unknown-subcommand", _UNKNOWN_SUBCOMMAND)
    add(
        "rph-f",
        "missing-file",
        "extract",
        "--graph",
        sample("missing"),
        "--assets",
        sample("assets"),
        "--out",
        f"{RUN}/out",
        "--json",
    )
    add(
        "rph-f",
        "malformed-input",
        "extract",
        "--graph",
        sample("bad_graph"),
        "--assets",
        sample("bad_graph"),
        "--out",
        f"{RUN}/out",
        "--json",
    )
    add(
        "rph-f",
        "forbidden-writer",
        "extract",
        "--graph",
        sample("graph"),
        "--assets",
        sample("assets"),
        "--out",
        f"{LOCKED}/runs/rph-f-out",
        "--json",
    )

    # -- rph-t: labels / training ----------------------------------------------
    add("rph-t", "noargs")
    add("rph-t", "help", "--help")
    for sub in ("import-workbook", "link", "fit", "evaluate", "coverage"):
        add("rph-t", f"help-{sub}", sub, "--help")
    add(
        "rph-t",
        "import-workbook-sample",
        "import-workbook",
        "--workbook",
        sample("workbook"),
        "--out",
        f"{RUN}/out",
        "--json",
    )
    add("rph-t", "missing-arg", "import-workbook", "--workbook", sample("workbook"))
    add("rph-t", "unknown-subcommand", _UNKNOWN_SUBCOMMAND)
    add("rph-t", "missing-file", "import-workbook", "--workbook", sample("missing"), "--out", f"{RUN}/out", "--json")
    add(
        "rph-t",
        "malformed-input",
        "import-workbook",
        "--workbook",
        sample("not_workbook"),
        "--out",
        f"{RUN}/out",
        "--json",
    )
    add(
        "rph-t",
        "forbidden-writer",
        "import-workbook",
        "--workbook",
        sample("workbook"),
        "--out",
        f"{LOCKED}/runs/rph-t-out",
        "--json",
    )

    # -- rph-serve: help and argument failures only; ``serve`` is never started --
    add("rph-serve", "noargs")
    add("rph-serve", "help", "--help")
    add("rph-serve", "version", "--version")
    for sub in ("serve", "credential", "link", "check", "command"):
        add("rph-serve", f"help-{sub}", sub, "--help")
    for sub in ("create", "list", "revoke"):
        add("rph-serve", f"help-credential-{sub}", "credential", sub, "--help")
    add("rph-serve", "help-command-submit", "command", "submit", "--help")
    add("rph-serve", "missing-arg", "credential", "create")
    add("rph-serve", "missing-nested-subcommand", "credential")
    add("rph-serve", "unknown-subcommand", _UNKNOWN_SUBCOMMAND)
    add("rph-serve", "invalid-value", "serve", "--port", "not-a-port")
    add(
        "rph-serve",
        "invalid-config",
        "serve",
        "--data-root",
        f"{RUN}/svc-data",
        "--host",
        "127.0.0.1",
        "--port",
        PORT,
        "--max-workers",
        "0",
        note="limits.max_workers=0 fails configuration validation before the runtime opens; "
        "{PORT} is kept bound by the replayer so a server can never start",
    )
    add("rph-serve", "missing-file", "command", "submit", "--file", sample("missing"), "--url", f"http://127.0.0.1:{PORT}")
    add(
        "rph-serve",
        "malformed-json",
        "command",
        "submit",
        "--file",
        sample("malformed"),
        "--url",
        f"http://127.0.0.1:{PORT}",
    )
    add("rph-serve", "malformed-document", "command", "submit", "--file", sample("array"), "--url", f"http://127.0.0.1:{PORT}")

    # -- bin/rph-flow: checkout-only composition entry -------------------------
    flow = ("checkout",)
    add("rph-flow", "noargs", applies=flow)
    add("rph-flow", "help", "--help", applies=flow)
    for sub in ("dry-run", "real-check", "verify"):
        add("rph-flow", f"help-{sub}", sub, "--help", applies=flow)
    add("rph-flow", "dry-run-sample", "dry-run", "--out", f"{RUN}/flow", applies=flow)
    add("rph-flow", "missing-arg", "verify", applies=flow)
    add("rph-flow", "unknown-subcommand", _UNKNOWN_SUBCOMMAND, applies=flow)
    add("rph-flow", "missing-file", "dry-run", "--out", f"{RUN}/flow", "--record", sample("missing"), applies=flow)
    add("rph-flow", "verify-missing-run", "verify", "--run", sample("missing_run"), applies=flow)
    add(
        "rph-flow",
        "malformed-input",
        "real-check",
        "--out",
        f"{RUN}/real-check",
        "--graph",
        sample("bad_graph"),
        applies=flow,
    )
    add(
        "rph-flow",
        "force-missing-file",
        "dry-run",
        "--out",
        f"{RUN}/flow",
        "--force",
        "--record",
        sample("missing"),
        applies=flow,
        seed=("flow/rph_flow_summary.v1.json", "flow/e/literature_graph.v1.json"),
        note="review-cli finding 1: a non-empty previous run is seeded; --force with a missing "
        "record must leave it byte-identical (nothing created, nothing removed)",
    )
    add(
        "rph-flow",
        "force-malformed-input",
        "real-check",
        "--out",
        f"{RUN}/real-check",
        "--force",
        "--graph",
        sample("bad_graph"),
        applies=flow,
        seed=(
            "real-check/rph_flow_summary.v1.json",
            "real-check/dispatch_admission.v1.json",
            "real-check/runs/L2/qc_asset.v1.json",
        ),
        note="review-cli finding 1: --force with a malformed graph must leave the seeded previous "
        "run byte-identical; --execute is never passed, so no QC can be launched",
    )
    add("rph-flow", "forbidden-writer", "dry-run", "--out", f"{LOCKED}/runs/rph-flow-out", applies=flow)

    # -- frozen V4 entries: --help and argument errors only (never real QC) ----
    v4 = ("checkout",)
    add("rph_run", "noargs", applies=v4)
    add("rph_run", "help", "--help", applies=v4)
    add("rph_run", "missing-arg", "--csv", sample("missing"), "--rx-id", _RX_ID, applies=v4)
    required = ("--csv", sample("missing"), "--rx-id", _RX_ID, "--output", f"{RUN}/v4")
    add("rph_run", "unknown-argument", *required, "no-such-argument", applies=v4)
    add("rph_run", "invalid-choice", *required, "--stop-after", "s9", applies=v4)
    add(
        "rph_run",
        "invalid-combination",
        *required,
        "--start-from",
        "s2",
        applies=v4,
        note="argparse cross-field error, raised before logging is set up",
    )
    add("rph_watch", "noargs", applies=v4)
    add("rph_watch", "help", "--help", applies=v4)
    add(
        "rph_watch",
        "missing-arg",
        "--watch",
        applies=v4,
        note="--watch without the required --output: argparse exits before the viewer loop",
    )
    add("rph_watch", "unknown-argument", "--output", f"{RUN}/v4", "no-such-argument", applies=v4)
    add("rph_watch", "invalid-value", "--output", f"{RUN}/v4", "--interval", "0", applies=v4)
    add("rph_watch", "invalid-number", "--output", f"{RUN}/v4", "--interval", "soon", applies=v4)

    ids = [case.id for case in cases]
    if len(set(ids)) != len(ids):  # pragma: no cover - table integrity
        raise AssertionError("duplicate case ids")
    return cases


def cases_by_id(cases: Iterable[Case]) -> dict[str, Case]:
    return {case.id: case for case in cases}


def cases_by_kind(cases: Iterable[Case], kind: str) -> list[Case]:
    return [case for case in cases if case.kind == kind]


# ---------------------------------------------------------------------------
# synthetic samples (fixture factory)
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _restabilise_xlsx(data: bytes, path: Path) -> None:
    """Rewrite an openpyxl archive with fixed ZIP entry stamps and core properties."""

    core = "docProps/core.xml"
    stamp = re.compile(r"(dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:)")

    def fixed_core(content: bytes) -> bytes:
        text = content.decode("utf-8")
        return stamp.sub(lambda match: f"{match.group(1)}{WORKBOOK_STAMP}{match.group(2)}", text).encode("utf-8")

    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(path, "w") as target:
        for info in source.infolist():
            content = source.read(info.filename)
            if info.filename == core:
                content = fixed_core(content)
            entry = zipfile.ZipInfo(info.filename, date_time=WORKBOOK_EPOCH)
            entry.compress_type = info.compress_type
            entry.external_attr = info.external_attr
            entry.create_system = info.create_system
            target.writestr(entry, content)


def write_deterministic_workbook(path: Path) -> None:
    """The synthetic ``rph-t`` sample workbook (two rows, the import-contract header).

    The header names are the import contract of ``rph_ml.workbook``.  The file is
    byte-stable for a given openpyxl version because every wall-clock stamp is
    replaced; ``rph-t`` echoes the workbook sha256 on stdout.
    """

    try:
        from openpyxl import Workbook
    except ImportError as error:  # pragma: no cover - environment problem
        raise RuntimeError(f"openpyxl is required to stage the synthetic rph-t workbook: {error}") from None
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    sheet.append([])
    sheet.append(list(WORKBOOK_HEADER))
    for row in WORKBOOK_ROWS:
        sheet.append(list(row))
    moment = datetime(1980, 1, 1)
    workbook.properties.created = moment
    workbook.properties.modified = moment
    buffer = io.BytesIO()
    workbook.save(buffer)
    _restabilise_xlsx(buffer.getvalue(), Path(path))


def empty_assets_payload() -> dict[str, Any]:
    return {
        "schema_version": "qc_asset.v1",
        "run_id": "run-cli-contract",
        "profile_id": "v5_L2_r2scan3c_irc_v1",
        "assets": [],
    }


def stage_samples(stage: Path, tests_dir: Path, repo_root: Path) -> dict[str, Path]:
    """(Re)build every synthetic sample below *stage* and return name -> path.

    ``record`` / ``graph`` are copied from the frozen test fixtures below
    *tests_dir*, ``defaults`` from the default configuration of *repo_root*;
    everything else is written here.  Research data is never touched.
    """

    stage = Path(stage)
    stage.mkdir(parents=True, exist_ok=True)
    tests_dir = Path(tests_dir)
    repo_root = Path(repo_root)
    for name in SAMPLE_SOURCES:
        shutil.copyfile(sample_source(name, tests_dir, repo_root), stage / SAMPLES[name])
    texts = {
        "assets": json.dumps(empty_assets_payload()) + "\n",
        "bad_graph": "{}\n",
        "malformed": '{"schema_version": "reaction_graph.v1",\n',
        "array": "[]\n",
        "not_workbook": "this is not a spreadsheet\n",
    }
    for name, text in texts.items():
        (stage / SAMPLES[name]).write_text(text, encoding="utf-8", newline="\n")
    write_deterministic_workbook(stage / SAMPLES["workbook"])
    return {name: stage / SAMPLES[name] for name in SAMPLES}


def input_fingerprints(sample_paths: Mapping[str, Path]) -> dict[str, dict[str, Any]]:
    """sha256/size of every existing synthetic input (diagnostics for the golden)."""

    return {
        name: {"file": path.name, "sha256": sha256_file(path), "bytes": path.stat().st_size}
        for name, path in sorted(sample_paths.items())
        if name not in ("missing", "missing_run")
    }


# ---------------------------------------------------------------------------
# normalisation
# ---------------------------------------------------------------------------

_TRACEBACK_HEADER = "Traceback (most recent call last):"
_CHAIN_HEADERS = (
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)
#: Lines that carry no CLI contract: dependency warnings.  Both patterns are
#: anchored to the format that emits them, so they cannot match a CLI-owned
#: line that merely mentions a warning, a clock time or a date:
#:   * RDKit's log prefix: ``[HH:MM:SS] WARNING: ...``
#:   * the Python ``warnings`` module: ``<file>.py:<line>: <Category>Warning: ...``
#: (review-cli finding F3: the former unanchored ``Warning`` / ``HH:MM:SS`` /
#: ``YYYY-MM-DD`` rules dropped ``rph-c: Warning: ...`` as well).
_NOISE = (
    re.compile(r"^\s*\[\d{2}:\d{2}:\d{2}\]\s"),
    re.compile(r"^\s*\S+\.py:\d+:\s*\w*Warning\b"),
)
_PID = re.compile(r"\bpid=\d+")
#: A run id of :func:`rph_core.v5.contracts.new_run_id`:
#: ``<prefix>-<YYYYMMDDTHHMMSSZ>-<6 hex>``, unique per process.
_RUN_ID = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*-\d{8}T\d{6}Z-[0-9a-f]{6}\b")
_WHITESPACE = re.compile(r"\s+")
_ABSOLUTE_PATH_LEAK = re.compile(
    r"(?<![\w<>])['\"(]?[A-Za-z]:[\\/][\w.\-]+|(?<![\w<>./-])/(?:home|Users|tmp|var|mnt|opt|usr)/"
)

_TOKEN_RULES = (
    ("forbidden_writer", re.compile(r"forbidden_writer")),
    ("usage", re.compile(r"^usage:", re.M)),
    ("argparse_required", re.compile(r"the following arguments are required")),
    ("argparse_invalid_choice", re.compile(r"invalid choice:")),
    ("argparse_unrecognized", re.compile(r"unrecognized arguments:")),
    ("argparse_invalid_value", re.compile(r"argument \S+: invalid \S+ value:")),
    ("argparse_expected_one_argument", re.compile(r"expected one argument")),
    ("cli_error", re.compile(r"^\S+(?: \S+)?: error:", re.M)),
    ("configuration_error", re.compile(r"configuration error")),
    ("contract_error", re.compile(r"contract error|\"contract_error\"")),
    ("input_error", re.compile(r"input error|\"input_error\"")),
    ("logging_error", re.compile(r"^ERROR\s+\S+:", re.M)),
    ("traceback", re.compile(r"Traceback \(most recent call last\)")),
    ("not_valid_json", re.compile(r"is not valid JSON")),
    ("cannot_read", re.compile(r"cannot read ")),
    ("not_json_object", re.compile(r"must be a JSON object")),
    ("json_error_field", re.compile(r'"error"\s*:\s*"')),
    ("json_code_field", re.compile(r'"code"\s*:\s*"')),
    ("ok_false", re.compile(r'"ok"\s*:\s*false')),
)


def tokens(text: str) -> list[str]:
    """Ordered, de-duplicated error-class tokens of one output stream."""

    return [name for name, pattern in _TOKEN_RULES if pattern.search(text)]


def collapse_tracebacks(lines: list[str]) -> list[str]:
    """Replace every traceback with ``<header> <final exception line>``.

    The frames, source excerpts and carets of a traceback are implementation
    detail (they move with every edit and with every dependency upgrade); the
    exception type and message at the end are the contract.  Only that one
    line is taken: whatever a CLI prints afterwards (another log line, ...) is
    kept verbatim rather than being mistaken for the exception message.
    """

    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip() != _TRACEBACK_HEADER:
            out.append(line)
            index += 1
            continue
        index += 1
        exception = ""
        while index < len(lines):
            candidate = lines[index]
            if candidate.strip() in _CHAIN_HEADERS or candidate.strip() == _TRACEBACK_HEADER:
                break  # a chained traceback follows; the outer loop handles it
            if candidate[:1].isspace():
                index += 1  # frame line, source excerpt or caret
                continue
            exception = candidate.strip()
            index += 1
            break
        out.append(" ".join([_TRACEBACK_HEADER, exception]).strip())
    return out


def _is_noise(line: str) -> bool:
    return any(pattern.search(line) for pattern in _NOISE)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Normaliser:
    """Path / PID / traceback / fingerprint normalisation for one replay.

    ``roots`` maps a placeholder token (``<RUN>``, ``<REPO>``, ...) to one or
    more absolute directories that are to be replaced by it.
    """

    #: One path separator as a CLI may print it: ``os.sep``, ``Path.as_posix()``
    #: or doubled inside a JSON string / ``repr()`` of an OSError filename.
    _SEP = r"(?:\\\\|[\\/])"
    _SEGMENT = r"[^\\/\s\"'<>|:,;)\]}]+"

    def __init__(
        self,
        roots: Mapping[str, Sequence[Path | str]],
        fingerprints: Mapping[str, tuple[str, int]] | None = None,
    ):
        self.rules: list[tuple[re.Pattern[str], str]] = []
        items = [(token, str(path)) for token, paths in roots.items() for path in paths]
        for token, root in sorted(items, key=lambda item: len(item[1]), reverse=True):
            root = root.rstrip("\\/") or root
            # The match continues over the path below the root and is re-emitted
            # with "/" separators so the digest does not depend on the platform
            # or on how the path was escaped.
            literal = re.escape(root).replace("\\\\", self._SEP)
            tail = "(?P<tail>(?:" + self._SEP + self._SEGMENT + ")*)"
            self.rules.append((re.compile("(?:" + literal + ")" + tail, re.IGNORECASE), token))
        self.fingerprints = dict(fingerprints or {})

    # -- primitives -----------------------------------------------------------
    @staticmethod
    def _replace(match: re.Match[str], token: str) -> str:
        return token + match.group("tail").replace("\\\\", "/").replace("\\", "/")

    def string(self, value: str) -> str:
        for pattern, token in self.rules:
            value = pattern.sub(lambda match, token=token: self._replace(match, token), value)
        for sha256, (label, _size) in self.fingerprints.items():
            # CLIs log the sha256 (or its first 12 hex digits) of an input.
            value = value.replace(sha256, f"<sha256:{label}>").replace(sha256[:12], f"<sha256:{label}>")
        value = _PID.sub("pid=<PID>", value)
        # The run id is unique per process (UTC stamp + random suffix); it is an
        # identity, not a contract, so every stream digests it as one token.
        return _RUN_ID.sub("<RUN_ID>", value)

    def strict_text(self, value: str) -> str:
        """Paths / PIDs / run ids replaced, line endings unified, whitespace collapsed."""

        return _WHITESPACE.sub(" ", self.string(value.replace("\r\n", "\n").replace("\r", "\n"))).strip()

    def contract_text(self, value: str, *, drop_noise: bool = False) -> str:
        lines = collapse_tracebacks(value.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
        lines = [line for line in lines if not drop_noise or not _is_noise(line)]
        return _WHITESPACE.sub(" ", " ".join(self.string("\n".join(lines)).split())).strip()

    def semantic(self, value: Any) -> Any:
        """Normalised copy of a parsed JSON document (compared as data)."""

        if isinstance(value, str):
            return self.string(value)
        if isinstance(value, list):
            return [self.semantic(item) for item in value]
        if isinstance(value, dict):
            result: dict[str, Any] = {}
            sizes: list[tuple[str, int]] = []
            for key, item in value.items():
                if isinstance(item, str) and item in self.fingerprints:
                    # The sha256 of a synthetic input is a property of the
                    # fixture writer, not of the CLI; it must still be the
                    # true fingerprint of that input or the digest changes.
                    label, size = self.fingerprints[item]
                    result[key] = f"<sha256:{label}>"
                    sizes.append((label, size))
                else:
                    result[key] = self.semantic(item)
            for key, item in result.items():
                # The byte size of a fingerprinted input is as environment-bound
                # as its hash (xlsx writers differ); keep it only in that role.
                if isinstance(item, int) and not isinstance(item, bool):
                    for label, size in sizes:
                        if item == size:
                            result[key] = f"<bytes:{label}>"
            return result
        return value

    # -- one output stream ----------------------------------------------------
    def stream(self, raw: str) -> dict[str, Any]:
        """Digest record of one output stream.

        ``sha256`` is the contract digest (JSON: semantic; text: whitespace
        collapsed; stderr: tracebacks collapsed and dependency noise dropped).
        ``strict_sha256`` only replaces paths/PIDs/run ids and is used for the A/B
        of the freeze, where both trees run in the very same environment.

        ``kind`` is decided on the same noise-filtered text as ``sha256``
        (review-cli finding F3: deciding it on the raw stream reported a
        dependency warning on an otherwise empty stderr as ``empty -> text``
        although both digests were identical).  ``noise_lines`` counts the
        lines the filter dropped; it is a diagnostic and is never frozen.
        """

        strict = self.strict_text(raw)
        contract = self.contract_text(raw, drop_noise=True)
        noise_lines = sum(1 for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n") if _is_noise(line))
        if not contract:
            kind, sha = "empty", digest("")
        else:
            try:
                document = json.loads(raw.strip())
            except ValueError:
                kind, sha = "text", digest(contract)
            else:
                kind, sha = "json", digest(canonical_json(self.semantic(document)))
        return {
            "kind": kind,
            "sha256": sha,
            "strict_sha256": digest(strict),
            "head": contract[:160],
            "tokens": tokens(raw),
            "noise_lines": noise_lines,
        }


def leaked_absolute_paths(*texts: str) -> list[str]:
    """Absolute paths that survived normalisation (freeze-time lint)."""

    found: list[str] = []
    for text in texts:
        found.extend(match.group(0) for match in _ABSOLUTE_PATH_LEAK.finditer(text))
    return found


# ---------------------------------------------------------------------------
# replay
# ---------------------------------------------------------------------------

LockFactory = Callable[[Path], ContextManager[Any]]


@contextmanager
def inprocess_lock(root: Path):
    """Hold ``<root>/service/service.lock`` in the calling process (C1 protocol).

    The CLI under test runs in another process, so the OS advisory lock is
    visible to it exactly as a live ``rph-serve`` would be.  Every forbidden
    writer case gets its own root, so replays can run concurrently.
    """

    from rph_core.utils.service_lock import InstanceLock

    lock_path = Path(root) / "service" / "service.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = InstanceLock(lock_path).acquire()
    try:
        yield lock_path
    finally:
        lock.release()


def child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Child environment: inherited variables plus the determinism set.

    ``PYTHONPATH`` / ``TEMP`` / ``TMP`` are passed through unchanged: the
    ``bin/`` wrappers put their own repository root on ``sys.path``, so the
    child needs nothing else from the checkout.
    """

    env = dict(os.environ if base is None else base)
    for name in ("PYTHONSTARTUP", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["COLUMNS"] = "100"
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return env


def default_roots() -> dict[str, list[Path]]:
    """Environment roots that outputs may echo: interpreter and home directories."""

    return {
        "<VENV>": [Path(sys.prefix)],
        "<BASE>": [Path(sys.base_prefix)],
        "<HOME>": [Path.home()],
    }


def instantiate_argv(template: Sequence[str], paths: Mapping[str, Path], port: int | None = None) -> list[str]:
    """Replace ``{RUN}``/``{STAGE}``/``{LOCKED}`` (native separators) and ``{PORT}``."""

    argv: list[str] = []
    for token in template:
        for placeholder, root in paths.items():
            if token == placeholder or token.startswith(placeholder + "/"):
                rest = token[len(placeholder):].lstrip("/")
                argv.append(str(root.joinpath(*rest.split("/")) if rest else root))
                break
        else:
            argv.append(token.replace(PORT, str(port)) if port is not None else token)
    return argv


def list_entries(root: Path) -> set[str]:
    """Files and directories below *root* (directories end with "/")."""

    if not root.exists():
        return set()
    return {path.relative_to(root).as_posix() + ("/" if path.is_dir() else "") for path in root.rglob("*")}


def _seed_state(root: Path, seed: Sequence[str]) -> dict[str, str]:
    """sha256 of every seeded file that exists, keyed by its relative path.

    A missing entry means the file is gone; a changed digest means it was
    rewritten.  The case freezes that the *before* state is left untouched.
    """

    state: dict[str, str] = {}
    for relative in seed:
        path = Path(root).joinpath(*relative.split("/"))
        if path.is_file():
            state[relative] = sha256_file(path)
    return state


def side_effects(created: Sequence[str]) -> list[str]:
    """Created files plus created *empty* directories (dirs end with "/").

    A created directory that received anything is implied by that content, so
    it is not listed twice; a leaf directory is the only directory that is a
    side effect of its own (for example an output directory a CLI creates
    before it rejects its input).
    """

    entries = list(created)
    return [item for item in entries if not item.endswith("/") or not any(other.startswith(item) for other in entries if other != item)]


class Replayer:
    """Runs frozen cases and turns raw process output into comparable records."""

    def __init__(
        self,
        *,
        launcher: Callable[[str], Sequence[str]],
        stage: Path,
        work: Path,
        env: Mapping[str, str] | None = None,
        roots: Mapping[str, Sequence[Path | str]] | None = None,
        lock: LockFactory = inprocess_lock,
        timeout: float = 300.0,
        table: Mapping[str, Case] | None = None,
    ):
        self.launcher = launcher
        self.stage = Path(stage)
        self.work = Path(work)
        self.env = child_env(env)
        self.roots: dict[str, list[Path | str]] = {token: list(paths) for token, paths in default_roots().items()}
        for token, paths in (roots or {}).items():
            self.roots.setdefault(token, []).extend(paths)
        self.lock = lock
        self.timeout = timeout
        #: id -> case, for the prerequisites of chained cases (``Case.requires``);
        #: :func:`replay_all` fills it from the replayed table when empty.
        self.table: dict[str, Case] = dict(table or {})

    def _execute(self, command: Sequence[str], cwd: Path) -> tuple[int | None, bool, str, str, float]:
        started = time.monotonic()
        try:
            completed = subprocess.run(
                list(command),
                cwd=str(cwd),
                env=self.env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as expired:
            def text(value: Any) -> str:
                if value is None:
                    return ""
                return value.decode("utf-8", "replace") if isinstance(value, bytes) else value

            return None, True, text(expired.stdout), text(expired.stderr), time.monotonic() - started
        return completed.returncode, False, completed.stdout, completed.stderr, time.monotonic() - started

    def _one(self, current: Case, paths: dict[str, Path]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        run_dir, locked_root = paths[RUN], paths[LOCKED]
        fingerprints: dict[str, tuple[str, int]] = {}
        for token in current.argv:
            if token.startswith(STAGE + "/"):
                path = self.stage / token[len(STAGE) + 1:]
                if path.is_file():
                    fingerprints[sha256_file(path)] = (path.name, path.stat().st_size)
        normaliser = Normaliser({**{RUN: [run_dir], STAGE: [self.stage], LOCKED: [locked_root]}, **self.roots}, fingerprints)
        holder: ContextManager[Any] | None = None
        keeper: socket.socket | None = None
        try:
            if any(LOCKED in token for token in current.argv):
                # The lock (and the marker file its holder writes) belongs to
                # the fixture, so it is part of the "before" state, never a
                # side effect of the CLI under test.
                holder = self.lock(locked_root)
                holder.__enter__()
            before = {name: list_entries(path) for name, path in paths.items()}
            seed_before = _seed_state(run_dir, current.seed)
            port: int | None = None
            if any(PORT in token for token in current.argv):
                # A port nobody can bind: no case can start (or reach) a service.
                keeper = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                keeper.bind(("127.0.0.1", 0))
                keeper.listen(0)
                port = int(keeper.getsockname()[1])
            argv = instantiate_argv(current.argv, paths, port)
            command = [*self.launcher(current.entry), *argv[1:]]
            code, timed_out, stdout, stderr, seconds = self._execute(command, run_dir)
        finally:
            if holder is not None:
                holder.__exit__(None, None, None)
            if keeper is not None:
                keeper.close()
        after = {name: list_entries(path) for name, path in paths.items()}
        seed_after = _seed_state(run_dir, current.seed)
        created = sorted(f"{name}/{relative}" for name in paths for relative in after[name] - before[name])
        contract_stdout = normaliser.contract_text(stdout)
        contract_stderr = normaliser.contract_text(stderr, drop_noise=True)
        record = {
            "id": current.id,
            "exit": code,
            "timed_out": timed_out,
            "seconds": round(seconds, 2),
            "stdout": normaliser.stream(stdout),
            "stderr": normaliser.stream(stderr),
            "creates": side_effects(created),
            "seed_unchanged": seed_before == seed_after and len(seed_before) == len(set(current.seed)),
        }
        raw = {
            "command": " ".join(command),
            "argv": argv,
            "stdout": stdout,
            "stderr": stderr,
            "stdout_contract": contract_stdout,
            "stderr_contract": contract_stderr,
        }
        return record, raw, leaked_absolute_paths(contract_stdout, contract_stderr)

    def run(self, case: Case) -> dict[str, Any]:
        """Replay *case* from a new empty ``{RUN}`` directory."""

        slug = case.id.replace("/", "__")
        run_dir = self.work / slug
        if run_dir.exists():
            raise FileExistsError(f"{run_dir} already exists; every replay needs an empty run directory")
        run_dir.mkdir(parents=True)
        # Seeds are the *before* state of the case ("a previous run that the
        # case must neither remove nor alter").  They are written before the
        # before-snapshot, so they are never reported as a side effect.
        for relative in case.seed:
            target = run_dir.joinpath(*relative.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(seed_content(relative), encoding="utf-8")
        paths = {RUN: run_dir, STAGE: self.stage, LOCKED: self.work / (slug + "__locked")}
        if case.requires is not None:
            # Sample chaining: the prerequisite (for example the plan step that
            # writes the obligations a later ``run`` reads) runs first in the
            # same ``{RUN}``, so its outputs are the "before" state of the case
            # under test and are never reported as its side effects.  The
            # prerequisite's own record is not compared here; it is frozen as
            # its own case.
            self._one(self._prerequisite(case), paths)
        record, raw, leaks = self._one(case, paths)
        record["_raw"] = raw
        record["_paths"] = {"run": str(run_dir), "locked": str(paths[LOCKED])}
        record["_leaks"] = leaks
        return record

    def _prerequisite(self, case: Case) -> Case:
        required = case.requires
        if required is None or required not in self.table:
            raise KeyError(f"{case.id} requires {required!r}, which is not part of this replay")
        return self.table[required]


def replay_all(
    replayer: Replayer,
    cases: Iterable[Case],
    *,
    workers: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Replay every case (a small thread pool: the work is process start-up)."""

    table = list(cases)
    if not replayer.table:
        # A chained case looks its prerequisite up in the replayed table.
        replayer.table = {case.id: case for case in table}
    if workers is None:
        workers = min(6, max(1, os.cpu_count() or 1))
    if workers <= 1:
        return {case.id: replayer.run(case) for case in table}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        records = [future.result() for future in [pool.submit(replayer.run, case) for case in table]]
    return {record["id"]: record for record in records}


def expect_of(record: Mapping[str, Any]) -> dict[str, Any]:
    """The frozen part of a replay record (what the golden file stores)."""

    stdout = {key: record["stdout"][key] for key in ("kind", "sha256", "head", "tokens")}
    stderr = {key: record["stderr"][key] for key in ("kind", "sha256", "head", "tokens")}
    return {
        "exit": record["exit"],
        "stdout": stdout,
        "stderr": stderr,
        "creates": list(record["creates"]),
        "seed_unchanged": bool(record.get("seed_unchanged", True)),
        "zero_side_effects": not record["creates"],
    }


def compare(expected: Mapping[str, Any], observed: Mapping[str, Any]) -> list[str]:
    """Human-readable differences between a frozen expectation and a replay.

    *observed* is a replay record (or its ``expect`` projection) and may carry
    ``strict`` digests, which the freeze also compares.
    """

    problems: list[str] = []
    if expected.get("exit") != observed.get("exit"):
        problems.append(f"exit code {expected.get('exit')} -> {observed.get('exit')}")
    if observed.get("timed_out"):
        problems.append("timed out after the replay budget")
    for stream in ("stdout", "stderr"):
        want, got = expected.get(stream, {}), observed.get(stream, {})
        if want.get("kind") != got.get("kind"):
            problems.append(f"{stream} kind {want.get('kind')} -> {got.get('kind')}")
        if want.get("sha256") != got.get("sha256"):
            problems.append(
                f"{stream} digest {str(want.get('sha256'))[:12]} -> {str(got.get('sha256'))[:12]}\n"
                f"      frozen: {want.get('head')!r}\n"
                f"      actual: {got.get('head')!r}"
            )
        if "strict_sha256" in want and want.get("strict_sha256") != got.get("strict_sha256"):
            problems.append(f"{stream} strict digest {str(want.get('strict_sha256'))[:12]} -> {str(got.get('strict_sha256'))[:12]}")
        if want.get("tokens") != got.get("tokens"):
            problems.append(f"{stream} tokens {want.get('tokens')} -> {got.get('tokens')}")
    if expected.get("creates") != observed.get("creates"):
        problems.append(f"created paths {expected.get('creates')} -> {observed.get('creates')}")
    if bool(expected.get("seed_unchanged", True)) != bool(observed.get("seed_unchanged", True)):
        problems.append(
            f"seeded before state changed: unchanged={expected.get('seed_unchanged')} "
            f"-> {observed.get('seed_unchanged')}"
        )
    return problems


# ---------------------------------------------------------------------------
# golden file
# ---------------------------------------------------------------------------

#: sha256 of the empty string: the digest of every stream without output.
EMPTY_SHA256 = digest("")
#: Longest excerpt of a stream kept in the golden file (failure messages).
HEAD_LIMIT = 72

CONTRACT_ENCODING = {
    "case": "one JSON object per line: id (<entry>/<kind>), args (argv without the program name), "
            "applies (checkout = bin/ script, wheel = installed console script), exit, stdout, stderr, creates",
    "stream": '"-" for a stream without output; otherwise {"sha256", "kind" (only "json" is written), '
              '"tokens" (only when non-empty), "head" (first excerpt of the normalised text)}',
    "creates": "created files below {RUN}/{STAGE}/{LOCKED}, plus created *empty* directories (trailing /); "
               "an empty list means the case wrote nothing at all",
    "seed": "a seeded case gets these files below {RUN} written before the CLI starts (a previous run); "
            "seed_unchanged freezes that every one of them still exists with the same sha256",
    "requires": "a chained case first runs the named case in the same {RUN} (sample chaining: the plan step "
                "that writes the obligations the run step reads); the prerequisite's own record is not compared",
}


def contract_path(tests_dir: Path) -> Path:
    return Path(tests_dir) / "fixtures" / CONTRACT_DIRNAME / CONTRACT_FILENAME


def load_contract(path: Path) -> dict[str, Any]:
    contract = json.loads(Path(path).read_text(encoding="utf-8"))
    if contract.get("schema") != CONTRACT_SCHEMA:
        raise ValueError(f"{path}: unknown contract schema {contract.get('schema')!r}")
    return contract


def encode_stream(stream: Mapping[str, Any]) -> Any:
    tokens = list(stream.get("tokens") or [])
    sha = stream.get("sha256")
    if not tokens and sha == EMPTY_SHA256 and stream.get("kind") in (None, "empty", "text"):
        return "-"
    payload: dict[str, Any] = {"sha256": sha}
    if stream.get("kind") == "json":
        payload["kind"] = "json"
    if tokens:
        payload["tokens"] = tokens
    if stream.get("head"):
        payload["head"] = str(stream["head"])[:HEAD_LIMIT]
    return payload


def decode_stream(value: Any) -> dict[str, Any]:
    if value == "-":
        return {"kind": "empty", "sha256": EMPTY_SHA256, "head": "", "tokens": []}
    return {
        "kind": value.get("kind", "text"),
        "sha256": value["sha256"],
        "head": value.get("head", ""),
        "tokens": list(value.get("tokens") or []),
    }


def encode_case(case: Case, expect: Mapping[str, Any]) -> dict[str, Any]:
    payload = case.to_json()
    payload["exit"] = expect["exit"]
    payload["stdout"] = encode_stream(expect["stdout"])
    payload["stderr"] = encode_stream(expect["stderr"])
    payload["creates"] = list(expect["creates"])
    if case.seed:
        # A seeded case prescribes a *before* state; the golden freezes that the
        # CLI left those files untouched (content and existence).
        payload["seed_unchanged"] = bool(expect.get("seed_unchanged", True))
    return payload


def decode_case(item: Mapping[str, Any]) -> tuple[Case, dict[str, Any]]:
    entry, _separator, kind = item["id"].partition("/")
    case = Case(
        id=item["id"],
        entry=entry,
        kind=kind,
        argv=(entry, *item["args"]),
        applies=tuple(item.get("applies", ())),
        note=item.get("note", ""),
        seed=tuple(item.get("seed", ())),
        requires=item.get("requires"),
    )
    expect = {
        "exit": item["exit"],
        "stdout": decode_stream(item["stdout"]),
        "stderr": decode_stream(item["stderr"]),
        "creates": list(item["creates"]),
        "seed_unchanged": bool(item.get("seed_unchanged", True)),
        "zero_side_effects": not item["creates"],
    }
    return case, expect


def frozen_cases(contract: Mapping[str, Any]) -> list[tuple[Case, dict[str, Any]]]:
    """``(case, expectation)`` pairs of a loaded golden file, in file order."""

    pairs = [decode_case(item) for item in contract["cases"]]
    ids = [case.id for case, _expect in pairs]
    if len(set(ids)) != len(ids):  # pragma: no cover - golden integrity
        raise ValueError("duplicate case ids in the golden file")
    unknown = sorted({case.entry for case, _expect in pairs} - set(ENTRIES))
    if unknown:  # pragma: no cover - golden integrity
        raise ValueError(f"golden file names entries outside the ruling: {unknown}")
    return pairs


def applicable(contract: Mapping[str, Any], entries: Iterable[str], form: str) -> tuple[list[Case], list[dict[str, str]]]:
    """Cases of *entries* replayable in *form* and the ones skipped with a reason."""

    wanted = set(entries)
    replay: list[Case] = []
    skipped: list[dict[str, str]] = []
    for case, expect in frozen_cases(contract):
        if case.entry not in wanted:
            continue
        if form in case.applies:
            replay.append(case)
        else:
            skipped.append({"id": case.id, "reason": f"applies only to {sorted(case.applies)}"})
    return replay, skipped


def run_table_drift(contract: Mapping[str, Any], cases: Iterable[Case]) -> list[str]:
    """Differences between the case definitions in code and in the golden file.

    An empty list means nobody edited an argv template, an ``applies`` list or a
    case id in code without re-freezing the expectations.  A case listed in
    ``contract["excluded"]`` is deliberately not frozen (and documented there),
    so it may exist in the live table without a frozen record.
    """

    frozen = {item["id"]: item for item in contract["cases"]}
    live = {case.id: case for case in cases}
    excluded = {item["id"] for item in contract.get("excluded", [])}
    problems: list[str] = []
    for case_id in sorted((set(frozen) | set(live)) - excluded):
        if case_id not in live:
            problems.append(f"{case_id}: frozen case missing from build_cases()")
            continue
        if case_id not in frozen:
            problems.append(f"{case_id}: new case, not frozen")
            continue
        for key, value in live[case_id].to_json().items():
            if frozen[case_id].get(key) != value:
                problems.append(f"{case_id}: {key} {frozen[case_id].get(key)!r} -> {value!r}")
    return problems


def changed_cli_files(contract: Mapping[str, Any], repo_root: Path) -> list[str]:
    """Frozen CLI files whose content no longer matches the freeze (triage hint)."""

    return [
        name
        for name, sha in sorted(contract.get("cli_files", {}).items())
        if not (Path(repo_root) / name).is_file() or sha256_file(Path(repo_root) / name) != sha
    ]


def render_contract(contract: Mapping[str, Any]) -> str:
    """Golden file text: indented header, then one compact line per case."""

    header = {key: value for key, value in contract.items() if key != "cases"}
    text = json.dumps(header, indent=1, ensure_ascii=True)
    if not text.endswith("\n}"):  # pragma: no cover - json.dumps invariant
        raise AssertionError("unexpected json.dumps layout")
    body = text[:-2].rstrip() + ',\n "cases": [\n'
    rows = [json.dumps(item, ensure_ascii=True, separators=(",", ":")) for item in contract["cases"]]
    return body + ",\n".join("  " + row for row in rows) + "\n ]\n}\n"
