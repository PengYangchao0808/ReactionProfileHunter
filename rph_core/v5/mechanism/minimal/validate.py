"""Independent validator for RPH-P Minimal V1.0 reaction graphs.

``validate_reaction(graph)`` audits a ``core_reaction_graph.v1`` or a
``completed_reaction_graph.v1`` payload and returns an
``rph_p_validation.v1`` report payload (see
:class:`rph_core.v5.mechanism.minimal.models.ValidationReport`).

Design rules
------------
* **Independent of the producers.**  Nothing from the reaction-centre executor
  (``center.py``), the recovery tools (``inspect.py``/``transform.py``), the
  dissipation/compilation workstream (``dissipation.py``/``compile.py``) is
  imported.  Every claim in the graph is re-derived here from the payload: the
  molecules are re-built with RDKit from ``species.smiles``, the declared
  ``bond_changes`` are replayed with an independent RWMol implementation, and
  product identity is compared with a symmetry-tolerant fragment canonical
  SMILES comparison.
* **Layered.**  Contract layer (schema/hash/graph-id), species layer (identity,
  formula, charge, multiplicity, AtomUIDs, atom maps), core-chemistry layer
  (replay, conservation, bond-change semantics, spectator skeleton/stereo,
  referential integrity) and, for completed graphs, the completed-graph layer
  (reference closure, compute coverage, denominator sets, frozen model spec,
  evidence-state honesty, one-count-per-loss, no self-certified validation).
* **Deterministic and non-mutating.**  The input payload is deep-copied first;
  no RNG, no clock inside the report (``created_utc`` stays empty so two runs
  over the same graph are byte-identical).
* **Never raise on a bad graph.**  Every layer is guarded: a malformed value
  becomes a failing check, not an exception.  Only a non-graph input raises
  :class:`rph_core.v5.contracts.ContractError`.
* **Golden enumeration counts.**  The validator API takes only the graph.
  ``check_goldens(graph, goldens)`` is a separate function returning
  ``validation_check`` payloads; the benchmark and the fault-injection tests
  call it directly.  ``validate_reaction(graph, goldens=...)`` optionally
  merges those checks into the report (the frozen ``api.validate_reaction``
  wrapper calls the graph-only form).

Documented limitations (contract gaps reported to the integration owner)
------------------------------------------------------------------------
* The graph carries rule *references* (``rule_id``/``version``/``content_hash``)
  but not the rule *content*, so the validator cannot decide from the graph
  alone whether a bond change lies inside the rule's declared reaction centre.
  The spectator-skeleton check therefore uses two graph-internal criteria:
  (a) no bond-order/connectivity difference may be visible on a bond whose two
  mapped atoms are both outside the declared change endpoints, and (b) for
  intermolecular steps every connected cluster of bond edits must contain at
  least one inter-fragment (forming/breaking) edit.  A producer that edits a
  spectator atom *and* declares that edit in ``bond_changes`` and in a
  consistently re-built product species is not distinguishable without the
  rule content.
* **Step charge changes (contract revision 2).**  ``steps[].charge_changes``
  (``{"atom": <AtomUID>, "to": <int>}``) are frozen step chemistry: they enter
  ``models.core_graph_hash`` and are applied by the independent replay after
  the bond changes.  A charge-change atom must resolve inside the step
  reactants (an AtomUID naming a product species cannot be applied while
  replaying from the reactants); applying it must leave a molecule that
  sanitises.  Legacy graphs that predate ``charge_changes`` are still replayed:
  for those, the formal charge of a *touched* atom that entered the edit with a
  non-zero charge is re-derived from its post-edit valence
  (``q = valence - default_valence``).  That valence heuristic reconstructs the
  nitrone ``N+-O- -> N-O`` neutralisation of the frozen demonstration fixtures
  but is not a chemical proof; it never overrides an explicit charge change.
* The completed graph stores a dissipation reaction node's ``evidence_state``
  and the edge ``compute_class``, but not the dissipation edge ``kind``
  (``EXPLICIT_EDGE``/``HYPOTHETICAL_EDGE``/``EFFECTIVE_CHANNEL``) nor the
  ``loss_type``, so "hypothetical evidence presented as an observed edge" can
  only be checked through the evidence-state / ``bond_changes`` / job-class
  consistency, not by matching the frozen ``DISSIPATION_KINDS`` vocabulary.
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Iterable, Mapping, Sequence

from rdkit import Chem

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import models, molecule

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Check identifiers (stable; tests, goldens and the benchmark reference them)
# ---------------------------------------------------------------------------

CHECK_CONTRACT_SCHEMA = "contract.schema"
CHECK_CONTRACT_HASH = "contract.graph_hash"
CHECK_CONTRACT_GRAPH_ID = "contract.graph_id"
CHECK_CONTRACT_CORE_EMBED = "contract.core_graph_embed"

CHECK_SPECIES_IDENTITY = "species.identity"
CHECK_SPECIES_CANONICAL = "species.canonical_smiles"
CHECK_SPECIES_FORMULA = "species.formula"
CHECK_SPECIES_CHARGE = "species.charge"
CHECK_SPECIES_MULTIPLICITY = "species.multiplicity"
CHECK_SPECIES_STEREO_FLAG = "species.stereo_defined"
CHECK_SPECIES_ATOM_UIDS = "species.atom_uids"
CHECK_SPECIES_ATOM_MAPS = "species.atom_maps"

CHECK_CORE_REFERENTIAL = "core.referential_integrity"
CHECK_CORE_COVERAGE = "core.coverage_consistency"
CHECK_CORE_PATHWAY_PRODUCT = "core.pathway_product"
CHECK_CORE_BOND_SEMANTICS = "core.bond_change_semantics"
CHECK_CORE_REPLAY_IDENTITY = "core.replay_product_identity"
CHECK_CORE_CONSERVATION_FORMULA = "core.conservation_formula"
CHECK_CORE_CONSERVATION_CHARGE = "core.conservation_charge"
CHECK_CORE_CONSERVATION_SPIN = "core.conservation_spin"
CHECK_CORE_SPECTATOR_SKELETON = "core.spectator_skeleton"
CHECK_CORE_SPECTATOR_STEREO = "core.spectator_stereo"
CHECK_CORE_ATOM_MAP_ENDPOINTS = "core.atom_map_endpoints"
CHECK_CORE_CHARGE_CHANGES = "core.charge_changes"

CHECK_COMPLETED_CLOSURE = "completed.reference_closure"
CHECK_COMPLETED_COMPUTE_COVERAGE = "completed.compute_coverage"
CHECK_COMPLETED_DENOMINATORS = "completed.denominator_sets"
CHECK_COMPLETED_MODEL_SPEC = "completed.model_spec"
CHECK_COMPLETED_EVIDENCE_STATE = "completed.evidence_state"
CHECK_COMPLETED_ONE_COUNT_PER_LOSS = "completed.one_count_per_loss"
CHECK_COMPLETED_VALIDATION_BLOCK = "completed.validation_not_self_certified"

CHECK_GOLDEN_PATH_COUNT = "golden.path_count"
CHECK_GOLDEN_PATH_IDS = "golden.path_ids"
CHECK_GOLDEN_PRODUCT_COUNT = "golden.product_count"
CHECK_GOLDEN_PRODUCT_IDS = "golden.product_ids"
CHECK_GOLDEN_FORMING_BONDS = "golden.forming_bonds"
CHECK_GOLDEN_FULL_CORE_PES = "golden.full_core_pes"
CHECK_GOLDEN_DISSIPATION_EDGES = "golden.dissipation_edges"
CHECK_GOLDEN_CORE_HASH = "golden.core_graph_hash"
CHECK_GOLDEN_COMPLETED_HASH = "golden.completed_graph_hash"

#: Evidence states frozen for completed reaction nodes (``models`` has no
#: vocabulary constant for them yet).
EVIDENCE_STATES = ("confirmed", "hypothetical", "effective")

#: Core-path job classes that are explicitly declared as "computable here".
CORE_PATH_JOB_CLASSES = ("FULL_CORE_PES", "NO_COMPUTE")

#: Keys a frozen ``model_spec.masks`` block must carry.
MODEL_MASK_KEYS = (
    "direct_activation_closes_generation_loss",
    "one_count_per_loss",
    "single_observation_shared_stage_parameters",
)


# ---------------------------------------------------------------------------
# Small coercion helpers
# ---------------------------------------------------------------------------


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _declared_int(value: Any, *, label: str) -> tuple[int | None, str | None]:
    """Validate one declared ``charge``/``multiplicity`` field.

    Returns ``(value, problem)``: ``None``/``None`` for an explicit null,
    ``(int, None)`` for a valid integer, and ``(None, message)`` for anything
    else (a null identity is legal; a non-integer declaration is not).
    """

    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, f"declared {label} must be an integer or null, got {value!r}"
    if isinstance(value, int):
        return int(value), None
    if isinstance(value, float):
        if not value.is_integer():
            return None, f"declared {label} must be an integer or null, got {value!r}"
        return int(value), None
    text = str(value).strip()
    digits = text[1:] if text[:1] in ("+", "-") else text
    if digits.isdigit():
        return int(text), None
    return None, f"declared {label} must be an integer or null, got {value!r}"


def _scope(*parts: str) -> str:
    return ":".join(str(part) for part in parts)


def _bond_order(molecule_obj: Chem.Mol, bond: Chem.Bond) -> float:
    """Representation-independent bond order used by the replay diff."""

    if bond.GetIsAromatic():
        return 1.5
    return round(float(bond.GetBondTypeAsDouble()), 1)


def _bond_type_for_order(order: float) -> Chem.BondType:
    if abs(order - 1.5) < 1e-6:
        return Chem.BondType.AROMATIC
    if abs(order - 2.0) < 1e-6:
        return Chem.BondType.DOUBLE
    if abs(order - 3.0) < 1e-6:
        return Chem.BondType.TRIPLE
    return Chem.BondType.SINGLE


def _strip_atom_maps(molecule_obj: Chem.Mol) -> Chem.Mol:
    editable = Chem.RWMol(molecule_obj)
    for atom in editable.GetAtoms():
        atom.SetAtomMapNum(0)
    plain = editable.GetMol()
    Chem.SanitizeMol(plain)
    return plain


def _fragment_smiles(molecule_obj: Chem.Mol, *, isomeric: bool) -> list[str]:
    """Sorted canonical SMILES of every connected fragment."""

    fragments = Chem.GetMolFrags(molecule_obj, asMols=True, sanitizeFrags=False)
    return sorted(Chem.MolToSmiles(fragment, isomericSmiles=isomeric) for fragment in fragments)


def _element_isotope_counts(molecule_obj: Chem.Mol) -> dict[str, int]:
    counts: dict[str, int] = {}
    for atom in molecule_obj.GetAtoms():
        symbol = atom.GetSymbol()
        if symbol == "H":
            continue
        isotope = int(atom.GetIsotope())
        key = symbol if isotope == 0 else f"[{isotope}{symbol}]"
        counts[key] = counts.get(key, 0) + 1
    hydrogens = sum(int(atom.GetTotalNumHs()) for atom in molecule_obj.GetAtoms())
    if hydrogens:
        counts["H"] = counts.get("H", 0) + hydrogens
    return counts


def _radical_electrons(molecule_obj: Chem.Mol) -> int:
    return sum(int(atom.GetNumRadicalElectrons()) for atom in molecule_obj.GetAtoms())


def _declared_charge_total(species_payloads: Sequence[Mapping[str, Any]]) -> int | None:
    """Sum the declared charges, or ``None`` when any declaration is unresolved.

    Identity null semantics (design section 6.5): a null charge means "not
    resolved", so a declared-charge comparison must be skipped rather than
    silently summing it as neutral.
    """

    total = 0
    for payload in species_payloads:
        raw = payload.get("charge")
        if raw is None:
            return None
        try:
            total += int(raw)
        except (TypeError, ValueError):
            return None
    return total


def _combine_molecules(molecules: Sequence[Chem.Mol]) -> Chem.Mol:
    """Copy ``molecules`` into one disconnected molecule (no inter-fragment bonds)."""

    if not molecules:
        raise contracts.ContractError("cannot combine an empty molecule list")
    combined = Chem.RWMol(molecules[0])
    for source in molecules[1:]:
        offset = combined.GetNumAtoms()
        for atom in source.GetAtoms():
            combined.AddAtom(Chem.Atom(atom))
        for bond in source.GetBonds():
            combined.AddBond(
                offset + bond.GetBeginAtomIdx(),
                offset + bond.GetEndAtomIdx(),
                bond.GetBondType(),
            )
    product = combined.GetMol()
    Chem.SanitizeMol(product)
    return product


def _parse_species_smiles(payload: Mapping[str, Any], issues: list[str]) -> Chem.Mol | None:
    smiles = _text(payload.get("smiles"))
    if not smiles:
        issues.append(f"species {payload.get('species_id')!r} has no smiles")
        return None
    try:
        return molecule.parse_smiles(smiles)
    except ValueError as exc:
        issues.append(str(exc))
        return None


# ---------------------------------------------------------------------------
# Validation state collector
# ---------------------------------------------------------------------------


class _State:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self._seen: set[tuple[str, str]] = set()

    def add(
        self,
        check_id: str,
        status: str,
        *,
        scope: str = "graph",
        message: str = "",
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        # Keep one aggregate row per (check_id, scope): the first failure wins,
        # repeated passes collapse into it, so reports stay small and stable.
        key = (check_id, scope)
        if key in self._seen:
            for existing in self.checks:
                if (existing["check_id"], existing["scope"]) != key:
                    continue
                if existing["status"] == "fail" or status != "fail":
                    return existing
                existing["status"] = "fail"
                existing["message"] = message
                existing["details"] = dict(details or {})
                return existing
        check = models.validation_check(
            check_id,
            status,
            scope=scope,
            message=message,
            details=dict(details or {}),
        )
        self.checks.append(check)
        self._seen.add(key)
        return check

    def ok(self, check_id: str, *, scope: str = "graph", message: str = "", details: Mapping[str, Any] | None = None) -> None:
        self.add(check_id, "pass", scope=scope, message=message, details=details)

    def fail(self, check_id: str, *, scope: str = "graph", message: str = "", details: Mapping[str, Any] | None = None) -> None:
        self.add(check_id, "fail", scope=scope, message=message, details=details)

    def skip(self, check_id: str, *, scope: str = "graph", message: str = "", details: Mapping[str, Any] | None = None) -> None:
        self.add(check_id, "skip", scope=scope, message=message, details=details)

    def guard(self, check_id: str, scope: str) -> "_Guard":
        return _Guard(self, check_id, scope)


class _Guard:
    """Turns an unexpected exception inside one layer into a failing check."""

    def __init__(self, state: _State, check_id: str, scope: str) -> None:
        self.state = state
        self.check_id = check_id
        self.scope = scope

    def __enter__(self) -> "_Guard":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if exc_type is None:
            return False
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            return False
        self.state.fail(
            self.check_id,
            scope=self.scope,
            message=f"validator internal error: {exc}",
            details={"error": type(exc).__name__},
        )
        logger.debug("validate: guarded failure in %s", self.check_id, exc_info=exc)
        return True


# ---------------------------------------------------------------------------
# Contract layer
# ---------------------------------------------------------------------------


def _check_contract(state: _State, payload: Mapping[str, Any], *, completed: bool) -> None:
    validator = models.validate_completed_graph if completed else models.validate_core_graph
    label = models.SCHEMA_COMPLETED_GRAPH if completed else models.SCHEMA_CORE_GRAPH
    with state.guard(CHECK_CONTRACT_SCHEMA, "graph"):
        try:
            validator(payload)
        except contracts.ContractError as exc:
            state.fail(CHECK_CONTRACT_SCHEMA, message=str(exc), details={"schema": label})
        else:
            state.ok(CHECK_CONTRACT_SCHEMA, message=f"{label} schema and frozen validators pass")

    with state.guard(CHECK_CONTRACT_HASH, "graph"):
        if completed:
            expected = models.completed_graph_hash(payload)
            declared = _text(payload.get("completed_graph_hash"))
        else:
            expected = models.core_graph_hash(payload)
            declared = _text(payload.get("core_graph_hash"))
        if declared == expected:
            state.ok(CHECK_CONTRACT_HASH, message="declared content hash matches recomputed chemistry")
        else:
            state.fail(
                CHECK_CONTRACT_HASH,
                message="declared content hash does not match the recomputed chemistry",
                details={"declared": declared, "recomputed": expected},
            )

    with state.guard(CHECK_CONTRACT_GRAPH_ID, "graph"):
        core_for_hash = _text(payload.get("core_graph_hash"))
        if completed:
            expected_id = models.make_id("crg", {"completed_graph_hash": _text(payload.get("completed_graph_hash"))})
        else:
            expected_id = models.make_id("cg", {"core_graph_hash": core_for_hash})
        declared_id = _text(payload.get("graph_id"))
        if declared_id == expected_id:
            state.ok(CHECK_CONTRACT_GRAPH_ID, message="graph_id is deterministic from the content hash")
        else:
            state.fail(
                CHECK_CONTRACT_GRAPH_ID,
                message="graph_id is not the deterministic identifier of this chemistry",
                details={"declared": declared_id, "expected": expected_id},
            )


# ---------------------------------------------------------------------------
# Species layer
# ---------------------------------------------------------------------------


def _check_species(state: _State, species_payload: Mapping[str, Any]) -> None:
    species_id = _text(species_payload.get("species_id"))
    scope = _scope("species", species_id or "?")
    smiles = _text(species_payload.get("smiles"))
    issues: list[str] = []
    mol = _parse_species_smiles(species_payload, issues)
    if mol is None:
        state.fail(CHECK_SPECIES_CANONICAL, scope=scope, message="; ".join(issues))
        state.fail(CHECK_SPECIES_IDENTITY, scope=scope, message="cannot verify identity without a parsable SMILES")
        return
    natoms = mol.GetNumAtoms()
    charge_int, charge_problem = _declared_int(species_payload.get("charge"), label="charge")
    multiplicity_int, multiplicity_problem = _declared_int(
        species_payload.get("multiplicity"), label="multiplicity"
    )

    # identity (identity null semantics: an undeclared charge/spin enters the
    # content identity as ``null``; it is never silently folded into 0/1)
    identity_problems = [item for item in (charge_problem, multiplicity_problem) if item]
    if identity_problems:
        state.fail(
            CHECK_SPECIES_IDENTITY,
            scope=scope,
            message="cannot verify the species identity: " + "; ".join(identity_problems),
        )
    else:
        expected_id = models.species_id_for(smiles, charge_int, multiplicity_int)
        if expected_id == species_id:
            state.ok(CHECK_SPECIES_IDENTITY, scope=scope, message="species_id matches canonical smiles/charge/multiplicity")
        else:
            state.fail(
                CHECK_SPECIES_IDENTITY,
                scope=scope,
                message="species_id is not the content identity of the declared species",
                details={"declared": species_id, "expected": expected_id},
            )

    # canonical SMILES
    try:
        canonical = molecule.canonical_smiles(smiles)
    except ValueError as exc:  # pragma: no cover - parse already succeeded
        canonical = f"<error:{exc}>"
    if canonical == smiles:
        state.ok(CHECK_SPECIES_CANONICAL, scope=scope, message="smiles is canonical isomeric SMILES")
    else:
        state.fail(
            CHECK_SPECIES_CANONICAL,
            scope=scope,
            message="smiles is not the canonical isomeric SMILES",
            details={"declared": smiles, "canonical": canonical},
        )

    # formula
    formula = _text(species_payload.get("formula"))
    try:
        expected_formula = molecule.molecule_formula(smiles)
    except ValueError:  # pragma: no cover - parse already succeeded
        expected_formula = ""
    if formula and formula == expected_formula:
        state.ok(CHECK_SPECIES_FORMULA, scope=scope, message="declared formula matches the SMILES")
    else:
        state.fail(
            CHECK_SPECIES_FORMULA,
            scope=scope,
            message="declared formula does not match the SMILES",
            details={"declared": formula, "recomputed": expected_formula},
        )

    # charge
    if charge_problem is not None:
        state.fail(CHECK_SPECIES_CHARGE, scope=scope, message=charge_problem)
    elif charge_int is None:
        state.skip(
            CHECK_SPECIES_CHARGE,
            scope=scope,
            message="charge is not declared (null identity; real dispatch is gated by rule A4)",
        )
    else:
        try:
            actual_charge = molecule.formal_charge(smiles)
        except ValueError:  # pragma: no cover
            actual_charge = 0
        if actual_charge == charge_int:
            state.ok(CHECK_SPECIES_CHARGE, scope=scope, message="declared charge matches the SMILES")
        else:
            state.fail(
                CHECK_SPECIES_CHARGE,
                scope=scope,
                message="declared charge does not match the SMILES formal charge",
                details={"declared": charge_int, "recomputed": actual_charge},
            )

    # multiplicity vs radical electrons (frozen convention: multiplicity 1 for
    # closed-shell species; a multiplet must have unpaired electrons)
    if multiplicity_problem is not None:
        state.fail(CHECK_SPECIES_MULTIPLICITY, scope=scope, message=multiplicity_problem)
    elif multiplicity_int is None:
        state.skip(
            CHECK_SPECIES_MULTIPLICITY,
            scope=scope,
            message="multiplicity is not declared (null identity; real dispatch is gated by rule A4)",
        )
    else:
        radicals = _radical_electrons(mol)
        if radicals == 0:
            valid_multiplicity = multiplicity_int == 1
        else:
            valid_multiplicity = multiplicity_int == radicals + 1
        if valid_multiplicity:
            state.ok(CHECK_SPECIES_MULTIPLICITY, scope=scope, message="multiplicity is consistent with the spin state")
        else:
            state.fail(
                CHECK_SPECIES_MULTIPLICITY,
                scope=scope,
                message="multiplicity is inconsistent with the unpaired electrons in the SMILES",
                details={"declared": multiplicity_int, "radical_electrons": radicals},
            )

    # stereo_defined flag (frozen: canonical isomeric != canonical non-isomeric)
    try:
        stereo_defined = molecule.is_stereo_defined(smiles)
    except ValueError:  # pragma: no cover
        stereo_defined = False
    if bool(species_payload.get("stereo_defined")) == bool(stereo_defined):
        state.ok(CHECK_SPECIES_STEREO_FLAG, scope=scope, message="stereo_defined flag matches the SMILES")
    else:
        state.fail(
            CHECK_SPECIES_STEREO_FLAG,
            scope=scope,
            message="stereo_defined flag does not match whether the SMILES carries stereo",
            details={"declared": bool(species_payload.get("stereo_defined")), "recomputed": bool(stereo_defined)},
        )

    # AtomUIDs: belong to the species and cover [0, natoms), in parse order
    raw_uids = _as_list(species_payload.get("atom_uids"))
    uid_issues: list[str] = []
    if len(raw_uids) != natoms:
        uid_issues.append(f"expected {natoms} atom_uids, got {len(raw_uids)}")
    covered: set[int] = set()
    for position, raw_uid in enumerate(raw_uids):
        try:
            parsed = models.AtomUID.parse(raw_uid)
        except contracts.ContractError as exc:
            uid_issues.append(str(exc))
            continue
        if parsed.species_id != species_id:
            uid_issues.append(f"atom_uids[{position}]={raw_uid!r} belongs to {parsed.species_id!r}")
        if parsed.atom_index != position:
            uid_issues.append(f"atom_uids[{position}]={raw_uid!r} is out of parse order")
        if parsed.atom_index in covered:
            uid_issues.append(f"atom_uids[{position}]={raw_uid!r} duplicates an atom occurrence")
        covered.add(parsed.atom_index)
    missing = sorted(set(range(natoms)) - covered)
    if missing:
        uid_issues.append(f"missing atom indices {missing}")
    if uid_issues:
        state.fail(CHECK_SPECIES_ATOM_UIDS, scope=scope, message="; ".join(uid_issues))
    else:
        state.ok(CHECK_SPECIES_ATOM_UIDS, scope=scope, message=f"{natoms} AtomUIDs cover the canonical parse order")

    # atom maps: length parallel to the parse order and bijective where present
    raw_maps = _as_list(species_payload.get("atom_maps"))
    map_issues: list[str] = []
    if raw_maps:
        if len(raw_maps) != natoms:
            map_issues.append(f"expected {natoms} atom_maps, got {len(raw_maps)}")
        seen: dict[int, int] = {}
        for position, value in enumerate(raw_maps):
            if value is None:
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                map_issues.append(f"atom_maps[{position}]={value!r} is not an integer")
                continue
            if number in seen:
                map_issues.append(
                    f"atom_maps[{position}]={number} duplicates atom_maps[{seen[number]}]"
                )
            else:
                seen[number] = position
    if map_issues:
        state.fail(CHECK_SPECIES_ATOM_MAPS, scope=scope, message="; ".join(map_issues))
    elif raw_maps:
        state.ok(CHECK_SPECIES_ATOM_MAPS, scope=scope, message="atom maps are length-matched and bijective where present")
    else:
        state.skip(
            CHECK_SPECIES_ATOM_MAPS,
            scope=scope,
            message="species carries no atom maps (outside the projected core)",
        )


def _check_all_species(state: _State, species_list: Sequence[Any]) -> None:
    for raw in species_list:
        if not isinstance(raw, Mapping):
            state.fail(
                CHECK_SPECIES_IDENTITY,
                scope="species:?",
                message=f"species entry is not a JSON object: {type(raw).__name__}",
            )
            continue
        with state.guard(CHECK_SPECIES_IDENTITY, _scope("species", _text(raw.get("species_id")) or "?")):
            _check_species(state, raw)


# ---------------------------------------------------------------------------
# Core chemistry: independent replay
# ---------------------------------------------------------------------------


class _StepReplay:
    """Result of independent replay of one reaction step."""

    def __init__(self) -> None:
        self.issues: list[str] = []
        self.semantics_issues: list[str] = []
        self.spectator_issues: list[str] = []
        self.stereo_issues: list[str] = []
        self.map_issues: list[str] = []
        self.charge_issues: list[str] = []
        self.replayed_products: list[str] = []
        self.bond_change_count = 0
        self.ok = False


def _collect_charge_changes(
    step: Mapping[str, Any],
    uid_to_combined: Mapping[tuple[str, int], int],
    reactant_ids: Sequence[str],
    product_ids: Sequence[str],
) -> tuple[dict[int, int], list[str]]:
    """Resolve ``step.charge_changes`` (contract revision 2) onto reactant atoms.

    Charge changes are part of the frozen step chemistry (they enter
    ``models.core_graph_hash``), so the replay must apply them instead of
    inferring the neutralisation from valence.  Every entry must name an atom
    that exists inside the step; an AtomUID naming a *product* species cannot be
    applied while replaying from the reactants and is reported as a failure.
    """

    explicit: dict[int, int] = {}
    issues: list[str] = []
    reactant_set = set(reactant_ids)
    product_set = set(product_ids)
    for index, entry in enumerate(_as_list(step.get("charge_changes"))):
        label = f"charge_changes[{index}]"
        if not isinstance(entry, Mapping):
            issues.append(f"{label} is not a JSON object")
            continue
        raw_atom = entry.get("atom")
        try:
            parsed = models.AtomUID.parse(raw_atom)
        except contracts.ContractError as exc:
            issues.append(f"{label}: {exc}")
            continue
        try:
            target_charge = int(entry.get("to"))
        except (TypeError, ValueError):
            issues.append(f"{label}.to is not an integer: {entry.get('to')!r}")
            continue
        if parsed.species_id in reactant_set:
            combined_index = uid_to_combined.get((parsed.species_id, parsed.atom_index))
            if combined_index is None:
                issues.append(f"{label} atom {raw_atom!r} is outside the step reactants")
                continue
        elif parsed.species_id in product_set:
            issues.append(
                f"{label} atom {raw_atom!r} names a product species; charge changes "
                "must name an atom of the step reactants"
            )
            continue
        else:
            issues.append(f"{label} atom {raw_atom!r} is outside the step")
            continue
        if combined_index in explicit and explicit[combined_index] != target_charge:
            issues.append(
                f"{label} conflicts with an earlier charge change on {raw_atom!r} "
                f"({explicit[combined_index]} != {target_charge})"
            )
            continue
        explicit[combined_index] = target_charge
    return explicit, issues


def _reactant_offsets(
    reactant_ids: Sequence[str], species_by_id: Mapping[str, Mapping[str, Any]]
) -> dict[str, int]:
    offsets: dict[str, int] = {}
    offset = 0
    for species_id in reactant_ids:
        if species_id in offsets:
            continue
        payload = species_by_id.get(species_id)
        if payload is None:
            continue
        smiles = _text(payload.get("smiles"))
        try:
            count = molecule.atom_count(smiles)
        except ValueError:
            count = len(_as_list(payload.get("atom_uids")))
        offsets[species_id] = offset
        offset += count
    return offsets


def _build_reactant_complex(
    reactant_ids: Sequence[str],
    species_by_id: Mapping[str, Mapping[str, Any]],
    issues: list[str],
) -> tuple[Chem.RWMol | None, dict[str, int], dict[tuple[str, int], int]]:
    """Build one RWMol from the step reactants; return species offsets and
    a map from ``(species_id, atom_index)`` to combined atom index."""

    offsets = _reactant_offsets(reactant_ids, species_by_id)
    combined: Chem.RWMol | None = None
    uid_to_combined: dict[tuple[str, int], int] = {}
    for species_id in reactant_ids:
        payload = species_by_id.get(species_id)
        if payload is None:
            issues.append(f"reactant {species_id!r} is not a declared species")
            continue
        mol = _parse_species_smiles(payload, issues)
        if mol is None:
            continue
        mol = _strip_atom_maps(mol)
        if combined is None:
            combined = Chem.RWMol(mol)
        else:
            offset = combined.GetNumAtoms()
            for atom in mol.GetAtoms():
                combined.AddAtom(Chem.Atom(atom))
            for bond in mol.GetBonds():
                combined.AddBond(
                    offset + bond.GetBeginAtomIdx(),
                    offset + bond.GetEndAtomIdx(),
                    bond.GetBondType(),
                )
    if combined is None:
        return None, offsets, uid_to_combined
    for species_id, offset in offsets.items():
        payload = species_by_id.get(species_id) or {}
        try:
            count = molecule.atom_count(_text(payload.get("smiles")))
        except ValueError:
            continue
        for atom_index in range(count):
            uid_to_combined.setdefault((species_id, atom_index), offset + atom_index)
    return combined, offsets, uid_to_combined


def _resolve_endpoint(
    raw_uid: Any,
    uid_to_combined: Mapping[tuple[str, int], int],
    issues: list[str],
) -> int | None:
    try:
        parsed = models.AtomUID.parse(raw_uid)
    except contracts.ContractError as exc:
        issues.append(str(exc))
        return None
    index = uid_to_combined.get((parsed.species_id, parsed.atom_index))
    if index is None:
        issues.append(f"bond-change endpoint {raw_uid!r} does not resolve inside the step reactants")
        return None
    return index


def _normalise_touched_charges(combined: Chem.RWMol, touched: Iterable[int]) -> None:
    """Re-derive formal charges of touched, originally charged atoms from valence.

    Bond changes carry no charge bookkeeping; the nitrone ``N+-O-`` centre is
    neutralised by its new sigma bond.  Only atoms that entered the edit with a
    non-zero formal charge are re-derived, so neutral carbon centres are never
    reinterpreted as carbanions.
    """

    periodic = Chem.GetPeriodicTable()
    for index in sorted(set(touched)):
        atom = combined.GetAtomWithIdx(index)
        if atom.GetFormalCharge() == 0:
            continue
        valence = int(round(sum(bond.GetBondTypeAsDouble() for bond in atom.GetBonds())))
        default_valence = int(periodic.GetDefaultValence(atom.GetAtomicNum()))
        if default_valence <= 0:
            continue
        atom.SetFormalCharge(valence - default_valence)
        atom.SetNoImplicit(True)


def _declared_change_pairs(
    step: Mapping[str, Any],
    uuid_to_combined: Mapping[tuple[str, int], int],
    issues: list[str],
) -> dict[tuple[int, int], tuple[str, float]]:
    declared: dict[tuple[int, int], tuple[str, float]] = {}
    for change in _as_list(step.get("bond_changes")):
        if not isinstance(change, Mapping):
            issues.append("bond change entry is not a JSON object")
            continue
        left = _resolve_endpoint(change.get("a"), uuid_to_combined, issues)
        right = _resolve_endpoint(change.get("b"), uuid_to_combined, issues)
        if left is None or right is None:
            continue
        if left == right:
            issues.append(f"bond change endpoints collapsed onto atom {left}")
            continue
        try:
            order = float(change.get("order") or 0.0)
        except (TypeError, ValueError):
            order = 0.0
        key = (min(left, right), max(left, right))
        if key in declared:
            issues.append(f"duplicate bond change on atoms {key}")
            continue
        declared[key] = (_text(change.get("op")), order)
    return declared


def _product_bonds_under_match(
    product_mol: Chem.Mol, match: Sequence[int]
) -> dict[tuple[int, int], float]:
    inverse = {product_index: replayed_index for replayed_index, product_index in enumerate(match)}
    bonds: dict[tuple[int, int], float] = {}
    for bond in product_mol.GetBonds():
        left = inverse.get(bond.GetBeginAtomIdx())
        right = inverse.get(bond.GetEndAtomIdx())
        if left is None or right is None:
            continue
        key = (min(left, right), max(left, right))
        bonds[key] = _bond_order(product_mol, bond)
    return bonds


def _diff_against_declared(
    replayed_bonds: Mapping[tuple[int, int], float],
    product_bonds: Mapping[tuple[int, int], float],
    declared: Mapping[tuple[int, int], tuple[str, float]],
    touched: set[int],
) -> tuple[list[str], list[str]]:
    semantics: list[str] = []
    spectator: list[str] = []
    all_pairs = set(replayed_bonds) | set(product_bonds) | set(declared)
    for pair in sorted(all_pairs):
        left, right = pair
        reactant_order = replayed_bonds.get(pair, 0.0)
        product_order = product_bonds.get(pair, 0.0)
        entry = declared.get(pair)
        if entry is None:
            if abs(reactant_order - product_order) < 1e-6:
                continue
            if left not in touched and right not in touched:
                spectator.append(
                    f"bond {left}-{right} changes order {reactant_order}->{product_order} "
                    "without being declared as a bond change"
                )
            else:
                semantics.append(
                    f"bond {left}-{right} changes order {reactant_order}->{product_order} "
                    "but no bond change is declared"
                )
            continue
        op, declared_order = entry
        if op == "form":
            if abs(reactant_order) > 1e-6:
                semantics.append(f"form {left}-{right}: bond already present in the reactants")
            if abs(product_order) < 1e-6:
                semantics.append(f"form {left}-{right}: bond absent from the declared product")
            elif abs(product_order - declared_order) > 1e-6:
                semantics.append(
                    f"form {left}-{right}: declared order {declared_order} != product order {product_order}"
                )
        elif op == "break":
            if abs(reactant_order) < 1e-6:
                semantics.append(f"break {left}-{right}: bond absent from the reactants")
            if abs(product_order) > 1e-6:
                semantics.append(f"break {left}-{right}: bond still present in the declared product")
        elif op == "change_order":
            if abs(reactant_order) < 1e-6:
                semantics.append(f"change_order {left}-{right}: bond absent from the reactants")
            elif abs(product_order) < 1e-6:
                semantics.append(f"change_order {left}-{right}: bond absent from the product")
            elif abs(product_order - declared_order) > 1e-6:
                semantics.append(
                    f"change_order {left}-{right}: declared order {declared_order} "
                    f"!= product order {product_order}"
                )
        else:  # pragma: no cover - contract layer already rejects unknown ops
            semantics.append(f"unknown bond-change op {op!r} on {left}-{right}")
    return semantics, spectator


def _spectator_centre_closure(
    step: Mapping[str, Any],
    uuid_to_combined: Mapping[tuple[str, int], int],
    reactant_ids: Sequence[str],
) -> list[str]:
    """Every cluster of bond edits must touch the inter-fragment reaction centre.

    For an intermolecular step a bond edit that is disconnected (by shared
    atoms) from every inter-fragment edit edits a spectator skeleton without
    declaring a reaction centre.  Intramolecular steps (one reactant species)
    are skipped: there the whole molecule is the candidate centre.
    """

    if len(set(reactant_ids)) < 2:
        return []
    nodes: list[tuple[tuple[int, int], str]] = []
    for change in _as_list(step.get("bond_changes")):
        if not isinstance(change, Mapping):
            continue
        left = uuid_to_combined.get(_endpoint_key(change.get("a")))
        right = uuid_to_combined.get(_endpoint_key(change.get("b")))
        if left is None or right is None:
            continue
        nodes.append(((min(left, right), max(left, right)), _text(change.get("op"))))
    parent = list(range(len(nodes)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for left_index in range(len(nodes)):
        for right_index in range(left_index + 1, len(nodes)):
            if set(nodes[left_index][0]) & set(nodes[right_index][0]):
                root_left = find(left_index)
                root_right = find(right_index)
                if root_left != root_right:
                    parent[root_right] = root_left
    clusters: dict[int, list[int]] = {}
    for index in range(len(nodes)):
        clusters.setdefault(find(index), []).append(index)
    issues: list[str] = []
    species_of_atom = {
        combined_index: uid_species
        for (uid_species, _atom_index), combined_index in uuid_to_combined.items()
    }
    for members in clusters.values():
        cross_fragment = False
        for member_index in members:
            pair = nodes[member_index][0]
            if len({species_of_atom.get(pair[0]), species_of_atom.get(pair[1])} - {None}) > 1:
                cross_fragment = True
                break
        if cross_fragment:
            continue
        atoms = sorted({atom for member_index in members for atom in nodes[member_index][0]})
        issues.append(
            f"bond edits on atoms {atoms} form a cluster with no inter-fragment "
            "reaction-centre edit (undeclared spectator skeleton change)"
        )
    return issues


def _endpoint_key(raw_uid: Any) -> tuple[str, int]:
    try:
        parsed = models.AtomUID.parse(raw_uid)
    except contracts.ContractError:
        return ("", -1)
    return (parsed.species_id, parsed.atom_index)


def _check_atom_map_endpoints(
    step: Mapping[str, Any],
    species_by_id: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Reactant/product atom-map multisets must agree for a mapped core step."""

    issues: list[str] = []
    reactant_ids = [_text(item) for item in _as_list(step.get("reactants"))]
    product_ids = [_text(item) for item in _as_list(step.get("products"))]
    reactant_maps: list[int] = []
    product_maps: list[int] = []
    for species_id, bucket in ((item, reactant_maps) for item in reactant_ids):
        payload = species_by_id.get(species_id) or {}
        raw = _as_list(payload.get("atom_maps"))
        if not raw or any(value is None for value in raw):
            return []
        bucket.extend(int(value) for value in raw)
    for species_id in product_ids:
        payload = species_by_id.get(species_id) or {}
        raw = _as_list(payload.get("atom_maps"))
        if not raw or any(value is None for value in raw):
            return []
        product_maps.extend(int(value) for value in raw)
    if sorted(reactant_maps) != sorted(product_maps):
        missing = sorted(set(reactant_maps) - set(product_maps))
        extra = sorted(set(product_maps) - set(reactant_maps))
        issues.append(
            "reactant/product atom-map sets disagree"
            + (f"; missing from products {missing}" if missing else "")
            + (f"; unexpected in products {extra}" if extra else "")
        )
        return issues
    for change in _as_list(step.get("bond_changes")):
        if not isinstance(change, Mapping):
            continue
        for side in ("a", "b"):
            key = _endpoint_key(change.get(side))
            payload = species_by_id.get(key[0]) or {}
            raw = _as_list(payload.get("atom_maps"))
            if not raw:
                continue
            if key[1] < 0 or key[1] >= len(raw) or raw[key[1]] is None:
                issues.append(
                    f"bond-change endpoint {change.get(side)!r} has no external atom-map number"
                )
    return issues


