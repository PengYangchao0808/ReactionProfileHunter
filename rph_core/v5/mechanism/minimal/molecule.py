"""RDKit helpers shared by every RPH-P Minimal tool.

The Wave-0 contract freezes the *identity conventions* here so that the
inspection/recovery, reaction-centre, compilation and audit workstreams all
build the same :class:`~rph_core.v5.mechanism.minimal.models.Species` payloads:

* ``Species.smiles`` is the RDKit **canonical isomeric SMILES**;
* ``atom_index == i`` labels the atom at position ``i`` of parsing that
  canonical SMILES (so input SMILES atom order never leaks into ``AtomUID``);
* ``species_id`` is derived from canonical SMILES + charge + multiplicity only;
* external atom-map numbers are 1-based and live in ``Species.atom_maps`` in the
  same canonical order (``None`` when a species is not projected).

The reaction-centre executor extends this module with matching/replay/product
construction; the functions frozen here must keep their signatures.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models


def parse_smiles(smiles: str) -> Chem.Mol:
    """Parse ``smiles``, raising :class:`ValueError` on failure."""

    text = str(smiles).strip()
    if not text:
        raise ValueError("empty SMILES")
    molecule = Chem.MolFromSmiles(text)
    if molecule is None:
        raise ValueError(f"RDKit could not parse SMILES {text!r}")
    return molecule


def canonical_smiles(smiles: str) -> str:
    """Return the canonical isomeric SMILES of ``smiles``."""

    return Chem.MolToSmiles(parse_smiles(smiles), isomericSmiles=True)


def strip_atom_maps(molecule: Chem.Mol) -> str:
    """Return the canonical isomeric SMILES with all atom maps erased."""

    editable = Chem.RWMol(molecule)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    plain = editable.GetMol()
    Chem.SanitizeMol(plain)
    return Chem.MolToSmiles(plain, isomericSmiles=True)


def molecule_formula(smiles: str) -> str:
    return rdMolDescriptors.CalcMolFormula(parse_smiles(smiles))


def formal_charge(smiles: str) -> int:
    return int(Chem.GetFormalCharge(parse_smiles(smiles)))


def is_stereo_defined(smiles: str) -> bool:
    molecule = parse_smiles(smiles)
    return Chem.MolToSmiles(molecule, isomericSmiles=True) != Chem.MolToSmiles(
        molecule, isomericSmiles=False
    )


def atom_count(smiles: str) -> int:
    return parse_smiles(smiles).GetNumAtoms()


def atom_counts(smiles: str) -> dict[str, int]:
    """Element counts including implicit hydrogens (Hill-independent)."""

    molecule = parse_smiles(smiles)
    counts: dict[str, int] = {}
    for atom in molecule.GetAtoms():
        symbol = atom.GetSymbol()
        if symbol == "H":
            continue
        counts[symbol] = counts.get(symbol, 0) + 1
    hydrogen = sum(atom.GetTotalNumHs() for atom in molecule.GetAtoms())
    if hydrogen:
        counts["H"] = counts.get("H", 0) + int(hydrogen)
    return counts


#: Sentinel for "the caller did not declare charge/multiplicity".  ``None`` is
#: an explicit declaration that the electronic state is unresolved (design
#: section 6.5), so the two cases must stay distinguishable.
_INFER_IDENTITY = object()


def _declared_identity_int(value: Any, *, label: str) -> int | None:
    """Parse one declared charge/multiplicity, keeping explicit ``None``."""

    if value is None:
        return None
    if isinstance(value, bool):
        raise contracts.ContractError(f"{label} must be an integer or null, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise contracts.ContractError(
            f"{label} must be an integer or null, got {value!r}"
        ) from exc


def build_species(
    smiles: str,
    role: str,
    *,
    declared_charge: int | None | object = _INFER_IDENTITY,
    declared_multiplicity: int | None | object = _INFER_IDENTITY,
    atom_maps: Iterable[int | None] | None = None,
    activation_mode: str = "DIRECT",
    precursor_ids: Iterable[str] = (),
    source_rows: Iterable[str] = (),
    extras: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a validated ``Species`` payload from a SMILES.

    ``atom_maps`` are the external 1-based map numbers in the species'
    canonical atom order; omit them for species outside the projected core.

    ``declared_charge``/``declared_multiplicity`` are the *declared* electronic
    state of the record.  Omitting them keeps the frozen legacy convention
    (formal charge from the structure, multiplicity 1).  Passing ``None`` means
    "not declared": the field stays ``None`` and the derived ``species_id``
    carries that null identity (design section 6.5, rule A4).  A non-null
    declared charge must agree with the SMILES' formal charge.
    """

    molecule = parse_smiles(smiles)
    canonical = Chem.MolToSmiles(molecule, isomericSmiles=True)
    structure_charge = int(Chem.GetFormalCharge(molecule))
    if declared_charge is _INFER_IDENTITY:
        charge: int | None = structure_charge
    else:
        charge = _declared_identity_int(
            declared_charge, label=f"build_species({canonical}).declared_charge"
        )
        if charge is not None and int(charge) != structure_charge:
            raise contracts.ContractError(
                f"build_species({canonical}): declared charge {charge} does not match "
                f"the structure formal charge {structure_charge}"
            )
    if declared_multiplicity is _INFER_IDENTITY:
        multiplicity: int | None = 1
    else:
        multiplicity = _declared_identity_int(
            declared_multiplicity, label=f"build_species({canonical}).declared_multiplicity"
        )
        if multiplicity is not None and int(multiplicity) < 1:
            raise contracts.ContractError(
                f"build_species({canonical}): declared multiplicity must be >= 1, "
                f"got {multiplicity}"
            )
    identity = {
        "smiles": canonical,
        "charge": charge,
        "multiplicity": multiplicity,
    }
    species_id = models.make_id("sp", identity)
    maps: list[int | None]
    if atom_maps is None:
        maps = [None] * molecule.GetNumAtoms()
    else:
        maps = [None if item is None else int(item) for item in atom_maps]
        if len(maps) != molecule.GetNumAtoms():
            raise contracts.ContractError(
                f"build_species({canonical}): {len(maps)} atom maps for "
                f"{molecule.GetNumAtoms()} atoms"
            )
    payload = {
        "species_id": species_id,
        "role": str(role),
        "smiles": canonical,
        "formula": rdMolDescriptors.CalcMolFormula(molecule),
        "charge": charge,
        "multiplicity": multiplicity,
        "stereo_defined": is_stereo_defined(canonical),
        "activation_mode": str(activation_mode),
        "atom_uids": [str(models.atom_uid(species_id, index)) for index in range(molecule.GetNumAtoms())],
        "atom_maps": maps,
        "precursor_ids": [str(item) for item in precursor_ids],
        "source_rows": [str(item) for item in source_rows],
        "extras": dict(extras or {}),
    }
    models.validate_species(payload, label=f"species {canonical}")
    return payload


