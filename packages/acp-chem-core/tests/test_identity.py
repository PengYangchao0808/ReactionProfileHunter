"""Unit tests: the six identity levels, None-preserving builders, golden ids."""

from __future__ import annotations

import hashlib
import inspect
import json

import pytest

from acp_chem_core import identity as idm

DIGEST = "a" * 64


def canonical_digest(payload) -> str:
    """Independent re-derivation of the id format (no kernel code involved)."""
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# the six levels are six explicit types with six builders
# ---------------------------------------------------------------------------


def test_six_levels_are_separate_types_and_builders():
    species = idm.species_identity("CCO", charge=0, multiplicity=1)
    molecule = idm.molecule_identity("CCO")
    conformer = idm.conformer_identity(species, DIGEST)
    reaction = idm.reaction_identity(
        reactant_smiles_canon="C", product_smiles_canon="CO", reaction_type="t", cyclo_mode="concerted"
    )
    computation = idm.computation_identity({"job_key": "k"}, input_geometry_sha256=DIGEST)
    asset = idm.asset_identity("k")
    for builder, kind in (
        (idm.molecule_identity, idm.MoleculeIdentity),
        (idm.species_identity, idm.SpeciesIdentity),
        (idm.conformer_identity, idm.ConformerIdentity),
        (idm.reaction_identity, idm.ReactionIdentity),
        (idm.computation_identity, idm.ComputationIdentity),
        (idm.asset_identity, idm.AssetIdentity),
    ):
        assert callable(builder)
        assert inspect.isclass(kind) and kind.__module__ == idm.__name__
    assert {type(item) for item in (molecule, species, conformer, reaction, computation, asset)} == {
        idm.MoleculeIdentity, idm.SpeciesIdentity, idm.ConformerIdentity,
        idm.ReactionIdentity, idm.ComputationIdentity, idm.AssetIdentity,
    }
    assert conformer.species is species


# ---------------------------------------------------------------------------
# None means unknown: it survives every builder unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "charge, multiplicity, unresolved",
    [(None, None, ("charge", "multiplicity")), (None, 1, ("charge",)), (0, None, ("multiplicity",)), (0, 1, ())],
)
def test_none_survives_the_species_builder(charge, multiplicity, unresolved):
    species = idm.species_identity("CCO", charge=charge, multiplicity=multiplicity)
    assert species.charge == charge and species.multiplicity == multiplicity
    assert species.unresolved_fields == unresolved
    payload = species.payload()
    assert payload == {"smiles": "CCO", "charge": charge, "multiplicity": multiplicity}
    for item in payload.values():
        assert item is None or item == item  # None stayed None, nothing was filled


def test_none_survives_the_conformer_builder():
    species = idm.species_identity("CCO", charge=None, multiplicity=None)
    conformer = idm.conformer_identity(species, DIGEST)
    assert conformer.species.unresolved_fields == ("charge", "multiplicity")
    assert conformer.conformer_id is None
    assert conformer.to_payload("minimal") == {
        "species_id": species.id("minimal"), "geometry_sha256": DIGEST, "conformer_id": None,
    }
    assert conformer.key("minimal") == (species.id("minimal"), DIGEST, None)


def test_none_survives_the_computation_builder():
    obligation = {"job_key": "k", "charge": None, "multiplicity": None}
    computation = idm.computation_identity(obligation, input_geometry_sha256=DIGEST)
    assert computation.payload["electronic_state"] == {"charge": None, "multiplicity": None}
    assert computation.fingerprint == "sha256:" + canonical_digest(computation.payload)
    # An unknown input geometry is never hashed into a number.
    unknown = idm.computation_identity(obligation, input_geometry_sha256=None)
    assert unknown.fingerprint is None
    assert idm.computation_fingerprint(obligation, input_geometry_sha256="") is None


# ---------------------------------------------------------------------------
# negative: builders never fill defaults (0 / 1 / "radicals + 1")
# ---------------------------------------------------------------------------


def test_species_builder_has_no_defaults_for_charge_or_multiplicity():
    parameters = inspect.signature(idm.species_identity).parameters
    for name in ("charge", "multiplicity"):
        assert name in parameters
        assert parameters[name].default is inspect.Parameter.empty
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(TypeError):
        idm.species_identity("CCO")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        idm.species_identity("CCO", charge=None)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        idm.SpeciesIdentity("CCO")  # type: ignore[call-arg]