def _replay_step(
    step: Mapping[str, Any],
    species_by_id: Mapping[str, Mapping[str, Any]],
) -> _StepReplay:
    result = _StepReplay()
    if not isinstance(step, Mapping):
        result.issues.append("step entry is not a JSON object")
        return result
    reactant_ids = [_text(item) for item in _as_list(step.get("reactants"))]
    product_ids = [_text(item) for item in _as_list(step.get("products"))]
    if not reactant_ids or not product_ids:
        result.issues.append("step must declare reactants and products")
        return result
    if len(set(reactant_ids)) < len(reactant_ids):
        result.issues.append("repeated reactant species cannot be resolved by AtomUID occurrence")
    result.bond_change_count = len(_as_list(step.get("bond_changes")))

    combined, _offsets, uid_to_combined = _build_reactant_complex(
        reactant_ids, species_by_id, result.issues
    )
    if combined is None:
        return result
    if combined.GetNumAtoms() == 0:
        result.issues.append("reactant complex is empty")
        return result

    declared = _declared_change_pairs(step, uid_to_combined, result.issues)
    reactant_bonds: dict[tuple[int, int], float] = {}
    for bond in combined.GetBonds():
        key = (
            min(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()),
            max(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()),
        )
        reactant_bonds[key] = _bond_order(combined, bond)
    touched: set[int] = set()
    for pair in declared:
        touched.update(pair)
    # Contract revision 2: formal-charge edits are step chemistry.  Resolve
    # them first (reporting invalid endpoints) and apply them after the bond
    # changes; the valence heuristic below only covers legacy graphs that
    # predate ``charge_changes``.
    explicit_charges, charge_problems = _collect_charge_changes(
        step, uid_to_combined, reactant_ids, product_ids
    )
    result.charge_issues.extend(charge_problems)
    touched.update(explicit_charges)
    # A bond edit cluster that is disconnected from the inter-fragment centre is
    # an undeclared spectator skeleton change.  This runs before the chemistry
    # replay so it still reports when the tampered edit cannot even sanitize.
    try:
        result.spectator_issues.extend(
            _spectator_centre_closure(step, uid_to_combined, reactant_ids)
        )
    except Exception as exc:  # noqa: BLE001 - heuristic must not abort the audit
        result.issues.append(f"spectator centre closure check failed: {exc}")
    # every declared change must have resolved its endpoints
    declared_count = len(_as_list(step.get("bond_changes")))
    if len(declared) != declared_count:
        result.issues.append(
            f"{declared_count - len(declared)} bond change(s) could not be resolved to reactant atoms"
        )

    for pair, (op, order) in declared.items():
        left, right = pair
        bond = combined.GetBondBetweenAtoms(left, right)
        if op == "form":
            if bond is None:
                combined.AddBond(left, right, _bond_type_for_order(order))
        elif op == "break":
            if bond is not None:
                combined.RemoveBond(left, right)
        elif op == "change_order":
            if bond is None:
                result.issues.append(f"change_order on absent bond {left}-{right}")
            else:
                bond.SetBondType(_bond_type_for_order(order))
    for combined_index, target_charge in sorted(explicit_charges.items()):
        atom = combined.GetAtomWithIdx(combined_index)
        atom.SetFormalCharge(int(target_charge))
        atom.SetNoImplicit(True)
    _normalise_touched_charges(combined, touched - set(explicit_charges))

    replayed: Chem.Mol | None
    try:
        replayed = combined.GetMol()
        Chem.SanitizeMol(replayed)
    except Exception as exc:  # noqa: BLE001 - chemistry failure must be reported
        result.issues.append(f"replayed product is not a valid molecule: {exc}")
        if explicit_charges:
            result.charge_issues.append(
                f"applying charge_changes breaks valence/sanitisation: {exc}"
            )
        return result
    # Identity null semantics: a declared-null product charge skips the
    # declared-vs-replayed comparison instead of treating null as neutral.
    declared_charge = _declared_charge_total(
        [species_by_id.get(species_id) or {} for species_id in product_ids]
    )
    if declared_charge is not None:
        replayed_charge = int(Chem.GetFormalCharge(replayed))
        if replayed_charge != declared_charge:
            result.charge_issues.append(
                f"replayed product carries total charge {replayed_charge} but the declared "
                f"product carries {declared_charge}"
            )

    product_mols: list[Chem.Mol] = []
    for species_id in product_ids:
        payload = species_by_id.get(species_id)
        if payload is None:
            result.issues.append(f"product {species_id!r} is not a declared species")
            return result
        mol = _parse_species_smiles(payload, result.issues)
        if mol is None:
            return result
        product_mols.append(_strip_atom_maps(mol))
    try:
        declared_product = _combine_molecules(product_mols)
    except Exception as exc:  # noqa: BLE001
        result.issues.append(f"declared product complex is not a valid molecule: {exc}")
        return result

    try:
        result.replayed_products = _fragment_smiles(replayed, isomeric=True)
    except Exception:  # noqa: BLE001 - canonicalisation should not fail
        result.replayed_products = []

    # --- product identity ---------------------------------------------------
    stereo_defined = all(bool(species_by_id.get(item, {}).get("stereo_defined")) for item in product_ids)
    if replayed.GetNumAtoms() != declared_product.GetNumAtoms():
        result.issues.append(
            f"replay atom count {replayed.GetNumAtoms()} != declared product atom count "
            f"{declared_product.GetNumAtoms()}"
        )
    else:
        try:
            replayed_fragments = _fragment_smiles(replayed, isomeric=stereo_defined)
            declared_fragments = _fragment_smiles(declared_product, isomeric=stereo_defined)
        except Exception as exc:  # noqa: BLE001
            result.issues.append(f"cannot canonicalise replay/product fragments: {exc}")
            replayed_fragments = []
            declared_fragments = []
        if replayed_fragments != declared_fragments:
            result.issues.append(
                "replayed product "
                + (".".join(replayed_fragments) or "<none>")
                + " != declared product "
                + (".".join(declared_fragments) or "<none>")
                + ("" if stereo_defined else " (connectivity-only comparison)")
            )

    # --- bond-change semantics / spectator skeleton ------------------------
    if replayed.GetNumAtoms() == declared_product.GetNumAtoms():
        matches = declared_product.GetSubstructMatches(replayed, uniquify=False, maxMatches=256)
        best_semantics: list[str] | None = None
        best_spectator: list[str] | None = None
        if matches:
            for match in matches:
                product_bonds = _product_bonds_under_match(declared_product, match)
                semantics, spectator = _diff_against_declared(
                    reactant_bonds, product_bonds, declared, touched
                )
                if best_semantics is None or (
                    len(semantics), len(spectator)
                ) < (len(best_semantics), len(best_spectator or [])):
                    best_semantics = semantics
                    best_spectator = spectator
                if not semantics and not spectator:
                    break
        else:
            best_semantics = ["declared product is not isomorphic to the replayed product"]
            best_spectator = []
        result.semantics_issues = best_semantics or []
        result.spectator_issues = best_spectator or []

        # --- spectator stereo ---------------------------------------------
        if matches:
            result.stereo_issues = _spectator_stereo_issues(
                replayed, declared_product, matches, touched
            )
    else:
        result.semantics_issues.append("cannot compare bond changes: molecule sizes differ")

    # --- atom maps ----------------------------------------------------------
    result.map_issues = _check_atom_map_endpoints(step, species_by_id)

    result.ok = not (
        result.issues
        or result.semantics_issues
        or result.spectator_issues
        or result.stereo_issues
        or result.map_issues
        or result.charge_issues
    )
    return result


