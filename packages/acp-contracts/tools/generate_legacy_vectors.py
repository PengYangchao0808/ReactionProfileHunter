#!/usr/bin/env python
"""Freeze the golden vectors of the three LEGACY hash algorithms, produced by the EXISTING implementations.

Dev-time tool.  It imports the legacy packages themselves (``rph_e.contracts``,
``rph_core.v5.contracts``, ``rph_service.util``), which the ``acp_contracts``
package is never allowed to do, so that every expected value in
``RPH/contracts/vectors/legacy-hash.v1.json`` is an observation of the original
code, not of the kernel wrappers.  Run it from the RPH checkout with the full
dependency set::

    python packages/acp-contracts/tools/generate_legacy_vectors.py --out <contracts/vectors>

``--rph`` names the RPH root to import the legacy packages from (default: the
checkout this tool lives in).  The output records the provenance (source file
digests, Python version) so drift is detectable.  ``packages/acp-contracts/tests/
test_acp_contracts_legacy.py`` proves three things on these vectors: the verbatim
wrapper reproduces the frozen value, the original implementation still produces
it (when importable), and wrapper == original on further awkward inputs.

Inputs: every ``input_json`` of ``canonical.v1.json`` (the same values the new
algorithm sees, which is what makes the differences between the four algorithms
visible) plus Python-only values that JSON text cannot express (tuples, sets,
non-string keys, ``drop_none``).

Each expected entry is the outcome of the ORIGINAL digest call on the value:
``{"canonical_utf8", "sha256"}`` when the original canonical text and digest both
succeed (and the generator asserts the digest is the SHA-256 of that text), or
``{"raises": {"type", "message"}}`` with the exception the original raised.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
from pathlib import Path
from typing import Any, Callable

TOOL = "packages/acp-contracts/tools/generate_legacy_vectors.py"
JCS = "rfc8785-jcs+sha-256"
V5 = "rph.v5.sorted-json+sha256"
SERVICE = "rph.service.sorted-json+sha256"

#: (id, purpose, Python literal, variant) -- values JSON text cannot express.
PYTHON_ONLY: list[tuple[str, str, str, str | None]] = [
    ("py_tuple", "a tuple is an array for JCS / V5 / json.dumps", "{'a': (1, 2)}", None),
    ("py_set", "a set: JCS rejects it, V5 sorts it into a list, the service raises TypeError", "{'a': {3, 1}}", None),
    ("py_int_keys", "integer keys: JCS rejects them, V5 stringifies then sorts, the service sorts as integers then stringifies", "{2: 'b', 1: 'a'}", None),
    ("py_bool_key", "a boolean key next to a string key", "{True: 1, 'x': 2}", None),
    ("py_none_key", "None as a key", "{None: 1}", None),
    ("py_drop_none", "V5 can drop null values before hashing (hash_json(drop_none=True))", "{'a': None, 'b': [None, 1], 'c': {'d': None}}", "drop_none"),
]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def observe(text_of: Callable[[Any], Any], digest_of: Callable[[Any, Any], Any], value: Any) -> dict[str, Any]:
    """Run the ORIGINAL text and digest functions on ``value`` and record what happened.

    ``digest_of(value, text)`` mirrors how each original is called: JCS hashes the
    canonical text it produced (``sha256_hex(canonical_json(value))``), the V5 and
    service digests take the value itself.
    """

    try:
        raw = text_of(value)
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        digest = digest_of(value, raw)
    except Exception as error:  # noqa: BLE001 - the exception IS the observation
        return {"raises": {"type": type(error).__name__, "message": str(error)}}
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != digest:
        raise SystemExit("the original digest is not the SHA-256 of its own canonical text")
    # Every legacy digest is the SHA-256 of its own canonical text (asserted above), so the
    # frozen vector records the canonical text; the digest is recomputed, not repeated.
    return {"canonical_utf8": text}


def load_originals(rph_root: Path) -> tuple[dict[str, tuple[Callable[[Any], Any], Callable[[Any, Any], Any]]], dict[str, dict[str, str]]]:
    sys.path.insert(0, str(rph_root))
    from rph_core.v5 import contracts as v5  # noqa: PLC0415
    from rph_e import contracts as econtracts  # noqa: PLC0415
    from rph_service import util as service_util  # noqa: PLC0415

    originals = {
        JCS: (econtracts.canonical_json, lambda value, text: econtracts.sha256_hex(text)),
        V5: (v5.canonical_json, lambda value, text: v5.hash_json(value)),
        SERVICE: (service_util.canonical_json, lambda value, text: service_util.payload_digest(value)),
    }
    sources = {
        "jcs": {"path": "RPH/rph_e/contracts/v2/jcs.py", "sha256": sha256_file(rph_root / "rph_e" / "contracts" / "v2" / "jcs.py")},
        "v5": {"path": "RPH/rph_core/v5/contracts.py", "sha256": sha256_file(rph_root / "rph_core" / "v5" / "contracts.py")},
        "service": {"path": "RPH/rph_service/util.py", "sha256": sha256_file(rph_root / "rph_service" / "util.py")},
    }
    return originals, sources


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Freeze the legacy hash golden vectors with the existing implementations.")
    parser.add_argument("--out", type=Path, required=True, help="contracts/vectors directory to write into")
    parser.add_argument("--rph", type=Path, default=Path(__file__).resolve().parents[3], help="RPH root to import the legacy packages from")
    args = parser.parse_args(argv)
    canonical_path = args.out / "canonical.v1.json"
    if not canonical_path.is_file():
        parser.error(f"{canonical_path} is missing; freeze canonical.v1.json first")

    originals, sources = load_originals(args.rph)
    algorithms = {
        JCS: {"wrapper": "acp_contracts.legacy.legacy_jcs_digest", "original": "rph_e.contracts.canonical_json + rph_e.contracts.sha256_hex"},
        V5: {"wrapper": "acp_contracts.legacy.legacy_v5_digest", "original": "rph_core.v5.contracts.hash_json"},
        SERVICE: {"wrapper": "acp_contracts.legacy.legacy_service_digest", "original": "rph_service.util.payload_digest"},
    }
    vectors: list[dict[str, Any]] = []
    canonical = json.loads(canonical_path.read_text(encoding="utf-8"))

    def compact(vector: dict[str, Any]) -> dict[str, Any]:
        """Three identical outcomes are written once (``"all"``) instead of three times."""

        expected = vector.pop("expected")
        values = list(expected.values())
        if values[0] == values[1] == values[2]:
            vector["all"] = values[0]
        else:
            vector["expected"] = expected
        return vector

    # Every canonical vector is also a legacy vector: the same id and the same `input_json`
    # (kept in canonical.v1.json, not repeated here), three more algorithms.
    for entry in canonical["vectors"]:
        value = json.loads(entry["input_json"])
        vectors.append(compact({"id": entry["id"], "expected": {name: observe(*functions, value) for name, functions in originals.items()}}))
    for vector_id, purpose, literal, variant in PYTHON_ONLY:
        value = ast_literal(literal)
        vector: dict[str, Any] = {
            "id": vector_id,
            "purpose": purpose,
            "input_python": literal,
            "expected": {name: observe(*functions, value) for name, functions in originals.items()},
        }
        if variant == "drop_none":
            from rph_core.v5 import contracts as v5  # noqa: PLC0415

            vector["variant"] = {V5: "drop_none"}
            vector["expected"][V5] = observe(
                lambda item: v5.canonical_json(item, drop_none=True),
                lambda item, text: v5.hash_json(item, drop_none=True),
                value,
            )
        vectors.append(compact(vector))

    document = {
        "schema_version": "legacy_hash_vectors.v1",
        "description": "Golden vectors of the three LEGACY hash algorithms, each produced by its EXISTING RPH implementation (not by the kernel wrappers). The first vectors share id and `input_json` with canonical.v1.json (the same value the new algorithm sees); the `py_*` vectors carry `input_python`, a Python literal JSON text cannot express. Each vector holds the outcome of all three algorithms on one value -- written once as `all` when the three agree, else per algorithm under `expected` -- so their differences are pinned: key order for astral keys, 1.0, -0.0, 1e-7, tuples, sets and non-string keys. The outcome is the canonical text (every legacy digest is the SHA-256 of it) or `raises`, the exception type and message of the original. Nothing here re-hashes an existing id: it only preserves the evidence needed to verify old digests by name.",
        "provenance": {
            "generator": TOOL,
            "python": platform.python_version(),
            "sources": sources,
            "note": "Expected values are observations of the original code at the source digests above. The wrappers in acp_contracts.legacy are verbatim copies of the cited functions; the equivalence test compares wrapper output with these vectors and with the live originals.",
        },
        "algorithms": algorithms,
        "vectors": vectors,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / "legacy-hash.v1.json"
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        # ASCII with \uXXXX escapes (editors cannot silently re-encode it); one vector per line.
        handle.write(dump_document(document))
    return 0


def dump_document(document: dict[str, Any]) -> str:
    """JSON text with one compact line per vector (the header keeps ``indent=1``)."""

    head = {key: value for key, value in document.items() if key != "vectors"}
    text = json.dumps(head, ensure_ascii=True, indent=1)
    lines = text.splitlines()
    out = lines[:-1]  # drop the closing brace
    out[-1] = out[-1] + ","
    out.append(' "vectors": [')
    out.extend(",\n".join("  " + json.dumps(vector, ensure_ascii=True, separators=(",", ":")) for vector in document["vectors"]).splitlines())
    out.append(" ]")
    out.append("}")
    return "\n".join(out) + "\n"


def ast_literal(literal: str) -> Any:
    import ast  # noqa: PLC0415

    return ast.literal_eval(literal)


if __name__ == "__main__":
    sys.exit(main())
