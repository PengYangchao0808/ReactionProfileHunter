"""Chemistry-review tests for the registered RPH-P Minimal V1.0 core rules.

This is the **chemistry review** of the two registered families, written
independently of Agent A's reaction-centre executor (``minimal/center.py`` is
absent from this worktree and must not be imported here).  The tests

1. load every registered core rule through the frozen loader
   (``rules.load_rule_dir`` / ``load_rule_document``) and validate it with
   ``models.validate_core_rule_document``;
2. pin rule versions and verify that the content hash is stable across reloads
   and changes when (and only when) the chemistry content changes;
3. re-construct the products *independently* with RDKit: the rule's SMARTS are
   matched, the rule's ``bond_formation`` / ``bond_order_changes`` /
   ``charge_changes`` are applied, the result is sanitised and compared with
   the frozen Wave-0 fixture product, a synthetic intramolecular golden and the
   17 furan-containing historical records of ``data/reaxys_cleaned.csv``;
4. assert SMARTS-negative counterexamples for both families;
5. verify the family/scope audit denominators (19 nitrone pairs + 20 candidate
   [4+3] records = 39) from the *local* evidence directory when it is present,
   and skip (never fail) when it is not - the private workbook itself is never
   required by this file.

Run:
    python -m pytest -q tests/test_rph_p_contract.py tests/test_rph_p_core_rules.py
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from rph_core.v5.mechanism.minimal import models, rules

REPO = Path(__file__).resolve().parents[1]
RULES_DIR = REPO / "rph_core" / "v5" / "mechanism" / "minimal" / "rules"
FIXTURES = Path(__file__).resolve().parent / "rph_p_fixtures"
LOCAL_EVIDENCE = REPO / ".v5_local" / "rph-p-minimal"
HISTORICAL_CSV = REPO / "data" / "reaxys_cleaned.csv"

NITRONE_RULE_ID = "nitrone_3_2_direct"
OXYALLYL_RULE_ID = "oxyallyl_4_3_furan"
FIXTURE_NITRONE_SMILES = "C[N+]([O-])=Cc1ccccc1"
FIXTURE_ALKENE_SMILES = "C=C"
FIXTURE_PRODUCT_SMILES = "CN1OCCC1c1ccccc1"
FIXTURE_PRODUCT_SPECIES_ID = "sp_90effaabd8e4"

#: First-batch golden answers (synthetic + one committed historical record).
#: Real workbook rows are deliberately absent: their row-level chemistry lives
#: only in ``.v5_local`` (gitignored) and is verified by the audit test.
GOLDEN_ANSWERS = (
    {
        "golden_id": "nitrone_direct_wave0_fixture",
        "rule_id": NITRONE_RULE_ID,
        "rule_version": "1.0.0",
        "reactant_smiles": [FIXTURE_NITRONE_SMILES, FIXTURE_ALKENE_SMILES],
        "expected_product_smiles": FIXTURE_PRODUCT_SMILES,
        "expected_new_sigma_bonds": 2,
        "expected_molecularity": 2,
        "stereo_allowance": "unspecified: re/si paths enumerated by the rule",
        "regio_allowance": "identity and swapped enumerated; ethene makes them degenerate",
        "source": "synthetic Wave-0 fixture tests/rph_p_fixtures/core_graph_direct_nitrone.json",
    },
    {
        "golden_id": "nitrone_intramolecular_synthetic_5_6_fused",
        "rule_id": NITRONE_RULE_ID,
        "rule_version": "1.0.0",
        "reactant_smiles": ["C[N+]([O-])=CCCCC=C"],
        "expected_product_smiles": "CN1OC2CCCC1C2",
        "expected_new_sigma_bonds": 2,
        "expected_molecularity": 1,
        "stereo_allowance": "unspecified: re/si paths enumerated by the rule",
        "regio_allowance": "identity (5,6-fused) and swapped (5,5-fused) are distinct regioisomers",
        "source": "synthetic intramolecular control (constructed for this chemistry review)",
    },
    {
        "golden_id": "oxyallyl_furan_record_01",
        "rule_id": OXYALLYL_RULE_ID,
        "rule_version": "0.9.0",
        "reactant_smiles": ["C=C=CN(CCCc1ccco1)C(=O)OC(C)(C)C"],
        "expected_product_smiles": (
            "CC(C)(C)OC(=O)N1CCC[C@@]23C=C[C@@H](CC(=O)[C@H]12)O3"
        ),
        "expected_new_sigma_bonds": 2,
        "expected_molecularity": 1,
        "stereo_allowance": "unspecified: re/si paths enumerated by the rule",
        "regio_allowance": "identity orientation is the recorded one; swapped is a kept competitor",
        "source": (
            "data/reaxys_cleaned.csv rx_id=1 (allenamide + furan, DMDO oxidation; "
            "activation transform is Agent B scope)"
        ),
    },
)


# ---------------------------------------------------------------------------
# loading / independent construction helpers (executor-free)
# ---------------------------------------------------------------------------


def load_core_rules() -> dict[str, dict]:
    return {document["rule_id"]: document for document in rules.load_rule_dir(RULES_DIR, kind="core")}


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def connectivity(smiles: str) -> str | None:
    """Canonical connectivity-only SMILES (stereochemistry removed)."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    Chem.RemoveStereochemistry(mol)
    return Chem.MolToSmiles(Chem.RemoveHs(mol))