def _spectator_stereo_issues(
    replayed: Chem.Mol,
    declared_product: Chem.Mol,
    matches: Sequence[Sequence[int]],
    touched: set[int],
) -> list[str]:
    """A spectator atom that carries a defined configuration must keep it."""

    try:
        Chem.AssignStereochemistry(replayed, cleanIt=True, force=True)
        Chem.AssignStereochemistry(declared_product, cleanIt=True, force=True)
    except Exception:  # noqa: BLE001 - stereo perception is best effort
        return []
    replayed_cip: dict[int, str] = {
        atom.GetIdx(): str(atom.GetProp("_CIPCode"))
        for atom in replayed.GetAtoms()
        if atom.HasProp("_CIPCode")
    }
    product_cip: dict[int, str] = {
        atom.GetIdx(): str(atom.GetProp("_CIPCode"))
        for atom in declared_product.GetAtoms()
        if atom.HasProp("_CIPCode")
    }
    if not replayed_cip:
        return []
    issues: list[str] = []
    for match in matches:
        mapping = {int(replayed_index): int(product_index) for replayed_index, product_index in enumerate(match)}
        mapping_issues: list[str] = []
        for atom_index, cip in replayed_cip.items():
            if atom_index in touched:
                continue
            product_index = mapping.get(atom_index)
            if product_index is None:
                continue
            product_cip_code = product_cip.get(product_index)
            if product_cip_code != cip:
                mapping_issues.append(
                    f"spectator atom {atom_index} keeps {cip} but the declared product has "
                    f"{product_cip_code or 'no defined configuration'}"
                )
        if not mapping_issues:
            return []
        if not issues:
            issues = mapping_issues
    return issues


