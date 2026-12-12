"""Acceptance tests for the RPH-P Minimal reaction-centre executor (Agent A).

The tests use in-test synthetic core rule documents written to a tmp directory
and exposed through ``RPH_P_RULES_DIR`` (monkeypatched), so they never depend on
the registered chemistry rule files.  They cover the executor conventions, the
replayable bond edits of the frozen Wave-0 fixture, the direct-nitrone vertical
slice, PREDICT/EXPLAIN parity, regio/stereo/intramolecular enumeration,
atom-renumbering invariance, legacy projection and invalid-rule handling.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import center, compat, models, molecule, rules
from rph_core.v5.planning import api as planning

FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def core_content(**overrides) -> dict:
    """Synthetic nitrone [3+2] rule content (format-example chemistry)."""

    content = {
        "reaction_type": "nitrone_3_2",
        "executor": "concerted_cycloaddition",
        "molecularity": [2],
        "active_species": {
            "role": "active_species",
            "smarts": "[O-][N+]=C",
            "atom_labels": ["O", "N", "Calpha"],
        },
        "dipolarophile": {
            "role": "dipolarophile",
            "smarts": "C=C",
            "atom_labels": ["Wa", "Wb"],
        },
        "site": {"site_id": "nitrone_C_N_O", "description": "synthetic test site"},
        "bond_formation": [
            {"between": ["active_species:O", "dipolarophile:Wa"], "order": 1.0},
            {"between": ["active_species:Calpha", "dipolarophile:Wb"], "order": 1.0},
        ],
        "bond_order_changes": [
            {"between": ["active_species:N", "active_species:Calpha"], "order": 1.0},
            {"between": ["dipolarophile:Wa", "dipolarophile:Wb"], "order": 1.0},
        ],
        "charge_changes": [
            {"atom": "active_species:N", "to": 0},
            {"atom": "active_species:O", "to": 0},
        ],
        "stereo": {"modes": ["re", "si"], "product_stereo": "unspecified"},
        "regio": {"enumerate_orientations": True, "allowed_orientations": []},
        "applicability": {"description": "synthetic test scope", "counterexamples": []},
    }
    content.update(overrides)
    return content


def write_core_rule(
    directory: Path,
    content: dict,
    *,
    rule_id: str = "nitrone_3_2_test",
    version: str = "1.0.0",
    family: str = "nitrone_3_2",
) -> dict:
    document = rules.rule_document(
        rule_id=rule_id, version=version, kind="core", family=family, content=content
    )
    models.validate_core_rule_document(document)
    payload = {
        "schema_version": document["schema_version"],
        "rule_id": document["rule_id"],
        "version": document["version"],
        "kind": document["kind"],
        "family": document["family"],
        "description": "synthetic test rule",
        "content": document["content"],
    }
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{rule_id}.yaml").write_text(
        yaml.safe_dump(payload, sort_keys=False), encoding="utf-8"
    )
    return document


def candidates_payload(
    entries,
    *,
    mode: str = "predict",
    observed: dict | None = None,
    activation_mode: str = "DIRECT",
) -> dict:
    species = [molecule.build_species(smiles, role) for role, smiles in entries]
    payload = models.SpeciesCandidates(
        candidates_id="",
        record_id="test_record",
        mode=mode,
        status="READY",
        activation_mode=activation_mode,
        candidates=tuple(models.Species.from_dict(item) for item in species),
        observed=dict(observed or {}),
    ).to_dict()
    models.validate_species_candidates(payload)
    return payload


@pytest.fixture()
def rule_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "rules"
    directory.mkdir()
    monkeypatch.setenv("RPH_P_RULES_DIR", str(directory))
    return directory


def product_of(graph: dict, path: dict) -> dict:
    return next(
        species
        for species in graph["species"]
        if species["species_id"] == path["product_species_id"]
    )


def diagnostic_codes(graph: dict) -> set[str]:
    return {str(item["code"]) for item in graph["diagnostics"]}


# ---------------------------------------------------------------------------
# 1. species / molecule conventions
# ---------------------------------------------------------------------------


def test_species_and_molecule_conventions() -> None:
    canonical = molecule.build_species("C[N+]([O-])=Cc1ccccc1", "active_species")
    reordered = molecule.build_species("c1ccccc1C=[N+](C)[O-]", "active_species")
    assert canonical["species_id"] == reordered["species_id"]
    assert canonical["atom_uids"] == reordered["atom_uids"]
    assert molecule.canonical_smiles("c1ccccc1C=[N+](C)[O-]") == canonical["smiles"]
    assert len(canonical["atom_uids"]) == molecule.atom_count(canonical["smiles"]) == 10
    assert canonical["atom_uids"][0] == f"{canonical['species_id']}:0"

    counts = molecule.atom_counts(canonical["smiles"])
    assert counts == {"C": 8, "H": 9, "N": 1, "O": 1}
    assert molecule.molecule_formula(canonical["smiles"]) == "C8H9NO"
    assert molecule.formal_charge("C[N+]([O-])=Cc1ccccc1") == 0
    assert molecule.formal_charge("[O-][N+]=C") == 0

    ethene = molecule.build_species("C=C", "dipolarophile")
    assigned = molecule.assign_external_maps([canonical, ethene])
    assert assigned == [list(range(1, 11)), [11, 12]]

    # species_mol applies that external map table in canonical atom order.
    mapped = molecule.build_species("C=C", "dipolarophile", atom_maps=[11, 12])
    maps = [atom.GetAtomMapNum() for atom in molecule.species_mol(mapped).GetAtoms()]
    assert maps == [11, 12]

    # SMARTS matching is unique (the two directions of C=C collapse).
    assert molecule.match_smarts(molecule.parse_smiles("C=C"), "C=C") == [(0, 1)]
    assert len(molecule.match_smarts(molecule.parse_smiles(canonical["smiles"]), "[O-][N+]=C")) == 1
    with pytest.raises(contracts.ContractError):
        molecule.match_smarts(molecule.parse_smiles("C=C"), "[O-][N+=C")


# ---------------------------------------------------------------------------
# 2. replay of the frozen fixture steps (independent of rule data)
# ---------------------------------------------------------------------------


def test_replay_of_frozen_fixture_steps() -> None:
    graph = load("core_graph_direct_nitrone.json")
    species_by_id = {species["species_id"]: species for species in graph["species"]}
    declared_smiles = next(
        species["smiles"] for species in graph["species"] if species["role"] == "product"
    )
    assert graph["steps"]
    for step in graph["steps"]:
        result = molecule.replay_step(species_by_id, step)
        assert result["status"] == "pass", result
        assert result["product_matches"] is True
        assert result["replayed_product_smiles"] == declared_smiles
        assert result["declared_product_smiles"] == declared_smiles
        assert result["element_conservation"] is True
        assert result["charge_conservation"] is True
        assert result["reactant_formula"] == result["product_formula"] == "C10H13NO"
        assert result["reactant_charge"] == result["product_charge"] == 0
        assert not [
            item for item in result["issues"] if item["severity"] in ("error", "blocker")
        ]


def test_apply_bond_changes_is_strict_and_declared_charges_replay() -> None:
    graph = load("core_graph_direct_nitrone.json")
    species_by_id = {species["species_id"]: species for species in graph["species"]}
    step = graph["steps"][0]
    reactants = [species_by_id[species_id] for species_id in step["reactants"]]
    declared = species_by_id[step["products"][0]]

    # Bond orders alone leave the nitrone zwitterion non-sanitisable.
    with pytest.raises(contracts.ContractError):
        molecule.apply_bond_changes(reactants, step["bond_changes"])

    nitrone, ethene = reactants
    charge_changes = [
        {"atom": f"{nitrone['species_id']}:1", "to": 0},
        {"atom": f"{nitrone['species_id']}:2", "to": 0},
    ]
    product_mol = molecule.apply_bond_changes(
        reactants, step["bond_changes"], charge_changes=charge_changes
    )
    assert molecule.strip_atom_maps(product_mol) == declared["smiles"]


# ---------------------------------------------------------------------------
# 3. direct nitrone vertical slice: two stereo paths to one product
# ---------------------------------------------------------------------------


def test_direct_nitrone_enumerates_two_stereo_paths(rule_dir: Path) -> None:
    write_core_rule(rule_dir, core_content())
    candidates = load("species_candidates_direct.json")

    graph = center.identify_center(candidates, mode="predict")
    models.validate_core_graph(graph)
    assert graph["status"] == "READY"
    assert graph["coverage"]["complete"] is True
    assert len(graph["pathways"]) == 2
    assert len(graph["steps"]) == 2
    assert {path["stereo_id"] for path in graph["pathways"]} == {"re", "si"}
    assert len({path["product_species_id"] for path in graph["pathways"]}) == 1
    assert len({path["path_id"] for path in graph["pathways"]}) == 2
    assert len({step["step_id"] for step in graph["steps"]}) == 2

    # The product is the frozen golden isoxazolidine, sanitised as expected.
    product = product_of(graph, graph["pathways"][0])
    assert product["species_id"] == "sp_90effaabd8e4"
    assert product["smiles"] == "CN1OCCC1c1ccccc1"
    assert product["formula"] == "C10H13NO"
    assert len(product["atom_maps"]) == len(product["atom_uids"]) == 12

    # Both paths reference the same product/site/regio and identical edits;
    # only the stereo id (and therefore the step/path id) differs.
    first, second = sorted(graph["pathways"], key=lambda item: item["stereo_id"])
    assert first["product_species_id"] == second["product_species_id"]
    assert first["site_id"] == second["site_id"]
    assert first["regio_id"] == second["regio_id"] == "identity"
    assert first["step_ids"] != second["step_ids"]
    first_step = next(step for step in graph["steps"] if step["step_id"] == first["step_ids"][0])
    second_step = next(step for step in graph["steps"] if step["step_id"] == second["step_ids"][0])
    assert first_step["bond_changes"] == second_step["bond_changes"]
    assert first_step["reactants"] == second_step["reactants"]
    # The symmetric dipolarophile orientations collapse with recorded degeneracy.
    assert {path["degeneracy"] for path in graph["pathways"]} == {2}
    assert graph["coverage"]["matched_sites"] == 1

    # Determinism: identical input -> byte-identical payload.
    again = center.identify_center(copy.deepcopy(candidates), mode="predict")
    assert json.dumps(again, sort_keys=True) == json.dumps(graph, sort_keys=True)

    # Every step replays independently.
    species_by_id = {species["species_id"]: species for species in graph["species"]}
    for step in graph["steps"]:
        assert molecule.replay_step(species_by_id, step)["status"] == "pass"


# ---------------------------------------------------------------------------
# 4. PREDICT / EXPLAIN parity and endpoint mismatch
# ---------------------------------------------------------------------------


def test_predict_explain_parity_and_product_mismatch(rule_dir: Path) -> None:
    write_core_rule(rule_dir, core_content())
    predict_candidates = load("species_candidates_direct.json")
    predict = center.identify_center(predict_candidates, mode="predict")
    product_smiles = product_of(predict, predict["pathways"][0])["smiles"]

    explain_candidates = copy.deepcopy(predict_candidates)
    explain_candidates["mode"] = "explain"
    explain_candidates["observed"] = {"product_smiles": product_smiles}
    explain = center.identify_center(explain_candidates, mode="explain")

    assert explain["status"] == "READY"
    assert explain["core_graph_hash"] == predict["core_graph_hash"]
    assert len(explain["pathways"]) == len(predict["pathways"]) == 2
    assert all(
        path["evidence"]["match"] in ("exact", "connectivity") for path in explain["pathways"]
    )
    # The constructed product is stereo-undefined, so comparison is connectivity-only.
    assert {path["evidence"]["match"] for path in explain["pathways"]} == {"connectivity"}

    mismatch_candidates = copy.deepcopy(predict_candidates)
    mismatch_candidates["mode"] = "explain"
    mismatch_candidates["observed"] = {"product_smiles": "CCCC(=O)OC"}
    mismatch = center.identify_center(mismatch_candidates, mode="explain")

    assert mismatch["status"] == "REVIEW_REQUIRED"
    assert models.DIAG_PRODUCT_MISMATCH in diagnostic_codes(mismatch)
    assert len(mismatch["pathways"]) == 2
    assert {path["evidence"]["match"] for path in mismatch["pathways"]} == {"none"}


# ---------------------------------------------------------------------------
# 5. regio enumeration with an unsymmetric dipolarophile
# ---------------------------------------------------------------------------


def test_regio_enumeration_unsymmetric_dipolarophile(rule_dir: Path) -> None:
    write_core_rule(rule_dir, core_content())
    candidates = candidates_payload(
        [
            ("active_species", "C[N+]([O-])=Cc1ccccc1"),
            ("dipolarophile", "CC=C"),
        ]
    )
    graph = center.identify_center(candidates, mode="predict")
    models.validate_core_graph(graph)
    assert graph["status"] == "READY"
    products = {path["product_species_id"] for path in graph["pathways"]}
    assert len(products) == 2
    assert {path["regio_id"] for path in graph["pathways"]} == {"identity", "swapped"}
    assert len(graph["pathways"]) == 4
    for product_id in products:
        assert {
            path["stereo_id"]
            for path in graph["pathways"]
            if path["product_species_id"] == product_id
        } == {"re", "si"}
    # Regio-distinct products are different species.
    assert len({product_of(graph, path)["smiles"] for path in graph["pathways"]}) == 2


# ---------------------------------------------------------------------------
# 6. intramolecular site inside one species
# ---------------------------------------------------------------------------


def test_intramolecular_single_species_pathway(rule_dir: Path) -> None:
    write_core_rule(
        rule_dir,
        core_content(
            molecularity=[1],
            regio={"enumerate_orientations": False, "allowed_orientations": []},
        ),
    )
    candidates = candidates_payload([("active_species", "C[N+]([O-])=CCCC=C")])
    graph = center.identify_center(candidates, mode="predict")
    models.validate_core_graph(graph)
    assert graph["status"] == "READY"
    assert len(graph["pathways"]) == 2
    assert {path["stereo_id"] for path in graph["pathways"]} == {"re", "si"}
    product_id = graph["pathways"][0]["product_species_id"]
    assert {path["product_species_id"] for path in graph["pathways"]} == {product_id}
    assert all(len(step["reactants"]) == 1 for step in graph["steps"])
    product = next(
        species for species in graph["species"] if species["species_id"] == product_id
    )
    molecule.parse_smiles(product["smiles"])  # sanitised / parseable product

    species_by_id = {species["species_id"]: species for species in graph["species"]}
    for step in graph["steps"]:
        result = molecule.replay_step(species_by_id, step)
        assert result["status"] == "pass", result
        assert result["element_conservation"] is True


# ---------------------------------------------------------------------------
# 7. atom-renumbering / component-order invariance
# ---------------------------------------------------------------------------


def test_atom_renumbering_invariance(rule_dir: Path) -> None:
    write_core_rule(rule_dir, core_content())
    first = candidates_payload(
        [
            ("active_species", "C[N+]([O-])=Cc1ccccc1"),
            ("dipolarophile", "C=C"),
        ]
    )
    renumbered = candidates_payload(
        [
            ("active_species", "c1ccccc1C=[N+](C)[O-]"),
            ("dipolarophile", "C=C"),
        ]
    )
    reordered_components = candidates_payload(
        [
            ("dipolarophile", "C=C"),
            ("active_species", "C[N+]([O-])=Cc1ccccc1"),
        ]
    )
    baseline = center.identify_center(first, mode="predict")
    variant_graphs = []
    for variant in (renumbered, reordered_components):
        graph = center.identify_center(variant, mode="predict")
        variant_graphs.append(graph)
        assert graph["core_graph_hash"] == baseline["core_graph_hash"]
        assert graph["graph_id"] == baseline["graph_id"]
        assert [path["path_id"] for path in graph["pathways"]] == [
            path["path_id"] for path in baseline["pathways"]
        ]
        assert [step["step_id"] for step in graph["steps"]] == [
            step["step_id"] for step in baseline["steps"]
        ]

    # The change signature is renumbering invariant as well.
    baseline_species = [models.Species.from_dict(item) for item in first["candidates"]]
    renumbered_species = [models.Species.from_dict(item) for item in renumbered["candidates"]]
    nitrone = baseline_species[0]
    ethene = baseline_species[1]
    baseline_payloads = [item.to_dict() for item in baseline_species]
    renumbered_payloads = [item.to_dict() for item in renumbered_species]
    changes = [
        models.BondChange(
            op="form",
            a=models.atom_uid(nitrone.species_id, 2),
            b=models.atom_uid(ethene.species_id, 0),
            order=1.0,
        ).to_dict(),
        models.BondChange(
            op="form",
            a=models.atom_uid(nitrone.species_id, 3),
            b=models.atom_uid(ethene.species_id, 1),
            order=1.0,
        ).to_dict(),
    ]
    nitrone_2 = renumbered_species[0]
    ethene_2 = renumbered_species[1]
    changes_2 = [
        models.BondChange(
            op="form",
            a=models.atom_uid(nitrone_2.species_id, 2),
            b=models.atom_uid(ethene_2.species_id, 0),
            order=1.0,
        ).to_dict(),
        models.BondChange(
            op="form",
            a=models.atom_uid(nitrone_2.species_id, 3),
            b=models.atom_uid(ethene_2.species_id, 1),
            order=1.0,
        ).to_dict(),
    ]
    assert molecule.canonical_change_signature(
        baseline_payloads, changes
    ) == molecule.canonical_change_signature(renumbered_payloads, changes_2)

    # The full path signature (product identity + site/stereo + edits) is
    # likewise identical for the renumbered/component-reordered enumerations.
    def signature_of(graph: dict, index: int) -> str:
        by_id = {item["species_id"]: item for item in graph["species"]}
        step = graph["steps"][index]
        return molecule.path_signature(
            by_id,
            product_species_id=step["products"][0],
            bond_changes=step["bond_changes"],
            site_id=step["site_id"],
            stereo_id=step["stereo_id"],
        )

    assert signature_of(baseline, 0) == signature_of(variant_graphs[0], 0)
    assert signature_of(baseline, 0) == signature_of(variant_graphs[1], 0)


# ---------------------------------------------------------------------------
# 8. legacy projection and independent TS work orders
# ---------------------------------------------------------------------------


def test_projection_and_planning_keep_two_ts_jobs(rule_dir: Path) -> None:
    write_core_rule(rule_dir, core_content())
    graph = center.identify_center(load("species_candidates_direct.json"), mode="predict")
    legacy = compat.project_reaction_graph(graph)
    contracts.validate_reaction_graph(legacy)
    assert legacy["reaction_type"] == "[3+2]"
    assert len(legacy["pathways"]) == 2

    profile = planning.load_profile("L3")
    obligations = planning.plan_jobs(legacy, profile)
    ts_jobs = [item for item in obligations if item["job_type"] == "ts_opt"]
    assert len(ts_jobs) == 2
    assert len({item["job_key"] for item in ts_jobs}) == 2
    assert all(item["reaction_center_bonds"] for item in ts_jobs)
    # Every core path carries its own initial-guess scan.  The edge job is
    # config-driven: L3 defaults to the reverse SE-GSM ``path_scan`` while an
    # older run config keeps ``peb_scan``, so the invariant is one independent
    # edge work order per path, not one job-type spelling.
    edge_jobs = [
        item for item in obligations if item["job_type"] in {"peb_scan", "path_scan"}
    ]
    assert len(edge_jobs) == 2
    assert len({item["job_key"] for item in edge_jobs}) == 2


# ---------------------------------------------------------------------------
# 9. invalid rules are rejected, unmatched input is UNSUPPORTED
# ---------------------------------------------------------------------------


def test_schema_invalid_rule_is_rejected(rule_dir: Path) -> None:
    invalid = core_content()
    invalid.pop("applicability")
    document = rules.rule_document(
        rule_id="broken_rule", version="1.0.0", kind="core", family="nitrone_3_2", content=invalid
    )
    (rule_dir / "broken_rule.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": document["schema_version"],
                "rule_id": document["rule_id"],
                "version": document["version"],
                "kind": document["kind"],
                "family": document["family"],
                "description": "broken",
                "content": document["content"],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(contracts.ContractError):
        center.identify_center(load("species_candidates_direct.json"), mode="predict")


def test_bad_smarts_is_rejected(rule_dir: Path) -> None:
    write_core_rule(
        rule_dir,
        core_content(
            active_species={
                "role": "active_species",
                "smarts": "[O-][N+=C",
                "atom_labels": ["O", "N", "Calpha"],
            }
        ),
        rule_id="bad_smarts",
    )
    with pytest.raises(contracts.ContractError):
        center.identify_center(load("species_candidates_direct.json"), mode="predict")


def test_unmatched_input_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RPH_P_RULES_DIR", str(tmp_path / "missing_rules"))
    graph = center.identify_center(load("species_candidates_direct.json"), mode="predict")
    models.validate_core_graph(graph)
    assert graph["status"] == "UNSUPPORTED"
    assert models.DIAG_NO_COMPATIBLE_RULE in diagnostic_codes(graph)
    assert graph["pathways"] == []
