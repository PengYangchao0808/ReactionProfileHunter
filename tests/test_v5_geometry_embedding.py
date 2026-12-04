"""Embedding fallback tests for the V5 geometry provider.

A fused polycyclic product whose ring nitrogen carries an explicit stereocentre
can be infeasible under RDKit's chirality enforcement (row_006: every ETKDG
variant failed).  The provider relaxes only that nitrogen tag and retries; the
carbon stereocentres stay enforced.  All fixtures are synthetic and no QC is
launched.
"""

from __future__ import annotations

from rdkit import Chem

from rph_core.v5.planning import geometry


def _amine_with_nitrogen_stereo() -> Chem.Mol:
    molecule = Chem.MolFromSmiles("C[C@H](O)CCN(C)C")
    assert molecule is not None
    nitrogen = next(atom for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 7)
    nitrogen.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
    return molecule


def test_relaxed_nitrogen_copy_clears_only_nitrogen_stereo() -> None:
    molecule = _amine_with_nitrogen_stereo()
    relaxed = geometry._relaxed_nitrogen_copy(molecule)
    assert relaxed is not None

    nitrogen = next(atom for atom in relaxed.GetAtoms() if atom.GetAtomicNum() == 7)
    carbon = next(
        atom
        for atom in relaxed.GetAtoms()
        if atom.GetAtomicNum() == 6 and atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
    )
    assert nitrogen.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED
    assert carbon.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED

    # The input molecule is not mutated.
    original_nitrogen = next(atom for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 7)
    assert original_nitrogen.GetChiralTag() == Chem.ChiralType.CHI_TETRAHEDRAL_CW


def test_relaxed_nitrogen_copy_returns_none_without_nitrogen_stereo() -> None:
    molecule = Chem.MolFromSmiles("C[C@H](O)CCN(C)C")
    assert molecule is not None
    assert geometry._relaxed_nitrogen_copy(molecule) is None


def test_embed_retries_with_relaxed_nitrogen(monkeypatch) -> None:
    molecule = _amine_with_nitrogen_stereo()
    calls = {"n": 0}

    def _fake_embed(mol: Chem.Mol, _params: object, *_args: object, **_kwargs: object) -> int:
        calls["n"] += 1
        if calls["n"] <= 2:
            return -1
        has_nitrogen_stereo = any(
            atom.GetAtomicNum() == 7 and atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
            for atom in mol.GetAtoms()
        )
        return -1 if has_nitrogen_stereo else 0

    monkeypatch.setattr("rdkit.Chem.AllChem.EmbedMolecule", _fake_embed)
    embedded = geometry._embed_molecule(molecule, seed=7)

    assert calls["n"] == 3
    nitrogen = next(atom for atom in embedded.GetAtoms() if atom.GetAtomicNum() == 7)
    assert nitrogen.GetChiralTag() == Chem.ChiralType.CHI_UNSPECIFIED
    carbon = next(
        atom
        for atom in embedded.GetAtoms()
        if atom.GetAtomicNum() == 6 and atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
    )
    assert carbon.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
