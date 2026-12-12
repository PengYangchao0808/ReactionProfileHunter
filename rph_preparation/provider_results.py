"""Translate external model results to Preparation proposals without loading a model.

Adapters require the exact model atom-number map for the submitted reactant
pool. The returned proposal still goes through ``preview_electron_flow``.
"""

from math import isfinite
import re

from rdkit import Chem

from rph_preparation.molecule import ChemistryError, molecule, normalize_edits


_ARROW = re.compile(
    r"Electron\(([1-9][0-9]*)(?:,\s*([1-9][0-9]*))?\)\s*->\s*"
    r"Electron\(([1-9][0-9]*)(?:,\s*([1-9][0-9]*))?\)"
)


def _state(graph, slots):
    if not isinstance(slots, dict) or not slots:
        raise ChemistryError("A provider input needs participant slots", "ATOM_MAP_INVALID")
    if any(not isinstance(slot, str) or not slot or not isinstance(sid, str) or sid not in graph["species"]
           for slot, sid in slots.items()):
        raise ChemistryError("A participant slot does not resolve to a species", "ATOM_MAP_INVALID")
    atoms = {}
    bonds = {}
    for slot, sid in sorted(slots.items()):
        species = graph["species"][sid]
        atoms.update(((slot, atom["atom_id"]), atom) for atom in species["atoms"])
        bonds.update((tuple(sorted((slot, i) for i in bond["atoms"])), bond["order"])
                     for bond in species["bonds"])
    return atoms, bonds


def mapped_provider_input(graph, participant_slots):
    """Return explicit-H SMILES and a model number → [slot, canonical atom ID] map.

    Consume a provider's verified updated map if its preprocessor renumbers
    atoms. Do not assume FlowER's beam-search input preserves these numbers.
    """
    atoms, _ = _state(graph, participant_slots)
    atom_map = {number: list(ref) for number, ref in enumerate(atoms, 1)}
    numbers = {tuple(ref): number for number, ref in atom_map.items()}
    parts = []
    for slot, sid in sorted(participant_slots.items()):
        component = molecule(graph["species"][sid]["smiles"])
        for atom in component.GetAtoms():
            atom.SetAtomMapNum(numbers[slot, atom.GetIdx()])
        parts.append(Chem.MolToSmiles(component, canonical=False, allHsExplicit=True))
    return {"smiles": ".".join(parts), "atom_map": atom_map}


def _bind(atom_map, atoms):
    if not isinstance(atom_map, dict):
        raise ChemistryError("Provider atom map must be a number-to-reference object", "ATOM_MAP_INVALID")
    bound = {}
    for number, ref in atom_map.items():
        if isinstance(number, str) and re.fullmatch(r"[1-9][0-9]*", number):
            number = int(number)
        if (type(number) is not int or number < 1 or number in bound
                or not isinstance(ref, (tuple, list)) or len(ref) != 2
                or not isinstance(ref[0], str) or type(ref[1]) is not int):
            raise ChemistryError("Invalid provider atom number or reference", "ATOM_MAP_INVALID")
        bound[number] = tuple(ref)
    if len(bound) != len(atoms) or set(bound.values()) != set(atoms):
        raise ChemistryError("Model atoms must bijectively cover the participant inventory", "ATOM_MAP_INVALID")
    return bound


def _net_edits(atoms, before_bonds, after_bonds, after_atoms):
    if sum(atom["formal_charge"] for atom in atoms.values()) != sum(q for q, _ in after_atoms.values()):
        raise ChemistryError("Provider result changes total charge", "STOICH_IMBALANCE")
    return normalize_edits({
        "bonds": [{"atoms": edge, "order": after_bonds.get(edge, 0)}
                  for edge in before_bonds.keys() | after_bonds.keys()
                  if before_bonds.get(edge, 0) != after_bonds.get(edge, 0)],
        "charges": [{"atom": ref, "charge": q} for ref, (q, _) in after_atoms.items()
                    if q != atoms[ref]["formal_charge"]],
        "radicals": [{"atom": ref, "electrons": radical} for ref, (_, radical) in after_atoms.items()
                     if radical != atoms[ref]["radical_electrons"]],
    })