def _check_core_chemistry(
    state: _State,
    graph: Mapping[str, Any],
    *,
    label: str = "core",
) -> dict[str, Any]:
    """Run referential checks and replay every declared pathway."""

    species_list = [item for item in _as_list(graph.get("species")) if isinstance(item, Mapping)]
    species_by_id = {_text(item.get("species_id")): item for item in species_list}
    steps = [item for item in _as_list(graph.get("steps")) if isinstance(item, Mapping)]
    step_by_id = {_text(item.get("step_id")): item for item in steps}
    pathways = [item for item in _as_list(graph.get("pathways")) if isinstance(item, Mapping)]

    # --- referential integrity ---------------------------------------------
    referential: list[str] = []
    path_by_id: dict[str, Mapping[str, Any]] = {}
    for pathway in pathways:
        path_id = _text(pathway.get("path_id"))
        if path_id in path_by_id:
            referential.append(f"duplicate path_id {path_id!r}")
        path_by_id[path_id] = pathway
        step_ids = [_text(item) for item in _as_list(pathway.get("step_ids"))]
        if not step_ids:
            referential.append(f"pathway {path_id!r} has no steps")
        for step_id in step_ids:
            if step_id not in step_by_id:
                referential.append(f"pathway {path_id!r} references unknown step {step_id!r}")
    referenced_steps: set[str] = set()
    for step in steps:
        step_id = _text(step.get("step_id"))
        pathway_id = _text(step.get("pathway_id"))
        if pathway_id not in path_by_id:
            referential.append(f"step {step_id!r} references unknown pathway {pathway_id!r}")
        else:
            if step_id not in [_text(item) for item in _as_list(path_by_id[pathway_id].get("step_ids"))]:
                referential.append(
                    f"step {step_id!r} declares pathway {pathway_id!r} that does not list it"
                )
        referenced_steps.add(step_id)
        for side in ("reactants", "products"):
            for species_id in _as_list(step.get(side)):
                if _text(species_id) not in species_by_id:
                    referential.append(f"step {step_id!r} references unknown species {species_id!r}")
    for step_id in sorted(set(step_by_id) - referenced_steps):
        referential.append(f"step {step_id!r} is not referenced by any pathway")
    if referential:
        state.fail(CHECK_CORE_REFERENTIAL, scope=f"{label}:graph", message="; ".join(referential))
    else:
        state.ok(CHECK_CORE_REFERENTIAL, scope=f"{label}:graph", message="steps/pathways/species references are closed")

    # --- coverage consistency ----------------------------------------------
    coverage = _as_mapping(graph.get("coverage"))
    coverage_issues: list[str] = []
    if "enumerated_paths" in coverage:
        try:
            declared_count = int(coverage.get("enumerated_paths"))
        except (TypeError, ValueError):
            coverage_issues.append("coverage.enumerated_paths is not an integer")
        else:
            if declared_count != len(pathways):
                coverage_issues.append(
                    f"coverage.enumerated_paths={declared_count} but {len(pathways)} pathways are declared"
                )
    diagnostics = [item for item in _as_list(graph.get("diagnostics")) if isinstance(item, Mapping)]
    truncated = any(
        _text(item.get("code")) == models.DIAG_COVERAGE_TRUNCATED for item in diagnostics
    )
    if truncated and bool(coverage.get("complete")):
        coverage_issues.append("coverage.complete=True contradicts a COVERAGE_TRUNCATED diagnostic")
    if coverage_issues:
        state.fail(CHECK_CORE_COVERAGE, scope=f"{label}:graph", message="; ".join(coverage_issues))
    else:
        state.ok(CHECK_CORE_COVERAGE, scope=f"{label}:graph", message="coverage declarations agree with the enumerated paths")

    # --- pathway product versus its steps ----------------------------------
    for pathway in pathways:
        path_id = _text(pathway.get("path_id"))
        scope = _scope("path", path_id)
        if _text(pathway.get("review_status") or "approved") != "approved":
            state.skip(
                CHECK_CORE_PATHWAY_PRODUCT,
                scope=scope,
                message="pathway is not approved; its product is not released to compute",
            )
            continue
        step_ids = [_text(item) for item in _as_list(pathway.get("step_ids"))]
        final_step = step_by_id.get(step_ids[-1]) if step_ids else None
        product_id = _text(pathway.get("product_species_id"))
        if final_step is None:
            state.fail(CHECK_CORE_PATHWAY_PRODUCT, scope=scope, message="approved pathway has no final step")
            continue
        step_products = [_text(item) for item in _as_list(final_step.get("products"))]
        if step_products == [product_id]:
            state.ok(CHECK_CORE_PATHWAY_PRODUCT, scope=scope, message="pathway product equals its final step product")
        else:
            state.fail(
                CHECK_CORE_PATHWAY_PRODUCT,
                scope=scope,
                message="pathway product does not equal the final step product",
                details={"pathway_product": product_id, "step_products": step_products},
            )

    # --- per-path replay ----------------------------------------------------
    path_replays: list[dict[str, Any]] = []
    for pathway in sorted(pathways, key=lambda item: _text(item.get("path_id"))):
        path_id = _text(pathway.get("path_id"))
        scope = _scope("path", path_id)
        step_ids = [_text(item) for item in _as_list(pathway.get("step_ids"))]
        issues: list[str] = []
        replayed_fragments: list[str] = []
        bond_changes = 0
        step_ok = True
        with state.guard(CHECK_CORE_REPLAY_IDENTITY, scope):
            for step_id in step_ids:
                step = step_by_id.get(step_id)
                if step is None:
                    issues.append(f"step {step_id!r} is missing")
                    step_ok = False
                    continue
                bond_changes += len(_as_list(step.get("bond_changes")))
                replay = _replay_step(step, species_by_id)
                replayed_fragments.extend(replay.replayed_products)
                issues.extend(replay.issues)
                if replay.issues:
                    state.fail(
                        CHECK_CORE_REPLAY_IDENTITY,
                        scope=scope,
                        message="; ".join(replay.issues),
                        details={"step_id": step_id},
                    )
                else:
                    state.ok(
                        CHECK_CORE_REPLAY_IDENTITY,
                        scope=scope,
                        message="declared bond changes replay to the declared product",
                        details={"step_id": step_id},
                    )
                _emit_step_checks(state, scope, replay, step_id, species_by_id)
                if not replay.ok:
                    step_ok = False
        # conservation checks are step-level totals rolled up per path
        _emit_conservation(state, scope, step_ids, step_by_id, species_by_id)
        path_replays.append(
            {
                "path_id": path_id,
                "status": "pass" if step_ok else "fail",
                "replayed_products": sorted(set(replayed_fragments)),
                "bond_change_count": bond_changes,
                "issues": issues,
            }
        )

    return {
        "species_by_id": species_by_id,
        "step_by_id": step_by_id,
        "path_by_id": path_by_id,
        "pathways": pathways,
        "path_replays": path_replays,
    }