def test_identity_strings_distinguish_unresolved_from_neutral_singlet():
    neutral = idm.species_identity("CCO", charge=0, multiplicity=1)
    unresolved = idm.species_identity("CCO", charge=None, multiplicity=None)
    assert unresolved.id() != neutral.id()
    assert unresolved.hash() != neutral.hash()
    assert unresolved.payload() != neutral.payload()
    # Every partially unresolved state is distinct too.
    others = {
        idm.species_identity("CCO", charge=None, multiplicity=1).id(),
        idm.species_identity("CCO", charge=0, multiplicity=None).id(),
        idm.species_identity("CCO", charge=None, multiplicity=3).id(),
        idm.species_identity("CCO", charge=1, multiplicity=1).id(),
        idm.species_identity("CCO", charge=0, multiplicity=3).id(),
    }
    assert len(others | {neutral.id(), unresolved.id()}) == 7


def test_no_builder_infers_a_radical_multiplicity():
    """A radical (odd electron count) declared as unresolved stays unresolved.

    The legacy rule "odd electrons -> multiplicity 2 (radicals + 1)" exists in
    RPH only behind explicit functions; no kernel builder applies it.
    """
    methyl_radical = idm.species_identity("C", charge=None, multiplicity=None)
    assert methyl_radical.multiplicity is None
    assert methyl_radical.id() != idm.species_identity("C", charge=0, multiplicity=2).id()
    assert methyl_radical.id() != idm.species_identity("C", charge=0, multiplicity=1).id()
    # Even with a resolved charge an unresolved multiplicity stays unresolved.
    assert idm.species_identity("C", charge=0, multiplicity=None).multiplicity is None


def test_identity_int_keeps_none_and_rejects_non_integers():
    assert idm.identity_int(None) is None
    assert idm.identity_int(0) == 0 and idm.identity_int(-2) == -2
    assert idm.identity_int("3") == 3
    for bad in (True, False, "x", [1]):
        with pytest.raises(idm.ContractError):
            idm.identity_int(bad)
    assert issubclass(idm.ContractError, ValueError)


def test_builders_do_not_truncate_a_non_integral_declaration():
    for bad in (1.5, -0.25):
        with pytest.raises(idm.ContractError):
            idm.species_identity("CCO", charge=bad, multiplicity=1)
        with pytest.raises(idm.ContractError):
            idm.species_identity("CCO", charge=0, multiplicity=bad)
    for bad in (True, "x"):
        with pytest.raises(idm.ContractError):
            idm.species_identity("CCO", charge=bad, multiplicity=1)
    # An integral float is a lossless integer.
    assert idm.species_identity("CCO", charge=1.0, multiplicity=2.0).charge == 1


# ---------------------------------------------------------------------------
# species: two explicit namespaces, golden ids
# ---------------------------------------------------------------------------


def test_species_ids_match_the_independent_format_in_both_namespaces():
    species = idm.species_identity(" CCO ", charge=1, multiplicity=3)
    assert species.canonical_smiles == "CCO"
    minimal = {"smiles": "CCO", "charge": 1, "multiplicity": 3}
    v5 = {"canonical_smiles": "CCO", "charge": 1, "multiplicity": 3}
    assert species.id("minimal") == "sp_" + canonical_digest(minimal)[:12]
    assert species.hash("minimal") == "sha256:" + canonical_digest(minimal)
    assert species.id("v5") == "sp_" + canonical_digest(v5)[:12]
    assert species.hash("v5") == "sha256:" + canonical_digest(v5)
    # The namespaces never collide.
    assert species.id("minimal") != species.id("v5")
    assert species.hash("minimal") != species.hash("v5")


def test_species_namespace_is_explicit_and_validated():
    species = idm.species_identity("CCO", charge=0, multiplicity=1)
    with pytest.raises(ValueError):
        species.id("other")
    with pytest.raises(ValueError):
        species.hash("other")
    with pytest.raises(ValueError):
        species.payload("other")


def test_v5_namespace_refuses_an_unresolved_identity_instead_of_hashing_a_default():
    unresolved = idm.species_identity("CCO", charge=None, multiplicity=None)
    with pytest.raises(idm.ContractError):
        unresolved.id("v5")
    with pytest.raises(idm.ContractError):
        unresolved.hash("v5")
    with pytest.raises(idm.ContractError):
        unresolved.payload("v5")


def test_species_identity_depends_on_every_part():
    base = idm.species_identity("CCO", charge=0, multiplicity=1).id()
    assert idm.species_identity("CC", charge=0, multiplicity=1).id() != base
    assert idm.species_identity("C[N+](C)=N", charge=1, multiplicity=1).id() != base
    assert idm.species_identity("C[C@H](N)C(=O)O", charge=0, multiplicity=1).id() != (
        idm.species_identity("C[C@@H](N)C(=O)O", charge=0, multiplicity=1).id()
    )


