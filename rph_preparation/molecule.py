"""Canonical explicit-atom structures and deterministic net graph replay."""

from collections import Counter
from collections.abc import Mapping
from hashlib import sha256

from rdkit import Chem

from acp_chem_core.topology.species import unmapped_canonical_smiles
from acp_contracts import canonical_bytes


_BONDS = {1: Chem.BondType.SINGLE, 1.5: Chem.BondType.AROMATIC,
          2: Chem.BondType.DOUBLE, 3: Chem.BondType.TRIPLE}
_CHIRAL = {str(tag): tag for tag in (Chem.ChiralType.CHI_UNSPECIFIED,
                                     Chem.ChiralType.CHI_TETRAHEDRAL_CW,
                                     Chem.ChiralType.CHI_TETRAHEDRAL_CCW)}
_GEOMETRY = {Chem.BondStereo.STEREOZ: True, Chem.BondStereo.STEREOCIS: True,
             Chem.BondStereo.STEREOE: False, Chem.BondStereo.STEREOTRANS: False}


class ChemistryError(ValueError):
    def __init__(self, message, code="REPLAY_MISMATCH"):
        super().__init__(message)
        self.code = code


def molecule(smiles):
    params = Chem.SmilesParserParams()
    params.removeHs = False
    params.parseName = False
    parsed = Chem.MolFromSmiles(smiles, params)
    if parsed is None or not parsed.GetNumAtoms():
        raise ChemistryError(f"invalid SMILES {smiles!r}", "INVALID_STRUCTURE")
    if any(atom.GetAtomicNum() == 0 for atom in parsed.GetAtoms()):
        raise ChemistryError("wildcard atoms do not define an inventory", "UNSUPPORTED_CHEMISTRY")
    return Chem.AddHs(parsed)


def _identifier(prefix, value):
    return prefix + "_" + sha256(canonical_bytes(value)).hexdigest()


def _species(source, multiplicity=None):
    if len(Chem.GetMolFrags(source)) != 1:
        raise ChemistryError("prepare_species requires one connected molecule", "INVALID_STRUCTURE")
    if source.GetStereoGroups():
        raise ChemistryError("enhanced stereo groups need a separate identity policy", "UNSUPPORTED_CHEMISTRY")
    # Remove ordinary H only for identity serialization. Isotope, hydride, and
    # stereogenic H are retained by RDKit when their removal changes identity.
    unmapped = Chem.Mol(source)
    for atom in unmapped.GetAtoms():
        atom.SetAtomMapNum(0)
    smiles = unmapped_canonical_smiles(Chem.RemoveHs(unmapped))
    canonical = molecule(smiles)
    Chem.AssignStereochemistry(canonical, cleanIt=True, force=True)
    alignment = canonical.GetSubstructMatch(unmapped, useChirality=True)
    if len(alignment) != unmapped.GetNumAtoms() or len(alignment) != canonical.GetNumAtoms():
        raise ChemistryError("explicit atoms cannot be aligned to the canonical stereograph")
    charge = Chem.GetFormalCharge(canonical)
    radicals = sum(atom.GetNumRadicalElectrons() for atom in canonical.GetAtoms())
    electrons = sum(atom.GetAtomicNum() for atom in canonical.GetAtoms()) - charge
    if radicals > electrons or (electrons - radicals) % 2:
        raise ChemistryError("radicals are incompatible with the molecular electron count", "ELECTRON_COUNT_INVALID")
    if multiplicity is not None and (type(multiplicity) is not int or multiplicity < 1
                                     or multiplicity > electrons + 1
                                     or (electrons + multiplicity) % 2 != 1):
        raise ChemistryError("declared multiplicity has invalid electron parity", "ELECTRON_COUNT_INVALID")
    atoms = [
        {"atom_id": a.GetIdx(), "element": a.GetSymbol(), "isotope": a.GetIsotope(),
         "formal_charge": a.GetFormalCharge(), "radical_electrons": a.GetNumRadicalElectrons(),
         "chiral_tag": str(a.GetChiralTag()),
         "chiral_neighbors": list(_neighbors(a)) if a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED else []}
        for a in canonical.GetAtoms()
    ]
    if any(a["chiral_tag"] not in _CHIRAL for a in atoms):
        raise ChemistryError("non-tetrahedral stereochemistry is unsupported", "UNSUPPORTED_CHEMISTRY")
    bonds = []
    for bond in canonical.GetBonds():
        order = bond.GetBondTypeAsDouble()
        if bond.GetBondType() not in _BONDS.values():
            raise ChemistryError("bond type is outside the covalent rewrite model", "UNSUPPORTED_CHEMISTRY")
        first, second = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        stereo_atoms = list(bond.GetStereoAtoms())
        if first > second:
            first, second = second, first
            stereo_atoms.reverse()
        bonds.append({"atoms": [first, second], "order": int(order) if order.is_integer() else order,
                      "stereo": str(bond.GetStereo()), "stereo_atoms": stereo_atoms})
    # Strip stereochemistry, but retain isotope, charge, and aromaticity in
    # this index. RDKit's isomericSmiles=False would drop isotope as well.
    backbone = Chem.RemoveHs(canonical)
    Chem.RemoveStereochemistry(backbone)
    return {
        "species_id": _identifier("sp", [smiles, multiplicity]),
        "smiles": smiles,
        "connectivity_key": _identifier("conn", Chem.MolToSmiles(backbone)),
        "atoms": atoms,
        "bonds": sorted(bonds, key=lambda bond: bond["atoms"]),
        "charge": charge,
        "multiplicity": multiplicity,
        "spin_multiplicities": [multiplicity] if multiplicity is not None else list(range(radicals + 1, 0, -2)),
    }, alignment