def reactant_mol(active_smiles: str, dipolarophile_smiles: str | None = None) -> Chem.Mol:
    active = Chem.MolFromSmiles(active_smiles)
    assert active is not None, active_smiles
    if dipolarophile_smiles is None:
        return active
    dipolarophile = Chem.MolFromSmiles(dipolarophile_smiles)
    assert dipolarophile is not None, dipolarophile_smiles
    return Chem.CombineMols(active, dipolarophile)


def labelled_matches(mol: Chem.Mol, block: dict) -> list[dict[str, int]]:
    pattern = Chem.MolFromSmarts(block["smarts"])
    assert pattern is not None, block["smarts"]
    labels = [str(label) for label in block["atom_labels"]]
    return [
        {label: int(index) for label, index in zip(labels, match)}
        for match in mol.GetSubstructMatches(pattern)
    ]


def apply_core_rule(
    content: dict,
    active_smiles: str,
    dipolarophile_smiles: str | None = None,
    *,
    orientation: str = "identity",
) -> list[str]:
    """Apply one registered core rule and return sanitised product SMILES.

    This is an independent re-implementation of the frozen executor semantics,
    intentionally *not* imported from the executor package.
    """
    mol = reactant_mol(active_smiles, dipolarophile_smiles)
    active = content["active_species"]
    dipolarophile = content["dipolarophile"]
    bond_types = {
        1.0: Chem.BondType.SINGLE,
        2.0: Chem.BondType.DOUBLE,
        3.0: Chem.BondType.TRIPLE,
    }
    products: list[str] = []
    for active_match in labelled_matches(mol, active):
        for dipolarophile_match in labelled_matches(mol, dipolarophile):
            if set(active_match.values()) & set(dipolarophile_match.values()):
                continue
            mapping = {
                "active_species": dict(active_match),
                "dipolarophile": dict(dipolarophile_match),
            }
            if orientation == "swapped":
                swapped = []
                for item in content["bond_formation"]:
                    for reference in item["between"]:
                        side, label = reference.split(":")
                        if side == "dipolarophile" and label not in swapped:
                            swapped.append(label)
                assert len(swapped) == 2, swapped
                left, right = swapped
                mapping["dipolarophile"][left], mapping["dipolarophile"][right] = (
                    mapping["dipolarophile"][right],
                    mapping["dipolarophile"][left],
                )

            def resolve(reference: str) -> int:
                side, label = reference.split(":")
                return mapping[side][label]

            editable = Chem.RWMol(mol)
            try:
                for item in content["bond_formation"]:
                    first, second = (resolve(ref) for ref in item["between"])
                    editable.AddBond(first, second, Chem.BondType.SINGLE)
                for item in content["bond_order_changes"]:
                    first, second = (resolve(ref) for ref in item["between"])
                    editable.GetBondBetweenAtoms(first, second).SetBondType(
                        bond_types[float(item["order"])]
                    )
                for item in content["charge_changes"]:
                    editable.GetAtomWithIdx(resolve(item["atom"])).SetFormalCharge(int(item["to"]))
                # The frozen schema has no "aromatic -> Kekule" edit: for an
                # aromatic dipolarophile (furan) the executor must clear the
                # aromatic flags on every atom whose bonds it explicitly orders.
                touched: set[int] = set()
                for item in list(content["bond_formation"]) + list(content["bond_order_changes"]):
                    touched.update(resolve(reference) for reference in item["between"])
                for index in touched:
                    atom = editable.GetAtomWithIdx(index)
                    if atom.GetIsAromatic():
                        atom.SetIsAromatic(False)
                    for bond in atom.GetBonds():
                        bond.SetIsAromatic(False)
                product = editable.GetMol()
                Chem.SanitizeMol(product)
            except Exception:  # noqa: BLE001 - a non-constructible path is skipped
                continue
            products.append(Chem.MolToSmiles(product))
    # deterministic de-duplication of equivalent products
    unique: dict[str, str] = {}
    for smiles in products:
        unique.setdefault(connectivity(smiles) or smiles, smiles)
    return list(unique.values())


