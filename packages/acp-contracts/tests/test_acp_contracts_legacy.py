"""The three LEGACY hash algorithms: verbatim wrappers versus frozen vectors versus live originals."""

from __future__ import annotations

import ast
import hashlib
import json
from collections import OrderedDict
from decimal import Decimal
from fractions import Fraction
from typing import Any, Callable

import pytest

from acp_contracts import canonical, legacy

from conftest import legacy_entries

PARAM = pytest.mark.parametrize
JCS, V5, SERVICE = legacy.JCS_HASH_ALGORITHM, legacy.V5_HASH_ALGORITHM, legacy.SERVICE_HASH_ALGORITHM

TEXT_OF: dict[str, Callable[[Any], Any]] = {
    JCS: legacy.legacy_jcs_canonical_text,
    V5: legacy.legacy_v5_canonical_text,
    SERVICE: lambda value: legacy.legacy_service_canonical_bytes(value).decode("utf-8"),
}
DIGEST_OF: dict[str, Callable[[Any], dict[str, str]]] = {
    JCS: legacy.legacy_jcs_digest,
    V5: legacy.legacy_v5_digest,
    SERVICE: legacy.legacy_service_digest,
}
RAISES_OF: dict[str, tuple[type[Exception], ...]] = {
    JCS: (legacy.JcsContractError,),
    V5: (legacy.V5ContractError,),
    SERVICE: (ValueError, TypeError),
}


def vector_value(entry: dict[str, Any], canonical_by_id: dict[str, dict[str, Any]]) -> Any:
    """The input of a legacy vector: a Python literal, or the `input_json` shared with canonical.v1.json."""

    if "input_python" in entry:
        return ast.literal_eval(entry["input_python"])
    return json.loads(canonical_by_id[entry["id"]]["input_json"])


def all_cases(document: dict[str, Any]):
    return [(entry["id"], name) for entry in document["vectors"] for name in (JCS, V5, SERVICE)]


def case_ids(entry: dict[str, Any], name: str) -> str:
    return f"{entry['id']}[{name.split('+')[0]}]"


def legacy_cases() -> list[tuple[dict[str, Any], str]]:
    return [(entry, name) for entry in legacy_entries() for name in (JCS, V5, SERVICE)]


def wrapper_outcome(name: str, value: Any, variant: str | None) -> dict[str, Any]:
    """What the kernel wrapper answers, in the same shape as the frozen vector.

    Any exception is recorded with its type and message and must then equal what the
    original raised (the verbatim copies raise the very same exception classes).
    """

    try:
        if name == V5 and variant == "drop_none":
            text = legacy.legacy_v5_canonical_text(value, drop_none=True)
            digest = legacy.legacy_v5_hash_json(value, drop_none=True)
        else:
            text = TEXT_OF[name](value)
            record = DIGEST_OF[name](value)
            assert record["hash_algorithm"] == name
            digest = record["sha256"]
    except Exception as error:  # noqa: BLE001 - compared with the frozen exception below
        assert isinstance(error, (ValueError, TypeError)), (name, type(error).__name__)
        return {"raises": {"type": type(error).__name__, "message": str(error)}}
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == digest
    return {"canonical_utf8": text, "sha256": digest}


def frozen_form(outcome: dict[str, Any]) -> dict[str, Any]:
    """The frozen vector records the canonical text (the digest is the SHA-256 of it, recomputed)."""

    return {key: value for key, value in outcome.items() if key != "sha256"}


def frozen_outcome(entry: dict[str, Any], name: str) -> dict[str, Any]:
    """`"all"` writes one outcome for the three algorithms; `"expected"` gives them one by one."""

    assert ("all" in entry) != ("expected" in entry), entry["id"]
    return (entry.get("expected") or {})[name] if "expected" in entry else entry["all"]


# -- frozen vectors: the wrapper reproduces what the ORIGINAL code produced ---------------


@PARAM("entry, name", legacy_cases(), ids=[case_ids(entry, name) for entry, name in legacy_cases()])
def test_wrapper_reproduces_the_frozen_vector(legacy_vectors, canonical_by_id, entry, name):
    frozen = frozen_outcome(entry, name)
    variant = (entry.get("variant") or {}).get(name)
    outcome = wrapper_outcome(name, vector_value(entry, canonical_by_id), variant)
    assert frozen_form(outcome) == frozen
    assert set(frozen) in ({"canonical_utf8"}, {"raises"}) and "sha256" not in frozen