def _emit_step_checks(
    state: _State,
    scope: str,
    replay: _StepReplay,
    step_id: str,
    species_by_id: Mapping[str, Mapping[str, Any]],
) -> None:
    details = {"step_id": step_id}
    if replay.semantics_issues:
        state.fail(CHECK_CORE_BOND_SEMANTICS, scope=scope, message="; ".join(replay.semantics_issues), details=details)
    else:
        state.ok(CHECK_CORE_BOND_SEMANTICS, scope=scope, message="bond changes explain the reactant/product difference", details=details)
    if replay.spectator_issues:
        state.fail(CHECK_CORE_SPECTATOR_SKELETON, scope=scope, message="; ".join(replay.spectator_issues), details=details)
    else:
        state.ok(CHECK_CORE_SPECTATOR_SKELETON, scope=scope, message="no spectator skeleton change outside the declared centre", details=details)
    if replay.stereo_issues:
        state.fail(CHECK_CORE_SPECTATOR_STEREO, scope=scope, message="; ".join(replay.stereo_issues), details=details)
    else:
        state.ok(CHECK_CORE_SPECTATOR_STEREO, scope=scope, message="no undeclared spectator stereo flip", details=details)
    if replay.map_issues:
        state.fail(CHECK_CORE_ATOM_MAP_ENDPOINTS, scope=scope, message="; ".join(replay.map_issues), details=details)
    else:
        state.ok(CHECK_CORE_ATOM_MAP_ENDPOINTS, scope=scope, message="reactant/product atom maps and edit endpoints agree", details=details)
    if replay.charge_issues:
        state.fail(CHECK_CORE_CHARGE_CHANGES, scope=scope, message="; ".join(replay.charge_issues), details=details)
    else:
        state.ok(
            CHECK_CORE_CHARGE_CHANGES,
            scope=scope,
            message="step charge changes are inside the step and apply cleanly",
            details=details,
        )


