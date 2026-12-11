"""Declarative SMARTS grammar, reaction sites, and constrained competition."""

import json
from collections.abc import Mapping
from importlib.resources import files
from itertools import islice, product

from rdkit import Chem

from rph_preparation.molecule import (
    ChemistryError,
    edited_molecule,
    molecule,
    normalize_edits,
    odd_permutation,
    replay,
)


__all__ = ["RULES", "RULESET_VERSION", "enumerate_rewrites", "find_reactive_sites"]

_REGISTRY = json.loads(files("rph_preparation").joinpath("rules.json").read_text(encoding="utf-8"))
RULESET_VERSION = _REGISTRY["version"]
RULES = tuple(_REGISTRY["rules"])
_QUERIES = {
    role["smarts"]: Chem.MolFromSmarts(role["smarts"])
    for rule in RULES for role in rule["roles"].values()
}
_TAGS = (Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW)


def _matches(mol, rule, site, species_id, max_matches):
    role = rule["roles"][site]
    query = _QUERIES[role["smarts"]]
    matches = mol.GetSubstructMatches(query, uniquify=not role.get("all_orientations"),
                                     useChirality=True, maxMatches=max_matches + 1 if max_matches else 0)
    sites = []
    seen = set()
    for indices in matches[:max_matches] if max_matches else matches:
        atoms = dict(zip(role["labels"], indices))
        # Symmetric groups which never participate as labeled atoms do not
        # create extra reactive sites (e.g. the two methyls on DMDO).
        referenced = {label for row in rule["bonds"] for label in row[:2]}
        key = tuple(atoms[label] for label in role["labels"] if label in referenced)
        if key in seen:
            continue
        seen.add(key)
        sites.append({"rule_id": rule["rule_id"], "role": site, "species_id": species_id, "atoms": atoms})
    return sites, bool(max_matches and len(matches) > max_matches)


def _select_rules(rule_id, phase=None):
    if rule_id is not None and not any(rule["rule_id"] == rule_id for rule in RULES):
        raise ValueError(f"unknown rule {rule_id}")
    if phase not in (None, "activation", "reaction"):
        raise ValueError(f"unknown rule phase {phase}")
    return [rule for rule in RULES if rule_id in (None, rule["rule_id"]) and phase in (None, rule["phase"])]


def find_reactive_sites(graph, species_id=None, rule_id=None):
    """Inspect all supported sites on a single species or the whole graph."""
    species = graph["species"]
    selected = sorted(species) if species_id is None else [species_id]
    sites = []
    rules = _select_rules(rule_id)
    for current in selected:
        if current not in species:
            raise ValueError(f"unknown species {current}")
        mol = molecule(species[current]["smiles"])
        for rule in rules:
            for role in rule["roles"]:
                sites.extend(_matches(mol, rule, role, current, None)[0])
    return tuple(sites)


def _bindings(rule, inventory, choices):
    for first, second in product(*choices):
        first_id, second_id = first["species_id"], second["species_id"]
        if first_id == second_id and 1 in rule["molecularity"]:
            if not set(first["atoms"].values()).intersection(second["atoms"].values()):
                yield {"r0": first_id}, {label: ["r0", index] for site in (first, second)
                                        for label, index in site["atoms"].items()}
        if 2 in rule["molecularity"] and (first_id != second_id or inventory[first_id] >= 2):
            yield {"r0": first_id, "r1": second_id}, {
                label: [f"r{slot}", index] for slot, site in enumerate((first, second))
                for label, index in site["atoms"].items()
            }


def _stereo_references(bond, first):
    if bond is None or len(bond.GetStereoAtoms()) != 2:
        return None
    stereo = bond.GetStereo()
    if stereo in (Chem.BondStereo.STEREOZ, Chem.BondStereo.STEREOCIS):
        cis = True
    elif stereo in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOTRANS):
        cis = False
    else:
        return None
    refs = list(bond.GetStereoAtoms())
    if bond.GetBeginAtomIdx() != first:
        refs.reverse()
    return refs[0], refs[1], cis