def _product_state(smiles, bound, atoms):
    if not isinstance(smiles, str) or not smiles.strip():
        raise ChemistryError("Provider output needs a mapped product SMILES", "MODEL_OUTPUT_INVALID")
    product = molecule(smiles)
    numbers = [atom.GetAtomMapNum() for atom in product.GetAtoms()]
    if len(numbers) != len(bound) or set(numbers) != set(bound):
        raise ChemistryError("Product must keep every atom number, including hydrogens", "ATOM_MAP_INVALID")
    after_atoms = {}
    for atom in product.GetAtoms():
        ref = bound[atom.GetAtomMapNum()]
        if (atom.GetSymbol(), atom.GetIsotope()) != (atoms[ref]["element"], atoms[ref]["isotope"]):
            raise ChemistryError("Product changes the element or isotope of a mapped atom", "ATOM_MAP_INVALID")
        after_atoms[ref] = atom.GetFormalCharge(), atom.GetNumRadicalElectrons()
    if any(bond.GetBondType() not in (Chem.BondType.SINGLE, Chem.BondType.DOUBLE,
                                      Chem.BondType.TRIPLE, Chem.BondType.AROMATIC)
           for bond in product.GetBonds()):
        raise ChemistryError("Provider output contains an unsupported bond type", "UNSUPPORTED_CHEMISTRY")
    after_bonds = {
        tuple(sorted(bound[atom.GetAtomMapNum()] for atom in (bond.GetBeginAtom(), bond.GetEndAtom()))):
        bond.GetBondTypeAsDouble()
        for bond in product.GetBonds()
    }
    return after_bonds, after_atoms


def _proposal(graph, slots, provider, representation, edits, revision, checkpoint, marking, guided):
    if not all(isinstance(item, str) and item.strip() for item in (revision, checkpoint)):
        raise ChemistryError("Model revision and checkpoint ID are required", "MODEL_OUTPUT_INVALID")
    if type(guided) is not bool:
        raise ChemistryError("Observation guidance must be declared as a boolean", "MODEL_OUTPUT_INVALID")
    if not any(edits.values()):
        raise ChemistryError("Model stop output has no reaction edits", "MODEL_OUTPUT_NO_CHANGE")
    proposal = {
        "schema_version": "rph.electron_flow_proposal.v1",
        "starting_graph": graph["graph_id"],
        "source": provider,
        "model_revision": revision,
        "checkpoint_id": checkpoint,
        "representation": representation,
        "observation_guided": guided,
        "steps": [{"participant_slots": dict(slots), "net_edits": edits}],
    }
    if marking is not None:
        proposal["marking"] = dict(marking)
    return proposal