def new_sigma_bond_count(content: dict, active_smiles: str, dipolarophile_smiles: str | None, product_smiles: str) -> int:
    reactant = reactant_mol(active_smiles, dipolarophile_smiles)
    product = Chem.MolFromSmiles(product_smiles)
    assert product is not None
    return product.GetNumBonds() - reactant.GetNumBonds()


def make_oxyallyl(precursor_smiles: str) -> str:
    """Documented activation interface: allenamide -> charge-separated 2-oxyallyl.

    Allenamide C1=C2=C3-N is oxidised (DMDO) to the 2-oxyallyl
    ``[O-]C(=C)C+``: O is attached to the central carbon, C1=C2 stays double,
    C2-C3 becomes single and C3 carries the formal cation.  No registered
    ``kind: transform`` rule exists yet (Agent B scope), so the core-rule
    verification uses this explicitly documented form.
    """
    mol = Chem.MolFromSmiles(precursor_smiles)
    assert mol is not None, precursor_smiles
    matches = mol.GetSubstructMatches(Chem.MolFromSmarts("[CH2:1]=[C:2]=[CH:3][N:4]"))
    assert matches, f"not an allenamide: {precursor_smiles}"
    c1, c2, c3, _nitrogen = matches[0]
    editable = Chem.RWMol(mol)
    oxygen = editable.AddAtom(Chem.Atom(8))
    editable.GetAtomWithIdx(oxygen).SetFormalCharge(-1)
    editable.AddBond(oxygen, c2, Chem.BondType.SINGLE)
    editable.GetBondBetweenAtoms(c1, c2).SetBondType(Chem.BondType.DOUBLE)
    editable.GetBondBetweenAtoms(c2, c3).SetBondType(Chem.BondType.SINGLE)
    editable.GetAtomWithIdx(c3).SetFormalCharge(1)
    species = editable.GetMol()
    Chem.SanitizeMol(species)
    return Chem.MolToSmiles(species)


def historical_records() -> list[dict]:
    with HISTORICAL_CSV.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


# ---------------------------------------------------------------------------
# 1. rule envelopes, versions, schema validity, hashing
# ---------------------------------------------------------------------------