def _relative_face(mol, atom_id, before, after, reference):
    atom = mol.GetAtomWithIdx(atom_id)
    raw = [neighbor.GetIdx() for neighbor in atom.GetNeighbors()]
    arrangement = [before, after, reference]
    other = set(raw) - set(arrangement)
    if len(set(arrangement)) != 3 or not set(arrangement) <= set(raw) or len(other) != 1:
        raise ChemistryError("invalid mapped substituent order for relative stereo", "STEREO_CONFLICT")
    arrangement.append(other.pop())
    return (atom.GetChiralTag() == _TAGS[0]) ^ odd_permutation(raw, arrangement)


def _geometry_constraints(rule, pair, labels, indices, reactants):
    def local(label):
        return indices[tuple(labels[label])]

    def neighbors_at(label):
        return local(next(first for first, second in pair if second == label))

    test = None
    if "alkene_geometry" in rule:
        a, b = rule["alkene_geometry"]
        slot, first = labels[a]
        second = labels[b][1]
        known = _stereo_references(reactants[slot].GetBondBetweenAtoms(first, second), first)
        if known:
            ref_a, ref_b, cis = known
            test = ((local(a), neighbors_at(a), local(b), indices[slot, ref_a]),
                    (local(b), local(a), neighbors_at(b), indices[slot, ref_b]), cis, "alkene_geometry_retained")
    if "bridge_geometry" in rule:
        a, b, c, d, bridge = rule["bridge_geometry"]
        test = ((local(a), neighbors_at(a), local(b), local(bridge)),
                (local(d), local(c), neighbors_at(d), local(bridge)), True, "furan_oxygen_bridge_cis")
    if "diene_geometry" in rule:
        a, b, c, d = rule["diene_geometry"]
        slot, a_id = labels[a]
        b_id, c_id, d_id = (labels[label][1] for label in (b, c, d))
        reactant = reactants[slot]
        left = _stereo_references(reactant.GetBondBetweenAtoms(a_id, b_id), a_id)
        right = _stereo_references(reactant.GetBondBetweenAtoms(c_id, d_id), c_id)
        if left and right:
            same = (left[2] ^ (left[1] != c_id)) == (right[2] ^ (right[0] != b_id))
            test = ((local(a), neighbors_at(a), local(b), indices[slot, left[0]]),
                    (local(d), local(c), neighbors_at(d), indices[slot, right[1]]), same, "diene_geometry_retained")
    return test


def _assignments(mol, centers, geometry, max_stereoisomers):
    combinations = product(_TAGS, repeat=len(centers))
    for tags in islice(combinations, max_stereoisomers):
        for center, tag in zip(centers, tags):
            mol.GetAtomWithIdx(center).SetChiralTag(tag)
        if geometry is not None:
            first, second, cis, _ = geometry
            if all(mol.GetAtomWithIdx(item[0]).GetChiralTag() in _TAGS for item in (first, second)):
                if (_relative_face(mol, *first) == _relative_face(mol, *second)) != cis:
                    continue
        yield tuple(zip(centers, tags))