def species_mol(species: Mapping[str, Any]) -> Chem.Mol:
    """Return a copy of the species molecule with external atom maps applied."""

    molecule = parse_smiles(str(species["smiles"]))
    atom_maps = list(species.get("atom_maps") or [])
    if not atom_maps:
        return molecule
    if len(atom_maps) != molecule.GetNumAtoms():
        raise contracts.ContractError(
            f"species {species.get('species_id')!r}: atom_maps length mismatch"
        )
    if any(map_number is not None for map_number in atom_maps):
        for atom, map_number in zip(molecule.GetAtoms(), atom_maps, strict=True):
            if map_number is not None:
                atom.SetAtomMapNum(int(map_number))
    return molecule


def mapped_smiles(species: Mapping[str, Any]) -> str | None:
    """Mapped canonical SMILES for a species with complete external maps."""

    atom_maps = list(species.get("atom_maps") or [])
    if not atom_maps or any(item is None for item in atom_maps):
        return None
    return Chem.MolToSmiles(species_mol(species), isomericSmiles=True)


def species_element_counts(species: Mapping[str, Any]) -> dict[str, int]:
    return atom_counts(str(species["smiles"]))


def _mol_element_counts(molecule: Chem.Mol) -> dict[str, int]:
    """Element counts (heavy atoms + implicit/explicit hydrogens) of a mol."""

    counts: dict[str, int] = {}
    for atom in molecule.GetAtoms():
        symbol = atom.GetSymbol()
        if symbol == "H":
            continue
        counts[symbol] = counts.get(symbol, 0) + 1
    hydrogen = sum(int(atom.GetTotalNumHs()) for atom in molecule.GetAtoms())
    if hydrogen:
        counts["H"] = counts.get("H", 0) + hydrogen
    return counts