def test_registered_core_rules_load_and_validate() -> None:
    documents = rules.load_rule_dir(RULES_DIR, kind="core")
    by_id = {document["rule_id"]: document for document in documents}
    assert NITRONE_RULE_ID in by_id, sorted(by_id)
    assert OXYALLYL_RULE_ID in by_id, sorted(by_id)
    for document in documents:
        models.validate_core_rule_document(document)
        assert document["schema_version"] == models.SCHEMA_RULE
        assert document["kind"] == "core"
        assert document["content"]["reaction_type"] == document["family"]
        assert document["content"]["executor"] in models.CORE_EXECUTOR_FAMILIES
        assert document["content_hash"].startswith("sha256:")
    assert by_id[NITRONE_RULE_ID]["family"] == "nitrone_3_2"
    assert by_id[OXYALLYL_RULE_ID]["family"] == "oxyallyl_4_3"


def test_rule_versions_are_pinned_for_review() -> None:
    by_id = load_core_rules()
    assert by_id[NITRONE_RULE_ID]["version"] == "1.0.0"
    # oxyallyl is deliberately below 1.0.0: verified core step, provisional
    # activation interface (see applicability.description).
    assert by_id[OXYALLYL_RULE_ID]["version"] == "0.9.0"
    assert "PROVISIONAL" in by_id[OXYALLYL_RULE_ID]["content"]["applicability"]["description"]
    assert "VERIFIED CORE STEP" in by_id[OXYALLYL_RULE_ID]["content"]["applicability"]["description"]


def test_nitrone_rule_declares_intermolecular_and_intramolecular_scope() -> None:
    content = load_core_rules()[NITRONE_RULE_ID]["content"]
    assert content["molecularity"] == [1, 2]
    assert content["active_species"]["smarts"] == "[O-][N+]=C"
    assert content["active_species"]["atom_labels"] == ["O", "N", "Calpha"]
    assert content["dipolarophile"]["smarts"] == "C=C"
    assert len(content["bond_formation"]) == 2
    assert content["site"]["site_id"] == "nitrone_C=N+-O-"
    assert content["stereo"]["modes"] == ["re", "si"]
    assert content["stereo"]["product_stereo"] == "unspecified"
    assert content["regio"]["enumerate_orientations"] is True
    assert content["regio"]["allowed_orientations"] == []
    assert len(content["applicability"]["counterexamples"]) >= 8


def test_oxyallyl_rule_declares_intramolecular_furan_scope() -> None:
    content = load_core_rules()[OXYALLYL_RULE_ID]["content"]
    assert content["molecularity"] == [1]
    assert content["active_species"]["smarts"] == "[O-][C](=[CH0,CH1,CH2])[C+]"
    assert content["active_species"]["atom_labels"] == ["O", "Cx", "Ca", "Cb"]
    assert len(content["dipolarophile"]["atom_labels"]) == 5
    assert len(content["bond_formation"]) == 2
    furan_order_changes = [
        item for item in content["bond_order_changes"] if "dipolarophile" in item["between"][0]
    ]
    assert len(furan_order_changes) == 5
    assert content["stereo"]["modes"] == ["re", "si"]
    assert content["regio"]["enumerate_orientations"] is True
    assert len(content["applicability"]["counterexamples"]) >= 8


def test_rule_content_hash_is_stable_across_reload() -> None:
    first = rules.load_rule_document(RULES_DIR / "nitrone_3_2.yaml")
    second = rules.load_rule_document(RULES_DIR / "nitrone_3_2.yaml")
    assert first["content_hash"] == second["content_hash"]
    assert rules.rule_content_hash(first) == first["content_hash"]
    oxy_first = rules.load_rule_document(RULES_DIR / "oxyallyl_4_3.yaml")
    assert oxy_first["content_hash"] == rules.load_rule_document(RULES_DIR / "oxyallyl_4_3.yaml")["content_hash"]