def prepare_species_with_map(structure, policy=None):
    """Return the species and source explicit-atom index to canonical index."""
    if isinstance(structure, Mapping):
        smiles = structure.get("smiles")
        multiplicity = structure.get("multiplicity")
        declared_charge = structure.get("charge")
    else:
        smiles, multiplicity, declared_charge = structure, None, None
    if not isinstance(smiles, str) or not smiles.strip():
        raise ChemistryError("a nonempty SMILES is required", "INVALID_STRUCTURE")
    species, alignment = _species(molecule(smiles.strip()), multiplicity)
    if declared_charge is not None and (type(declared_charge) is not int or declared_charge != species["charge"]):
        raise ChemistryError("declared charge does not match the molecule", "STOICH_IMBALANCE")
    return species, alignment


def prepare_species(structure, policy=None):
    """Return one canonical species with every hydrogen represented as an atom."""
    return prepare_species_with_map(structure, policy)[0]


def normalize_edits(edits):
    """Return a canonical, strict net edit. Every label can be changed once."""
    if not isinstance(edits, Mapping):
        raise ChemistryError("edits must be an object")
    fields = {"bonds": ("atoms", "order"), "charges": ("atom", "charge"),
              "radicals": ("atom", "electrons"), "stereo": ("atom", "tag")}
    if edits.keys() - fields.keys():
        raise ChemistryError(f"unsupported edit fields: {sorted(edits.keys() - fields.keys())}",
                             "UNSUPPORTED_CHEMISTRY")
    result = {}
    for kind, (reference, value_field) in fields.items():
        rows = edits.get(kind, [])
        if not isinstance(rows, (list, tuple)):
            raise ChemistryError(f"{kind} must be a list")
        normalized = {}
        for row in rows:
            if not isinstance(row, Mapping) or set(row) != {reference, value_field}:
                raise ChemistryError(f"each {kind} edit requires {reference} and {value_field}")
            refs = row[reference] if kind == "bonds" else [row[reference]]
            if not isinstance(refs, (list, tuple)) or len(refs) != (2 if kind == "bonds" else 1):
                raise ChemistryError("incorrect number of atom references", "ATOM_MAP_INVALID")
            for ref in refs:
                if (not isinstance(ref, (list, tuple)) or len(ref) != 2 or not isinstance(ref[0], str)
                        or not ref[0] or type(ref[1]) is not int or ref[1] < 0):
                    raise ChemistryError("atom reference must be [slot, nonnegative index]", "ATOM_MAP_INVALID")
            refs = tuple(sorted(tuple(ref) for ref in refs))
            if len(set(refs)) != len(refs) or refs in normalized:
                raise ChemistryError(f"duplicate atom or target in {kind} edit", "ATOM_MAP_INVALID")
            value = row[value_field]
            if kind == "bonds":
                if type(value) not in (int, float) or value not in (0, *_BONDS):
                    raise ChemistryError("unsupported bond order", "UNSUPPORTED_CHEMISTRY")
                value = value if value == 1.5 else int(value)
            elif kind == "stereo":
                if not isinstance(value, str) or value not in _CHIRAL:
                    raise ChemistryError("unsupported tetrahedral tag", "STEREO_CONFLICT")
            elif type(value) is not int or not (-8 <= value <= 8) or (kind == "radicals" and value < 0):
                raise ChemistryError(f"invalid {value_field}", "ELECTRON_COUNT_INVALID")
            normalized[refs] = value
        result[kind] = [
            {reference: [list(ref) for ref in refs] if kind == "bonds" else list(refs[0]), value_field: value}
            for refs, value in sorted(normalized.items())
        ]
    return result