def _emit_conservation(
    state: _State,
    scope: str,
    step_ids: Sequence[str],
    step_by_id: Mapping[str, Mapping[str, Any]],
    species_by_id: Mapping[str, Mapping[str, Any]],
) -> None:
    formula_issues: list[str] = []
    charge_issues: list[str] = []
    spin_issues: list[str] = []
    for step_id in step_ids:
        step = step_by_id.get(step_id)
        if step is None:
            continue
        reactant_counts: dict[str, int] = {}
        product_counts: dict[str, int] = {}
        reactant_charge = 0
        product_charge = 0
        reactant_radicals = 0
        product_radicals = 0
        ok = True
        for side, counts, label in (
            ("reactants", reactant_counts, "reactant"),
            ("products", product_counts, "product"),
        ):
            for species_id in _as_list(step.get(side)):
                payload = species_by_id.get(_text(species_id))
                if payload is None:
                    ok = False
                    continue
                try:
                    mol = molecule.parse_smiles(_text(payload.get("smiles")))
                except ValueError:
                    ok = False
                    continue
                for key, value in _element_isotope_counts(mol).items():
                    counts[key] = counts.get(key, 0) + value
                charge = int(Chem.GetFormalCharge(mol))
                radicals = _radical_electrons(mol)
                if side == "reactants":
                    reactant_charge += charge
                    reactant_radicals += radicals
                else:
                    product_charge += charge
                    product_radicals += radicals
        if not ok:
            continue
        if reactant_counts != product_counts:
            formula_issues.append(
                f"step {step_id}: element/isotope counts are not conserved "
                f"({reactant_counts} -> {product_counts})"
            )
        if reactant_charge != product_charge:
            charge_issues.append(
                f"step {step_id}: total charge is not conserved ({reactant_charge} -> {product_charge})"
            )
        if (reactant_radicals % 2) != (product_radicals % 2):
            spin_issues.append(
                f"step {step_id}: spin parity is not conserved "
                f"({reactant_radicals} -> {product_radicals} unpaired electrons)"
            )
    if formula_issues:
        state.fail(CHECK_CORE_CONSERVATION_FORMULA, scope=scope, message="; ".join(formula_issues))
    else:
        state.ok(CHECK_CORE_CONSERVATION_FORMULA, scope=scope, message="element and isotope counts are conserved")
    if charge_issues:
        state.fail(CHECK_CORE_CONSERVATION_CHARGE, scope=scope, message="; ".join(charge_issues))
    else:
        state.ok(CHECK_CORE_CONSERVATION_CHARGE, scope=scope, message="total charge is conserved")
    if spin_issues:
        state.fail(CHECK_CORE_CONSERVATION_SPIN, scope=scope, message="; ".join(spin_issues))
    else:
        state.ok(CHECK_CORE_CONSERVATION_SPIN, scope=scope, message="spin parity is conserved")


# ---------------------------------------------------------------------------
# Completed-graph layer
# ---------------------------------------------------------------------------