def test_rule_content_hash_changes_only_with_chemistry(tmp_path: Path) -> None:
    source = (RULES_DIR / "nitrone_3_2.yaml").read_text(encoding="utf-8")
    original = rules.load_rule_document(RULES_DIR / "nitrone_3_2.yaml")

    changed = source.replace('smarts: "[O-][N+]=C"', 'smarts: "[O-][N+]=CC"')
    assert changed != source
    (tmp_path / "changed.yaml").write_text(changed, encoding="utf-8")
    assert rules.load_rule_document(tmp_path / "changed.yaml")["content_hash"] != original["content_hash"]

    annotated = source.replace(
        "Direct concerted 1,3-dipolar cycloaddition",
        "Direct concerted 1,3-dipolar cycloaddition (reviewed annotation)",
    )
    assert annotated != source
    (tmp_path / "annotated.yaml").write_text(annotated, encoding="utf-8")
    assert rules.load_rule_document(tmp_path / "annotated.yaml")["content_hash"] == original["content_hash"]


# ---------------------------------------------------------------------------
# 2. nitrone rule: independent construction vs the frozen Wave-0 fixture
# ---------------------------------------------------------------------------


def test_nitrone_rule_reconstructs_wave0_fixture_product() -> None:
    content = load_core_rules()[NITRONE_RULE_ID]["content"]
    candidates = load_fixture("species_candidates_direct.json")
    species = {item["role"]: item for item in candidates["candidates"]}
    nitrone = species["active_species"]["smiles"]
    alkene = species["dipolarophile"]["smiles"]
    assert nitrone == FIXTURE_NITRONE_SMILES
    assert alkene == FIXTURE_ALKENE_SMILES

    for orientation in ("identity", "swapped"):
        products = apply_core_rule(content, nitrone, alkene, orientation=orientation)
        assert len(products) == 1, (orientation, products)
        assert Chem.MolToSmiles(Chem.MolFromSmiles(products[0])) == FIXTURE_PRODUCT_SMILES
        assert connectivity(products[0]) == connectivity(FIXTURE_PRODUCT_SMILES)

    product = apply_core_rule(content, nitrone, alkene)[0]
    assert models.species_id_for(Chem.MolToSmiles(Chem.MolFromSmiles(product))) == FIXTURE_PRODUCT_SPECIES_ID
    assert rdMolDescriptors.CalcMolFormula(Chem.MolFromSmiles(product)) == "C10H13NO"
    assert Chem.GetFormalCharge(Chem.MolFromSmiles(product)) == 0


def test_nitrone_rule_matches_fixture_core_graph_contract() -> None:
    rule = load_core_rules()[NITRONE_RULE_ID]
    graph = load_fixture("core_graph_direct_nitrone.json")
    assert graph["reaction_type"] == "nitrone_3_2"
    assert graph["template_rule"] == rule["rule_id"]
    assert graph["rules"][0]["rule_id"] == rule["rule_id"]
    assert graph["rules"][0]["version"] == rule["version"]
    assert graph["rules"][0]["family"] == rule["family"]
    assert {path["stereo_id"] for path in graph["pathways"]} == {"re", "si"}
    assert len(graph["pathways"]) == 2
    for step in graph["steps"]:
        forming = [change for change in step["bond_changes"] if change["op"] == "form"]
        assert len(forming) == 2
        assert step["site_id"] == rule["content"]["site"]["site_id"]
        assert step["regio_id"] == "O-W"
    product = next(item for item in graph["species"] if item["role"] == "product")
    assert product["species_id"] == FIXTURE_PRODUCT_SPECIES_ID