def _species_sequence(reactant_species: Any) -> list[Mapping[str, Any]]:
    """Coerce one species or a sequence of species to a non-empty list."""

    if isinstance(reactant_species, Mapping):
        return [reactant_species]
    if isinstance(reactant_species, (str, bytes)):
        raise contracts.ContractError(
            "reactant_species must be a species mapping or a sequence of species mappings"
        )
    try:
        items = list(reactant_species or [])
    except TypeError:
        raise contracts.ContractError(
            "reactant_species must be a species mapping or a sequence of species mappings"
        ) from None
    if not items:
        raise contracts.ContractError("at least one reactant species is required")
    species: list[Mapping[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise contracts.ContractError(f"reactant_species[{index}] is not a species mapping")
        species.append(item)
    return species


def assign_external_maps(
    species: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    start: int = 1,
) -> list[int] | list[list[int]]:
    """Assign 1-based external atom-map numbers over species in the given order.

    A single species mapping returns a flat list; a sequence returns one list
    per species.  Numbers are allocated consecutively in the species' canonical
    SMILES parse order, so the result is invariant to input atom renumbering.
    """

    single = isinstance(species, Mapping)
    species_list = [species] if single else _species_sequence(species)
    counter = int(start)
    assigned: list[list[int]] = []
    for item in species_list:
        heavy = atom_count(str(item["smiles"]))
        numbers = list(range(counter, counter + heavy))
        counter += heavy
        assigned.append(numbers)
    return assigned[0] if single else assigned


def _with_complete_maps(
    species_list: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return copies of ``species_list`` with globally unique, complete atom maps."""

    complete = True
    seen: set[int] = set()
    for species in species_list:
        atom_maps = list(species.get("atom_maps") or [])
        if len(atom_maps) != atom_count(str(species["smiles"])):
            complete = False
            break
        if any(item is None for item in atom_maps):
            complete = False
            break
        for item in atom_maps:
            number = int(item)
            if number in seen:
                complete = False
                break
            seen.add(number)
        if not complete:
            break
    if complete:
        return [dict(item) for item in species_list]
    assigned = assign_external_maps(list(species_list), start=1)
    copies: list[dict[str, Any]] = []
    for species, numbers in zip(species_list, assigned, strict=True):
        copy = dict(species)
        copy["atom_maps"] = list(numbers)
        copies.append(copy)
    return copies


def match_smarts(molecule: Chem.Mol, smarts: str) -> list[tuple[int, ...]]:
    """Return unique SMARTS matches as sorted atom-index tuples.

    ``uniquify=True`` drops matches that only differ by an automorphism of the
    query pattern (e.g. the two directions of ``C=C``); the returned order is
    sorted so enumeration is deterministic.
    """

    text = str(smarts).strip()
    if not text:
        raise contracts.ContractError("SMARTS pattern must be a non-empty string")
    pattern = Chem.MolFromSmarts(text)
    if pattern is None:
        raise contracts.ContractError(f"invalid SMARTS pattern {text!r}")
    try:
        matches = molecule.GetSubstructMatches(pattern, uniquify=True)
    except Exception as exc:  # pragma: no cover - defensive
        raise contracts.ContractError(f"SMARTS matching failed for {text!r}: {exc}") from exc
    return [tuple(int(index) for index in match) for match in sorted(matches)]


class _ReactantAssembly:
    """Index bookkeeping for a set of reactant species laid out in one mol."""

    __slots__ = ("combined", "offsets", "atom_counts", "id_positions", "map_numbers", "species_ids")

    def __init__(self, combined: Chem.RWMol) -> None:
        self.combined = combined
        self.offsets: list[int] = []
        self.atom_counts: list[int] = []
        self.id_positions: dict[str, int] = {}
        self.map_numbers: dict[int, int] = {}
        self.species_ids: list[str] = []


def _assemble_reactants(species_list: Sequence[Mapping[str, Any]]) -> _ReactantAssembly:
    combined = Chem.RWMol()
    assembly = _ReactantAssembly(combined)
    for position, species in enumerate(species_list):
        species_id = str(species.get("species_id") or "").strip()
        if not species_id:
            raise contracts.ContractError(f"reactant_species[{position}] has no species_id")
        if species_id in assembly.id_positions:
            raise contracts.ContractError(f"duplicate reactant species_id {species_id!r}")
        assembly.id_positions[species_id] = position
        assembly.species_ids.append(species_id)
        molecule_obj = species_mol(species)
        offset = combined.GetNumAtoms()
        assembly.offsets.append(offset)
        assembly.atom_counts.append(molecule_obj.GetNumAtoms())
        for atom in molecule_obj.GetAtoms():
            new_atom = Chem.Atom(atom)
            new_atom.SetAtomMapNum(int(atom.GetAtomMapNum()))
            new_atom.SetChiralTag(atom.GetChiralTag())
            new_atom.SetIsAromatic(atom.GetIsAromatic())
            new_atom.SetNumExplicitHs(atom.GetNumExplicitHs())
            new_atom.SetNoImplicit(atom.GetNoImplicit())
            index = combined.AddAtom(new_atom)
            map_number = int(new_atom.GetAtomMapNum())
            if map_number:
                if map_number in assembly.map_numbers:
                    raise contracts.ContractError(
                        f"duplicate external atom-map number {map_number} across reactants"
                    )
                assembly.map_numbers[map_number] = index
        for bond in molecule_obj.GetBonds():
            left = offset + bond.GetBeginAtomIdx()
            right = offset + bond.GetEndAtomIdx()
            combined.AddBond(left, right, bond.GetBondType())
            if bond.GetIsAromatic():
                combined.GetBondBetweenAtoms(left, right).SetIsAromatic(True)
    combined.UpdatePropertyCache(strict=False)
    return assembly


def _resolve_endpoint(assembly: _ReactantAssembly, value: Any, *, label: str) -> int:
    """Resolve an atom reference (AtomUID string or external map number) to a mol index."""

    if isinstance(value, bool) or value is None:
        raise contracts.ContractError(f"{label}: invalid atom reference {value!r}")
    if isinstance(value, int):
        if value not in assembly.map_numbers:
            raise contracts.ContractError(f"{label}: unknown external atom-map number {value}")
        return assembly.map_numbers[value]
    text = str(value).strip()
    if not text:
        raise contracts.ContractError(f"{label}: empty atom reference")
    if text.lstrip("-").isdigit():
        number = int(text)
        if number not in assembly.map_numbers:
            raise contracts.ContractError(f"{label}: unknown external atom-map number {number}")
        return assembly.map_numbers[number]
    if ":" not in text:
        raise contracts.ContractError(
            f"{label}: atom reference {value!r} must be '<species_id>:<atom_index>' "
            "or an external atom-map number"
        )
    uid = models.AtomUID.parse(text)
    position = assembly.id_positions.get(uid.species_id)
    if position is None:
        raise contracts.ContractError(
            f"{label}: atom reference {value!r} names a species that is not a declared reactant"
        )
    if not 0 <= uid.atom_index < assembly.atom_counts[position]:
        raise contracts.ContractError(
            f"{label}: atom index {uid.atom_index} is outside species {uid.species_id!r}"
        )
    return assembly.offsets[position] + uid.atom_index


def _bond_type_for_order(order: float) -> Chem.BondType:
    value = float(order)
    for candidate, bond_type in (
        (1.0, Chem.BondType.SINGLE),
        (1.5, Chem.BondType.AROMATIC),
        (2.0, Chem.BondType.DOUBLE),
        (3.0, Chem.BondType.TRIPLE),
    ):
        if abs(value - candidate) < 1e-6:
            return bond_type
    raise contracts.ContractError(f"unsupported bond order {order!r}; expected 1.0, 1.5, 2.0 or 3.0")


def _normalize_bond_changes(
    assembly: _ReactantAssembly, bond_changes: Iterable[Any]
) -> list[tuple[str, int, int, float]]:
    edits: list[tuple[str, int, int, float]] = []
    for index, change in enumerate(bond_changes or ()):
        label = f"bond change[{index}]"
        if isinstance(change, models.BondChange):
            op = change.op
            left_ref: Any = change.a
            right_ref: Any = change.b
            order = float(change.order)
        elif isinstance(change, Mapping):
            op = str(change.get("op") or "").strip()
            left_ref = change.get("a")
            right_ref = change.get("b")
            raw_order = change.get("order")
            order = 1.0 if raw_order is None else float(raw_order)
        else:
            raise contracts.ContractError(f"{label}: unsupported bond-change payload {change!r}")
        if op not in ("form", "break", "change_order"):
            raise contracts.ContractError(f"{label}: unknown op {op!r}")
        left = _resolve_endpoint(assembly, left_ref, label=f"{label}.a")
        right = _resolve_endpoint(assembly, right_ref, label=f"{label}.b")
        if left == right:
            raise contracts.ContractError(f"{label}: endpoints must differ")
        if op == "form":
            _bond_type_for_order(order if order else 1.0)
        edits.append((op, left, right, order))
    return edits


def _normalize_charge_changes(
    assembly: _ReactantAssembly, charge_changes: Iterable[Any]
) -> list[tuple[int, int]]:
    edits: list[tuple[int, int]] = []
    for index, change in enumerate(charge_changes or ()):
        label = f"charge change[{index}]"
        if isinstance(change, Mapping):
            atom_ref = change.get("atom")
            if "to" not in change:
                raise contracts.ContractError(f"{label}: missing 'to' charge")
            target = int(change["to"])
        elif isinstance(change, (tuple, list)) and len(change) == 2:
            atom_ref, target = change[0], int(change[1])
        else:
            raise contracts.ContractError(f"{label}: unsupported charge-change payload {change!r}")
        index_in_mol = _resolve_endpoint(assembly, atom_ref, label=f"{label}.atom")
        edits.append((index_in_mol, target))
    return edits


def _apply_bond_edits(
    molecule_obj: Chem.Mol, edits: Sequence[tuple[str, int, int, float]]
) -> Chem.Mol:
    editable = Chem.RWMol(molecule_obj)
    for op, left, right, order in edits:
        bond = editable.GetBondBetweenAtoms(left, right)
        if op == "form":
            if bond is not None:
                raise contracts.ContractError(
                    f"cannot form bond between atoms {left} and {right}: it already exists"
                )
            editable.AddBond(left, right, _bond_type_for_order(order if order else 1.0))
            editable.GetBondBetweenAtoms(left, right).SetIsAromatic(False)
        elif op == "break":
            if bond is None:
                raise contracts.ContractError(
                    f"cannot break bond between atoms {left} and {right}: it does not exist"
                )
            editable.RemoveBond(left, right)
        else:  # change_order
            if bond is None:
                raise contracts.ContractError(
                    f"cannot change the order of a missing bond between atoms {left} and {right}"
                )
            bond.SetBondType(_bond_type_for_order(order))
            bond.SetIsAromatic(False)
    return editable.GetMol()


def _apply_charge_edits(molecule_obj: Chem.Mol, edits: Sequence[tuple[int, int]]) -> None:
    for index, target in edits:
        molecule_obj.GetAtomWithIdx(index).SetFormalCharge(int(target))


def _kekulized_copy(molecule_obj: Chem.Mol) -> Chem.Mol | None:
    copy = Chem.Mol(molecule_obj)
    try:
        Chem.Kekulize(copy, clearAromaticFlags=True)
    except Exception:  # pragma: no cover - defensive
        return None
    return copy


def _repair_formal_charges(
    molecule_obj: Chem.Mol, original_hydrogens: Sequence[int]
) -> list[tuple[int, int, int]]:
    """Reconcile formal charges with the edited bond graph (valence inference).

    A core step cannot currently carry charge changes (``BondChange`` only knows
    form/break/change_order), so replay infers the smallest charge set that keeps
    every atom's valence and hydrogen count consistent with the reactant atom it
    came from.  Returns ``(atom_index, previous_charge, new_charge)`` changes.
    """

    table = Chem.GetPeriodicTable()
    changes: list[tuple[int, int, int]] = []
    for atom in molecule_obj.GetAtoms():
        atom.UpdatePropertyCache(strict=False)
        try:
            explicit_valence = float(atom.GetValence(Chem.ValenceType.EXPLICIT))
        except AttributeError:  # pragma: no cover - older RDKit
            explicit_valence = float(atom.GetExplicitValence())
        hydrogen = int(original_hydrogens[atom.GetIdx()])
        neutral_valences = [int(value) for value in table.GetValenceList(atom.GetAtomicNum())]
        current = int(atom.GetFormalCharge())
        chosen: int | None = None
        seen: set[int] = set()
        for candidate in (current, 0, 1, -1, 2, -2):
            if candidate in seen:
                continue
            seen.add(candidate)
            allowed = {
                neutral + candidate
                for neutral in neutral_valences
                if neutral + candidate >= 0
            }
            if int(round(explicit_valence + hydrogen)) in allowed:
                chosen = candidate
                break
        if chosen is None:
            continue
        if chosen != current:
            atom.SetFormalCharge(chosen)
            changes.append((atom.GetIdx(), current, chosen))
    molecule_obj.UpdatePropertyCache(strict=False)
    return changes


def apply_bond_changes(
    reactant_species: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    bond_changes: Iterable[Any],
    *,
    charge_changes: Iterable[Any] = (),
) -> Chem.Mol:
    """Copy the reactant mol(s) with external maps and apply bond/charge edits.

    Edits are applied in the documented executor order: ``bond_changes`` first,
    then ``charge_changes``, then RDKit sanitisation.  Inconsistencies (forming
    an existing bond, breaking a missing bond, unknown references, a product
    that does not sanitise) raise :class:`~rph_core.v5.contracts.ContractError`.
    Aromatically flagged reactants are retried in Kekule form so that
    dearomatising edits can sanitise.
    """

    species_list = _with_complete_maps(_species_sequence(reactant_species))
    assembly = _assemble_reactants(species_list)
    edits = _normalize_bond_changes(assembly, bond_changes)
    charge_edits = _normalize_charge_changes(assembly, charge_changes)
    combined = assembly.combined

    def build(base: Chem.Mol) -> Chem.Mol:
        molecule_obj = _apply_bond_edits(base, edits)
        _apply_charge_edits(molecule_obj, charge_edits)
        try:
            Chem.SanitizeMol(molecule_obj)
        except Exception as exc:
            raise contracts.ContractError(
                f"bond changes do not produce a sanitizable molecule: {exc}"
            ) from exc
        return molecule_obj

    try:
        return build(Chem.Mol(combined))
    except contracts.ContractError as first_error:
        kekulized = _kekulized_copy(combined)
        if kekulized is None:
            raise first_error
        try:
            return build(kekulized)
        except contracts.ContractError:
            raise first_error from None


def align_atom_maps(mapped_mol: Chem.Mol, smiles: str) -> list[int]:
    """Align a mapped product mol to the parse order of its canonical SMILES.

    Returns the external 1-based map numbers in the canonical SMILES order.
    """

    query_maps = [int(atom.GetAtomMapNum()) for atom in mapped_mol.GetAtoms()]
    if any(number <= 0 for number in query_maps):
        raise contracts.ContractError(
            "cannot align atom maps: the product molecule carries incomplete external maps"
        )
    plain = Chem.Mol(mapped_mol)
    for atom in plain.GetAtoms():
        atom.SetAtomMapNum(0)
    Chem.SanitizeMol(plain)
    canonical = Chem.MolToSmiles(plain, isomericSmiles=True)
    target = parse_smiles(smiles)
    if target.GetNumAtoms() != mapped_mol.GetNumAtoms():
        raise contracts.ContractError(
            f"cannot align atom maps: {target.GetNumAtoms()} product atoms for "
            f"{mapped_mol.GetNumAtoms()} mapped atoms"
        )
    matches: list[tuple[int, ...]] = []
    for use_chirality in (True, False):
        matches = list(
            target.GetSubstructMatches(Chem.Mol(mapped_mol), uniquify=False, useChirality=use_chirality)
        )
        if matches:
            break
    if not matches:
        raise contracts.ContractError(
            f"cannot align atom maps: no graph isomorphism between the product and {canonical!r}"
        )
    aligned = [0] * target.GetNumAtoms()
    for query_index, target_index in enumerate(matches[0]):
        aligned[target_index] = query_maps[query_index]
    if any(number <= 0 for number in aligned) or len(set(aligned)) != len(aligned):
        raise contracts.ContractError("cannot align atom maps: the mapping is not bijective")
    return aligned


def product_from_changes(
    reactant_species: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    bond_changes: Iterable[Any],
    *,
    charge_changes: Iterable[Any] = (),
    repair_charges: bool | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Build the product species payload from bond (and optional charge) edits.

    Returns ``(product_payload, issues)``.  ``product_payload`` is ``None`` when
    the edited graph cannot be sanitisied; ``issues`` are frozen
    :func:`~rph_core.v5.mechanism.minimal.models.diagnostic` payloads.

    ``repair_charges`` controls the replay fallback used when the step does not
    carry charge changes: ``None`` (default) infers the minimal formal-charge
    set from the edited valences, ``True`` forces that inference, ``False``
    treats the declared charges as authoritative (the executor path).
    """

    species_list = _with_complete_maps(_species_sequence(reactant_species))
    assembly = _assemble_reactants(species_list)
    edits = _normalize_bond_changes(assembly, bond_changes)
    charge_edits = _normalize_charge_changes(assembly, charge_changes)
    combined = assembly.combined
    issues: list[dict[str, Any]] = []

    reactant_charge = int(sum(atom.GetFormalCharge() for atom in combined.GetAtoms()))
    expected_charge = reactant_charge
    for index, target in charge_edits:
        expected_charge += int(target) - int(combined.GetAtomWithIdx(index).GetFormalCharge())
    original_hydrogens = [int(atom.GetTotalNumHs()) for atom in combined.GetAtoms()]
    reactant_counts: dict[str, int] = {}
    for species in species_list:
        for symbol, count in species_element_counts(species).items():
            reactant_counts[symbol] = reactant_counts.get(symbol, 0) + int(count)

    allow_repair = (not tuple(charge_edits)) if repair_charges is None else bool(repair_charges)

    product_mol: Chem.Mol | None = None
    last_error: Exception | None = None
    repaired: list[tuple[int, int, int]] = []
    for base in (Chem.Mol(combined), _kekulized_copy(combined)):
        if base is None:
            continue
        molecule_obj = _apply_bond_edits(base, edits)
        _apply_charge_edits(molecule_obj, charge_edits)
        if allow_repair:
            repaired = _repair_formal_charges(molecule_obj, original_hydrogens)
        try:
            Chem.SanitizeMol(molecule_obj)
            product_mol = molecule_obj
            break
        except Exception as exc:
            last_error = exc
            repaired = []
    if product_mol is None:
        issues.append(
            models.diagnostic(
                models.DIAG_INVALID_STRUCTURE,
                f"bond changes do not produce a sanitizable product: {last_error}",
                severity="error",
                scope="molecule",
                evidence={"reactants": [str(item["species_id"]) for item in species_list]},
            )
        )
        return None, issues

    if repaired:
        issues.append(
            models.diagnostic(
                "CHARGE_REPAIR",
                "formal charges inferred from the edited valences (the step carries no charge changes)",
                severity="info",
                scope="molecule",
                evidence={
                    "atoms": [
                        {"atom_index": index, "from": previous, "to": current}
                        for index, previous, current in repaired
                    ]
                },
            )
        )

    product_counts = _mol_element_counts(product_mol)
    if product_counts != reactant_counts:
        issues.append(
            models.diagnostic(
                models.DIAG_ELEMENT_DIFFERENCE,
                f"product element counts {product_counts} differ from reactants {reactant_counts}",
                severity="error",
                scope="molecule",
                evidence={"reactants": reactant_counts, "product": product_counts},
            )
        )

    product_charge = int(Chem.GetFormalCharge(product_mol))
    if product_charge != expected_charge:
        issues.append(
            models.diagnostic(
                models.DIAG_CHARGE_DIFFERENCE,
                f"product charge {product_charge} differs from the declared {expected_charge}",
                severity="error",
                scope="molecule",
                evidence={"reactant_charge": reactant_charge, "expected": expected_charge,
                          "product": product_charge},
            )
        )

    radical_electrons = int(sum(atom.GetNumRadicalElectrons() for atom in product_mol.GetAtoms()))
    if radical_electrons:
        issues.append(
            models.diagnostic(
                models.DIAG_SPIN_DIFFERENCE,
                f"product carries {radical_electrons} radical electron(s); singlet multiplicity expected",
                severity="warning",
                scope="molecule",
                evidence={"radical_electrons": radical_electrons},
            )
        )

    plain = Chem.Mol(product_mol)
    for atom in plain.GetAtoms():
        atom.SetAtomMapNum(0)
    Chem.SanitizeMol(plain)
    canonical = Chem.MolToSmiles(plain, isomericSmiles=True)
    try:
        aligned_maps = align_atom_maps(product_mol, canonical)
    except contracts.ContractError as exc:
        issues.append(
            models.diagnostic(
                models.DIAG_INVALID_STRUCTURE,
                str(exc),
                severity="error",
                scope="molecule",
                evidence={"canonical_smiles": canonical},
            )
        )
        return None, issues

    product = build_species(canonical, "product", atom_maps=aligned_maps)
    return product, issues


def canonical_change_signature(
    reactant_species: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    bond_changes: Iterable[Any],
    *,
    charge_changes: Iterable[Any] = (),
) -> str:
    """Atom-renumbering-invariant, symmetry-aware signature of a set of edits.

    Endpoints are compared through RDKit canonical symmetry ranks
    (``breakTies=False``) of the combined reactant graph, so edits related by an
    automorphism of the reactants (e.g. the two orientations of a symmetric
    alkene) receive the same signature while regio-distinct edits do not.
    """

    species_list = _with_complete_maps(_species_sequence(reactant_species))
    assembly = _assemble_reactants(species_list)
    edits = _normalize_bond_changes(assembly, bond_changes)
    charge_edits = _normalize_charge_changes(assembly, charge_changes)

    plain_species: list[dict[str, Any]] = []
    for species in species_list:
        copy = dict(species)
        copy["atom_maps"] = [None] * atom_count(str(species["smiles"]))
        plain_species.append(copy)
    plain_mol = _assemble_reactants(plain_species).combined.GetMol()
    Chem.SanitizeMol(plain_mol)
    ranks = list(Chem.CanonicalRankAtoms(plain_mol, breakTies=False, includeChirality=False))

    signature_changes = sorted(
        (
            op,
            round(float(order), 6),
            min(ranks[left], ranks[right]),
            max(ranks[left], ranks[right]),
        )
        for op, left, right, order in edits
    )
    signature_charges = sorted((ranks[index], int(target)) for index, target in charge_edits)
    payload = {
        "reactants": sorted(str(species["smiles"]) for species in species_list),
        "changes": [list(item) for item in signature_changes],
        "charges": [list(item) for item in signature_charges],
    }
    return "sha256:" + contracts.hash_json(payload)


def path_signature(
    species_by_id: Mapping[str, Mapping[str, Any]],
    *,
    product_species_id: str,
    bond_changes: Iterable[Any],
    charge_changes: Iterable[Any] = (),
    site_id: str = "",
    stereo_id: str = "",
) -> str:
    """Stable path signature: product identity + site/stereo + canonical edits."""

    reactant_ids: set[str] = set()
    for change in bond_changes or ():
        if isinstance(change, models.BondChange):
            left, right = change.a, change.b
        elif isinstance(change, Mapping):
            left, right = change.get("a"), change.get("b")
        else:
            raise contracts.ContractError(f"unsupported bond-change payload {change!r}")
        for reference in (left, right):
            if isinstance(reference, int):
                raise contracts.ContractError(
                    "path_signature needs AtomUID endpoints, not external map numbers"
                )
            reactant_ids.add(models.AtomUID.parse(str(reference)).species_id)
    missing = sorted(reactant_ids - set(map(str, species_by_id)))
    if missing:
        raise contracts.ContractError(f"path_signature references unknown species {missing}")
    reactants = [species_by_id[species_id] for species_id in sorted(reactant_ids)]
    signature = canonical_change_signature(
        reactants, bond_changes, charge_changes=charge_changes
    )
    payload = {
        "product_species_id": str(product_species_id),
        "site_id": str(site_id),
        "stereo_id": str(stereo_id),
        "change_signature": signature,
    }
    return "sha256:" + contracts.hash_json(payload)


def replay_step(
    species_by_id: Mapping[str, Mapping[str, Any]],
    step: Mapping[str, Any] | Any,
) -> dict[str, Any]:
    """Replay one core step from its declared reactants, independent of rule data.

    The replay applies the step's ``bond_changes`` (and optional ``charge_changes``
    extension) to the declared reactants, sanitises, and reports the replayed
    product SMILES plus element/charge conservation.  Steps that do not carry
    charge changes fall back to valence-inferred formal charges so that frozen
    Wave-0 fixtures replay exactly.
    """

    payload = step.to_dict() if hasattr(step, "to_dict") else dict(step)
    reactant_ids = [str(item) for item in payload.get("reactants") or []]
    if not reactant_ids:
        raise contracts.ContractError(f"step {payload.get('step_id')!r} declares no reactants")
    reactants: list[Mapping[str, Any]] = []
    for species_id in reactant_ids:
        species = species_by_id.get(species_id)
        if species is None:
            raise contracts.ContractError(
                f"step {payload.get('step_id')!r} references unknown reactant {species_id!r}"
            )
        reactants.append(species)
    product_ids = [str(item) for item in payload.get("products") or []]
    declared_id = ""
    declared_smiles = ""
    for species_id in product_ids:
        species = species_by_id.get(species_id)
        if species is not None:
            declared_id = species_id
            declared_smiles = str(species.get("smiles") or "")
            break

    charge_changes = list(payload.get("charge_changes") or [])
    product, issues = product_from_changes(
        reactants,
        payload.get("bond_changes") or [],
        charge_changes=charge_changes,
        repair_charges=None,
    )

    reactant_counts: dict[str, int] = {}
    reactant_charge = 0
    for species in reactants:
        for symbol, count in species_element_counts(species).items():
            reactant_counts[symbol] = reactant_counts.get(symbol, 0) + int(count)
        reactant_charge += int(species.get("charge") or 0)
    expected_charge = int(reactant_charge)
    for change in charge_changes:
        if not isinstance(change, Mapping):
            continue
        reference = change.get("atom")
        if reference is None or "to" not in change:
            continue
        uid = models.AtomUID.parse(str(reference))
        species = species_by_id.get(uid.species_id)
        if species is None:
            continue
        molecule_obj = species_mol(species)
        expected_charge += int(change["to"]) - int(
            molecule_obj.GetAtomWithIdx(uid.atom_index).GetFormalCharge()
        )

    replayed_smiles = str(product.get("smiles") or "") if product else ""
    product_counts = species_element_counts(product) if product else {}
    product_charge = int(product.get("charge") or 0) if product else 0
    product_matches = bool(declared_smiles) and replayed_smiles == declared_smiles
    element_conservation = bool(product) and reactant_counts == product_counts
    charge_conservation = bool(product) and product_charge == expected_charge
    has_error = any(str(item.get("severity")) in ("error", "blocker") for item in issues)
    status = "pass" if (product is not None and product_matches and element_conservation
                        and charge_conservation and not has_error) else "fail"
    return {
        "step_id": str(payload.get("step_id") or ""),
        "pathway_id": str(payload.get("pathway_id") or ""),
        "status": status,
        "replayed_product_smiles": replayed_smiles,
        "declared_product_species_id": declared_id,
        "declared_product_smiles": declared_smiles,
        "product_matches": bool(product_matches),
        "element_conservation": bool(element_conservation),
        "charge_conservation": bool(charge_conservation),
        "reactant_formula": _formula_from_counts(reactant_counts),
        "product_formula": _formula_from_counts(product_counts),
        "reactant_charge": int(reactant_charge),
        "product_charge": int(product_charge),
        "issues": list(issues),
    }


def _formula_from_counts(counts: Mapping[str, int]) -> str:
    """Hill-order formula string from element counts."""

    order = [symbol for symbol in ("C", "H") if symbol in counts]
    order.extend(sorted(symbol for symbol in counts if symbol not in ("C", "H")))
    return "".join(
        f"{symbol}{counts[symbol] if counts[symbol] != 1 else ''}" for symbol in order
    )


__all__ = [
    "align_atom_maps",
    "apply_bond_changes",
    "assign_external_maps",
    "atom_count",
    "atom_counts",
    "build_species",
    "canonical_change_signature",
    "canonical_smiles",
    "formal_charge",
    "is_stereo_defined",
    "match_smarts",
    "mapped_smiles",
    "molecule_formula",
    "parse_smiles",
    "path_signature",
    "product_from_changes",
    "replay_step",
    "species_element_counts",
    "species_mol",
    "strip_atom_maps",
]