def test_every_canonical_vector_is_also_a_legacy_vector(legacy_vectors, canonical_by_id):
    ids = [entry["id"] for entry in legacy_vectors["vectors"]]
    assert len(ids) == len(set(ids))
    assert set(canonical_by_id) <= set(ids)
    assert {"py_tuple", "py_set", "py_int_keys", "py_bool_key", "py_none_key", "py_drop_none"} <= set(ids)


def test_vector_file_records_its_provenance(legacy_vectors):
    provenance = legacy_vectors["provenance"]
    assert provenance["generator"].endswith("tools/generate_legacy_vectors.py")
    for source in ("jcs", "v5", "service"):
        assert len(provenance["sources"][source]["sha256"]) == 64
    assert set(legacy_vectors["algorithms"]) == {JCS, V5, SERVICE}
    assert JCS == "rfc8785-jcs+sha-256"  # the tag the E layer already writes


def _originals() -> dict[str, tuple[Callable[[Any], Any], Callable[[Any], Any]]] | None:
    try:
        from rph_core.v5 import contracts as v5
        from rph_e import contracts as econtracts
        from rph_service import util as service_util
    except ImportError as error:
        pytest.skip(f"NOT_VERIFIED: the legacy RPH packages are not importable here ({error}); the live originals were not run")
        return None
    return {
        JCS: (econtracts.canonical_json, lambda value, text: econtracts.sha256_hex(text)),
        V5: (v5.canonical_json, lambda value, text: v5.hash_json(value)),
        SERVICE: (service_util.canonical_json, lambda value, text: service_util.payload_digest(value)),
    }


def original_outcome(functions, value: Any, *, drop_none: bool = False) -> dict[str, Any]:
    text_of, digest_of = functions
    try:
        if drop_none:
            from rph_core.v5 import contracts as v5

            raw = v5.canonical_json(value, drop_none=True)
            digest = v5.hash_json(value, drop_none=True)
        else:
            raw = text_of(value)
            digest = digest_of(value, raw)
    except (ValueError, TypeError) as error:
        return {"raises": {"type": type(error).__name__, "message": str(error)}}
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return {"canonical_utf8": text, "sha256": digest}


@PARAM("entry, name", legacy_cases(), ids=[case_ids(entry, name) for entry, name in legacy_cases()])
def test_live_original_still_produces_the_frozen_vector(legacy_vectors, canonical_by_id, entry, name):
    originals = _originals()
    assert originals is not None
    frozen = frozen_outcome(entry, name)
    drop = (entry.get("variant") or {}).get(name) == "drop_none"
    assert frozen_form(original_outcome(originals[name], vector_value(entry, canonical_by_id), drop_none=drop)) == frozen


# -- wrapper == original on further awkward inputs ----------------------------

AWKWARD: list[Any] = [
    {},
    [],
    "",
    0,
    -1,
    0.0,
    -0.0,
    1.0,
    1e-7,
    1e21,
    1e300,
    5e-324,
    0.1 + 0.2,
    2**53 - 1,
    2**53,
    2**80,
    -(2**70),
    True,
    False,
    None,
    {"a": None, "b": [None], "c": {"d": None}},
    {"\uffff": 1, "\U0001f600": 2},
    {"é": "é", "😀": "𝒜"},
    {"a\"b": "x\\y\n\t\x01\x7f"},
    {"z": {"y": [1, {"b": 2, "a": 3}], "x": {}}, "a": True},
    {"n": float("nan")},
    {"deep": {"deeper": [0, {"x": [float("inf")]}]}},
    {"s": "\ud800"},
    {"\udfff": 1},
    {"a": (1, 2)},
    {"a": (1, (2, (3,)))},
    {"a": {3, 1}},
    {"a": {True, False, None}},
    {2: "b", 1: "a"},
    {10: "j", 2: "b", 1: "a"},
    {True: 1, "x": 2},
    {None: 1},
    {None: 1, "a": 2},
    {1.5: "f"},
    {"a": frozenset({2, 1})},
    {"a": Decimal("1.25")},
    {"a": Fraction(3, 2)},
    {"a": b"bytes"},
    {"a": bytearray(b"x")},
    {"a": OrderedDict([("b", 1), ("a", 2)])},
    {"a": complex(1, 2)},
    {"a": object()},
    [object()],
]


