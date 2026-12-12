"""``acp.canonical-json.v1+sha256``: golden vectors, rejection paths and the digest record."""

from __future__ import annotations

import copy
import hashlib
import json
from collections import OrderedDict
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

from acp_contracts import canonical

from conftest import canonical_entries

PARAM = pytest.mark.parametrize


def python_result(value: Any) -> dict[str, Any]:
    """What the Python kernel answers for one vector: canonical text + stdlib SHA-256, or the error code."""

    try:
        text = canonical.canonical_text(value)
    except canonical.CanonicalizationError as error:
        return {"error": error.code}
    return {"canonical_utf8": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def expected_result(entry: dict[str, Any]) -> dict[str, Any]:
    if "error" in entry:
        return {"error": entry["error"]}
    return {"canonical_utf8": entry["canonical_utf8"], "sha256": entry["sha256"]}


def all_ids(document: dict[str, Any]) -> list[str]:
    return [entry["id"] for entry in document["vectors"]]


# -- golden vectors ------------------------------------------------------------


@PARAM("entry", canonical_entries(), ids=lambda entry: entry["id"])
def test_every_canonical_vector_matches_the_written_expectation(entry):
    assert python_result(json.loads(entry["input_json"])) == expected_result(entry)


def test_only_the_declared_vectors_are_machine_frozen(canonical_vectors):
    """Every expectation is hand-written except the three labelled crosswalk results."""

    frozen = [entry["id"] for entry in canonical_vectors["vectors"] if "origin" in entry]
    assert all(item.startswith("crosswalk_result.") for item in frozen) and len(frozen) == 3
    for entry in canonical_vectors["vectors"]:
        assert set(entry) <= {"id", "purpose", "input_json", "canonical_utf8", "sha256", "error", "origin", "crosswalk_vector"}
        assert ("error" in entry) != ("canonical_utf8" in entry)


def test_vectors_cover_the_required_families(canonical_vectors):
    ids = set(all_ids(canonical_vectors))
    for required in (
        "key_order_ascii",
        "unicode_cjk_literal",
        "unicode_combining_not_normalized",
        "unicode_astral_literal",
        "float_sum_0_1_plus_0_2",
        "float_1e300",
        "float_negative_zero",
        "float_1e-7",
        "int_vs_float",
        "nested_arrays_and_objects",
        "null_and_booleans",
        "reject_nan",
        "reject_infinity",
    ):
        assert required in ids, required
    assert canonical_vectors["hash_algorithm"] == canonical.HASH_ALGORITHM


@PARAM("entry", canonical_entries(), ids=lambda entry: entry["id"])
def test_canonical_text_round_trips_through_json(entry):
    if "error" in entry:
        return
    value = json.loads(entry["input_json"])
    text = canonical.canonical_text(value)
    assert json.loads(text) == value  # nothing is lost, nothing is added
    assert canonical.canonical_bytes(value).decode("utf-8") == text


@PARAM(
    "vector_id",
    ["unicode_cjk_literal", "unicode_combining_not_normalized", "unicode_astral_literal", "astral_vs_bmp_key_order"],
)
def test_non_ascii_is_literal_never_escaped(canonical_vectors, vector_id):
    entry = next(item for item in canonical_vectors["vectors"] if item["id"] == vector_id)
    raw = canonical.canonical_bytes(json.loads(entry["input_json"]))
    assert b"\\u" not in raw
    text = raw.decode("utf-8")
    assert any(ord(char) > 127 for char in text)
    # astral characters are single code points, never escaped surrogate pairs
    assert not any(0xD800 <= ord(char) <= 0xDFFF for char in text)


def test_control_characters_use_the_short_escapes_and_lower_case_hex():
    assert canonical.canonical_text({"s": '"\\\b\t\n\f\r\x01\x1f'}) == '{"s":"\\"\\\\\\b\\t\\n\\f\\r\\u0001\\u001f"}'
    assert canonical.canonical_text("\x7f") == '"\x7f"'  # DEL is not a control character for JSON


# -- rule details --------------------------------------------------------------


def test_keys_are_sorted_by_unicode_code_point_not_utf16_unit():
    value = {"\uffff": 1, "\U0001f600": 2, "a": 3, "B": 4}
    text = canonical.canonical_text(value)
    # B (U+0042) < a (U+0061) < U+FFFF (65535) < the astral key (128512)
    assert text.index('"B"') < text.index('"a"') < text.index('"\uffff"') < text.index('"\U0001f600"')
    assert text == '{"B":4,"a":3,"\uffff":1,"\U0001f600":2}'
    assert list(json.loads(text)) == sorted(value)


def test_insertion_order_and_repetition_do_not_matter():
    first = {"a": 1, "b": {"d": 2, "c": 3}}
    second = {"b": {"c": 3, "d": 2}, "a": 1}
    assert canonical.canonical_bytes(first) == canonical.canonical_bytes(second)
    assert canonical.canonical_bytes(first) == canonical.canonical_bytes(first)
    assert canonical.canonical_text(first) == '{"a":1,"b":{"c":3,"d":2}}'


def test_no_insignificant_whitespace_anywhere():
    assert canonical.canonical_text({"a": [1, 2], "b": {"c": None}}) == '{"a":[1,2],"b":{"c":null}}'
    assert " " not in canonical.canonical_text({"a b": [1, {"c": 2}]}).replace("a b", "")


def test_integers_and_floats_are_distinguished():
    assert canonical.canonical_text({"i": 1, "f": 1.0, "g": 1e20, "h": 1e21, "k": 100.0}) == (
        '{"f":1.0,"g":100000000000000000000.0,"h":1e+21,"i":1,"k":100.0}'
    )


def test_shortest_round_trip_float_digits():
    assert json.loads(canonical.canonical_text(0.1 + 0.2)) == 0.1 + 0.2
    assert canonical.canonical_text(0.1 + 0.2) == "0.30000000000000004"
    for value in (1e300, -1.5e300, 2.5e-301, 5e-324, 1.7976931348623157e308, 123.456, 1e-6, 1e-7, 0.1, -0.5):
        assert float(canonical.canonical_text(value)) == value, value
    assert canonical.canonical_text(1e-6) == "0.000001"
    assert canonical.canonical_text(1e-7) == "1e-7"
    assert canonical.canonical_text(1e300) == "1e+300"


def test_sign_of_zero_is_kept_and_integer_zero_has_no_sign():
    assert canonical.canonical_text([-0.0, 0.0, -0, 0]) == "[-0.0,0.0,0,0]"
    assert canonical.canonical_text(0.0) == "0.0"


def test_null_is_preserved_and_booleans_are_not_numbers():
    assert canonical.canonical_text({"a": None, "b": [None, True, False]}) == '{"a":null,"b":[null,true,false]}'
    assert canonical.canonical_text([True, 1]) == "[true,1]"


def test_any_json_value_may_be_the_root():
    assert canonical.canonical_text(None) == "null"
    assert canonical.canonical_text(42) == "42"
    assert canonical.canonical_text("x") == '"x"'
    assert canonical.canonical_text([]) == "[]"
    assert canonical.canonical_text({}) == "{}"


def test_tuples_are_arrays_and_json_type_subclasses_are_accepted():
    assert canonical.canonical_text((1, (2, 3))) == "[1,[2,3]]"
    assert canonical.canonical_text(OrderedDict([("b", 1), ("a", 2)])) == '{"a":2,"b":1}'

    class Text(str):
        pass

    class Number(float):
        pass

    class Whole(int):
        pass

    assert canonical.canonical_text([Text("x"), Number(1.5), Whole(3)]) == '["x",1.5,3]'


def test_safe_integer_range_is_exact_and_beyond_it_is_rejected():
    limit = canonical.MAX_SAFE_INTEGER
    assert canonical.canonical_text([limit, -limit]) == f"[{limit},-{limit}]"
    for value in (limit + 1, -limit - 1, 2**80):
        with pytest.raises(canonical.CanonicalizationError) as info:
            canonical.canonical_text({"n": value})
        assert info.value.code == "integer_out_of_range"
        assert info.value.path == "$.n"


# -- rejection paths -----------------------------------------------------------


@PARAM(
    ("value", "code", "path"),
    [
        ({"x": float("nan")}, "non_finite_number", "$.x"),
        ([1, float("inf")], "non_finite_number", "$[1]"),
        ({"a": {"b": [float("-inf")]}}, "non_finite_number", "$.a.b[0]"),
        ({"s": "\ud800"}, "invalid_string", "$.s"),
        ({"\udfff": 1}, "invalid_string", "$"),
        ({"a\x00b": {"\ud83d": 1}}, "invalid_string", '$["a\\u0000b"]'),
        ({1: "a"}, "invalid_object_key", "$"),
        ({"a": {None: 1}}, "invalid_object_key", "$.a"),
        ({"a": {1, 2}}, "unsupported_type", "$.a"),
        ({"a": frozenset({1})}, "unsupported_type", "$.a"),
        ({"a": b"bytes"}, "unsupported_type", "$.a"),
        ({"a": bytearray(b"x")}, "unsupported_type", "$.a"),
        ({"a": Decimal("1.5")}, "unsupported_type", "$.a"),
        ({"a": Fraction(1, 3)}, "unsupported_type", "$.a"),
        ({"a": object()}, "unsupported_type", "$.a"),
        ({"a": (1, object())}, "unsupported_type", "$.a[1]"),
        ({"a": complex(1, 2)}, "unsupported_type", "$.a"),
    ],
)
def test_values_that_are_not_json_are_rejected_with_a_code_and_a_path(value, code, path):
    with pytest.raises(canonical.CanonicalizationError) as info:
        canonical.canonical_bytes(value)
    assert info.value.code == code
    assert info.value.path == path
    assert isinstance(info.value, ValueError)
    assert str(info.value).startswith(code)


def test_numpy_scalars_are_not_json_values():
    numpy = pytest.importorskip("numpy", reason="NOT_VERIFIED: numpy is not importable in this interpreter")
    for scalar in (numpy.int64(1), numpy.float32(1.5), numpy.bool_(True)):
        with pytest.raises(canonical.CanonicalizationError) as info:
            canonical.canonical_text(scalar)
        assert info.value.code == "unsupported_type"
    # numpy.float64 IS a Python float subclass, so it is a JSON value and is written exactly.
    assert canonical.canonical_text(numpy.float64(1.5)) == "1.5"


def test_rejection_happens_before_any_output_is_produced():
    with pytest.raises(canonical.CanonicalizationError):
        canonical.canonical_text({"ok": "x" * 1000, "bad": float("nan"), "also": [float("inf")]})


# -- digest record -------------------------------------------------------------


def test_digest_record_names_the_algorithm():
    record = canonical.digest({"b": 1, "a": 2})
    assert record == {"hash_algorithm": "acp.canonical-json.v1+sha256", "sha256": hashlib.sha256(b'{"a":2,"b":1}').hexdigest()}
    assert record["hash_algorithm"] == canonical.HASH_ALGORITHM
    assert len(record["sha256"]) == 64 and record["sha256"] == record["sha256"].lower()


def test_verify_digest():
    value = {"a": 1, "b": [1.5, None]}
    record = canonical.digest(value)
    assert canonical.verify_digest(value, record) is True
    assert canonical.verify_digest({"a": 1, "b": [1.5, None]}, dict(record)) is True
    # another algorithm is never verified by this implementation, even for the same content
    assert canonical.verify_digest(value, {"hash_algorithm": "rfc8785-jcs+sha-256", "sha256": record["sha256"]}) is False
    assert canonical.verify_digest(value, {"hash_algorithm": "acp.canonical-json.v1+sha256", "sha256": "0" * 64}) is False
    assert canonical.verify_digest({"a": 2}, record) is False
    for malformed in (None, "x", 42, [], {}, {"sha256": record["sha256"]}, {"hash_algorithm": canonical.HASH_ALGORITHM}, {"hash_algorithm": canonical.HASH_ALGORITHM, "sha256": None}):
        assert canonical.verify_digest(value, malformed) is False


def test_verify_digest_raises_for_a_value_that_cannot_be_serialised():
    with pytest.raises(canonical.CanonicalizationError):
        canonical.verify_digest({"x": float("nan")}, canonical.digest({}))


def test_hashing_does_not_modify_the_value():
    value = {"a": [1, {"b": 2}], "c": None}
    snapshot = copy.deepcopy(value)
    canonical.digest(value)
    assert value == snapshot


def test_public_surface():
    assert canonical.__all__ == [
        "HASH_ALGORITHM",
        "MAX_SAFE_INTEGER",
        "CanonicalizationError",
        "canonical_bytes",
        "canonical_text",
        "digest",
        "verify_digest",
    ]