def test_nitrone_rule_intramolecular_golden() -> None:
    content = load_core_rules()[NITRONE_RULE_ID]["content"]
    substrate = "C[N+]([O-])=CCCCC=C"
    identity = apply_core_rule(content, substrate, None, orientation="identity")
    swapped = apply_core_rule(content, substrate, None, orientation="swapped")
    assert identity == ["CN1OC2CCCC1C2"]
    assert swapped == ["CN1OCC2CCCC21"]
    product = Chem.MolFromSmiles(identity[0])
    assert rdMolDescriptors.CalcMolFormula(product) == "C7H13NO"
    assert sorted(len(ring) for ring in product.GetRingInfo().AtomRings()) == [5, 6]
    assert new_sigma_bond_count(content, substrate, None, identity[0]) == 2
    assert Chem.GetFormalCharge(product) == 0


def test_nitrone_rule_does_not_apply_to_counterexamples() -> None:
    content = load_core_rules()[NITRONE_RULE_ID]["content"]
    active = Chem.MolFromSmarts(content["active_species"]["smarts"])
    dipolarophile = Chem.MolFromSmarts(content["dipolarophile"]["smarts"])
    non_nitrones = {
        "imine N-benzylideneaniline": "c1ccccc1C=Nc1ccccc1",
        "acetaldoxime": "CC=NO",
        "trimethylamine N-oxide": "C[N+]([O-])(C)C",
        "nitroethane": "CC[N+]([O-])=O",
        "nitrile oxide": "C#[N+][O-]",
        "isoxazolidine product": FIXTURE_PRODUCT_SMILES,
        "isolated alkene": "C=C",
        "carbonyl ylide precursor (ketone)": "CC(C)=O",
    }
    for label, smiles in non_nitrones.items():
        mol = Chem.MolFromSmiles(smiles)
        assert mol is not None, f"{label}: {smiles}"
        assert not mol.HasSubstructMatch(active), f"{label} must not match the nitrone SMARTS"
    for label, smiles in {
        "alkyne dipolarophile": "C#C",
        "saturated ether": "C1CCOC1",
        "aromatic ring": "c1ccccc1",
    }.items():
        mol = Chem.MolFromSmiles(smiles)
        assert not mol.HasSubstructMatch(dipolarophile), f"{label} must not match C=C"


# ---------------------------------------------------------------------------
# 3. oxyallyl rule: independent construction vs the recorded [4+3] records
# ---------------------------------------------------------------------------


def test_oxyallyl_rule_reconstructs_all_historical_furan_records() -> None:
    content = load_core_rules()[OXYALLYL_RULE_ID]["content"]
    furan_pattern = Chem.MolFromSmarts(content["dipolarophile"]["smarts"])
    records = historical_records()
    assert len(records) == 20
    furan_records = 0
    diene_records = 0
    for record in records:
        precursor = Chem.MolFromSmiles(record["precursor_smiles"])
        assert precursor is not None
        if not precursor.HasSubstructMatch(furan_pattern):
            diene_records += 1
            # same oxyallyl family, but outside the furan dearomatisation sub-rule
            active_smiles = make_oxyallyl(record["precursor_smiles"])
            assert apply_core_rule(content, active_smiles) == []
            continue
        furan_records += 1
        assert record["reaction_type"] == "4+3"
        assert record["new_ring_size"] == "7"
        assert len(json.loads(record["mechanistic_forming_bonds"])) == 2
        active_smiles = make_oxyallyl(record["precursor_smiles"])
        products = apply_core_rule(content, active_smiles)
        expected = connectivity(record["product_smiles_main"])
        assert expected in {connectivity(item) for item in products}, record["rx_id"]
        matching = next(item for item in products if connectivity(item) == expected)
        assert rdMolDescriptors.CalcMolFormula(Chem.MolFromSmiles(matching)) == rdMolDescriptors.CalcMolFormula(
            Chem.MolFromSmiles(active_smiles)
        )
        assert new_sigma_bond_count(content, active_smiles, None, matching) == 2
    assert (furan_records, diene_records) == (17, 3)


