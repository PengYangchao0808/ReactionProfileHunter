"""Deterministic atom mapping for V5 reaction rows (graph-theoretic mapper).

Background
----------
The V4 ``[4+3]`` workflow did **not** compute atom mappings inside this
repository.  An upstream cleaner ran RXNMapper 0.4.3 over every record and
emitted the handoff columns ``rxn_smiles_mapped`` / ``map_status`` /
``mapping_confidence`` (see ``data/cleaning_report.md`` §T4h and
``data/reaxys_cleaned.csv``).  RPH then *consumed* that mapping through
:mod:`rph_core.utils.cleaner_adapter`,
:mod:`rph_core.steps.mechanism_classifier.s0_record` and
:mod:`rph_core.utils.atom_mapping` (map space -> product-SMILES space ->
product-XYZ space).

Everything *after* the mapping is graph theory and V5 already has it as
:func:`rph_core.v5.mechanism.checks.derive_bond_edits`.  What was missing for
V5 is the mapper itself: the research workbook carries plain, unmapped SMILES
and RXNMapper is not a dependency of this repository.  The ``[4+3]`` cleaner
also shows why a *template-aware* objective matters -- its downstream
``core_bond_changes`` are split into ``formed`` / ``broken`` /
``order_changed``, not into "a cheapest set of edge edits".

This module replaces the RXNMapper stage with a deterministic graph search that
keeps a compatible handoff vocabulary:

``rxn_smiles_mapped``
    ``"mapped_reactants>>mapped_product"`` with shared 1-based map numbers.
``map_status``
    ``ok`` | ``ambiguous`` | ``template_mismatch`` | ``no_mapping`` |
    ``stoichiometry_mismatch`` | ``invalid``.
``mapping_confidence``
    ``1 / number of chemically distinct edit sets``.
``core_bond_changes``
    ``"a-b:formed;c-d:order_changed(DOUBLE->SINGLE)"`` in map space.
``mechanistic_forming_bonds``
    The formed sigma bonds, in map space.

Algorithm
---------
1. Reactants (one or more components) and products are combined into two
   molecular graphs; heavy atoms only (explicit hydrogens are folded into the
   implicit count so ``[H]``-annotated product SMILES still map).
2. Every heavy-atom bijection is a candidate.  The search is a depth-first,
   connectivity-ordered assignment with **bond-change budget pruning**: an
   assignment is only explored while the number of already-mismatched bonds
   stays within the budget.  Both graph directions are compared, so a bond
   that exists only in the product (a formed bond) is counted.
3. Two colour passes are tried: strict (element + charge + radicals) and
   relaxed (element only).  Formal charge is not an atom invariant across a
   cycloaddition -- the nitrone ``C=N(+)-O(-)`` becomes a neutral isoxazolidine
   N/O -- so the relaxed pass scores charge changes instead of pruning on them.
4. Candidates are scored by
   ``(template penalty, bond changes, charge changes, hydrogen changes)``.
   The template penalty compares the edit signature against the template's
   ``expected_edit_signature`` (``[3+2]``: 2 form, 0 break, 2 change_order).
   Without it a mapping that breaks one bond instead of changing two bond
   orders is "cheaper" and chemically wrong.
5. Equivalent mappings (graph automorphisms, e.g. two ends of ethene) are
   collapsed by a canonical-rank edit signature, so ``distinct_edit_sets == 1``
   means the chemistry is unique even when the atom permutation is not.
6. Only rows that map cleanly (``ok``, zero hydrogen changes, template
   satisfied) are promoted to ``approved_edits.v1``; everything else lands in a
   mapping report and stays out of the reaction graph.

The mapper never consults yield/dr values: branches require explicit product
structures.
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism import templates as template_module

logger = logging.getLogger(__name__)

MAPPING_SCHEMA = "atom_mapping.v1"
MAPPING_REPORT_SCHEMA = "mapping_report.v1"

STATUS_OK = "ok"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_TEMPLATE_MISMATCH = "template_mismatch"
STATUS_NO_MAPPING = "no_mapping"
STATUS_SEARCH_TIMEOUT = "search_timeout"
STATUS_STOICHIOMETRY = "stoichiometry_mismatch"
STATUS_INVALID = "invalid"

#: Default search envelope.  ``[3+2]`` needs exactly 4 changed bonds
#: (2 formed + 2 order changes); the budget leaves room for steps that consume
#: a precursor (one break + one formed bond) without exploring unrelated
#: chemistries.
DEFAULT_MAX_BOND_CHANGES = 8
DEFAULT_MAX_SOLUTIONS = 48
DEFAULT_NODE_LIMIT = 3_000_000
#: Wall-clock guard per mapping.  Symmetric substrates can make the
#: enumeration exponentially wide; a truncated search is reported honestly
#: (``search_timeout``) instead of blocking a 50-row batch.
DEFAULT_TIME_LIMIT_S = 12.0

_NITRONE_SMARTS = Chem.MolFromSmarts("[#6]=[N+][O-]")

_BOND_ORDER_NAMES = {
    1.0: "SINGLE",
    1.5: "AROMATIC",
    2.0: "DOUBLE",
    3.0: "TRIPLE",
}

_EDIT_ORDER = {"form": 0, "break": 1, "change_order": 2}


class _SearchAborted(Exception):
    """Raised when the search exceeds ``node_limit``."""


class _SearchTimeout(Exception):
    """Raised when the search exceeds ``time_limit_s``."""


@dataclass(frozen=True)
class AtomPair:
    """One mapped atom pair: map number plus both atom indices."""

    map_number: int
    reactant_index: int
    product_index: int


@dataclass
class MappingResult:
    """Result of mapping one elementary step (reactants -> products)."""

    status: str
    reactant_smiles: tuple[str, ...]
    product_smiles: tuple[str, ...]
    mapped_reactants: tuple[str, ...] = ()
    mapped_product: str = ""
    pairs: tuple[AtomPair, ...] = ()
    edits: tuple[dict[str, Any], ...] = ()
    bond_changes: int = 0
    edit_counts: Mapping[str, int] | None = None
    charge_changes: int = 0
    hydrogen_changes: int = 0
    solutions: int = 0
    distinct_edit_sets: int = 0
    distinct_chemistries: int = 0
    symmetry_equivalent_solutions: int = 0
    template_name: str | None = None
    template_expected_formed: int | None = None
    template_penalty: int | None = None
    template_ok: bool | None = None
    relaxed_colours: bool = False
    diagnostics: tuple[str, ...] = ()
    runtime_ms: int = 0

    # ---- convenience projections -------------------------------------
    @property
    def rxn_smiles_mapped(self) -> str:
        return f"{'.'.join(self.mapped_reactants)}>>{self.mapped_product}"

    @property
    def map_status(self) -> str:
        return self.status

    @property
    def mapping_confidence(self) -> float:
        """``1 / number of chemically distinct edit classes``.

        Two atom permutations related by a graph automorphism are the same
        chemistry and must not lower the confidence.
        """

        classes = self.distinct_chemistries or self.distinct_edit_sets
        if classes <= 0:
            return 0.0
        return 1.0 / float(classes)

    @property
    def formed_bonds(self) -> tuple[tuple[int, int], ...]:
        return tuple(
            sorted((int(edit["a"]), int(edit["b"])) for edit in self.edits if edit["op"] == "form")
        )

    @property
    def mechanistic_forming_bonds(self) -> tuple[tuple[int, int], ...]:
        return self.formed_bonds

    @property
    def core_bond_changes(self) -> str:
        parts: list[str] = []
        for edit in self.edits:
            a, b = int(edit["a"]), int(edit["b"])
            left, right = (a, b) if a <= b else (b, a)
            if edit["op"] == "form":
                parts.append(f"{left}-{right}:formed")
            elif edit["op"] == "break":
                parts.append(f"{left}-{right}:broken")
            else:
                before = _BOND_ORDER_NAMES.get(float(edit.get("order_before") or 0.0), "?")
                after = _BOND_ORDER_NAMES.get(float(edit.get("order") or 0.0), "?")
                parts.append(f"{left}-{right}:order_changed({before}->{after})")
        return ";".join(parts)

    def to_payload(self) -> dict[str, Any]:
        """Project the result onto the cleaner-compatible handoff vocabulary."""

        return {
            "schema_version": MAPPING_SCHEMA,
            "status": self.status,
            "rxn_smiles_mapped": self.rxn_smiles_mapped,
            "map_status": self.map_status,
            "mapping_confidence": round(self.mapping_confidence, 6),
            "reactants": list(self.reactant_smiles),
            "products": list(self.product_smiles),
            "mapped_reactants": list(self.mapped_reactants),
            "mapped_product": self.mapped_product,
            "atom_pairs": [
                {
                    "map_number": pair.map_number,
                    "reactant_index": pair.reactant_index,
                    "product_index": pair.product_index,
                }
                for pair in self.pairs
            ],
            "bond_edits": [dict(edit) for edit in self.edits],
            "core_bond_changes": self.core_bond_changes,
            "mechanistic_forming_bonds": [list(pair) for pair in self.mechanistic_forming_bonds],
            "metrics": {
                "bond_changes": self.bond_changes,
                "edit_counts": dict(self.edit_counts or {}),
                "charge_changes": self.charge_changes,
                "hydrogen_changes": self.hydrogen_changes,
                "solutions": self.solutions,
                "distinct_edit_sets": self.distinct_edit_sets,
                "distinct_chemistries": self.distinct_chemistries,
                "symmetry_equivalent_solutions": self.symmetry_equivalent_solutions,
                "runtime_ms": self.runtime_ms,
            },
            "template": {
                "name": self.template_name,
                "expected_formed_bonds": self.template_expected_formed,
                "penalty": self.template_penalty,
                "check_ok": self.template_ok,
            },
            "diagnostics": list(self.diagnostics),
        }


# ---------------------------------------------------------------------------
# Graph helpers
# ---------------------------------------------------------------------------


def _require_mol(smiles: str, label: str) -> Chem.Mol:
    text = str(smiles or "").strip()
    if not text:
        raise ValueError(f"{label} is empty")
    molecule = Chem.MolFromSmiles(text)
    if molecule is None:
        raise ValueError(f"{label} is not a valid SMILES: {text!r}")
    return molecule


def _heavy_view(mol: Chem.Mol) -> tuple[Chem.Mol, list[int]]:
    """Return a heavy-atom-only copy and the original indices of those atoms."""

    heavy_indices = [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() > 1]
    if len(heavy_indices) == mol.GetNumAtoms():
        return Chem.Mol(mol), heavy_indices
    try:
        reduced = Chem.RemoveHs(mol)
    except Exception:  # pragma: no cover - defensive: unusual valence
        reduced = None
    if reduced is not None and reduced.GetNumAtoms() == len(heavy_indices):
        return reduced, heavy_indices
    editable = Chem.RWMol(mol)
    for index in sorted(
        (atom.GetIdx() for atom in editable.GetAtoms() if atom.GetAtomicNum() == 1),
        reverse=True,
    ):
        editable.RemoveAtom(index)
    reduced = editable.GetMol()
    Chem.SanitizeMol(reduced)
    return reduced, heavy_indices


def _bond_table(mol: Chem.Mol) -> dict[tuple[int, int], float]:
    table: dict[tuple[int, int], float] = {}
    for bond in mol.GetBonds():
        left, right = sorted((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()))
        table[(left, right)] = round(float(bond.GetBondTypeAsDouble()), 2)
    return table


def _adjacency(mol: Chem.Mol) -> dict[int, list[int]]:
    adjacency: dict[int, list[int]] = {atom.GetIdx(): [] for atom in mol.GetAtoms()}
    for bond in mol.GetBonds():
        a, b = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        adjacency[a].append(b)
        adjacency[b].append(a)
    return {key: sorted(value) for key, value in adjacency.items()}


def _atom_colour(atom: Chem.Atom) -> tuple[int, int, int, int]:
    """Strict colour: element + formal charge + radical electrons + H count.

    The H count is the cheapest strong discriminator (CH2 vs CH3 vs CH) and
    shrinks the candidate lists enough to make 30-atom substrates tractable.
    It is only used by the strict pass; the relaxed pass falls back to element
    only, so rows with a real hydrogen transfer still map.
    """

    return (
        int(atom.GetAtomicNum()),
        int(atom.GetFormalCharge()),
        int(atom.GetNumRadicalElectrons()),
        int(atom.GetTotalNumHs()),
    )


def _colours(mol: Chem.Mol) -> list[tuple[Any, ...]]:
    return [_atom_colour(atom) for atom in mol.GetAtoms()]


def _traversal_order(mol: Chem.Mol, adjacency: Mapping[int, Sequence[int]]) -> list[int]:
    """Breadth-first order so every new atom already has a mapped neighbour."""

    remaining = set(adjacency)
    order: list[int] = []
    starts = sorted(remaining, key=lambda index: (-len(adjacency[index]), index))
    for start in starts:
        if start not in remaining:
            continue
        queue: deque[int] = deque([start])
        remaining.discard(start)
        while queue:
            current = queue.popleft()
            order.append(current)
            for neighbour in adjacency[current]:
                if neighbour in remaining:
                    remaining.discard(neighbour)
                    queue.append(neighbour)
    return order


def _seeded_traversal_order(
    mol: Chem.Mol,
    adjacency: Mapping[int, Sequence[int]],
    seed: Mapping[int, int],
) -> list[int]:
    """Breadth-first order that starts at the seeded atoms and grows outward."""

    order: list[int] = []
    remaining = set(adjacency) - set(seed)
    queue: deque[int] = deque(sorted(seed))
    while queue:
        current = queue.popleft()
        order.append(current)
        for neighbour in adjacency[current]:
            if neighbour in remaining:
                remaining.discard(neighbour)
                queue.append(neighbour)
    starts = sorted(remaining, key=lambda index: (-len(adjacency[index]), index))
    for start in starts:
        if start not in remaining:
            continue
        queue = deque([start])
        remaining.discard(start)
        while queue:
            current = queue.popleft()
            order.append(current)
            for neighbour in adjacency[current]:
                if neighbour in remaining:
                    remaining.discard(neighbour)
                    queue.append(neighbour)
    return order


def _seed_mismatch(
    r_bonds: Mapping[tuple[int, int], float],
    p_bonds: Mapping[tuple[int, int], float],
    seed: Mapping[int, int],
) -> int:
    """Count bond mismatches among the seeded atom pairs."""

    atoms = sorted(seed)
    mismatch = 0
    for left in range(len(atoms)):
        for right in range(left + 1, len(atoms)):
            a, b = atoms[left], atoms[right]
            r_key = (min(a, b), max(a, b))
            p_key = (min(seed[a], seed[b]), max(seed[a], seed[b]))
            if r_bonds.get(r_key) != p_bonds.get(p_key):
                mismatch += 1
    return mismatch


def _canonical_ranks(mol: Chem.Mol) -> list[int]:
    return list(Chem.CanonicalRankAtoms(mol, breakTies=False))


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def _search_mappings(
    reactant: Chem.Mol,
    product: Chem.Mol,
    *,
    budget: int,
    max_solutions: int,
    node_limit: int,
    relaxed: bool = False,
    time_limit_s: float | None = None,
    deadline: float | None = None,
    seed: Mapping[int, int] | None = None,
) -> tuple[list[dict[int, int]], int, bool]:
    """Enumerate bijections whose bond mismatch count is ``<= budget``."""

    r_bonds = _bond_table(reactant)
    p_bonds = _bond_table(product)
    r_adj = _adjacency(reactant)
    p_adj = _adjacency(product)
    p_degrees = {index: len(p_adj[index]) for index in p_adj}

    if relaxed:
        r_colours: list[tuple[Any, ...]] = [(atom.GetAtomicNum(),) for atom in reactant.GetAtoms()]
        p_colours: list[tuple[Any, ...]] = [(atom.GetAtomicNum(),) for atom in product.GetAtoms()]
    else:
        r_colours = _colours(reactant)
        p_colours = _colours(product)

    candidates_by_colour: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    for index, colour in enumerate(p_colours):
        candidates_by_colour[colour].append(index)
    for colour in candidates_by_colour:
        candidates_by_colour[colour].sort()

    r_hydrogens = {
        index: int(reactant.GetAtomWithIdx(index).GetTotalNumHs()) for index in r_adj
    }
    p_hydrogens = {
        index: int(product.GetAtomWithIdx(index).GetTotalNumHs()) for index in p_adj
    }
    solutions: list[dict[int, int]] = []
    mapping: dict[int, int] = dict(seed or {})
    inverse: dict[int, int] = {value: key for key, value in mapping.items()}
    used: set[int] = set(mapping.values())
    initial_mismatch = _seed_mismatch(r_bonds, p_bonds, mapping) if mapping else 0
    if initial_mismatch > budget:
        return [], 0, False
    order = (
        _seeded_traversal_order(reactant, r_adj, mapping)
        if mapping
        else _traversal_order(reactant, r_adj)
    )
    # Order candidates by hydrogen/degree proximity so that chemically sensible
    # mappings are found early (the enumeration is capped, so order matters).
    candidates = {
        index: sorted(
            candidates_by_colour.get(r_colours[index], []),
            key=lambda candidate: (
                abs(r_hydrogens[index] - p_hydrogens[candidate]),
                abs(len(r_adj[index]) - p_degrees[candidate]),
                candidate,
            ),
        )
        for index in range(reactant.GetNumAtoms())
    }
    if any(not candidates[index] for index in candidates if index not in mapping):
        return [], 0, False

    nodes = 0
    started = time.monotonic()
    stop_at = deadline if deadline is not None else (
        started + time_limit_s if time_limit_s is not None else None
    )
    timed_out = False

    def recurse(position: int, mismatch: int) -> None:
        nonlocal nodes, timed_out
        nodes += 1
        if nodes > node_limit:
            raise _SearchAborted
        if (
            stop_at is not None
            and (nodes & 0x3FF) == 0
            and time.monotonic() > stop_at
        ):
            timed_out = True
            raise _SearchTimeout
        if len(solutions) >= max_solutions:
            return
        if position == len(order):
            solutions.append(dict(mapping))
            return
        atom = order[position]
        if atom in mapping:
            recurse(position + 1, mismatch)
            return
        for candidate in candidates[atom]:
            if candidate in used:
                continue
            # Every degree difference needs at least one bond change.
            if abs(len(r_adj[atom]) - p_degrees[candidate]) > budget - mismatch:
                continue
            # Compare every bond touching this atom and an already mapped atom.
            # Both graph directions matter: a *formed* bond exists only in the
            # product graph, so iterating reactant adjacency alone would miss it.
            neighbours: dict[int, int] = {}
            for neighbour in r_adj[atom]:
                if neighbour in mapping:
                    neighbours[neighbour] = mapping[neighbour]
            for product_neighbour in p_adj[candidate]:
                reactant_neighbour = inverse.get(product_neighbour)
                if reactant_neighbour is not None:
                    neighbours[reactant_neighbour] = product_neighbour
            added = 0
            feasible = True
            for neighbour, mapped_neighbour in neighbours.items():
                r_key = (min(atom, neighbour), max(atom, neighbour))
                p_key = (min(candidate, mapped_neighbour), max(candidate, mapped_neighbour))
                if r_bonds.get(r_key) != p_bonds.get(p_key):
                    added += 1
                    if mismatch + added > budget:
                        feasible = False
                        break
            if not feasible:
                continue
            mapping[atom] = candidate
            inverse[candidate] = atom
            used.add(candidate)
            recurse(position + 1, mismatch + added)
            used.remove(candidate)
            del inverse[candidate]
            del mapping[atom]

    try:
        recurse(0, initial_mismatch)
    except _SearchAborted:
        logger.debug("mapping search aborted after %d nodes (budget=%d)", nodes, budget)
    except _SearchTimeout:
        logger.debug("mapping search timed out after %d nodes (budget=%d)", nodes, budget)
    return solutions, nodes, timed_out


# ---------------------------------------------------------------------------
# Edits and scoring
# ---------------------------------------------------------------------------


def _edits_from_mapping(
    reactant: Chem.Mol,
    product: Chem.Mol,
    mapping: Mapping[int, int],
    map_numbers: Mapping[int, int],
) -> list[dict[str, Any]]:
    """Derive form / break / change_order edits in map-number space."""

    r_bonds = _bond_table(reactant)
    p_bonds = _bond_table(product)

    def map_pair(left: int, right: int, *, side: str) -> tuple[int, int]:
        keys = map_numbers if side == "reactant" else {p: map_numbers[r] for r, p in mapping.items()}
        a, b = keys[left], keys[right]
        return (a, b) if a <= b else (b, a)

    reactant_pairs = {map_pair(a, b, side="reactant"): order for (a, b), order in r_bonds.items()}
    product_pairs = {map_pair(a, b, side="product"): order for (a, b), order in p_bonds.items()}

    edits: list[dict[str, Any]] = []
    for key in sorted(set(product_pairs) - set(reactant_pairs)):
        edits.append({"op": "form", "a": key[0], "b": key[1], "order": product_pairs[key]})
    for key in sorted(set(reactant_pairs) - set(product_pairs)):
        edits.append({"op": "break", "a": key[0], "b": key[1], "order": reactant_pairs[key]})
    for key in sorted(set(reactant_pairs) & set(product_pairs)):
        before = reactant_pairs[key]
        after = product_pairs[key]
        if abs(before - after) > 1e-6:
            edits.append(
                {
                    "op": "change_order",
                    "a": key[0],
                    "b": key[1],
                    "order": after,
                    "order_before": before,
                }
            )
    edits.sort(key=lambda edit: (_EDIT_ORDER[edit["op"]], int(edit["a"]), int(edit["b"])))
    return edits


def _edit_counts(edits: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counter = Counter(str(edit["op"]) for edit in edits)
    return {operation: int(counter.get(operation, 0)) for operation in ("form", "break", "change_order")}


def _edit_signature(edits: Sequence[Mapping[str, Any]]) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        sorted(
            (
                str(edit["op"]),
                min(int(edit["a"]), int(edit["b"])),
                max(int(edit["a"]), int(edit["b"])),
                round(float(edit.get("order") or 0.0), 2),
                round(float(edit.get("order_before") or 0.0), 2),
            )
            for edit in edits
        )
    )


def _symmetry_signature(edits: Sequence[Mapping[str, Any]], reactant: Chem.Mol) -> tuple[Any, ...]:
    """Edit signature that collapses graph-automorphism-equivalent solutions."""

    ranks = _canonical_ranks(reactant)
    items: list[tuple[Any, ...]] = []
    for edit in edits:
        a = int(edit["a"]) - 1
        b = int(edit["b"]) - 1
        left, right = sorted((ranks[a], ranks[b]))
        items.append(
            (
                str(edit["op"]),
                left,
                right,
                round(float(edit.get("order") or 0.0), 2),
                round(float(edit.get("order_before") or 0.0), 2),
            )
        )
    return tuple(sorted(items))


def _template_penalty(
    counts: Mapping[str, int],
    expected: Mapping[str, int] | None,
) -> int:
    if not expected:
        return 0
    penalty = 0
    for operation, wanted in expected.items():
        penalty += abs(int(counts.get(operation, 0)) - int(wanted))
    return penalty


def _count_charge_changes(
    reactant: Chem.Mol,
    product: Chem.Mol,
    mapping: Mapping[int, int],
) -> int:
    changed = 0
    for r_index, p_index in mapping.items():
        if int(reactant.GetAtomWithIdx(r_index).GetFormalCharge()) != int(
            product.GetAtomWithIdx(p_index).GetFormalCharge()
        ):
            changed += 1
    return changed


def _count_hydrogen_changes(
    reactant: Chem.Mol,
    product: Chem.Mol,
    mapping: Mapping[int, int],
) -> int:
    changed = 0
    for r_index, p_index in mapping.items():
        if int(reactant.GetAtomWithIdx(r_index).GetTotalNumHs()) != int(
            product.GetAtomWithIdx(p_index).GetTotalNumHs()
        ):
            changed += 1
    return changed


def _expected_signature(
    template: template_module.MechanismTemplate | None,
) -> dict[str, int] | None:
    if template is None:
        return None
    if template.expected_edit_signature:
        return dict(template.expected_edit_signature)
    if template.bond_edits_per_step is not None:
        return {"form": int(template.bond_edits_per_step)}
    return None


# ---------------------------------------------------------------------------
# Public mapping entry point
# ---------------------------------------------------------------------------


def map_reaction(
    reactants: str | Sequence[str],
    products: str | Sequence[str],
    *,
    template: str | template_module.MechanismTemplate | None = None,
    max_bond_changes: int = DEFAULT_MAX_BOND_CHANGES,
    max_solutions: int = DEFAULT_MAX_SOLUTIONS,
    node_limit: int = DEFAULT_NODE_LIMIT,
    time_limit_s: float | None = DEFAULT_TIME_LIMIT_S,
    seed_mapping: Mapping[int, int] | None = None,
) -> MappingResult:
    """Map one elementary step ``reactants -> products``.

    ``reactants``/``products`` accept a SMILES string (components separated by
    ``.`` keep their order) or a sequence of SMILES.  The returned mapping uses
    shared 1-based map numbers assigned in reactant atom order, exactly like a
    mapped reaction SMILES.
    """

    started = time.monotonic()
    diagnostics: list[str] = []

    reactant_list = (
        [part for part in str(reactants).split(".") if part]
        if isinstance(reactants, str)
        else [str(item) for item in reactants]
    )
    product_list = (
        [part for part in str(products).split(".") if part]
        if isinstance(products, str)
        else [str(item) for item in products]
    )

    template_obj: template_module.MechanismTemplate | None
    if isinstance(template, str) or template is None:
        template_obj = None
        if template is not None:
            try:
                template_obj = template_module.load_templates()[str(template)]
            except KeyError:
                diagnostics.append(f"unknown template {template!r}; template check skipped")
    else:
        template_obj = template

    try:
        reactant_mols = [
            _require_mol(smiles, f"reactant[{index}]") for index, smiles in enumerate(reactant_list)
        ]
        product_mols = [
            _require_mol(smiles, f"product[{index}]") for index, smiles in enumerate(product_list)
        ]
    except ValueError as exc:
        return MappingResult(
            status=STATUS_INVALID,
            reactant_smiles=tuple(reactant_list),
            product_smiles=tuple(product_list),
            diagnostics=(str(exc),),
            runtime_ms=int((time.monotonic() - started) * 1000),
        )

    combined_reactant = reactant_mols[0]
    for extra in reactant_mols[1:]:
        combined_reactant = Chem.CombineMols(combined_reactant, extra)
    combined_product = product_mols[0]
    for extra in product_mols[1:]:
        combined_product = Chem.CombineMols(combined_product, extra)

    r_heavy, r_source = _heavy_view(combined_reactant)
    p_heavy, p_source = _heavy_view(combined_product)
    r_elements = Counter(atom.GetSymbol() for atom in r_heavy.GetAtoms() if atom.GetAtomicNum() > 1)
    p_elements = Counter(atom.GetSymbol() for atom in p_heavy.GetAtoms() if atom.GetAtomicNum() > 1)
    r_charge = sum(atom.GetFormalCharge() for atom in r_heavy.GetAtoms())
    p_charge = sum(atom.GetFormalCharge() for atom in p_heavy.GetAtoms())
    if r_elements != p_elements or r_charge != p_charge:
        diagnostics.append(
            "heavy-atom composition differs: "
            f"reactants={dict(sorted(r_elements.items()))} charge={r_charge}, "
            f"products={dict(sorted(p_elements.items()))} charge={p_charge}"
        )
        return MappingResult(
            status=STATUS_STOICHIOMETRY,
            reactant_smiles=tuple(reactant_list),
            product_smiles=tuple(product_list),
            diagnostics=tuple(diagnostics),
            template_name=template_obj.name if template_obj else None,
            runtime_ms=int((time.monotonic() - started) * 1000),
        )

    expected = _expected_signature(template_obj)
    expected_total = sum(int(value) for value in expected.values()) if expected else None

    deadline = time.monotonic() + time_limit_s if time_limit_s else None
    solutions: list[dict[int, int]] = []
    relaxed_used = False
    budget_used: int | None = None
    search_truncated = False
    if expected_total is not None and expected_total <= max_bond_changes:
        # One search at the template budget: it enumerates every mapping with
        # <= that many bond changes, which contains all template-consistent ones.
        for relaxed in (False, True):
            found, _nodes, timed_out = _search_mappings(
                r_heavy,
                p_heavy,
                budget=expected_total,
                max_solutions=max_solutions,
                node_limit=node_limit,
                relaxed=relaxed,
                deadline=deadline,
                seed=seed_mapping,
            )
            search_truncated = search_truncated or timed_out
            if found:
                solutions = found
                relaxed_used = relaxed
                budget_used = expected_total
                break
    if not solutions:
        # No template budget, or nothing fits it: iterative deepening over the
        # full envelope so that the failure can still be reported as a mapping
        # with a template penalty (rather than a bare "no mapping").
        for relaxed in (False, True):
            for budget in range(0, max_bond_changes + 1):
                found, _nodes, timed_out = _search_mappings(
                    r_heavy,
                    p_heavy,
                    budget=budget,
                    max_solutions=max_solutions,
                    node_limit=node_limit,
                    relaxed=relaxed,
                    deadline=deadline,
                    seed=seed_mapping,
                )
                search_truncated = search_truncated or timed_out
                if found:
                    solutions = found
                    relaxed_used = relaxed
                    budget_used = budget
                    break
                if deadline is not None and time.monotonic() > deadline:
                    break
            if solutions:
                break
            if deadline is not None and time.monotonic() > deadline:
                break
    if search_truncated:
        diagnostics.append(
            f"search capped (max_solutions={max_solutions} or time limit {time_limit_s}s); "
            "the reported edit set is a lower-bound sample"
        )
    if relaxed_used:
        diagnostics.append(
            "formal charges are not atom-invariant for this step; the element-only "
            "colouring pass was used and charge changes are scored"
        )

    if not solutions:
        if search_truncated:
            diagnostics.append(
                f"search timed out before any mapping was found "
                f"(heavy atoms: {r_heavy.GetNumAtoms()}, time limit {time_limit_s}s)"
            )
            return MappingResult(
                status=STATUS_SEARCH_TIMEOUT,
                reactant_smiles=tuple(reactant_list),
                product_smiles=tuple(product_list),
                diagnostics=tuple(diagnostics),
                template_name=template_obj.name if template_obj else None,
                runtime_ms=int((time.monotonic() - started) * 1000),
            )
        diagnostics.append(
            f"no mapping within {max_bond_changes} bond changes "
            f"(heavy atoms: {r_heavy.GetNumAtoms()})"
        )
        return MappingResult(
            status=STATUS_NO_MAPPING,
            reactant_smiles=tuple(reactant_list),
            product_smiles=tuple(product_list),
            diagnostics=tuple(diagnostics),
            template_name=template_obj.name if template_obj else None,
            runtime_ms=int((time.monotonic() - started) * 1000),
        )

    map_numbers = {index: index + 1 for index in range(r_heavy.GetNumAtoms())}

    scored: list[
        tuple[tuple[int, int, int, int, tuple[int, ...]], dict[int, int], list[dict[str, Any]], dict[str, int], int]
    ] = []
    for solution in solutions:
        edits = _edits_from_mapping(r_heavy, p_heavy, solution, map_numbers)
        counts = _edit_counts(edits)
        penalty = _template_penalty(counts, expected)
        charge_changes = _count_charge_changes(r_heavy, p_heavy, solution)
        hydrogen_changes = _count_hydrogen_changes(r_heavy, p_heavy, solution)
        key = (
            penalty,
            len(edits),
            charge_changes,
            hydrogen_changes,
            tuple(solution[index] for index in range(r_heavy.GetNumAtoms())),
        )
        scored.append((key, solution, edits, counts, hydrogen_changes))
    scored.sort(key=lambda item: item[0])

    best_prefix = scored[0][0][:4]
    best = [item for item in scored if item[0][:4] == best_prefix]
    best.sort(key=lambda item: item[0][4])

    by_edits: dict[tuple[tuple[Any, ...], ...], list[dict[str, Any]]] = {}
    for _key, _solution, edits, _counts, _h in best:
        by_edits.setdefault(_edit_signature(edits), edits)
    symmetry_signatures = {_symmetry_signature(edits, r_heavy) for edits in by_edits.values()}

    chosen_key, chosen_mapping, chosen_edits, chosen_counts, chosen_h = best[0]
    chosen_penalty = chosen_key[0]

    if chosen_penalty > 0:
        status = STATUS_TEMPLATE_MISMATCH
        diagnostics.append(
            f"best mapping does not match the {template_obj.name if template_obj else 'template'} "
            f"edit signature: got {chosen_counts}, expected {expected}"
        )
    elif len(symmetry_signatures) > 1:
        status = STATUS_AMBIGUOUS
        diagnostics.append(
            f"{len(symmetry_signatures)} chemically distinct edit sets share the best score; "
            "the lowest-index mapping was chosen"
        )
    else:
        status = STATUS_OK

    mapped_reactants: list[str] = []
    offset = 0
    for molecule in reactant_mols:
        heavy_local = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetAtomicNum() > 1]
        atom_map = {
            original_index: map_numbers[offset + position]
            for position, original_index in enumerate(heavy_local)
        }
        mapped_reactants.append(_mapped_smiles(molecule, atom_map))
        offset += len(heavy_local)
    product_atom_map = {
        int(p_source[p_index]): int(map_numbers[r_index]) for r_index, p_index in chosen_mapping.items()
    }
    mapped_product = _mapped_smiles(combined_product, product_atom_map)

    pairs = tuple(
        AtomPair(
            map_number=map_numbers[r_index],
            reactant_index=int(r_source[r_index]),
            product_index=int(p_source[p_index]),
        )
        for r_index, p_index in sorted(chosen_mapping.items(), key=lambda item: map_numbers[item[0]])
    )

    template_ok: bool | None = None
    if expected is not None:
        template_ok = chosen_penalty == 0

    return MappingResult(
        status=status,
        reactant_smiles=tuple(reactant_list),
        product_smiles=tuple(product_list),
        mapped_reactants=tuple(mapped_reactants),
        mapped_product=mapped_product,
        pairs=pairs,
        edits=tuple(chosen_edits),
        bond_changes=len(chosen_edits),
        edit_counts=dict(chosen_counts),
        charge_changes=int(chosen_key[2]),
        hydrogen_changes=int(chosen_h),
        solutions=len(best),
        distinct_edit_sets=len(by_edits),
        distinct_chemistries=len(symmetry_signatures),
        symmetry_equivalent_solutions=len(best) if len(symmetry_signatures) == 1 else 0,
        template_name=template_obj.name if template_obj else None,
        template_expected_formed=(
            int(expected["form"]) if expected and "form" in expected else None
        ),
        template_penalty=chosen_penalty if expected is not None else None,
        template_ok=template_ok,
        relaxed_colours=relaxed_used,
        diagnostics=tuple(diagnostics),
        runtime_ms=int((time.monotonic() - started) * 1000),
    )


def _mapped_smiles(molecule: Chem.Mol, atom_map: Mapping[int, int]) -> str:
    editable = Chem.RWMol(molecule)
    for index, map_number in atom_map.items():
        editable.GetAtomWithIdx(int(index)).SetAtomMapNum(int(map_number))
    result = editable.GetMol()
    Chem.SanitizeMol(result)
    return Chem.MolToSmiles(result)


# ---------------------------------------------------------------------------
# Row-level curation: structure_candidates.v1 -> approved_edits.v1
# ---------------------------------------------------------------------------


@dataclass
class RowMapping:
    """Per-row mapping outcome plus the promotion decision."""

    source_row_id: str
    status: str
    result: MappingResult
    reason: str | None = None

    @property
    def promotable(self) -> bool:
        return self.status == STATUS_OK and not (self.result.hydrogen_changes or 0)

    def to_payload(self) -> dict[str, Any]:
        return {
            "source_row_id": self.source_row_id,
            "status": self.status,
            "promotable": self.promotable,
            "reason": self.reason,
            "mapping": self.result.to_payload(),
        }


def _species_charge_mult(molecule: Chem.Mol) -> tuple[int, int]:
    charge = int(Chem.GetFormalCharge(molecule))
    radicals = sum(int(atom.GetNumRadicalElectrons()) for atom in molecule.GetAtoms())
    return charge, radicals + 1


def _role_for_component(molecule: Chem.Mol, index: int, total: int) -> str:
    if total == 1:
        return "active_species"
    if _NITRONE_SMARTS is not None and molecule.HasSubstructMatch(_NITRONE_SMARTS):
        return "active_species"
    return "dipolarophile"


def map_structure_rows(
    candidates: Mapping[str, Any],
    *,
    template: str = "[3+2]",
    max_bond_changes: int = DEFAULT_MAX_BOND_CHANGES,
    max_solutions: int = DEFAULT_MAX_SOLUTIONS,
    node_limit: int = DEFAULT_NODE_LIMIT,
    time_limit_s: float | None = DEFAULT_TIME_LIMIT_S,
    limit: int | None = None,
) -> list[RowMapping]:
    """Map every ``structure_candidates.v1`` row (one product per row)."""

    rows = candidates.get("rows") if isinstance(candidates, Mapping) else None
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise contracts.ContractError("structure candidates has no 'rows' sequence")

    outcomes: list[RowMapping] = []
    for index, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            raise contracts.ContractError(f"structure candidates.rows[{index}] must be an object")
        if limit is not None and len(outcomes) >= limit:
            break
        row_id = str(raw.get("source_row_id") or "").strip()
        if not row_id:
            raise contracts.ContractError(f"structure candidates.rows[{index}] has no source_row_id")
        substrate = str(raw.get("substrate_smiles") or "").strip()
        product = str(raw.get("product_smiles") or "").strip()
        if not substrate or not product:
            outcomes.append(
                RowMapping(
                    source_row_id=row_id,
                    status=STATUS_INVALID,
                    result=MappingResult(
                        status=STATUS_INVALID,
                        reactant_smiles=(substrate,),
                        product_smiles=(product,),
                        diagnostics=("missing substrate_smiles or product_smiles",),
                    ),
                    reason="missing_structure",
                )
            )
            continue
        result = map_reaction(
            substrate,
            product,
            template=template,
            max_bond_changes=max_bond_changes,
            max_solutions=max_solutions,
            node_limit=node_limit,
            time_limit_s=time_limit_s,
        )
        reason = None
        if result.status != STATUS_OK:
            reason = result.status
        elif result.hydrogen_changes:
            reason = f"hydrogen_count_changes:{result.hydrogen_changes}"
        elif result.template_penalty:
            reason = f"template_penalty:{result.template_penalty}"
        outcomes.append(RowMapping(source_row_id=row_id, status=result.status, result=result, reason=reason))
    return outcomes


def build_approved_edits(
    candidates: Mapping[str, Any],
    *,
    template: str = "[3+2]",
    outcomes: Sequence[RowMapping] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Promote cleanly mapped rows into an ``approved_edits.v1`` payload.

    Rows with a non-ok status (ambiguous, template mismatch, hydrogen changes,
    stoichiometry mismatch) are deliberately left out; they belong in the
    mapping report and in manual review, never silently in the graph.
    """

    if outcomes is None:
        outcomes = map_structure_rows(candidates, template=template, **kwargs)

    edits: list[dict[str, Any]] = []
    for outcome in outcomes:
        if not outcome.promotable:
            continue
        result = outcome.result
        row_id = outcome.source_row_id
        species: list[dict[str, Any]] = []
        reactant_mols: list[Chem.Mol] = []
        for index, (smiles, mapped) in enumerate(zip(result.reactant_smiles, result.mapped_reactants)):
            molecule = _require_mol(smiles, f"{row_id}.reactant[{index}]")
            reactant_mols.append(molecule)
            charge, multiplicity = _species_charge_mult(molecule)
            species.append(
                {
                    "species_id": f"sp_{row_id}_{index + 1}",
                    "role": _role_for_component(molecule, index, len(result.reactant_smiles)),
                    "smiles": smiles,
                    "mapped_smiles": mapped,
                    "charge": charge,
                    "multiplicity": multiplicity,
                }
            )
        product_mol = _require_mol(result.product_smiles[0], f"{row_id}.product")
        product_charge, product_multiplicity = _species_charge_mult(product_mol)
        product_id = f"sp_{row_id}_product"
        species.append(
            {
                "species_id": product_id,
                "role": "product",
                "smiles": result.product_smiles[0],
                "mapped_smiles": result.mapped_product,
                "charge": product_charge,
                "multiplicity": product_multiplicity,
            }
        )
        step_id = f"st_{row_id}_cycloaddition"
        pathway_id = f"pw_{row_id}_main"
        edits.append(
            {
                "edit_id": f"ed_{row_id}",
                "source_row_id": row_id,
                "approved": True,
                "reaction_type": template,
                "review_status": "approved",
                "notes": (
                    f"graph mapper: {result.bond_changes} bond changes "
                    f"({result.edit_counts}), {result.symmetry_equivalent_solutions or result.solutions} "
                    "symmetry-equivalent solutions, hydrogen changes 0"
                ),
                "mapping": {
                    "rxn_smiles_mapped": result.rxn_smiles_mapped,
                    "map_status": result.map_status,
                    "mapping_confidence": round(result.mapping_confidence, 6),
                    "core_bond_changes": result.core_bond_changes,
                },
                "species": species,
                "steps": [
                    {
                        "step_id": step_id,
                        "reactants": [item["species_id"] for item in species if item["role"] != "product"],
                        "products": [product_id],
                        "transition_state_id": None,
                        "review_status": "approved",
                    }
                ],
                "pathways": [
                    {
                        "pathway_id": pathway_id,
                        "kind": "main",
                        "product_species_id": product_id,
                        "step_ids": [step_id],
                        "endpoint_basis": "explicit_product",
                        "review_status": "approved",
                    }
                ],
            }
        )

    return {
        "schema_version": "approved_edits.v1",
        "template": template,
        "edits": edits,
    }