def _check_completed(
    state: _State,
    payload: Mapping[str, Any],
    core_info: Mapping[str, Any],
) -> dict[str, Any]:
    core = _as_mapping(payload.get("core_graph"))
    core_pathways = core_info.get("pathways") or []
    core_path_ids = {_text(item.get("path_id")) for item in core_pathways if isinstance(item, Mapping)}
    species_by_id = {
        _text(item.get("species_id")): item
        for item in _as_list(payload.get("species"))
        if isinstance(item, Mapping)
    }
    species_ids = set(species_by_id)

    # --- embedded core graph ------------------------------------------------
    with state.guard(CHECK_CONTRACT_CORE_EMBED, "graph"):
        embedded_hash = _text(core.get("core_graph_hash"))
        declared_hash = _text(payload.get("core_graph_hash"))
        recomputed = models.core_graph_hash(core) if core else ""
        if embedded_hash == declared_hash == recomputed:
            state.ok(
                CHECK_CONTRACT_CORE_EMBED,
                message="embedded core graph hash agrees with the completed graph core_graph_hash",
            )
        else:
            state.fail(
                CHECK_CONTRACT_CORE_EMBED,
                message="embedded core graph hash disagrees with the completed graph",
                details={"embedded": embedded_hash, "declared": declared_hash, "recomputed": recomputed},
            )

    # --- reference closure --------------------------------------------------
    closure: list[str] = []
    reactions = [item for item in _as_list(payload.get("reactions")) if isinstance(item, Mapping)]
    compute_spec = _as_mapping(payload.get("compute_spec"))
    spec_paths = [item for item in _as_list(compute_spec.get("pathways")) if isinstance(item, Mapping)]
    spec_edges = [item for item in _as_list(compute_spec.get("edges")) if isinstance(item, Mapping)]
    spec_edge_ids = {_text(item.get("edge_id")) for item in spec_edges}
    reaction_edge_ids: set[str] = set()
    reaction_ids: set[str] = set()
    for reaction in reactions:
        reaction_id = _text(reaction.get("reaction_id"))
        if reaction_id in reaction_ids:
            closure.append(f"duplicate reaction_id {reaction_id!r}")
        reaction_ids.add(reaction_id)
        for side in ("reactants", "products"):
            for ref in _as_list(reaction.get(side)):
                species_id = _text(_as_mapping(ref).get("species_id"))
                if species_id not in species_ids:
                    closure.append(f"reaction {reaction_id!r} references unknown species {species_id!r}")
        for path_id in _as_list(reaction.get("path_ids")):
            if _text(path_id) not in core_path_ids:
                closure.append(f"reaction {reaction_id!r} references unknown core path {path_id!r}")
        for edge_id in _as_list(reaction.get("edge_ids")):
            edge = _text(edge_id)
            reaction_edge_ids.add(edge)
            if edge not in spec_edge_ids:
                closure.append(f"reaction {reaction_id!r} references unknown compute-spec edge {edge!r}")
    for edge_id in sorted(spec_edge_ids - reaction_edge_ids):
        closure.append(f"compute-spec edge {edge_id!r} is not referenced by any reaction node")
    feature_spec = _as_mapping(payload.get("feature_spec"))
    for item in _as_list(feature_spec.get("pathways")):
        path_id = _text(_as_mapping(item).get("path_id"))
        if path_id and path_id not in core_path_ids:
            closure.append(f"feature_spec references unknown path {path_id!r}")
    for item in _as_list(feature_spec.get("species")):
        species_id = _text(_as_mapping(item).get("species_id"))
        if species_id and species_id not in species_ids:
            closure.append(f"feature_spec references unknown species {species_id!r}")
    for item in _as_list(feature_spec.get("competition_sets")):
        for path_id in _as_list(_as_mapping(item).get("path_ids")):
            if _text(path_id) not in core_path_ids:
                closure.append(f"feature_spec competition set references unknown path {path_id!r}")
    # core species of the embedded graph must be present in the completed graph
    for item in _as_list(core.get("species")):
        species_id = _text(_as_mapping(item).get("species_id"))
        if species_id and species_id not in species_ids:
            closure.append(f"completed graph is missing core species {species_id!r}")
    if closure:
        state.fail(CHECK_COMPLETED_CLOSURE, message="; ".join(closure))
    else:
        state.ok(CHECK_COMPLETED_CLOSURE, message="species/reaction/edge references are closed")

    # --- compute coverage ---------------------------------------------------
    coverage_issues: list[str] = []
    spec_by_path = {_text(item.get("path_id")): item for item in spec_paths}
    for pathway in core_pathways:
        if not isinstance(pathway, Mapping):
            continue
        path_id = _text(pathway.get("path_id"))
        entry = spec_by_path.get(path_id)
        if entry is None:
            coverage_issues.append(f"core path {path_id!r} has no compute_spec declaration")
            continue
        job_class = _text(entry.get("job_class"))
        if job_class not in CORE_PATH_JOB_CLASSES:
            coverage_issues.append(
                f"core path {path_id!r} is declared {job_class!r}; a core path must be "
                f"FULL_CORE_PES or explicitly NO_COMPUTE"
            )
        if job_class == "FULL_CORE_PES" and not _as_list(entry.get("jobs")):
            coverage_issues.append(f"core path {path_id!r} is FULL_CORE_PES but declares no compute jobs")
    for path_id in sorted(set(spec_by_path) - core_path_ids):
        coverage_issues.append(f"compute_spec declares unknown path {path_id!r}")
    if coverage_issues:
        state.fail(CHECK_COMPLETED_COMPUTE_COVERAGE, message="; ".join(coverage_issues))
    else:
        state.ok(CHECK_COMPLETED_COMPUTE_COVERAGE, message="every core path has a compute declaration")

    # --- model spec ---------------------------------------------------------
    model_spec = _as_mapping(payload.get("model_spec"))
    model_issues: list[str] = []
    if _text(model_spec.get("equation")) != models.MODEL_EQUATION:
        model_issues.append(f"equations must be frozen to {models.MODEL_EQUATION!r}")
    if _text(model_spec.get("loss_equation")) != models.MODEL_LOSS_EQ:
        model_issues.append(f"loss equation must be frozen to {models.MODEL_LOSS_EQ!r}")
    stages = [item for item in _as_list(model_spec.get("stages")) if isinstance(item, Mapping)]
    if [int(item.get("stage", 0) or 0) for item in stages] != [1, 2, 3]:
        model_issues.append("model_spec must declare stages 1, 2, 3 in order")
    for stage in stages:
        stage_id = int(stage.get("stage", 0) or 0)
        allowed = models.DISSIPATION_STAGES.get(stage_id, ())
        for term in _as_list(stage.get("loss_terms")):
            if _text(term) not in allowed:
                model_issues.append(f"stage {stage_id} declares loss term {term!r} outside {list(allowed)}")
        mask = _as_mapping(stage.get("mask"))
        if "applies" not in mask or not isinstance(mask.get("applies"), bool):
            model_issues.append(f"stage {stage_id} mask must declare a boolean 'applies'")
    masks = _as_mapping(model_spec.get("masks"))
    for key in MODEL_MASK_KEYS:
        if key not in masks:
            model_issues.append(f"model_spec.masks is missing frozen key {key!r}")
    if masks.get("one_count_per_loss") is not True:
        model_issues.append("model_spec.masks.one_count_per_loss must be true")
    if model_issues:
        state.fail(CHECK_COMPLETED_MODEL_SPEC, message="; ".join(model_issues))
    else:
        state.ok(CHECK_COMPLETED_MODEL_SPEC, message="model equation, stages and masks are frozen")

    # --- denominator sets ---------------------------------------------------
    denominator_issues: list[str] = []
    seen_paths: dict[str, str] = {}
    set_ids: set[str] = set()
    denominator_sets = [
        item for item in _as_list(model_spec.get("denominator_sets")) if isinstance(item, Mapping)
    ]
    approved_core_paths = [
        path
        for path in _as_list(core.get("pathways"))
        if isinstance(path, Mapping) and _text(path.get("review_status") or "approved") == "approved"
    ]
    if not denominator_sets and approved_core_paths:
        denominator_issues.append(
            "model_spec.denominator_sets is empty while the core graph has approved paths"
        )
    for entry in denominator_sets:
        set_id = _text(entry.get("set_id"))
        if not set_id:
            denominator_issues.append("denominator set without set_id")
        elif set_id in set_ids:
            denominator_issues.append(f"duplicate denominator set_id {set_id!r}")
        set_ids.add(set_id)
        path_ids = [_text(item) for item in _as_list(entry.get("path_ids"))]
        if not path_ids:
            denominator_issues.append(f"denominator set {set_id!r} has no paths")
        for path_id in path_ids:
            if path_id not in core_path_ids:
                denominator_issues.append(f"denominator set {set_id!r} references unknown path {path_id!r}")
            elif path_id in seen_paths:
                denominator_issues.append(
                    f"path {path_id!r} is counted in two denominator sets "
                    f"({seen_paths[path_id]!r}, {set_id!r})"
                )
            else:
                seen_paths[path_id] = set_id
        reference = _as_mapping(entry.get("reference_state"))
        reference_reactants = [_text(item) for item in _as_list(reference.get("reactants"))]
        if not reference_reactants:
            denominator_issues.append(f"denominator set {set_id!r} has no shared reactant reference state")
        for species_id in reference_reactants:
            if species_id not in species_ids:
                denominator_issues.append(
                    f"denominator set {set_id!r} reference state names unknown species {species_id!r}"
                )
    if denominator_issues:
        state.fail(CHECK_COMPLETED_DENOMINATORS, message="; ".join(denominator_issues))
    else:
        state.ok(CHECK_COMPLETED_DENOMINATORS, message="denominator sets reference existing paths and reference states")

    # --- evidence-state honesty --------------------------------------------
    evidence_issues: list[str] = []
    spec_edge_by_id = {_text(item.get("edge_id")): item for item in spec_edges}
    loss_accounts: dict[tuple[Any, ...], str] = {}
    for reaction in reactions:
        kind = _text(reaction.get("kind"))
        evidence_state = _text(reaction.get("evidence_state") or "confirmed")
        reaction_id = _text(reaction.get("reaction_id"))
        if evidence_state not in EVIDENCE_STATES:
            evidence_issues.append(f"reaction {reaction_id!r} has unknown evidence_state {evidence_state!r}")
            continue
        bond_changes = _as_list(reaction.get("bond_changes"))
        if kind in ("dissipation", "precursor_activation", "postprocessing"):
            if bond_changes and evidence_state != "confirmed":
                evidence_issues.append(
                    f"reaction {reaction_id!r} presents structural bond edits as evidence_state "
                    f"{evidence_state!r}; explicit observed edges must be confirmed"
                )
            for edge_id in _as_list(reaction.get("edge_ids")):
                edge = spec_edge_by_id.get(_text(edge_id)) or {}
                job_class = _text(edge.get("job_class") or "DESCRIPTOR_ONLY")
                if evidence_state != "confirmed" and job_class == "FULL_CORE_PES":
                    evidence_issues.append(
                        f"reaction {reaction_id!r} ({evidence_state}) is scheduled as FULL_CORE_PES "
                        "as if the edge were explicit"
                    )
        if kind == "dissipation":
            stage = reaction.get("stage")
            trigger = _as_mapping(reaction.get("trigger"))
            reactants = tuple(
                sorted(
                    _text(_as_mapping(ref).get("species_id"))
                    for ref in _as_list(reaction.get("reactants"))
                )
            )
            # A loss account is unique per (stage, rule, loss type, reactants).
            # The compiler records the edge's loss type in the reaction trigger;
            # without it, distinct stage-3 channels on the same species would be
            # indistinguishable and wrongly reported as double counting.
            key = (
                stage,
                _text(trigger.get("rule_id")),
                _text(trigger.get("loss_type")),
                reactants,
            )
            if key in loss_accounts:
                evidence_issues.append(
                    f"loss {key!r} is accounted twice "
                    f"(reactions {loss_accounts[key]!r} and {reaction_id!r})"
                )
            loss_accounts[key] = reaction_id
            if stage is not None:
                try:
                    stage_int = int(stage)
                except (TypeError, ValueError):
                    stage_int = 0
                if stage_int not in models.DISSIPATION_STAGES:
                    evidence_issues.append(f"reaction {reaction_id!r} has unknown dissipation stage {stage!r}")
                else:
                    evidence = _as_mapping(reaction.get("trigger"))
                    if evidence_state in ("hypothetical", "effective") and not evidence:
                        evidence_issues.append(
                            f"reaction {reaction_id!r} ({evidence_state}) has no trigger evidence"
                        )
    if evidence_issues:
        state.fail(CHECK_COMPLETED_EVIDENCE_STATE, message="; ".join(evidence_issues))
    else:
        state.ok(CHECK_COMPLETED_EVIDENCE_STATE, message="evidence states are honest and loss accounts are unique")

    # --- one count per loss (edge ownership) --------------------------------
    one_count_issues: list[str] = []
    edge_owner: dict[str, str] = {}
    for reaction in reactions:
        reaction_id = _text(reaction.get("reaction_id"))
        for edge_id in _as_list(reaction.get("edge_ids")):
            edge = _text(edge_id)
            if edge in edge_owner:
                one_count_issues.append(
                    f"edge {edge!r} is counted by both {edge_owner[edge]!r} and {reaction_id!r}"
                )
            else:
                edge_owner[edge] = reaction_id
    if one_count_issues:
        state.fail(CHECK_COMPLETED_ONE_COUNT_PER_LOSS, message="; ".join(one_count_issues))
    else:
        state.ok(CHECK_COMPLETED_ONE_COUNT_PER_LOSS, message="every dissipation edge has a single reaction-node owner")

    # --- embedded validation block is provenance, not an audit --------------
    embedded_validation = _as_mapping(payload.get("validation"))
    block_issues: list[str] = []
    claimed_valid = embedded_validation.get("valid")
    claimed_checks = _as_list(embedded_validation.get("checks"))
    if isinstance(claimed_valid, bool):
        block_issues.append(
            f"embedded validation.valid={claimed_valid} is a self-certification claim; "
            "an independent audit report is required"
        )
    if claimed_checks:
        passing = [
            item
            for item in claimed_checks
            if isinstance(item, Mapping) and _text(item.get("status")) == "pass"
        ]
        if passing:
            block_issues.append(
                f"embedded validation block repeats {len(passing)} passing checks as if it were the audit"
            )
    if block_issues:
        state.fail(CHECK_COMPLETED_VALIDATION_BLOCK, message="; ".join(block_issues))
    else:
        state.ok(
            CHECK_COMPLETED_VALIDATION_BLOCK,
            message="embedded validation block is provenance only and is not trusted",
            details={"status": _text(embedded_validation.get("status"))},
        )

    return {
        "core_path_ids": core_path_ids,
        "compute_spec": compute_spec,
        "reactions": reactions,
    }


# ---------------------------------------------------------------------------
# Golden enumeration counts
# ---------------------------------------------------------------------------


def _core_of(graph: Mapping[str, Any]) -> Mapping[str, Any]:
    if _text(graph.get("schema_version")) == models.SCHEMA_COMPLETED_GRAPH:
        core = _as_mapping(graph.get("core_graph"))
        return core if core else graph
    return graph


def _forming_bonds_per_path(core: Mapping[str, Any]) -> dict[str, int]:
    steps = {
        _text(item.get("step_id")): item
        for item in _as_list(core.get("steps"))
        if isinstance(item, Mapping)
    }
    result: dict[str, int] = {}
    for pathway in _as_list(core.get("pathways")):
        if not isinstance(pathway, Mapping):
            continue
        path_id = _text(pathway.get("path_id"))
        count = 0
        for step_id in _as_list(pathway.get("step_ids")):
            step = steps.get(_text(step_id)) or {}
            count += sum(
                1
                for change in _as_list(step.get("bond_changes"))
                if isinstance(change, Mapping) and _text(change.get("op")) == "form"
            )
        result[path_id] = count
    return result