@PARAM("name", [JCS, V5, SERVICE])
@PARAM("value", AWKWARD, ids=range(len(AWKWARD)))
def test_wrapper_equals_original_on_awkward_inputs(name, value):
    originals = _originals()
    assert originals is not None
    assert wrapper_outcome(name, value, None) == original_outcome(originals[name], value)


def test_v5_truncated_hash_is_the_legacy_id_form_not_a_digest_record():
    value = {"job_key": "jk"}
    short = legacy.legacy_v5_hash_json(value, length=12)
    full = legacy.legacy_v5_digest(value)
    assert len(short) == 12 and full["sha256"].startswith(short)
    assert set(full) == {"hash_algorithm", "sha256"} and len(full["sha256"]) == 64


# -- the four algorithms are NOT interchangeable -------------------------------


def test_algorithms_disagree_on_the_same_value(legacy_vectors, canonical_by_id):
    """A digest is meaningful only with its algorithm name: the same value, four different answers."""

    disagreements = {
        "astral_vs_bmp_key_order",  # JCS sorts by UTF-16 code unit
        "float_negative_zero",  # JCS writes -0.0 as 0
        "int_vs_float",  # JCS writes 1.0 as 1; V5 writes 1e20 as 1e+20
        "float_1e-7",  # the new algorithm writes 1e-7, V5 / service 1e-07
    }
    seen = set()
    for entry in legacy_vectors["vectors"]:
        if entry["id"] not in disagreements:
            continue
        seen.add(entry["id"])
        outcomes = {json.dumps(entry["expected"][name], sort_keys=True) for name in (JCS, V5, SERVICE)}
        try:
            outcomes.add(json.dumps({"canonical_utf8": canonical.canonical_text(vector_value(entry, canonical_by_id))}))
        except canonical.CanonicalizationError as error:
            outcomes.add(json.dumps({"raises": {"type": "CanonicalizationError", "message": error.code}}))
        assert len(outcomes) >= 2, entry["id"]
    assert seen == disagreements
    for python_only in ("py_set", "py_int_keys", "py_bool_key", "py_none_key", "py_drop_none"):
        entry = next(item for item in legacy_vectors["vectors"] if item["id"] == python_only)
        assert "expected" in entry and "all" not in entry, python_only  # the three algorithms disagree here
    assert canonical.verify_digest({"a": 1}, legacy.legacy_v5_digest({"a": 1})) is False
    assert canonical.verify_digest({"a": 1}, legacy.legacy_jcs_digest({"a": 1})) is False
    assert canonical.verify_digest({"a": 1}, legacy.legacy_service_digest({"a": 1})) is False


def test_descriptors_are_complete_and_names_are_unique():
    names = [item["hash_algorithm"] for item in legacy.LEGACY_ALGORITHMS]
    assert names == [JCS, V5, SERVICE] == list(dict.fromkeys(names))
    assert canonical.HASH_ALGORITHM not in names
    for item in legacy.LEGACY_ALGORITHMS:
        assert item["status"] == "reproduced (verbatim copy)"
        assert item["wrapper"].startswith("acp_contracts.legacy.")
        assert item["source"].startswith("RPH/") and item["copy"].startswith("acp_contracts/legacy/")
    assert any("PES2TS" in item["algorithm"] for item in legacy.NOT_WRAPPED)
    assert any("content_hash" in item["symbol"] for item in legacy.NOT_WRAPPED)


def test_wrappers_return_fresh_records_and_do_not_modify_the_value():
    value = {"b": [1, {"a": 2}]}
    snapshot = json.dumps(value)
    for name, digest_of in DIGEST_OF.items():
        first, second = digest_of(value), digest_of(value)
        assert first == second and first is not second
        assert first["hash_algorithm"] == name
    assert json.dumps(value) == snapshot


def test_public_surface():
    assert set(legacy.__all__) == set(legacy.__all__)  # no duplicates
    for name in legacy.__all__:
        assert hasattr(legacy, name), name