def test_oxyallyl_rule_does_not_apply_outside_scope() -> None:
    content = load_core_rules()[OXYALLYL_RULE_ID]["content"]
    active = Chem.MolFromSmarts(content["active_species"]["smarts"])
    dipolarophile = Chem.MolFromSmarts(content["dipolarophile"]["smarts"])
    for label, smiles in {
        "nitrone": FIXTURE_NITRONE_SMILES,
        "unoxidised allenamide": "C=C=CN(C)C(=O)OC",
        "ketene": "O=C=C",
        "enone": "O=CC=C",
        "simple ketone": "CC(C)=O",
        "furan alone": "c1ccco1",
    }.items():
        mol = Chem.MolFromSmiles(smiles)
        assert mol is not None, f"{label}: {smiles}"
        assert not mol.HasSubstructMatch(active), f"{label} must not match the oxyallyl SMARTS"
    for label, smiles in {
        "simple alkene": "C=C",
        "benzene": "c1ccccc1",
        "pyrrole": "c1cc[nH]c1",
        "thiophene": "c1ccsc1",
        "benzofuran (fused)": "c1ccc2c(c1)cco2",
        "cyclohexene": "C1CC=CCC1",
    }.items():
        mol = Chem.MolFromSmiles(smiles)
        assert not mol.HasSubstructMatch(dipolarophile), f"{label} must not match the furan SMARTS"
    # A furan without an oxyallyl partner produces no cycloadduct.
    assert apply_core_rule(content, "c1ccco1") == []


# ---------------------------------------------------------------------------
# 4. golden answers (first batch)
# ---------------------------------------------------------------------------


def test_first_batch_golden_answers_reconstruct() -> None:
    documents = load_core_rules()
    assert len(GOLDEN_ANSWERS) >= 3
    for golden in GOLDEN_ANSWERS:
        rule = documents[golden["rule_id"]]
        assert golden["rule_version"] == rule["version"]
        content = rule["content"]
        if golden["rule_id"] == OXYALLYL_RULE_ID:
            active_smiles = make_oxyallyl(golden["reactant_smiles"][0])
            products = apply_core_rule(content, active_smiles)
        else:
            reactants = golden["reactant_smiles"]
            active_smiles = reactants[0]
            dipolarophile = reactants[1] if len(reactants) > 1 else None
            products = apply_core_rule(content, active_smiles, dipolarophile)
        expected = connectivity(golden["expected_product_smiles"])
        assert expected in {connectivity(item) for item in products}, golden["golden_id"]
        matching = next(item for item in products if connectivity(item) == expected)
        assert 2 == golden["expected_new_sigma_bonds"]
        if golden["rule_id"] == OXYALLYL_RULE_ID:
            assert new_sigma_bond_count(content, active_smiles, None, matching) == 2
        else:
            reactants = golden["reactant_smiles"]
            dipolarophile = reactants[1] if len(reactants) > 1 else None
            assert new_sigma_bond_count(content, active_smiles, dipolarophile, matching) == 2
        assert golden["stereo_allowance"].startswith("unspecified")
        assert golden["source"]


# ---------------------------------------------------------------------------
# 5. family / scope audit denominators (local evidence only; never requires the
#    private workbook to be present in git)
# ---------------------------------------------------------------------------