def test_species_identity_rejects_empty_smiles():
    with pytest.raises(idm.ContractError):
        idm.species_identity("   ", charge=0, multiplicity=1)


# ---------------------------------------------------------------------------
# molecule
# ---------------------------------------------------------------------------


def test_molecule_identity_is_the_canonical_smiles_and_introduces_no_hash():
    molecule = idm.molecule_identity("  CCO ")
    assert molecule.canonical_smiles == "CCO"
    assert molecule.to_payload() == {"canonical_smiles": "CCO"}
    assert not hasattr(molecule, "id") and not hasattr(molecule, "hash")
    with pytest.raises(idm.ContractError):
        idm.molecule_identity("")
    assert idm.molecule_identity("CCO") == idm.molecule_identity("CCO")


# ---------------------------------------------------------------------------
# conformer
# ---------------------------------------------------------------------------


def test_conformer_identity_uses_the_asset_carrier_fields_and_keeps_the_digest_verbatim():
    species = idm.species_identity("CCO", charge=0, multiplicity=1)
    bare = idm.conformer_identity(species, DIGEST, conformer_id="conf_0001")
    prefixed = idm.conformer_identity(species, "sha256:" + DIGEST)
    assert bare.geometry_sha256 == DIGEST
    assert prefixed.geometry_sha256 == "sha256:" + DIGEST
    assert bare.key("minimal") == (species.id("minimal"), DIGEST, "conf_0001")
    assert bare.to_payload("v5")["species_id"] == species.id("v5")
    assert bare != prefixed
    assert idm.conformer_identity(species, DIGEST) == idm.conformer_identity(species, DIGEST)


@pytest.mark.parametrize("bad", ["", "a" * 63, "a" * 65, "g" * 64, "sha256:" + "a" * 63, 5, None])
def test_conformer_identity_needs_a_real_geometry_digest(bad):
    species = idm.species_identity("CCO", charge=0, multiplicity=1)
    with pytest.raises(idm.ContractError):
        idm.conformer_identity(species, bad)


def test_conformer_identity_rejects_an_empty_label_but_keeps_none():
    species = idm.species_identity("CCO", charge=0, multiplicity=1)
    with pytest.raises(idm.ContractError):
        idm.conformer_identity(species, DIGEST, conformer_id="  ")
    assert idm.conformer_identity(species, DIGEST, conformer_id=None).conformer_id is None


# ---------------------------------------------------------------------------
# reaction
# ---------------------------------------------------------------------------


def test_reaction_id_and_cache_key_match_the_independent_format():
    reaction = idm.reaction_identity(
        reactant_smiles_canon="C", product_smiles_canon="CO", reaction_type=" t ", cyclo_mode="m"
    )
    payload = "C>>CO|t|m"
    assert reaction.id() == "RXN_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]
    cached = "C>>CO|t|m|b97-3c"
    assert reaction.cache_key(theory_signature="b97-3c") == "RCACHE_" + hashlib.sha256(
        cached.encode("utf-8")
    ).hexdigest()[:16]
    # The cache key, unlike the id, depends on the theory signature.
    assert reaction.cache_key(theory_signature="xtb") != reaction.cache_key(theory_signature="b97-3c")
    assert idm.reaction_identity(
        reactant_smiles_canon="C", product_smiles_canon="CO", reaction_type="t", cyclo_mode="m"
    ).id() == reaction.id()


def test_reaction_builder_requires_all_four_parts():
    for missing in ("reactant_smiles_canon", "product_smiles_canon", "reaction_type", "cyclo_mode"):
        parts = {
            "reactant_smiles_canon": "C", "product_smiles_canon": "CO",
            "reaction_type": "t", "cyclo_mode": "m",
        }
        del parts[missing]
        with pytest.raises(TypeError):
            idm.reaction_identity(**parts)


# ---------------------------------------------------------------------------
# computation (rule A3)
# ---------------------------------------------------------------------------