def _variants(rule, species, mols, inputs, labels, pair, region, max_stereoisomers, report):
    edits = {"bonds": [{"atoms": [labels[a], labels[b]], "order": order} for a, b, order in rule["bonds"]],
             "charges": [{"atom": labels[a], "charge": charge} for a, charge in rule["charges"]]}
    reactants = {slot: mols[species_id] for slot, species_id in inputs.items()}
    for a, b in pair:
        a_slot, a_id = labels[a]
        b_slot, b_id = labels[b]
        if a_slot == b_slot and reactants[a_slot].GetBondBetweenAtoms(a_id, b_id) is not None:
            return
        if not any({before, after} == {a, b} for before, after, _ in rule["bonds"]):
            edits["bonds"].append({"atoms": [labels[a], labels[b]], "order": 1})
    edits = normalize_edits(edits)
    mol, indices = edited_molecule(species, inputs, edits)
    involved = {indices[tuple(ref)] for edit in edits["bonds"] for ref in edit["atoms"]}
    stereocenters = []
    if rule["phase"] == "reaction":
        stereocenters = sorted(
            item.centeredOn for item in Chem.FindPotentialStereo(mol)
            if item.type == Chem.StereoType.Atom_Tetrahedral and item.specified == Chem.StereoSpecified.Unspecified
            and item.centeredOn in involved
        )
    geometry = _geometry_constraints(rule, pair, labels, indices, reactants)
    refs = {index: list(ref) for ref, index in indices.items()}
    if 2 ** len(stereocenters) > max_stereoisomers:
        report("ENUMERATION_TRUNCATED", f"{rule['rule_id']} exceeds the stereoisomer limit")
    for assignments in _assignments(mol, stereocenters, geometry, max_stereoisomers):
        assignments = [{"atom": refs[center], "tag": str(tag)} for center, tag in assignments]
        variant_edits = normalize_edits({**edits, "stereo": assignments})
        try:
            products, atom_map = replay(species, inputs, variant_edits)
        except ChemistryError as exc:
            report(exc.code, f"{rule['rule_id']}: {exc}")
            continue
        yield {"inputs": inputs, "products": products, "atom_map": atom_map, "edits": variant_edits,
               "rule_id": rule["rule_id"], "path": {"mechanism": rule["mechanism"], "region": str(region),
               "molecularity": len(inputs), "stereo_constraints": [geometry[3]] if geometry else [],
               "stereo_assignment": variant_edits["stereo"]}}


def _bound(config, name, default):
    value = config.get(name, default)
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def enumerate_rewrites(species, inventory, config=None):
    """Enumerate legal DPO-style rule replays with explicit search bounds."""
    config = config or {}
    max_candidates = _bound(config, "max_candidates", 1_000)
    max_matches = _bound(config, "max_matches_per_site", 1_000)
    max_stereo = _bound(config, "max_stereoisomers", 32)
    selected = config.get("bindings")
    if isinstance(selected, Mapping):
        selected = list(selected.values())
    if selected is not None and (not isinstance(selected, (tuple, list)) or not selected):
        raise ValueError("bindings must be a nonempty list of site handles")
    mols = {key: molecule(species[key]["smiles"]) for key, count in inventory.items() if count > 0}
    drafts, diagnostics = [], []
    attempted = 0

    def report(code, message):
        event = {"code": code, "message": message}
        if event not in diagnostics:
            diagnostics.append(event)

    for rule in _select_rules(config.get("rule_id"), config.get("rule_phase")):
        choices = []
        for role in rule["roles"]:
            sites = []
            for key in sorted(mols):
                found, truncated = _matches(mols[key], rule, role, key, max_matches)
                if truncated:
                    report("ENUMERATION_TRUNCATED", f"{rule['rule_id']} {role} exceeds the site match limit")
                sites.extend(site for site in found if selected is None or site in selected)
            choices.append(sites)
        if selected is not None and any(not sites for sites in choices):
            if config.get("rule_id") is None:
                continue
            raise ValueError("selected bindings do not match the rule and available inventory")
        for inputs, labels in _bindings(rule, inventory, choices):
            for region, pair in enumerate(rule["pairings"]):
                if attempted >= max_candidates or len(drafts) >= max_candidates:
                    report("ENUMERATION_TRUNCATED", f"candidate limit reached at {rule['rule_id']}")
                    return drafts, diagnostics
                attempted += 1
                try:
                    for draft in _variants(rule, species, mols, inputs, labels, pair, region, max_stereo, report):
                        if len(drafts) == max_candidates:
                            report("ENUMERATION_TRUNCATED", f"candidate limit reached at {rule['rule_id']}")
                            return drafts, diagnostics
                        drafts.append(draft)
                except ChemistryError as exc:
                    report(exc.code, f"{rule['rule_id']}: {exc}")
    return drafts, diagnostics