def test_family_scope_audit_denominators_and_classification() -> None:
    audit_path = LOCAL_EVIDENCE / "core_rule_family_audit.json"
    if not audit_path.exists():
        pytest.skip(
            "local chemistry-review audit absent (.v5_local/rph-p-minimal); "
            "the private workbook is never required by the committed tests"
        )
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["denominators"] == {
        "nitrone_target": 19,
        "oxyallyl_candidate_target": 20,
        "target_total": 39,
        "nitrone_pairs_reviewed": 19,
        "oxyallyl_records_reviewed": 20,
    }
    nitrone_records = audit["nitrone"]["records"]
    oxyallyl_records = audit["oxyallyl"]["records"]
    assert len(nitrone_records) == 19
    assert len(oxyallyl_records) == 20
    assert audit["nitrone"]["source_rows"] == 50
    assert audit["nitrone"]["distinct_pairs"] == 19
    assert audit["nitrone"]["dedupe_rule"]

    nitrone_classes = {"confirmed_reconstructed", "to_verify", "out_of_scope_needs_precursor"}
    for record in nitrone_records:
        assert record["classification"] in nitrone_classes
        assert record["reason"]
    assert len({record["pair_index"] for record in nitrone_records}) == 19
    assert audit["nitrone"]["classified_counts"] == {
        "confirmed_reconstructed": 11,
        "to_verify": 3,
        "out_of_scope_needs_precursor": 5,
    }
    for record in nitrone_records:
        if record["classification"] == "confirmed_reconstructed":
            assert record["reproduced"] is True
            assert record["expected_connectivity"] == record["reconstructed_connectivity"]

    oxyallyl_classes = {"confirmed", "out_of_scope_diene"}
    for record in oxyallyl_records:
        assert record["classification"] in oxyallyl_classes
        assert record["reason"]
    assert len({record["rx_id"] for record in oxyallyl_records}) == 20
    assert audit["oxyallyl"]["classified_counts"] == {"confirmed": 17, "out_of_scope_diene": 3}
    for record in oxyallyl_records:
        assert record["forming_bond_count"] == 2
        if record["classification"] == "confirmed":
            assert record["has_furan"] is True
            assert record["reproduced"] is True
        else:
            assert record["has_furan"] is False


def test_local_golden_set_matches_audit_confirmed_records() -> None:
    goldens_path = LOCAL_EVIDENCE / "core_rule_goldens_local.json"
    if not goldens_path.exists():
        pytest.skip("local golden set absent (.v5_local/rph-p-minimal)")
    goldens = json.loads(goldens_path.read_text(encoding="utf-8"))
    documents = load_core_rules()
    # Every reviewed pair/record is registered exactly once; the confirmed
    # subset is the golden answer set (11 nitrone, 17 oxyallyl).
    assert len(goldens["nitrone"]) == 19
    assert len(goldens["oxyallyl"]) == 20
    assert sum(1 for item in goldens["nitrone"] if item["is_golden"]) == 11
    assert sum(1 for item in goldens["oxyallyl"] if item["is_golden"]) == 17
    for golden in goldens["nitrone"]:
        assert golden["rule_id"] == NITRONE_RULE_ID
        assert golden["rule_version"] == documents[NITRONE_RULE_ID]["version"]
        assert golden["rule_content_hash"] == documents[NITRONE_RULE_ID]["content_hash"]
        assert golden["expected_new_sigma_bonds"] == 2
        assert golden["source"]["doi"]
        if golden["is_golden"]:
            assert golden["status"] == "confirmed_reconstructed"
        else:
            assert golden["status"] in {"to_verify", "out_of_scope_needs_precursor"}
    for golden in goldens["oxyallyl"]:
        assert golden["rule_id"] == OXYALLYL_RULE_ID
        assert golden["rule_version"] == documents[OXYALLYL_RULE_ID]["version"]
        assert golden["rule_content_hash"] == documents[OXYALLYL_RULE_ID]["content_hash"]
        assert golden["expected_new_sigma_bonds"] == 2
        if golden["is_golden"]:
            assert golden["status"] == "confirmed"
            assert golden["active_species_smiles"]
        else:
            assert golden["status"] == "out_of_scope_diene"


def test_rules_readme_documents_scope_and_contract_gaps() -> None:
    readme = RULES_DIR / "README.md"
    assert readme.exists()
    text = readme.read_text(encoding="utf-8")
    for needle in (
        NITRONE_RULE_ID,
        OXYALLYL_RULE_ID,
        "verified",
        "provisional",
        "contract gap",
        "17",
        "19",
        "39",
    ):
        assert needle in text.lower() or needle in text, needle