def test_computation_payload_fields_and_fail_closed_fingerprint():
    upstream = [
        {"obligation_id": "b", "asset_id": "qc_2", "output_digest": "sha256:2"},
        {"obligation_id": "a", "asset_id": "qc_1", "output_digest": None},
        "not a mapping",
    ]
    obligation = {
        "job_key": "k", "job_type": "geometry_opt", "job_spec": "opt", "level": "L2",
        "profile_id": "p", "engine": "orca", "engine_version": "6.0.1",
        "charge": 0, "multiplicity": 1, "job_options": {"method": "r2scan-3c"},
    }
    payload = idm.computation_fingerprint_payload(
        obligation, input_geometry_sha256=DIGEST, upstream_assets=upstream
    )
    assert payload == {
        "schema_version": idm.INPUT_FINGERPRINT_SCHEMA,
        "job_key": "k", "job_type": "geometry_opt", "job_spec": "opt", "level": "L2", "profile_id": "p",
        "engine": {"id": "orca", "expected_version": "6.0.1"},
        "electronic_state": {"charge": 0, "multiplicity": 1},
        "job_options": {"method": "r2scan-3c"},
        "input_geometry_sha256": DIGEST,
        # sorted by (obligation_id, asset_id); the non-mapping entry is dropped
        "upstream": [
            {"obligation_id": "a", "asset_id": "qc_1", "output_digest": None},
            {"obligation_id": "b", "asset_id": "qc_2", "output_digest": "sha256:2"},
        ],
    }
    assert idm.INPUT_FINGERPRINT_SCHEMA == "input_fingerprint.v1"
    assert idm.computation_fingerprint(obligation, input_geometry_sha256=DIGEST, upstream_assets=upstream) == (
        "sha256:" + canonical_digest(payload)
    )
    assert idm.computation_fingerprint(obligation, input_geometry_sha256=None) is None
    # The fingerprint changes with every identity-bearing input.
    other = dict(obligation, charge=1)
    assert idm.computation_fingerprint(other, input_geometry_sha256=DIGEST) != (
        idm.computation_fingerprint(obligation, input_geometry_sha256=DIGEST)
    )
    assert idm.computation_fingerprint(obligation, input_geometry_sha256="b" * 64) != (
        idm.computation_fingerprint(obligation, input_geometry_sha256=DIGEST)
    )


def test_computation_engine_falls_back_to_job_options():
    payload = idm.computation_fingerprint_payload(
        {"job_options": {"engine": "orca", "engine_version": "5.0"}}, input_geometry_sha256=DIGEST
    )
    assert payload["engine"] == {"id": "orca", "expected_version": "5.0"}
    empty = idm.computation_fingerprint_payload({}, input_geometry_sha256=DIGEST)
    assert empty["engine"] == {"id": "", "expected_version": None}
    assert empty["job_options"] == {}


def test_computation_identity_returns_a_frozen_copy():
    obligation = {"job_key": "k", "job_options": {"a": 1}}
    computation = idm.computation_identity(obligation, input_geometry_sha256=DIGEST)
    obligation["job_options"]["a"] = 2
    assert computation.payload["job_options"] == {"a": 1}
    with pytest.raises(Exception):
        computation.fingerprint = "x"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# asset
# ---------------------------------------------------------------------------


def test_asset_id_matches_the_independent_format_and_the_attempt_rule():
    first = idm.asset_identity("job", attempt=1)
    assert first.asset_id == "qc_" + canonical_digest({"job_key": "job"})[:12]
    assert first.job_key == "job" and first.attempt == 1
    # attempt == 1 stays out of the payload (historical ids are unchanged).
    assert idm.asset_identity("job").asset_id == first.asset_id
    assert idm.asset_identity("job", attempt=0).asset_id == first.asset_id
    second = idm.asset_identity("job", attempt=2)
    assert second.asset_id == "qc_" + canonical_digest({"job_key": "job", "attempt": 2})[:12]
    assert second.asset_id != first.asset_id
    assert idm.asset_identity(7).asset_id == idm.asset_identity("7").asset_id


# ---------------------------------------------------------------------------
# canonical hashing (private plumbing re-exported for the identity builders)
# ---------------------------------------------------------------------------


def test_hash_json_known_value_and_float_rounding():
    assert idm.hash_json({"a": 1}) == hashlib.sha256(b'{"a":1}').hexdigest()
    assert idm.hash_json({"a": 1}, length=8) == hashlib.sha256(b'{"a":1}').hexdigest()[:8]
    # Run-to-run floating point noise never changes a key (rounded to 8 decimals).
    assert idm.hash_json({"a": 0.1 + 0.2}) == idm.hash_json({"a": 0.3})
    assert idm.hash_json({"a": (1, 2)}) == idm.hash_json({"a": [1, 2]})
    assert idm.hash_json({"a": {"b": 1, "c": 2}}) == idm.hash_json({"a": {"c": 2, "b": 1}})
    assert idm.stable_id("sp", {"smiles": "CCO", "charge": 0}) == "sp_" + canonical_digest(
        {"charge": 0, "smiles": "CCO"}
    )[:12]


def test_hash_json_refuses_non_finite_numbers():
    for value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(idm.ContractError):
            idm.hash_json({"a": value})