def _neighbors(atom):
    return tuple(neighbor.GetIdx() for neighbor in atom.GetNeighbors())


def odd_permutation(initial, final):
    permutation = [initial.index(index) for index in final]
    return sum(i > j for offset, i in enumerate(permutation) for j in permutation[offset + 1:]) % 2


def edited_molecule(species, inputs, edits):
    if not isinstance(inputs, Mapping) or not inputs:
        raise ChemistryError("inputs must address at least one species by slot", "ATOM_MAP_INVALID")
    if any(not isinstance(slot, str) or not slot or not isinstance(sp, str) or sp not in species
           for slot, sp in inputs.items()):
        raise ChemistryError("invalid input slot or species", "ATOM_MAP_INVALID")
    if not any(edits.values()):
        raise ChemistryError("an elementary rewrite must contain net edits")
    combined = Chem.Mol()
    indices = {}
    for slot, species_id in sorted(inputs.items()):
        component = molecule(species[species_id]["smiles"])
        offset = combined.GetNumAtoms()
        indices.update(((slot, a.GetIdx()), offset + a.GetIdx()) for a in component.GetAtoms())
        combined = Chem.CombineMols(combined, component)
    editable = Chem.RWMol(combined)

    def resolve(reference):
        try:
            return indices[tuple(reference)]
        except KeyError:
            raise ChemistryError(f"unknown atom reference {reference}", "ATOM_MAP_INVALID") from None

    for row in edits["bonds"]:
        first, second = map(resolve, row["atoms"])
        order = row["order"]
        bond = editable.GetBondBetweenAtoms(first, second)
        if (bond.GetBondTypeAsDouble() if bond else 0) == order:
            raise ChemistryError(f"bond edit does not change atoms {row['atoms']}")
        if order == 0:
            editable.RemoveBond(first, second)
        elif bond is None:
            editable.AddBond(first, second, _BONDS[order])
            editable.GetBondBetweenAtoms(first, second).SetIsAromatic(order == 1.5)
        else:
            bond.SetBondType(_BONDS[order])
            bond.SetIsAromatic(order == 1.5)
            bond.SetStereo(Chem.BondStereo.STEREONONE)
    for atom in editable.GetAtoms():
        atom.SetIsAromatic(any(bond.GetIsAromatic() for bond in atom.GetBonds()))

    specifications = {
        resolve(row["atom"]): _CHIRAL[row["tag"]] for row in edits["stereo"]
    }
    for before in combined.GetAtoms():
        after = editable.GetAtomWithIdx(before.GetIdx())
        if before.GetIdx() in specifications:
            after.SetChiralTag(specifications[before.GetIdx()])
        elif str(before.GetChiralTag()) != "CHI_UNSPECIFIED":
            old, new = _neighbors(before), _neighbors(after)
            if set(old) != set(new):
                raise ChemistryError("a changed stereocenter needs an explicit assignment", "STEREO_CONFLICT")
            if odd_permutation(old, new):
                after.InvertChirality()

    for kind, value, getter, setter in (
        ("charges", "charge", Chem.Atom.GetFormalCharge, Chem.Atom.SetFormalCharge),
        ("radicals", "electrons", Chem.Atom.GetNumRadicalElectrons, Chem.Atom.SetNumRadicalElectrons),
    ):
        for row in edits[kind]:
            atom = editable.GetAtomWithIdx(resolve(row["atom"]))
            if getter(atom) == row[value]:
                raise ChemistryError(f"{kind} edit does not change atom {row['atom']}")
            setter(atom, row[value])
    if Chem.GetFormalCharge(combined) != Chem.GetFormalCharge(editable):
        raise ChemistryError("charge edits change total charge", "STOICH_IMBALANCE")

    retained_geometry = []
    for bond in combined.GetBonds():
        if bond.GetStereo() not in _GEOMETRY:
            continue
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        updated = editable.GetBondBetweenAtoms(begin, end)
        if updated is not None and updated.GetBondType() == Chem.BondType.DOUBLE:
            if any(set(_neighbors(combined.GetAtomWithIdx(index))) != set(_neighbors(editable.GetAtomWithIdx(index)))
                   for index in (begin, end)):
                raise ChemistryError("edit changes a specified double-bond stereo neighborhood", "STEREO_CONFLICT")
            retained_geometry.append((bond, updated))
        else:
            # Remove slash directions attached only to the consumed double bond.
            for index in (begin, end):
                for attached in editable.GetAtomWithIdx(index).GetBonds():
                    if attached.GetBondDir() in (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDDOWNRIGHT):
                        attached.SetBondDir(Chem.BondDir.NONE)

    expected_radicals = [a.GetNumRadicalElectrons() for a in editable.GetAtoms()]
    for atom in editable.GetAtoms():
        atom.SetNoImplicit(True)
    try:
        Chem.SanitizeMol(editable)
        Chem.SetDoubleBondNeighborDirections(editable)
        Chem.AssignStereochemistry(editable, cleanIt=True, force=True)
    except (ValueError, RuntimeError) as exc:
        raise ChemistryError(f"valence or aromaticity cannot be validated: {exc}", "UNSUPPORTED_CHEMISTRY") from exc
    if expected_radicals != [a.GetNumRadicalElectrons() for a in editable.GetAtoms()]:
        raise ChemistryError("replay would create or remove undeclared radicals", "ELECTRON_COUNT_INVALID")
    for row in edits["bonds"]:
        bond = editable.GetBondBetweenAtoms(*map(resolve, row["atoms"]))
        if (bond.GetBondTypeAsDouble() if bond else 0) != row["order"]:
            raise ChemistryError("aromatic normalization changes a requested bond edit", "REPLAY_MISMATCH")
    for before, after in retained_geometry:
        target_relation = _GEOMETRY.get(after.GetStereo())
        old_refs = list(before.GetStereoAtoms())
        actual_refs = list(after.GetStereoAtoms())
        if before.GetBeginAtomIdx() != after.GetBeginAtomIdx():
            actual_refs.reverse()
        parity = sum(first != second for first, second in zip(old_refs, actual_refs)) % 2
        if target_relation is None or bool(_GEOMETRY[before.GetStereo()] ^ parity) != target_relation:
            raise ChemistryError("edit did not preserve mapped double-bond geometry", "STEREO_CONFLICT")
    for index, tag in specifications.items():
        if editable.GetAtomWithIdx(index).GetChiralTag() != tag:
            raise ChemistryError("requested tetrahedral assignment is incompatible with the graph", "STEREO_CONFLICT")
    return editable, indices


def replay(species, inputs, edits):
    """Replay edits and return product slots plus the complete atom bijection."""
    result, indices = edited_molecule(species, inputs, normalize_edits(edits))
    parts = []
    fragment_indices = []
    for fragment in Chem.GetMolFrags(result, asMols=True, fragsMolAtomMapping=fragment_indices):
        parts.append(_species(fragment))
    parts = sorted(zip(parts, fragment_indices), key=lambda item: (item[0][0]["species_id"], item[1]))
    outputs, targets = {}, {}
    for slot_index, ((product, alignment), source_indices) in enumerate(parts):
        slot = f"p{slot_index}"
        outputs[slot] = product
        targets.update((source, [slot, target]) for source, target in zip(source_indices, alignment))
    atom_map = [{"source": list(ref), "target": targets[index]} for ref, index in sorted(indices.items())]
    return outputs, atom_map