def normalize_bookkeeper_step(graph, participant_slots, atom_map, candidate, *,
                              model_revision, checkpoint_id, marking=None, observation_guided=False):
    """Translate one official ``predict_step.py --json-output`` candidate.

    Duplicate arrows are single-electron transfers and retain their multiplicity.
    Mapped product connectivity, charge and radicals independently constrain
    replay. Assignment of product stereochemistry and aromatic Lewis states
    requires evidence beyond these electronic outputs.
    """
    atoms, bonds = _state(graph, participant_slots)
    bound = _bind(atom_map, atoms)
    if not isinstance(candidate, dict) or not isinstance(candidate.get("arrows"), list):
        raise ChemistryError("Bookkeeper candidate needs an arrows array", "MODEL_OUTPUT_INVALID")

    def endpoint(first, second):
        numbers = sorted({int(value) for value in (first, second) if value is not None})
        try:
            return {"kind": "atom" if len(numbers) == 1 else "bond",
                    "atoms": sorted(list(bound[number]) for number in numbers)}
        except KeyError:
            raise ChemistryError("Bookkeeper arrow addresses an unmapped atom", "ATOM_MAP_INVALID") from None

    moves = []
    for raw in candidate["arrows"]:
        match = _ARROW.fullmatch(raw) if isinstance(raw, str) else None
        if match is None:
            raise ChemistryError("Invalid Bookkeeper electron-move notation", "MODEL_OUTPUT_INVALID")
        first, second, third, fourth = match.groups()
        moves.append({"source": endpoint(first, second), "target": endpoint(third, fourth), "electrons": 1})
    product = _product_state(candidate.get("mapped_smiles"), bound, atoms)
    edits = _net_edits(atoms, bonds, *product)
    if not moves and any(edits.values()):
        raise ChemistryError("Bookkeeper product changes without arrows", "MODEL_OUTPUT_INVALID")
    proposal = _proposal(graph, participant_slots, "bookkeeper", "native_moves", edits,
                         model_revision, checkpoint_id, marking, observation_guided)
    score = candidate.get("score")
    if (type(score) is float and isfinite(score)) or (type(score) is int and abs(score) < 2**53):
        proposal["model_score"] = score
    proposal["steps"][0]["moves"] = moves
    return proposal


def _matrix_state(matrix, bound, atoms):
    size = len(bound)
    if (set(bound) != set(range(1, size + 1)) or not isinstance(matrix, (tuple, list))
            or len(matrix) != size or any(not isinstance(row, (tuple, list)) or len(row) != size for row in matrix)):
        raise ChemistryError("FlowER matrix must be square and unpadded with labels 1..N", "MODEL_OUTPUT_INVALID")
    charges = {}
    bonds = {}
    periodic = Chem.GetPeriodicTable()
    for i, row in enumerate(matrix):
        lone = row[i]
        if type(lone) not in (int, float) or not isfinite(lone) or lone < 0 or lone % 2:
            raise ChemistryError("FlowER matrix has unsupported nonbonding occupancy", "UNSUPPORTED_CHEMISTRY")
        ref = bound[i + 1]
        total_order = 0
        for j, order in enumerate(row):
            if i == j:
                continue
            if type(order) not in (int, float) or order not in (0, 1, 1.5, 2, 3) or matrix[j][i] != order:
                raise ChemistryError("FlowER off-diagonal cells need symmetric bond orders", "MODEL_OUTPUT_INVALID")
            if j > i and order:
                bonds[tuple(sorted((ref, bound[j + 1])))] = order
            total_order += order
        charge = periodic.GetNOuterElecs(atoms[ref]["element"]) - total_order - lone
        if charge % 1:
            raise ChemistryError("FlowER matrix gives noninteger formal charge", "UNSUPPORTED_CHEMISTRY")
        charges[ref] = (int(charge), 0)
    return bonds, charges


def normalize_flower_matrix(graph, participant_slots, atom_map, reactant_matrix, product_matrix, *,
                            model_revision, checkpoint_id, marking=None, observation_guided=False):
    """Translate FlowER 2.0.0 rounded matrices using its get_BE_matrix convention.

    Pass unpadded arrays converted to ordinary lists. The diagonal counts
    nonbonding electrons and each off-diagonal entry is bond order. Accept
    only exact graph-compatible inputs and closed-shell integer occupancies,
    without deriving arrows or choosing a Kekulé form.
    """
    atoms, bonds = _state(graph, participant_slots)
    bound = _bind(atom_map, atoms)
    declared = (bonds, {ref: (atom["formal_charge"], atom["radical_electrons"]) for ref, atom in atoms.items()})
    if _matrix_state(reactant_matrix, bound, atoms) != declared:
        raise ChemistryError("FlowER input matrix disagrees with the declared atom map or Lewis state", "REPLAY_MISMATCH")
    edits = _net_edits(atoms, bonds, *_matrix_state(product_matrix, bound, atoms))
    return _proposal(graph, participant_slots, "flower", "net_edits_only", edits,
                     model_revision, checkpoint_id, marking, observation_guided)