def build_mapping_report(
    candidates: Mapping[str, Any],
    *,
    template: str = "[3+2]",
    outcomes: Sequence[RowMapping] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Return a ``mapping_report.v1`` payload for a candidates file."""

    if outcomes is None:
        outcomes = map_structure_rows(candidates, template=template, **kwargs)
    counts = Counter(outcome.status for outcome in outcomes)
    return {
        "schema_version": MAPPING_REPORT_SCHEMA,
        "template": template,
        "created_utc": contracts.utc_now_iso(),
        "summary": {
            "rows": len(outcomes),
            "promotable": sum(1 for outcome in outcomes if outcome.promotable),
            "ok": int(counts.get(STATUS_OK, 0)),
            "ambiguous": int(counts.get(STATUS_AMBIGUOUS, 0)),
            "template_mismatch": int(counts.get(STATUS_TEMPLATE_MISMATCH, 0)),
            "no_mapping": int(counts.get(STATUS_NO_MAPPING, 0)),
            "search_timeout": int(counts.get(STATUS_SEARCH_TIMEOUT, 0)),
            "stoichiometry_mismatch": int(counts.get(STATUS_STOICHIOMETRY, 0)),
            "invalid": int(counts.get(STATUS_INVALID, 0)),
        },
        "rows": [outcome.to_payload() for outcome in outcomes],
    }
