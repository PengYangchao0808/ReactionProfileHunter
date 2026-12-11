"""Cross-language equality: the dependency-free Node oracle recomputes every canonical vector."""

from __future__ import annotations

import json

from acp_contracts import canonical

from test_acp_contracts_canonical import expected_result, python_result


def test_node_oracle_agrees_with_python_on_every_canonical_vector(oracle_results, canonical_vectors):
    results = oracle_results["files"]["canonical.v1.json"]
    assert set(results) == {entry["id"] for entry in canonical_vectors["vectors"]}
    for entry in canonical_vectors["vectors"]:
        python = python_result(json.loads(entry["input_json"]))
        assert python == expected_result(entry), entry["id"]
        assert results[entry["id"]] == python, entry["id"]  # same text, same digest, same rejection code


def test_the_oracle_names_the_algorithm_and_its_runtime(oracle_results):
    assert oracle_results["hash_algorithm"] == canonical.HASH_ALGORITHM
    assert oracle_results["node"].startswith("v")
    assert set(oracle_results["files"]) == {"canonical.v1.json", "crosswalk.v1.json"}
    assert oracle_results["files"]["crosswalk.v1.json"] == {}  # crosswalk rows carry no JSON text


def test_cross_language_floats_integers_and_rejections_are_pinned(oracle_results, canonical_vectors):
    """The vectors that separate languages are exactly the ones the oracle also answers."""

    by_id = {entry["id"]: entry for entry in canonical_vectors["vectors"]}
    results = oracle_results["files"]["canonical.v1.json"]
    for vector_id in (
        "astral_vs_bmp_key_order",
        "unicode_combining_not_normalized",
        "unicode_astral_literal",
        "float_sum_0_1_plus_0_2",
        "float_1e300",
        "float_negative_zero",
        "float_1e-7",
        "int_vs_float",
        "integer_range_edges",
    ):
        assert "sha256" in results[vector_id], vector_id
        assert results[vector_id]["sha256"] == by_id[vector_id]["sha256"]
    for vector_id in ("reject_nan", "reject_infinity", "reject_integer_above_safe_range", "reject_lone_surrogate_value"):
        assert results[vector_id] == {"error": by_id[vector_id]["error"]}, vector_id
