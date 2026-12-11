"""S1 gate: migrated workspace journal/projection/store + native V2 ingest.

Ported from ``chemex_local`` ``tests/w1_core/test_workspace.py`` (TASKBOOK 3.1 /
3.2, decision D5) and extended for the R3-1a minimal slice:

* native ``Paper`` + ``ReactionFile`` -> ``kind:"ingest"`` with no V1 package, no
  ZIP and no FastAPI import;
* the native payload reproduces the frozen golden ``journal-chain`` ingest body
  byte-for-byte, including its ``line_sha256``;
* durable append, torn-tail recovery, replay consistency, path safety and
  "exactly one writer wins";
* ``import rph_e.workspace`` succeeds in an interpreter without ``fastapi``.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from rph_e import contracts
from rph_e.workspace import (
    JournalCorrupt,
    NativeIngestError,
    PathEscapeError,
    append_transaction,
    append_transaction_ex,
    build_native_ingest_payload,
    content_address,
    decode_reaction_id,
    encode_reaction_id,
    ingest_native_v2,
    journal_line_hash,
    native_import_id,
    native_payload_sha256,
    open_workspace,
    replay_paper,
    resolve_under,
    safe_segment,
    serialize_projection,
    subscribe,
)
from rph_e.workspace.journal import build_line, scan_journal

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def p05_paper() -> dict:
    return contracts.load_fixture("p05.paper")


@pytest.fixture(scope="module")
def p05_reactions() -> dict:
    return contracts.load_fixture("p05.reactions")


@pytest.fixture(scope="module")
def journal_chain() -> list[dict]:
    return contracts.load_fixture("journal-chain")


@pytest.fixture()
def workspace(tmp_path: Path):
    return open_workspace(tmp_path / "ws")


@pytest.fixture()
def p05_ref(p05_paper: dict) -> dict:
    return {"project_id": p05_paper["project_id"], "paper_id": p05_paper["paper_id"]}


def _ingest_body(import_id: str, paper: dict, candidates: list[dict]) -> dict:
    return {
        "kind": "ingest",
        "payload": {
            "import_id": import_id,
            "package_sha256": "b" * 64,
            "paper": paper,
            "candidates": candidates,
        },
    }


def _review_body(reaction: dict, *, event_id: str, op_id: str, actor: str = "reviewer-1") -> dict:
    after = copy.deepcopy(reaction)
    after["version"] = reaction["version"] + 1
    return {
        "kind": "review",
        "payload": {
            "project_id": reaction["project_id"],
            "paper_id": reaction["paper_id"],
            "reaction_id": reaction["reaction_id"],
            "event_id": event_id,
            "client_op_id": op_id,
            "actor": {"actor_id": actor, "display_name": actor},
            "created_at": "2026-12-01T00:00:00Z",
            "base_version": reaction["version"],
            "next_version": after["version"],
            "baseline_sha256": None,
            "operation": {"kind": "flag", "tag": "other", "note": "test"},
            "before": copy.deepcopy(reaction),
            "after": after,
            "template_added": None,
        },
    }


# --------------------------------------------------------------------------- #
# No HTTP framework: import rph_e.workspace in a clean interpreter
# --------------------------------------------------------------------------- #


def test_import_workspace_without_fastapi() -> None:
    """The venv has no FastAPI; the workspace layer must import anyway."""
    code = (
        "import sys\n"
        "import rph_e.workspace as ws\n"
        "assert 'fastapi' not in sys.modules, 'rph_e.workspace imported fastapi'\n"
        "assert not hasattr(ws, 'register_routes')\n"
        "assert not hasattr(ws, 'open_workspace_from_app')\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


# --------------------------------------------------------------------------- #
# Native V2 ingest: the R3-1 ZIP-free path
# --------------------------------------------------------------------------- #


def test_native_ingest_writes_journal_and_projection(
    workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    outcome = ingest_native_v2(workspace, p05_paper, p05_reactions)
    assert outcome.created is True
    line = outcome.line
    assert line is not None
    assert line["seq"] == 1
    assert line["previous_sha256"] is None
    assert line["line_sha256"] == journal_line_hash(line)
    assert line["body"]["kind"] == "ingest"
    payload = line["body"]["payload"]
    assert payload["paper"] == p05_paper
    assert payload["candidates"] == p05_reactions["reactions"]
    assert "proposals" not in payload  # empty proposals are not invented

    directory = workspace.paper_dir(p05_ref["project_id"], p05_ref["paper_id"])
    journal = directory / "review_log.jsonl"
    assert journal.is_file()
    raw = journal.read_bytes()
    assert raw.endswith(b"\n")
    assert len(raw.splitlines()) == 1

    reactions = json.loads((directory / "reactions.json").read_text(encoding="utf-8"))
    paper = json.loads((directory / "paper.json").read_text(encoding="utf-8"))
    assert reactions["seq"] == 1
    assert [item["reaction_id"] for item in reactions["reactions"]] == [
        item["reaction_id"] for item in p05_reactions["reactions"]
    ]
    assert reactions["proposals"] == []
    assert paper == p05_paper


def test_native_payload_reproduces_frozen_journal_ingest_body(journal_chain: list[dict]) -> None:
    """The native payload is wire-compatible with the frozen ingest body."""
    frozen_line = journal_chain[0]
    frozen_payload = frozen_line["body"]["payload"]
    paper = frozen_payload["paper"]
    reaction_file = {
        "project_id": paper["project_id"],
        "paper_id": paper["paper_id"],
        "schema_version": "2.0.0",
        "seq": 1,
        "reactions": frozen_payload["candidates"],
        "proposals": [],
    }
    payload = build_native_ingest_payload(
        paper,
        reaction_file,
        import_id=frozen_payload["import_id"],
        package_sha256=frozen_payload["package_sha256"],
    )
    assert payload == frozen_payload


def test_native_ingest_reproduces_frozen_golden_journal_line(
    tmp_path: Path, journal_chain: list[dict]
) -> None:
    """Ingest of the frozen native files equals the golden JournalLine, hash included."""
    frozen_line = journal_chain[0]
    frozen_payload = frozen_line["body"]["payload"]
    paper = frozen_payload["paper"]
    reaction_file = {
        "project_id": paper["project_id"],
        "paper_id": paper["paper_id"],
        "schema_version": "2.0.0",
        "seq": 1,
        "reactions": frozen_payload["candidates"],
        "proposals": [],
    }
    workspace = open_workspace(tmp_path / "golden-ws")
    outcome = ingest_native_v2(
        workspace,
        paper,
        reaction_file,
        import_id=frozen_payload["import_id"],
        package_sha256=frozen_payload["package_sha256"],
        created_at=frozen_line["created_at"],
    )
    assert outcome.line == frozen_line
    on_disk = workspace.journal_path(paper["project_id"], paper["paper_id"]).read_text(encoding="utf-8")
    assert json.loads(on_disk) == frozen_line


def test_native_ingest_is_idempotent(workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict) -> None:
    first = ingest_native_v2(workspace, p05_paper, p05_reactions)
    assert first.created is True
    journal = workspace.journal_path(p05_ref["project_id"], p05_ref["paper_id"])
    size = journal.stat().st_size

    retry = ingest_native_v2(workspace, p05_paper, p05_reactions)
    assert retry.created is False
    assert retry.line == first.line
    assert journal.stat().st_size == size
    assert len(journal.read_bytes().splitlines()) == 1


def test_native_import_id_and_digest_are_deterministic(
    p05_paper: dict, p05_reactions: dict
) -> None:
    first = native_import_id(p05_paper, p05_reactions)
    second = native_import_id(copy.deepcopy(p05_paper), copy.deepcopy(p05_reactions))
    assert first == second
    assert first.startswith("imp_") and len(first) == len("imp_") + 24
    assert native_payload_sha256(p05_paper, p05_reactions) == native_payload_sha256(
        p05_paper, p05_reactions
    )
    assert "proposals" not in build_native_ingest_payload(p05_paper, p05_reactions)


def test_native_ingest_carries_proposals(workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict) -> None:
    reaction_file = copy.deepcopy(p05_reactions)
    reaction_file["proposals"] = [
        {
            "proposal_id": "prop_1",
            "reaction_id": reaction_file["reactions"][0]["reaction_id"],
            "candidate": copy.deepcopy(reaction_file["reactions"][0]),
        }
    ]
    outcome = ingest_native_v2(workspace, p05_paper, reaction_file)
    assert outcome.created is True
    assert outcome.line["body"]["payload"]["proposals"] == reaction_file["proposals"]
    assert outcome.state.proposals["prop_1"] == reaction_file["proposals"][0]
    on_disk = json.loads(
        workspace.paper_file(p05_ref["project_id"], p05_ref["paper_id"], "reactions.json").read_text(
            encoding="utf-8"
        )
    )
    assert on_disk["proposals"] == reaction_file["proposals"]
    assert replay_paper(workspace, p05_ref) == on_disk


@pytest.mark.parametrize(
    ("mutate", "expected_path"),
    [
        (lambda p, r: p.update(schema_version="1.5.0"), "paper.schema_version"),
        (lambda p, r: r.update(schema_version="1.5.0"), "reaction_file.schema_version"),
        (lambda p, r: r.update(project_id="proj_other"), "reaction_file.project_id"),
        (
            lambda p, r: r["reactions"][0].update(
                reaction_id=r["reactions"][0]["reaction_id"].replace("%2D", "-")
            ),
            "reaction_file.reactions[0].reaction_id",
        ),
        (lambda p, r: r["reactions"][0].update(status="approved"), "reaction_file.reactions[0].status"),
        (lambda p, r: r["reactions"][0].update(version=0), "reaction_file.reactions[0].version"),
        (lambda p, r: r.update(reactions={}), "reaction_file.reactions"),
        (lambda p, r: r.update(proposals="nope"), "reaction_file.proposals"),
    ],
)
def test_native_ingest_rejects_invalid_documents(
    workspace, p05_paper: dict, p05_reactions: dict, mutate, expected_path: str
) -> None:
    paper = copy.deepcopy(p05_paper)
    reaction_file = copy.deepcopy(p05_reactions)
    mutate(paper, reaction_file)
    with pytest.raises(NativeIngestError) as error:
        ingest_native_v2(workspace, paper, reaction_file)
    assert error.value.path == expected_path
    # Rejected documents must not write anything.
    journal = workspace.journal_path(p05_paper["project_id"], p05_paper["paper_id"])
    assert not journal.exists()


def test_native_ingest_rejects_duplicate_reaction_ids(
    workspace, p05_paper: dict, p05_reactions: dict
) -> None:
    reaction_file = copy.deepcopy(p05_reactions)
    reaction_file["reactions"][1]["reaction_id"] = reaction_file["reactions"][0]["reaction_id"]
    with pytest.raises(NativeIngestError) as error:
        ingest_native_v2(workspace, p05_paper, reaction_file)
    assert "duplicate reaction_id" in str(error.value)


# --------------------------------------------------------------------------- #
# Normal write path / replay
# --------------------------------------------------------------------------- #


def test_projection_matches_fresh_replay(
    workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    ingest_native_v2(workspace, p05_paper, p05_reactions)
    candidates = copy.deepcopy(p05_reactions["reactions"])
    append_transaction(workspace, p05_ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1"))

    on_disk = json.loads(
        workspace.paper_file(p05_ref["project_id"], p05_ref["paper_id"], "reactions.json").read_text(
            encoding="utf-8"
        )
    )
    replayed = replay_paper(workspace, p05_ref)
    assert replayed == on_disk
    assert replayed["seq"] == 2
    assert replayed["reactions"][0]["version"] == 2


def test_append_chains_hashes(workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict) -> None:
    first = ingest_native_v2(workspace, p05_paper, p05_reactions).line
    candidates = copy.deepcopy(p05_reactions["reactions"])
    second = append_transaction(
        workspace, p05_ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1")
    )
    assert second["seq"] == 2
    assert second["previous_sha256"] == first["line_sha256"]

    scan = scan_journal(workspace.journal_path(p05_ref["project_id"], p05_ref["paper_id"]))
    assert [line["line_sha256"] for line in scan.lines] == [first["line_sha256"], second["line_sha256"]]
    assert scan.last_sha256 == second["line_sha256"]
    assert scan.next_seq == 3


def test_serialize_projection_document_names(
    p05_paper: dict, p05_reactions: dict
) -> None:
    from rph_e.workspace import apply_body, empty_state

    state = empty_state(p05_paper["project_id"], p05_paper["paper_id"])
    state.seq = 1
    state.previous_sha256 = "c" * 64
    line = build_line(
        project_id=state.project_id,
        paper_id=state.paper_id,
        seq=1,
        previous_sha256=None,
        body=_ingest_body("imp_1", p05_paper, copy.deepcopy(p05_reactions["reactions"])),
        created_at="2026-12-01T00:00:00Z",
    )
    apply_body(state, line)
    documents = serialize_projection(state)
    assert set(documents) == {"paper.json", "reactions.json"}
    assert documents["reactions.json"]["schema_version"] == "2.0.0"
    assert documents["reactions.json"]["project_id"] == p05_paper["project_id"]


# --------------------------------------------------------------------------- #
# Crash / torn tail recovery
# --------------------------------------------------------------------------- #


def test_torn_tail_is_recovered_not_raised(
    tmp_path: Path, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    root = tmp_path / "ws"
    ws = open_workspace(root)
    ingest_native_v2(ws, p05_paper, p05_reactions)
    journal = ws.journal_path(p05_ref["project_id"], p05_ref["paper_id"])
    good_size = journal.stat().st_size
    with open(journal, "ab") as handle:
        handle.write(b'{"project_id": "' + p05_ref["project_id"].encode() + b'", "seq": 2, "line_sha')
        handle.flush()
        os.fsync(handle.fileno())
    assert journal.stat().st_size > good_size

    reopened = open_workspace(root)
    state = reopened.paper_state(p05_ref)
    assert state.seq == 1
    assert len(state.reactions) == len(p05_reactions["reactions"])
    assert journal.stat().st_size == good_size
    assert any("torn journal tail" in warning for warning in state.warnings)

    candidates = copy.deepcopy(p05_reactions["reactions"])
    second = append_transaction(
        reopened, p05_ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1")
    )
    assert second["seq"] == 2


def test_tail_line_with_bad_hash_is_truncated(
    tmp_path: Path, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    root = tmp_path / "ws"
    ws = open_workspace(root)
    line = ingest_native_v2(ws, p05_paper, p05_reactions).line
    journal = ws.journal_path(p05_ref["project_id"], p05_ref["paper_id"])
    good_size = journal.stat().st_size
    tampered = dict(line)
    tampered["seq"] = 2
    tampered["previous_sha256"] = line["line_sha256"]
    tampered["line_sha256"] = "0" * 64
    with open(journal, "ab") as handle:
        handle.write(json.dumps(tampered).encode() + b"\n")

    reopened = open_workspace(root)
    state = reopened.paper_state(p05_ref)
    assert state.seq == 1
    assert journal.stat().st_size == good_size
    assert any("torn journal tail" in warning for warning in state.warnings)


def test_mid_journal_corruption_raises(
    tmp_path: Path, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    root = tmp_path / "ws"
    ws = open_workspace(root)
    ingest_native_v2(ws, p05_paper, p05_reactions)
    candidates = copy.deepcopy(p05_reactions["reactions"])
    append_transaction(ws, p05_ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1"))

    journal = ws.journal_path(p05_ref["project_id"], p05_ref["paper_id"])
    lines = journal.read_bytes().split(b"\n")
    broken = json.loads(lines[0])
    broken["line_sha256"] = "1" * 64
    journal.write_bytes(json.dumps(broken).encode() + b"\n" + lines[1] + b"\n")

    with pytest.raises(JournalCorrupt):
        scan_journal(journal, repair=True)


# --------------------------------------------------------------------------- #
# Projection replace failure (Windows sharing violation)
# --------------------------------------------------------------------------- #


def test_projection_replace_failure_keeps_journal(
    tmp_path: Path, monkeypatch, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    root = tmp_path / "ws"
    ws = open_workspace(root)
    real_replace = os.replace

    def failing_replace(source, destination):
        if Path(destination).name == "reactions.json":
            raise PermissionError(13, "sharing violation", str(destination))
        return real_replace(source, destination)

    monkeypatch.setattr(os, "replace", failing_replace)
    outcome = ingest_native_v2(ws, p05_paper, p05_reactions)
    assert outcome.created is True
    assert outcome.state.projection_dirty is True
    assert any("projection replace failed" in warning for warning in outcome.warnings)
    monkeypatch.undo()

    journal = ws.journal_path(p05_ref["project_id"], p05_ref["paper_id"])
    reactions_path = journal.parent / "reactions.json"
    assert len(journal.read_bytes().splitlines()) == 1
    assert not reactions_path.exists()

    reopened = open_workspace(root)
    state = reopened.paper_state(p05_ref)
    assert state.seq == 1
    assert len(state.reactions) == len(p05_reactions["reactions"])
    assert json.loads(reactions_path.read_text(encoding="utf-8"))["seq"] == 1


# --------------------------------------------------------------------------- #
# Path safety
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "segment",
    [
        "",
        "..",
        ".",
        "../escape",
        "a/b",
        "a\\b",
        "/etc/passwd",
        "C:\\Windows",
        "con",
        "NUL",
        "lpt1",
        "name.",
        "name ",
        "bad:name",
        "tab\tname",
        "\x00",
    ],
)
def test_unsafe_segments_rejected(segment) -> None:
    with pytest.raises(PathEscapeError):
        safe_segment(segment)


def test_safe_segments_accepted() -> None:
    for segment in ["p05", "proj_public_demo", "rx.a.b.c.d", "B02-p05-r1", "exp_10", "a%2Db"]:
        assert safe_segment(segment) == segment


def test_resolve_under_blocks_escape(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (tmp_path / "outside").mkdir()
    with pytest.raises(PathEscapeError):
        resolve_under(root, "..", "outside")
    assert resolve_under(root, "projects", "p1").is_relative_to(root.resolve())


def test_content_address_requires_lowercase_hex() -> None:
    good = "a" * 64
    assert content_address(good, ".pdf") == good + ".pdf"
    for bad in ["A" * 64, "a" * 63, "g" * 64, "", "../" + "a" * 64]:
        with pytest.raises(PathEscapeError):
            content_address(bad, ".pdf")
    with pytest.raises(PathEscapeError):
        content_address(good, ".exe")


def test_workspace_refuses_escaping_ids(workspace) -> None:
    with pytest.raises(PathEscapeError):
        workspace.paper_dir("..", "p05")
    with pytest.raises(PathEscapeError):
        workspace.paper_dir("proj", "..")
    with pytest.raises(PathEscapeError):
        append_transaction(workspace, {"project_id": "p", "paper_id": "../x"}, {"kind": "ingest"})


# --------------------------------------------------------------------------- #
# Concurrency: exactly one writer wins
# --------------------------------------------------------------------------- #


def test_concurrent_serial_appends_get_unique_seq(
    workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    ingest_native_v2(workspace, p05_paper, p05_reactions)
    candidates = copy.deepcopy(p05_reactions["reactions"])
    seqs: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            line = append_transaction(
                workspace,
                p05_ref,
                _review_body(candidates[0], event_id=f"evt_{index}", op_id=f"op_{index}"),
            )
            with lock:
                seqs.append(line["seq"])
        except BaseException as error:  # pragma: no cover - reported below
            with lock:
                errors.append(error)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert sorted(seqs) == list(range(2, 10))
    assert len(set(seqs)) == len(seqs)
    assert len(workspace.journal_path(p05_ref["project_id"], p05_ref["paper_id"]).read_bytes().splitlines()) == 9


def test_concurrent_dedupe_append_creates_exactly_once(
    workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    body = _ingest_body("imp_race", p05_paper, copy.deepcopy(p05_reactions["reactions"]))
    created: list[int] = []
    lines: list[dict] = []
    lock = threading.Lock()

    def worker() -> None:
        outcome = append_transaction_ex(workspace, p05_ref, body, dedupe_key="ingest:imp_race")
        with lock:
            created.append(1 if outcome.created else 0)
            lines.append(outcome.line)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(created) == 1
    assert len({line["seq"] for line in lines}) == 1
    assert len(workspace.journal_path(p05_ref["project_id"], p05_ref["paper_id"]).read_bytes().splitlines()) == 1


def test_subscribers_only_see_committed_changes(
    workspace, p05_paper: dict, p05_reactions: dict, p05_ref: dict
) -> None:
    candidates = copy.deepcopy(p05_reactions["reactions"])
    events: list[dict] = []
    unsubscribe = subscribe(workspace, p05_ref, events.append)

    ingest_native_v2(workspace, p05_paper, p05_reactions)
    # A retry of the same native documents must not broadcast a change.
    ingest_native_v2(workspace, p05_paper, p05_reactions)
    append_transaction(workspace, p05_ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1"))
    unsubscribe()
    append_transaction(workspace, p05_ref, _review_body(candidates[1], event_id="evt_2", op_id="op_2"))

    assert [event["kind"] for event in events] == ["ingested", "review_committed"]
    assert [event["seq"] for event in events] == [1, 2]


# --------------------------------------------------------------------------- #
# Id codec parity with the frozen wire rule (runtime.mjs mirror)
# --------------------------------------------------------------------------- #


def test_reaction_id_roundtrip_matches_golden_fixture(p05_reactions: dict) -> None:
    for reaction in p05_reactions["reactions"]:
        parts = decode_reaction_id(reaction["reaction_id"])
        assert parts["paper_id"] == "p05"
        assert parts["run_id"] == "B02-p05-r1"
        assert encode_reaction_id(parts) == reaction["reaction_id"]


@pytest.mark.parametrize(
    "bad",
    [
        "p05.B02.exp_10",
        "rx.p05.B02.exp_10",
        "rx.p05.B02%2dp05.exp_10",
        "rx.p05.B02 p05.exp_10",
        "rx.p05..exp_10",
    ],
)
def test_non_canonical_reaction_ids_rejected(bad: str) -> None:
    from rph_e.workspace import ContractError

    with pytest.raises(ContractError):
        decode_reaction_id(bad)
