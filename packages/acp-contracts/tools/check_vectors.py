#!/usr/bin/env python
"""Standalone check of every golden vector with ONLY ``acp_contracts`` and the standard library.

Dev-time / release tool.  It is the script the wheel install proof runs from an EMPTY
directory outside the repository, against the vectors of the checkout::

    python check_vectors.py <path-to-RPH/contracts/vectors>

It needs nothing but the installed ``acp_contracts`` package (pydantic for the models) and
prints one line per vector family plus a final ``OK`` / ``FAILED`` line.  Exit status is
0 only when every vector passes.  Nothing is written anywhere.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from acp_contracts import canonical, crosswalk, legacy

JCS, V5, SERVICE = legacy.JCS_HASH_ALGORITHM, legacy.V5_HASH_ALGORITHM, legacy.SERVICE_HASH_ALGORITHM


def python_result(value: Any) -> dict[str, Any]:
    try:
        text = canonical.canonical_text(value)
    except canonical.CanonicalizationError as error:
        return {"error": error.code}
    return {"canonical_utf8": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def expected_record(row: dict[str, Any]) -> dict[str, Any]:
    expect = row["expect"]
    # the legacy status is the vector id without its source-system prefix unless given explicitly
    legacy_status = expect.get("legacy_status", row["id"][len(row["source_system"]) + 1 :])
    review = None
    if expect.get("review"):
        stage, verdict = expect["review"].split("/")
        slots = {"reviewer": None, "reviewed_at": None, "content_sha256": None, "event_id": None}
        slots.update(expect.get("evidence") or {})
        review = {"lifecycle_stage": stage, "review_verdict": verdict, "evidence": slots}
    computation = None
    if expect.get("computation"):
        computation = dict(zip(("execution_state", "validation_state", "execution_mode"), expect["computation"]))
    return {
        "schema_version": "status_crosswalk.v1",
        "review": review,
        "computation": computation,
        "legacy_provenance": {
            "source_system": row["source_system"],
            "legacy_status": legacy_status,
            "rule_ids": expect.get("rule_ids", []),
            "missing_evidence": expect.get("missing", []),
            "notes": expect.get("notes", []),
        },
    }


def wrapper_outcome(name: str, value: Any, variant: str | None) -> dict[str, Any]:
    try:
        if name == V5 and variant == "drop_none":
            text = legacy.legacy_v5_canonical_text(value, drop_none=True)
            digest = legacy.legacy_v5_hash_json(value, drop_none=True)
        elif name == JCS:
            text, digest = legacy.legacy_jcs_canonical_text(value), legacy.legacy_jcs_digest(value)["sha256"]
        elif name == V5:
            text, digest = legacy.legacy_v5_canonical_text(value), legacy.legacy_v5_digest(value)["sha256"]
        else:
            text = legacy.legacy_service_canonical_bytes(value).decode("utf-8")
            digest = legacy.legacy_service_digest(value)["sha256"]
    except ValueError as error:  # ContractError subclasses ValueError; TypeError is not a ValueError
        return {"raises": {"type": type(error).__name__, "message": str(error)}}
    except TypeError as error:
        return {"raises": {"type": type(error).__name__, "message": str(error)}}
    return {"canonical_utf8": text, "sha256": digest}


def check(vectors_dir: Path) -> list[str]:
    problems: list[str] = []

    def load(name: str) -> dict[str, Any]:
        return json.loads((vectors_dir / name).read_text(encoding="utf-8"))

    canonical_doc = load("canonical.v1.json")
    assert canonical_doc["hash_algorithm"] == canonical.HASH_ALGORITHM
    for entry in canonical_doc["vectors"]:
        want = {"error": entry["error"]} if "error" in entry else {"canonical_utf8": entry["canonical_utf8"], "sha256": entry["sha256"]}
        if python_result(json.loads(entry["input_json"])) != want:
            problems.append(f"canonical.v1.json: {entry['id']}")
    print(f"canonical.v1.json: {len(canonical_doc['vectors'])} vectors, {len(problems)} failed")

    crosswalk_doc = load("crosswalk.v1.json")
    before = len(problems)
    by_id = {entry["id"]: entry for entry in canonical_doc["vectors"]}
    for row in crosswalk_doc["vectors"]:
        result = crosswalk.map_legacy_record(row["source_system"], row["record"])
        if result != expected_record(row):
            problems.append(f"crosswalk.v1.json: {row['id']}")
        pinned = by_id.get("crosswalk_result." + row["id"].split(".", 1)[1])
        if pinned is not None and canonical.digest(result)["sha256"] != pinned["sha256"]:
            problems.append(f"crosswalk.v1.json: pinned digest {row['id']}")
    print(f"crosswalk.v1.json: {len(crosswalk_doc['vectors'])} vectors, {len(problems) - before} failed")

    legacy_doc = load("legacy-hash.v1.json")
    before = len(problems)
    for entry in legacy_doc["vectors"]:
        value = ast.literal_eval(entry["input_python"]) if "input_python" in entry else json.loads(by_id[entry["id"]]["input_json"])
        # `"all"` writes one outcome for the three algorithms; `"expected"` gives them one by one
        expected = entry.get("expected") or {name: entry["all"] for name in (JCS, V5, SERVICE)}
        for name, frozen in expected.items():
            outcome = wrapper_outcome(name, value, (entry.get("variant") or {}).get(name))
            if {key: item for key, item in outcome.items() if key != "sha256"} != frozen:  # the digest is the SHA-256 of the text
                problems.append(f"legacy-hash.v1.json: {entry['id']} [{name}]")
    print(f"legacy-hash.v1.json: {len(legacy_doc['vectors'])} vectors x 3 algorithms, {len(problems) - before} failed")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: check_vectors.py <RPH/contracts/vectors>\n")
        return 2
    print(f"acp_contracts {__import__('acp_contracts').__version__} from {Path(__import__('acp_contracts').__file__).parent}")
    print(f"hash_algorithm: {canonical.HASH_ALGORITHM}")
    problems = check(Path(argv[1]))
    for line in problems[:20]:
        sys.stderr.write(f"FAILED {line}\n")
    print("OK" if not problems else f"FAILED ({len(problems)} problems)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