def check_goldens(
    graph: Mapping[str, Any],
    goldens: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Compare a graph against pre-registered golden enumeration counts.

    ``goldens`` is a mapping with any of the following optional keys::

        expected_paths, expected_path_ids, expected_products,
        expected_product_species_ids, expected_forming_bonds_per_path,
        expected_full_core_pes_paths, expected_dissipation_edges,
        expected_core_graph_hash, expected_completed_graph_hash

    Returns ``models.validation_check`` payloads (``golden.*`` ids).  The
    benchmark and the fault-injection tests merge these into the report; the
    graph-only ``validate_reaction`` remains unchanged unless ``goldens`` is
    passed explicitly.  A registered golden that cannot be evaluated is a
    ``fail`` (never silently skipped) because the acceptance item is
    "missing legal enumeration must be intercepted".
    """

    checks: list[dict[str, Any]] = []
    if not isinstance(goldens, Mapping):
        return [
            models.validation_check(
                CHECK_GOLDEN_PATH_COUNT, "fail", scope="graph",
                message="goldens payload is not a JSON object",
            )
        ]
    core = _core_of(graph)
    pathways = [item for item in _as_list(core.get("pathways")) if isinstance(item, Mapping)]
    path_ids = [_text(item.get("path_id")) for item in pathways]
    product_ids = sorted({_text(item.get("product_species_id")) for item in pathways})

    def _add(check_id: str, ok: bool, message: str, details: Mapping[str, Any] | None = None) -> None:
        checks.append(
            models.validation_check(
                check_id, "pass" if ok else "fail", scope="graph", message=message, details=dict(details or {})
            )
        )

    if "expected_paths" in goldens:
        try:
            expected = int(goldens.get("expected_paths"))
        except (TypeError, ValueError):
            _add(CHECK_GOLDEN_PATH_COUNT, False, "golden expected_paths is not an integer")
        else:
            _add(
                CHECK_GOLDEN_PATH_COUNT,
                expected == len(pathways),
                f"{len(pathways)} path(s) enumerated, {expected} registered as golden",
                {"expected": expected, "actual": len(pathways), "missing": max(0, expected - len(pathways))},
            )
    if "expected_path_ids" in goldens:
        expected_ids = sorted(_text(item) for item in _as_list(goldens.get("expected_path_ids")))
        missing = sorted(set(expected_ids) - set(path_ids))
        extra = sorted(set(path_ids) - set(expected_ids))
        _add(
            CHECK_GOLDEN_PATH_IDS,
            not missing and not extra,
            f"golden path ids: missing {missing}, unexpected {extra}",
            {"expected": expected_ids, "actual": sorted(path_ids), "missing": missing, "unexpected": extra},
        )
    if "expected_products" in goldens:
        try:
            expected = int(goldens.get("expected_products"))
        except (TypeError, ValueError):
            _add(CHECK_GOLDEN_PRODUCT_COUNT, False, "golden expected_products is not an integer")
        else:
            _add(
                CHECK_GOLDEN_PRODUCT_COUNT,
                expected == len(product_ids),
                f"{len(product_ids)} product species enumerated, {expected} registered as golden",
                {"expected": expected, "actual": len(product_ids)},
            )
    if "expected_product_species_ids" in goldens:
        expected_products = sorted(_text(item) for item in _as_list(goldens.get("expected_product_species_ids")))
        missing = sorted(set(expected_products) - set(product_ids))
        _add(
            CHECK_GOLDEN_PRODUCT_IDS,
            not missing,
            f"golden product species missing from the graph: {missing}",
            {"expected": expected_products, "actual": product_ids, "missing": missing},
        )
    if "expected_forming_bonds_per_path" in goldens:
        try:
            expected = int(goldens.get("expected_forming_bonds_per_path"))
        except (TypeError, ValueError):
            _add(CHECK_GOLDEN_FORMING_BONDS, False, "golden forming-bond count is not an integer")
        else:
            actual = _forming_bonds_per_path(core)
            wrong = {path_id: count for path_id, count in actual.items() if count != expected}
            _add(
                CHECK_GOLDEN_FORMING_BONDS,
                not wrong,
                f"per-path forming bond count must be {expected}; wrong paths {wrong}",
                {"expected": expected, "actual": actual},
            )
    if "expected_full_core_pes_paths" in goldens:
        try:
            expected = int(goldens.get("expected_full_core_pes_paths"))
        except (TypeError, ValueError):
            _add(CHECK_GOLDEN_FULL_CORE_PES, False, "golden FULL_CORE_PES count is not an integer")
        else:
            compute_spec = _as_mapping(graph.get("compute_spec")) or _as_mapping(core.get("compute_spec"))
            actual = sum(
                1
                for item in _as_list(compute_spec.get("pathways"))
                if isinstance(item, Mapping) and _text(item.get("job_class")) == "FULL_CORE_PES"
            )
            _add(
                CHECK_GOLDEN_FULL_CORE_PES,
                expected == actual,
                f"{actual} FULL_CORE_PES path(s), {expected} registered as golden",
                {"expected": expected, "actual": actual},
            )
    if "expected_dissipation_edges" in goldens:
        try:
            expected = int(goldens.get("expected_dissipation_edges"))
        except (TypeError, ValueError):
            _add(CHECK_GOLDEN_DISSIPATION_EDGES, False, "golden dissipation edge count is not an integer")
        else:
            edges = {
                _text(edge_id)
                for reaction in _as_list(graph.get("reactions"))
                if isinstance(reaction, Mapping)
                for edge_id in _as_list(reaction.get("edge_ids"))
            }
            if not edges:
                edges = {
                    _text(item.get("edge_id"))
                    for item in _as_list(_as_mapping(graph.get("compute_spec")).get("edges"))
                    if isinstance(item, Mapping)
                }
            _add(
                CHECK_GOLDEN_DISSIPATION_EDGES,
                expected == len(edges),
                f"{len(edges)} dissipation edge(s), {expected} registered as golden",
                {"expected": expected, "actual": len(edges)},
            )
    if "expected_core_graph_hash" in goldens:
        expected_hash = _text(goldens.get("expected_core_graph_hash"))
        actual_hash = _text(core.get("core_graph_hash")) or models.core_graph_hash(core)
        _add(
            CHECK_GOLDEN_CORE_HASH,
            expected_hash == actual_hash,
            "core graph hash does not match the registered golden",
            {"expected": expected_hash, "actual": actual_hash},
        )
    if "expected_completed_graph_hash" in goldens:
        expected_hash = _text(goldens.get("expected_completed_graph_hash"))
        actual_hash = _text(graph.get("completed_graph_hash"))
        _add(
            CHECK_GOLDEN_COMPLETED_HASH,
            expected_hash == actual_hash,
            "completed graph hash does not match the registered golden",
            {"expected": expected_hash, "actual": actual_hash},
        )
    return checks


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def validate_reaction(
    graph: Mapping[str, Any],
    *,
    goldens: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Independently audit a core or completed reaction graph.

    Parameters
    ----------
    graph:
        ``core_reaction_graph.v1`` or ``completed_reaction_graph.v1`` payload.
    goldens:
        Optional pre-registered golden counts; when supplied the
        ``check_goldens`` rows are merged into the report (used by the
        benchmark and the fault-injection tests).

    Returns
    -------
    dict
        An ``rph_p_validation.v1`` report payload that passes
        :func:`models.validate_validation_report`.  ``valid`` is true iff no
        check failed.
    """

    if not isinstance(graph, Mapping):
        raise contracts.ContractError(
            f"validate_reaction expects a mapping graph payload, got {type(graph).__name__}"
        )
    schema = _text(graph.get("schema_version"))
    if schema not in (models.SCHEMA_CORE_GRAPH, models.SCHEMA_COMPLETED_GRAPH):
        raise contracts.ContractError(
            "validate_reaction expects a core or completed reaction graph, "
            f"got schema {schema!r}"
        )

    payload = copy.deepcopy(dict(graph))
    completed = schema == models.SCHEMA_COMPLETED_GRAPH
    state = _State()

    _check_contract(state, payload, completed=completed)
    core = _as_mapping(payload.get("core_graph")) if completed else payload
    if completed and not core:
        core = {}

    # species layer: completed graphs carry the superset of species
    _check_all_species(state, _as_list(payload.get("species")) if completed else _as_list(core.get("species")))

    core_info: dict[str, Any] = {
        "species_by_id": {},
        "step_by_id": {},
        "path_by_id": {},
        "pathways": [],
        "path_replays": [],
    }
    if core:
        with state.guard(CHECK_CORE_REPLAY_IDENTITY, "graph"):
            core_info = _check_core_chemistry(state, core,
                                              label="core" if not completed else "embedded core")

    if completed:
        with state.guard(CHECK_COMPLETED_CLOSURE, "graph"):
            _check_completed(state, payload, core_info)

    if goldens is not None:
        for check in check_goldens(payload, goldens):
            state.add(
                _text(check.get("check_id")),
                _text(check.get("status")),
                scope=_text(check.get("scope")) or "graph",
                message=_text(check.get("message")),
                details=_as_mapping(check.get("details")),
            )

    checks = list(state.checks)
    failing = [item for item in checks if item["status"] == "fail"]
    skipped = [item for item in checks if item["status"] == "skip"]
    valid = not failing
    errors = [
        f"{item['scope']}: {item['check_id']}: {item['message']}" for item in failing
    ]
    warnings = [
        f"{item['scope']}: {item['check_id']}: {item['message']}" for item in skipped
    ]
    path_replays = list(core_info.get("path_replays") or [])
    rule_refs: list[dict[str, Any]] = []
    for raw in _as_list(payload.get("rules")):
        if not isinstance(raw, Mapping):
            continue
        if all(key in raw for key in ("rule_id", "version", "content_hash")):
            rule_refs.append(
                {
                    "rule_id": _text(raw.get("rule_id")),
                    "version": _text(raw.get("version")),
                    "content_hash": _text(raw.get("content_hash")),
                }
            )
    graph_hash = (
        _text(payload.get("completed_graph_hash"))
        if completed
        else _text(payload.get("core_graph_hash"))
    )
    status = "READY" if valid else "INVALID"
    coverage = {
        "schema_version": schema,
        "species": len(_as_list(payload.get("species"))) if completed else len(_as_list(core.get("species"))),
        "steps": len(_as_list(core.get("steps"))),
        "pathways": len(_as_list(core.get("pathways"))),
        "path_replays": len(path_replays),
        "path_replays_pass": sum(1 for item in path_replays if item.get("status") == "pass"),
        "path_replays_fail": sum(1 for item in path_replays if item.get("status") == "fail"),
        "checks_total": len(checks),
        "checks_pass": len(checks) - len(failing) - len(skipped),
        "checks_fail": len(failing),
        "checks_skip": len(skipped),
    }
    if completed:
        coverage["reactions"] = len(_as_list(payload.get("reactions")))
        coverage["compute_paths"] = len(_as_list(_as_mapping(payload.get("compute_spec")).get("pathways")))
    report = models.ValidationReport(
        report_id="",
        graph_id=_text(payload.get("graph_id")),
        graph_hash=graph_hash,
        status=status,
        valid=valid,
        checks=tuple(checks),
        path_replays=tuple(path_replays),
        errors=tuple(errors),
        warnings=tuple(warnings),
        rules=tuple(rule_refs),
        coverage=coverage,
        created_utc="",
    ).to_dict()
    models.validate_validation_report(report)
    return report


__all__ = [
    "CHECK_COMPLETED_CLOSURE",
    "CHECK_COMPLETED_COMPUTE_COVERAGE",
    "CHECK_COMPLETED_DENOMINATORS",
    "CHECK_COMPLETED_EVIDENCE_STATE",
    "CHECK_COMPLETED_MODEL_SPEC",
    "CHECK_COMPLETED_ONE_COUNT_PER_LOSS",
    "CHECK_COMPLETED_VALIDATION_BLOCK",
    "CHECK_CONTRACT_CORE_EMBED",
    "CHECK_CONTRACT_GRAPH_ID",
    "CHECK_CONTRACT_HASH",
    "CHECK_CONTRACT_SCHEMA",
    "CHECK_CORE_ATOM_MAP_ENDPOINTS",
    "CHECK_CORE_CHARGE_CHANGES",
    "CHECK_CORE_BOND_SEMANTICS",
    "CHECK_CORE_CONSERVATION_CHARGE",
    "CHECK_CORE_CONSERVATION_FORMULA",
    "CHECK_CORE_CONSERVATION_SPIN",
    "CHECK_CORE_COVERAGE",
    "CHECK_CORE_PATHWAY_PRODUCT",
    "CHECK_CORE_REFERENTIAL",
    "CHECK_CORE_REPLAY_IDENTITY",
    "CHECK_CORE_SPECTATOR_SKELETON",
    "CHECK_CORE_SPECTATOR_STEREO",
    "CHECK_GOLDEN_COMPLETED_HASH",
    "CHECK_GOLDEN_CORE_HASH",
    "CHECK_GOLDEN_DISSIPATION_EDGES",
    "CHECK_GOLDEN_FORMING_BONDS",
    "CHECK_GOLDEN_FULL_CORE_PES",
    "CHECK_GOLDEN_PATH_COUNT",
    "CHECK_GOLDEN_PATH_IDS",
    "CHECK_GOLDEN_PRODUCT_COUNT",
    "CHECK_GOLDEN_PRODUCT_IDS",
    "CHECK_SPECIES_ATOM_MAPS",
    "CHECK_SPECIES_ATOM_UIDS",
    "CHECK_SPECIES_CANONICAL",
    "CHECK_SPECIES_CHARGE",
    "CHECK_SPECIES_FORMULA",
    "CHECK_SPECIES_IDENTITY",
    "CHECK_SPECIES_MULTIPLICITY",
    "CHECK_SPECIES_STEREO_FLAG",
    "EVIDENCE_STATES",
    "check_goldens",
    "validate_reaction",
]
