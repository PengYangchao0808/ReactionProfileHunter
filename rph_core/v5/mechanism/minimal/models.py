"""Frozen data model for RPH-P Minimal V1.0.

This module is the **Wave 0 contract** shared by every RPH-P Minimal workstream
(reaction-centre executor, recovery, core rules, dissipation/compilation, audit
and the integration layer).  Wave 0 freezes:

* schema identifiers and the artifact file names,
* the closed vocabularies (status, role, activation mode, loss type, ...),
* importable types with deterministic JSON projections,
* structural validators used at every hand-off.

Design rules
------------
1. **JSON dicts are the wire format.**  API functions accept/return plain
   JSON-compatible mappings; the dataclasses here are convenience builders.
   Every payload carries ``schema_version`` and is accepted only after the
   matching ``validate_*`` function passes.
2. **Chemical identity never depends on provenance.**  Content hashes exclude
   ``source``/``diagnostics``/``coverage``/timestamps; see
   :func:`core_graph_hash` and :func:`completed_graph_hash`.
3. **Atom identity is canonical-order based.**  ``Species.smiles`` is the RDKit
   canonical isomeric SMILES of the species and ``atom_uids[i]`` labels the
   atom at position ``i`` of that SMILES parse.  Renumbering the input SMILES
   therefore leaves both ``species_id`` and ``AtomUID`` unchanged.  Atom-map
   numbers (``atom_maps``) are the external 1-based numbers used only when the
   graph is projected to the legacy ``reaction_graph.v1`` exchange format.
4. **Frozen status semantics.**

   ``READY``
       The object is complete for its scope and passed the checks of the step
       that produced it.
   ``NEEDS_COMPLETION``
       A recoverable gap was diagnosed (missing active species/reagent, an
       unassigned atom, an unrecoverable post-processing).  ``diagnostics``
       names the gap and the candidate recovery rules.
   ``REVIEW_REQUIRED``
       Ambigous chemistry needs a human decision (multiple compatible
       candidates, undetermined key stereochemistry, rule outside its verified
       domain).
   ``UNSUPPORTED``
       The input lies outside every registered rule's verified scope.
   ``INVALID``
       The input or an intermediate violates the frozen contract / conservation
       and cannot be repaired within scope.

   Downstream steps may consume ``READY`` objects only; a ``validation``
   artifact is required before a completed graph is projected for computation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts

# ---------------------------------------------------------------------------
# Schema identifiers and artifact names (frozen)
# ---------------------------------------------------------------------------

SCHEMA_RECORD = "rph_p_record.v1"
SCHEMA_INSPECTION = "rph_p_inspection.v1"
SCHEMA_SPECIES_CANDIDATES = "rph_p_species_candidates.v1"
SCHEMA_CORE_GRAPH = "core_reaction_graph.v1"
SCHEMA_DISSIPATION = "dissipation_spec.v1"
SCHEMA_COMPLETED_GRAPH = "completed_reaction_graph.v1"
SCHEMA_VALIDATION = "rph_p_validation.v1"
SCHEMA_RULE = "rph_p_rule.v1"
SCHEMA_COMPUTE_SPEC = "compute_spec.v1"
SCHEMA_FEATURE_SPEC = "feature_spec.v1"
SCHEMA_MODEL_SPEC = "model_spec.v1"
#: Deterministic provenance receipt of an automatic ``reaction_graph.v1``
#: projection (design section 6.6 / R8: no timestamps, no run ids).
SCHEMA_PROJECTION_RECEIPT = "projection_receipt.v1"

RULE_SET_VERSION = "rph-p-minimal-rules-1.0.0"

FILE_INSPECTION = "inspection.json"
FILE_SPECIES_CANDIDATES = "species_candidates.json"
FILE_CORE_GRAPH = "core_graph.json"
FILE_DISSIPATION = "dissipation.json"
FILE_COMPLETED_GRAPH = "completed_graph.json"
FILE_REACTION_GRAPH = "reaction_graph.json"
FILE_VALIDATION = "validation.json"
FILE_UNRESOLVED = "unresolved.jsonl"
FILE_PROJECTION_RECEIPT = "projection_receipt.v1.json"

#: ``P`` is deterministic: the same record + mode + rule versions must produce
#: byte-identical READY artifacts (timestamps/provenance excluded).
MODES = ("predict", "explain")

STATUSES = (
    "READY",
    "NEEDS_COMPLETION",
    "REVIEW_REQUIRED",
    "UNSUPPORTED",
    "INVALID",
)

ACTIVATION_MODES = ("DIRECT", "OXIDATION", "CONDENSATION")

#: Species roles reuse the V5 vocabulary so the compatibility projection is
#: lossless; ``rph_p`` adds no extra role.  Reagents/catalysts that are not
#: reaction participants are recorded in diagnostics, not as species.
SPECIES_ROLES = tuple(contracts.SPECIES_ROLES)

REACTION_TYPES = ("nitrone_3_2", "oxyallyl_4_3")

#: Minimal reaction type -> legacy V5 mechanism template name.
REACTION_TYPE_TO_TEMPLATE = {
    "nitrone_3_2": "[3+2]",
    "oxyallyl_4_3": "[4+3]",
}

PATHWAY_KINDS = tuple(contracts.PATHWAY_KINDS)
REVIEW_STATUSES = tuple(contracts.REVIEW_STATUSES)

#: Mechanism-level review status of a projected ``reaction_graph.v1`` (D-013).
#: This is a *separate* carrier from the per-pathway/step ``review_status``:
#: pathways stay ``approved`` (so ``planning.obligations`` keeps its approved
#: steps, risk R7) while the projected mechanism itself stays
#: ``machine_candidate`` for the whole of round 3.  ``human_approved`` may only
#: be produced by the future ``mechanism.approve`` command.
MECHANISM_REVIEW_STATUSES = ("machine_candidate", "human_approved")
DEFAULT_MECHANISM_REVIEW_STATUS = "machine_candidate"

#: Rule B1 (design sections 3 B1 and 6.4): a PREDICT record may carry only the
#: input side of the reaction.  ``validate_record`` enforces this whitelist; the
#: E -> P boundary builds the same whitelist in
#: ``rph_e.mapping.predict_input``.  ``rph_p_record.v1`` also has non-chemistry
#: bookkeeping (conditions/notes/source rows/provenance) which is input-side
#: metadata, so it stays allowed; the answer-bearing fields do not.
PREDICT_RECORD_ALLOWED_KEYS = (
    "schema_version",
    "record_id",
    "reaction_type",
    "mode",
    "activation_mode",
    "compounds",
    "conditions",
    "source_rows",
    "notes",
    "provenance",
    "observed",
    "derivation",
)

#: Compound fields a PREDICT record may carry.  Everything else (observed atom
#: maps, product alignments, ...) is answer leakage.
PREDICT_COMPOUND_ALLOWED_KEYS = (
    "role",
    "smiles",
    "formula",
    "charge",
    "multiplicity",
    "label",
    "name",
    "aliases",
    "participant_id",
    "source_role",
)

#: P-side species roles a PREDICT record must never carry (they are the answer).
PREDICT_FORBIDDEN_ROLES = ("product", "byproduct")

#: Answer-bearing field names B1 rejects explicitly (the whitelist above already
#: rejects every unknown key; this table only produces readable diagnostics).
PREDICT_FORBIDDEN_KEYS = {
    "products": "the real product chemistry",
    "byproducts": "the real byproduct chemistry",
    "outcome": "the observed outcome",
    "outcomes": "the observed outcomes (yield/selectivity)",
    "yield": "the reported yield",
    "selectivity": "the reported selectivity",
    "ee": "the reported enantiomeric excess",
    "dr": "the reported diastereomeric ratio",
    "rr": "the reported regioisomeric ratio",
    "conversion": "the reported conversion",
    "evidence": "evidence quotes/crops",
    "evidence_ids": "evidence references",
    "source_crops": "evidence crops",
    "template": "a template aligned to the real product",
    "templates": "templates aligned to the real product",
    "template_ref": "a template aligned to the real product",
    "proposal": "a review proposal",
    "proposals": "review proposals",
    "review": "review bookkeeping",
    "review_notes": "review notes",
    "last_decision": "the review decision notes",
    "atom_maps": "observed atom mappings",
    "atom_mapping": "observed atom mappings",
    "observed_atom_maps": "observed atom mappings",
}

#: Answer-bearing field names a PREDICT *compound* may not carry.
PREDICT_COMPOUND_FORBIDDEN_KEYS = {
    "atom_maps": "observed atom mappings",
    "atom_map": "observed atom mappings",
    "mapped_smiles": "an atom mapping aligned to the real product",
    "alignment": "a product alignment",
    "template": "a template aligned to the real product",
    "observed": "observed chemistry",
    "product_smiles": "the real product chemistry",
    "evidence": "evidence references",
}

#: First-order peripheral dissipation taxonomy (stage -> allowed loss types).
DISSIPATION_STAGES = {
    1: ("GENERATION_LOSS", "PRECURSOR_DEGRADATION"),
    2: ("ACTIVE_SPECIES_LOSS", "NON_CORE_COMPETITION"),
    3: ("PRODUCT_DEGRADATION", "REVERSE_PROCESS"),
}
LOSS_TYPES = tuple(
    loss for stage in sorted(DISSIPATION_STAGES) for loss in DISSIPATION_STAGES[stage]
)

#: Evidence class of a dissipation edge.
DISSIPATION_KINDS = ("EXPLICIT_EDGE", "HYPOTHETICAL_EDGE", "EFFECTIVE_CHANNEL")

#: Downstream compute treatment of a path/channel.
JOB_CLASSES = ("FULL_CORE_PES", "DESCRIPTOR_ONLY", "NO_COMPUTE")

#: Reaction-node kinds in the completed bipartite graph.
REACTION_NODE_KINDS = (
    "core_cycloaddition",
    "precursor_activation",
    "postprocessing",
    "dissipation",
)

#: Frozen model equation (Wave 3 deliverable, documented here so specs cannot
#: drift): ``Y_base = P_target * exp[-(L1+L2+L3)]``, ``Ls = ms*softplus(bs+ws.zs)``.
MODEL_EQUATION = "Y_base = P_target * exp(-(L1+L2+L3))"
MODEL_LOSS_EQ = "Ls = ms * softplus(bs + ws^T zs)"

#: Diagnostic severity levels.
SEVERITIES = ("info", "warning", "error", "blocker")

#: Common diagnostic codes (frozen; workstreams may add scoped codes but must
#: document them in their rule file).
DIAG_INVALID_STRUCTURE = "INVALID_STRUCTURE"
DIAG_ELEMENT_DIFFERENCE = "ELEMENT_DIFFERENCE"
DIAG_ISOTOPE_DIFFERENCE = "ISOTOPE_DIFFERENCE"
DIAG_CHARGE_DIFFERENCE = "CHARGE_DIFFERENCE"
DIAG_SPIN_DIFFERENCE = "SPIN_DIFFERENCE"
DIAG_MISSING_ROLE = "MISSING_ROLE"
DIAG_MISSING_ACTIVE_SPECIES = "MISSING_ACTIVE_SPECIES"
DIAG_SUSPECTED_MISSING_REAGENT = "SUSPECTED_MISSING_REAGENT"
DIAG_UNDEFINED_STEREOCHEMISTRY = "UNDEFINED_STEREOCHEMISTRY"
DIAG_NO_COMPATIBLE_RULE = "NO_COMPATIBLE_RULE"
DIAG_MULTIPLE_CANDIDATES = "MULTIPLE_COMPATIBLE_CANDIDATES"
DIAG_PRODUCT_MISMATCH = "PRODUCT_MISMATCH"
DIAG_UNRECOVERABLE_POSTPROCESSING = "UNRECOVERABLE_POSTPROCESSING"
DIAG_BUDGET_EXHAUSTED = "SEARCH_BUDGET_EXHAUSTED"
DIAG_COVERAGE_TRUNCATED = "COVERAGE_TRUNCATED"
#: Identity null semantics (design section 6.5): charge/spin not declared.  This
#: is an informational note, not an invalid record: the species identity is
#: simply unresolved and the real-dispatch gate (rule A4) will refuse it.
DIAG_IDENTITY_UNRESOLVED = "IDENTITY_UNRESOLVED"

#: Keys that never enter a chemistry content hash.
IDENTITY_EXCLUDE_KEYS = (
    "content_hash",
    "completed_graph_hash",
    "core_graph_hash",
    "created_utc",
    "diagnostics",
    "coverage",
    "source",
    "notes",
    "review",
    "mode",
    "status",
    "graph_id",
    "candidates_id",
    "report_id",
    "spec_id",
)


class PredictInputLeakage(contracts.ContractError):
    """A PREDICT record/input carries a non-white-listed field (rule B1 / B-2).

    The stable error code is ``predict_input_leakage``: PREDICT may only consume
    the input side of the reaction, never the observed answer (D-014, section
    3 B1).  :mod:`rph_e.mapping.predict_input` raises the same code at the E -> P
    boundary.
    """

    code = "predict_input_leakage"

    def __init__(self, message: str, *, path: str = "record") -> None:
        super().__init__(f"{message} (at {path})")
        self.path = path

_SCHEMA_BY_KIND = {
    "inspection": SCHEMA_INSPECTION,
    "species_candidates": SCHEMA_SPECIES_CANDIDATES,
    "core_graph": SCHEMA_CORE_GRAPH,
    "dissipation": SCHEMA_DISSIPATION,
    "completed_graph": SCHEMA_COMPLETED_GRAPH,
    "validation": SCHEMA_VALIDATION,
    "record": SCHEMA_RECORD,
}


# ---------------------------------------------------------------------------
# Canonical hashing / identifiers
# ---------------------------------------------------------------------------


def canonical_hash(payload: Any, *, exclude: Iterable[str] = IDENTITY_EXCLUDE_KEYS) -> str:
    """Return the ``sha256:<hex>`` content hash of a payload.

    Top-level bookkeeping keys are dropped so the same chemistry yields the
    same hash regardless of provenance.  Floats are rounded by
    :func:`rph_core.v5.contracts.hash_json`.
    """

    if not isinstance(payload, Mapping):
        raise contracts.ContractError("canonical_hash expects a mapping payload")
    excluded = set(exclude)
    stripped = {key: value for key, value in payload.items() if key not in excluded}
    return "sha256:" + contracts.hash_json(stripped)


def make_id(prefix: str, payload: Any, *, length: int = 12) -> str:
    """Stable ``prefix_<hash>`` identifier derived from ``payload``."""

    return contracts.stable_id(prefix, payload, length=length)


def species_id_for(
    smiles: str,
    charge: int | None = 0,
    multiplicity: int | None = 1,
) -> str:
    """Content identity of a species (stereo/charge/multiplicity included).

    ``charge``/``multiplicity`` may be ``None`` (identity not resolved yet, rule
    A4).  An explicit ``null`` participates in the hash, so an unresolved
    species never shares an id with its neutral/singlet sibling.  The legacy
    defaults stay ``0``/``1`` so existing non-null call sites and golden hashes
    are unchanged (design section 6.5).
    """

    payload = {
        "smiles": str(smiles).strip(),
        "charge": _identity_int(charge),
        "multiplicity": _identity_int(multiplicity),
    }
    return make_id("sp", payload)


def species_identity_hash(
    smiles: str,
    charge: int | None = 0,
    multiplicity: int | None = 1,
) -> str:
    payload = {
        "smiles": str(smiles).strip(),
        "charge": _identity_int(charge),
        "multiplicity": _identity_int(multiplicity),
    }
    return "sha256:" + contracts.hash_json(payload)


def core_graph_hash(graph: Mapping[str, Any]) -> str:
    """Chemistry-only hash of a core graph (pathways/sites/stereo included)."""

    payload = {
        "schema_version": SCHEMA_CORE_GRAPH,
        "reaction_type": _text(graph.get("reaction_type")),
        "template_rule": _text(graph.get("template_rule")),
        "activation_mode": _text(graph.get("activation_mode")),
        "species": [
            {
                "species_id": _text(item.get("species_id")),
                "role": _text(item.get("role")),
                "smiles": _text(item.get("smiles")),
                "formula": _text(item.get("formula")),
                "charge": _identity_int(item.get("charge")),
                "multiplicity": _identity_int(item.get("multiplicity")),
                "atom_uids": [str(uid) for uid in _seq(item.get("atom_uids"))],
                "atom_maps": list(_seq(item.get("atom_maps"))),
            }
            for item in _seq(graph.get("species"))
            if isinstance(item, Mapping)
        ],
        "steps": [
            {
                "step_id": _text(item.get("step_id")),
                "pathway_id": _text(item.get("pathway_id")),
                "reactants": [str(x) for x in _seq(item.get("reactants"))],
                "products": [str(x) for x in _seq(item.get("products"))],
                "bond_changes": [
                    {
                        "op": _text(change.get("op")),
                        "a": str(change.get("a")),
                        "b": str(change.get("b")),
                        "order": float(change.get("order") or 0.0),
                    }
                    for change in _seq(item.get("bond_changes"))
                    if isinstance(change, Mapping)
                ],
                "charge_changes": [
                    {
                        "atom": str(change.get("atom")),
                        "to": _int(change.get("to")),
                    }
                    for change in _seq(item.get("charge_changes"))
                    if isinstance(change, Mapping)
                ],
                "site_id": _text(item.get("site_id")),
                "regio_id": _text(item.get("regio_id")),
                "stereo_id": _text(item.get("stereo_id")),
                "template_rule": _text(item.get("template_rule")),
            }
            for item in _seq(graph.get("steps"))
            if isinstance(item, Mapping)
        ],
        "pathways": [
            {
                "path_id": _text(item.get("path_id")),
                "kind": _text(item.get("kind")),
                "product_species_id": _text(item.get("product_species_id")),
                "step_ids": [str(x) for x in _seq(item.get("step_ids"))],
                "site_id": _text(item.get("site_id")),
                "regio_id": _text(item.get("regio_id")),
                "stereo_id": _text(item.get("stereo_id")),
                "degeneracy": _int(item.get("degeneracy"), 1),
            }
            for item in _seq(graph.get("pathways"))
            if isinstance(item, Mapping)
        ],
        "rules": [
            {
                "rule_id": _text(item.get("rule_id")),
                "version": _text(item.get("version")),
                "content_hash": _text(item.get("content_hash")),
            }
            for item in _seq(graph.get("rules"))
            if isinstance(item, Mapping)
        ],
    }
    return "sha256:" + contracts.hash_json(payload)


def completed_graph_hash(graph: Mapping[str, Any]) -> str:
    """Chemistry-only hash of a completed graph.

    The embedded core graph, the bipartite reaction nodes and the three specs'
    chemical content participate; validation/provenance do not.
    """

    core = graph.get("core_graph")
    payload = {
        "schema_version": SCHEMA_COMPLETED_GRAPH,
        "core_graph_hash": _text(graph.get("core_graph_hash")),
        "core_graph": core if isinstance(core, Mapping) else {},
        "species": sorted(
            (
                {
                    "species_id": _text(item.get("species_id")),
                    "role": _text(item.get("role")),
                    "smiles": _text(item.get("smiles")),
                    "charge": _identity_int(item.get("charge")),
                    "multiplicity": _identity_int(item.get("multiplicity")),
                }
                for item in _seq(graph.get("species"))
                if isinstance(item, Mapping)
            ),
            key=lambda item: item["species_id"],
        ),
        "reactions": [
            {
                "reaction_id": _text(item.get("reaction_id")),
                "kind": _text(item.get("kind")),
                "stage": item.get("stage"),
                "reactants": _stoichiometry(item.get("reactants")),
                "products": _stoichiometry(item.get("products")),
                "path_ids": sorted(str(x) for x in _seq(item.get("path_ids"))),
                "evidence_state": _text(item.get("evidence_state")),
            }
            for item in _seq(graph.get("reactions"))
            if isinstance(item, Mapping)
        ],
        "model_spec": _chemistry_only_model_spec(graph.get("model_spec")),
    }
    return "sha256:" + contracts.hash_json(payload)


def _chemistry_only_model_spec(spec: Any) -> Any:
    if not isinstance(spec, Mapping):
        return spec
    keep = ("schema_version", "equation", "loss_equation", "target", "stages", "denominator_sets")
    return {key: spec.get(key) for key in keep if key in spec}


# ---------------------------------------------------------------------------
# Small coercion helpers (validators raise contracts.ContractError)
# ---------------------------------------------------------------------------


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _identity_int(value: Any) -> int | None:
    """Normalize a declared charge/multiplicity, keeping explicit ``None``.

    Identity null semantics (design section 6.5): ``None`` means "not resolved"
    and must stay distinguishable from ``0``/``1`` in hashes and payloads.  Any
    other non-integer value is a contract violation, not a default.
    """

    if value is None:
        return None
    if isinstance(value, bool):
        raise contracts.ContractError(f"charge/multiplicity must be an integer or null, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise contracts.ContractError(
            f"charge/multiplicity must be an integer or null, got {value!r}"
        ) from exc


def _seq(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _stoichiometry(value: Any) -> list[list[Any]]:
    items: list[list[Any]] = []
    for raw in _seq(value):
        if isinstance(raw, Mapping):
            items.append([_text(raw.get("species_id")), _int(raw.get("stoichiometry"), 1)])
    return sorted(items)


def _is_mapping(value: Any) -> bool:
    return isinstance(value, Mapping)


# ---------------------------------------------------------------------------
# Atom / species types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True)
class AtomUID:
    """One atom *occurrence* inside a chemical system.

    ``atom_index`` is the 0-based position in the species' canonical SMILES
    parse order; it is inherited through every edit of that atom.  The original
    input index (RDKit input order, external map number, XYZ index) never enters
    the UID.
    """

    species_id: str
    atom_index: int

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.species_id}:{int(self.atom_index)}"

    @classmethod
    def parse(cls, value: str | "AtomUID") -> "AtomUID":
        if isinstance(value, AtomUID):
            return value
        text = str(value).strip()
        species_id, separator, index = text.rpartition(":")
        if not separator or not species_id or not index.isdigit():
            raise contracts.ContractError(f"invalid AtomUID {value!r}; expected '<species_id>:<index>'")
        return cls(species_id=species_id, atom_index=int(index))


def atom_uid(species_id: str, atom_index: int) -> AtomUID:
    return AtomUID(species_id=_text(species_id), atom_index=int(atom_index))


@dataclass(frozen=True)
class BondChange:
    """One bond change expressed with inherited :class:`AtomUID` endpoints."""

    op: str
    a: AtomUID
    b: AtomUID
    order: float = 1.0
    a_xyz_index: int | None = None
    b_xyz_index: int | None = None

    def __post_init__(self) -> None:
        if self.op not in ("form", "break", "change_order"):
            raise contracts.ContractError(f"unknown bond-change op {self.op!r}")
        if self.a == self.b:
            raise contracts.ContractError("bond change endpoints must differ")

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "a": str(self.a),
            "b": str(self.b),
            "order": float(self.order),
            "a_xyz_index": self.a_xyz_index,
            "b_xyz_index": self.b_xyz_index,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "BondChange":
        return cls(
            op=_text(payload.get("op")),
            a=AtomUID.parse(payload.get("a")),
            b=AtomUID.parse(payload.get("b")),
            order=float(payload.get("order") or 1.0),
            a_xyz_index=_optional_int(payload.get("a_xyz_index")),
            b_xyz_index=_optional_int(payload.get("b_xyz_index")),
        )


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Species:
    """A chemically identified species plus its atom-occurrence identities.

    ``smiles`` must be the canonical isomeric SMILES (see module docstring).
    ``atom_uids`` and ``atom_maps`` are parallel to the SMILES parse order;
    ``atom_maps`` entries may be ``None`` when the species is not part of a
    projected core step.
    """

    species_id: str
    role: str
    smiles: str
    formula: str
    charge: int | None = None
    multiplicity: int | None = None
    stereo_defined: bool = False
    activation_mode: str = "DIRECT"
    atom_uids: tuple[AtomUID, ...] = ()
    atom_maps: tuple[int | None, ...] = ()
    precursor_ids: tuple[str, ...] = ()
    source_rows: tuple[str, ...] = ()
    extras: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.role not in SPECIES_ROLES:
            raise contracts.ContractError(f"unknown species role {self.role!r}")
        if self.activation_mode not in ACTIVATION_MODES:
            raise contracts.ContractError(f"unknown activation_mode {self.activation_mode!r}")
        if not self.species_id:
            raise contracts.ContractError("species_id must be non-empty")
        if not self.smiles:
            raise contracts.ContractError(f"species {self.species_id} has no smiles")
        if self.atom_uids and self.atom_maps and len(self.atom_uids) != len(self.atom_maps):
            raise contracts.ContractError(
                f"species {self.species_id}: atom_uids/atom_maps length mismatch"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "species_id": self.species_id,
            "role": self.role,
            "smiles": self.smiles,
            "formula": self.formula,
            "charge": _identity_int(self.charge),
            "multiplicity": _identity_int(self.multiplicity),
            "stereo_defined": bool(self.stereo_defined),
            "activation_mode": self.activation_mode,
            "atom_uids": [str(uid) for uid in self.atom_uids],
            "atom_maps": [None if map_number is None else int(map_number) for map_number in self.atom_maps],
            "precursor_ids": list(self.precursor_ids),
            "source_rows": list(self.source_rows),
            "extras": dict(self.extras),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "Species":
        atom_uids = tuple(AtomUID.parse(uid) for uid in _seq(payload.get("atom_uids")))
        raw_maps = _seq(payload.get("atom_maps"))
        atom_maps = tuple(_optional_int(item) for item in raw_maps)
        return cls(
            species_id=_text(payload.get("species_id")),
            role=_text(payload.get("role")),
            smiles=_text(payload.get("smiles")),
            formula=_text(payload.get("formula")),
            charge=_identity_int(payload.get("charge")),
            multiplicity=_identity_int(payload.get("multiplicity")),
            stereo_defined=bool(payload.get("stereo_defined")),
            activation_mode=_text(payload.get("activation_mode"), "DIRECT") or "DIRECT",
            atom_uids=atom_uids,
            atom_maps=atom_maps,
            precursor_ids=tuple(str(item) for item in _seq(payload.get("precursor_ids"))),
            source_rows=tuple(str(item) for item in _seq(payload.get("source_rows"))),
            extras=dict(payload.get("extras") or {}),
        )


# ---------------------------------------------------------------------------
# Reaction step / pathway / core graph
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReactionStep:
    """One elementary core step (a single concerted cycloaddition)."""

    step_id: str
    pathway_id: str
    reactants: tuple[str, ...]
    products: tuple[str, ...]
    bond_changes: tuple[BondChange, ...]
    site_id: str = ""
    regio_id: str = ""
    stereo_id: str = ""
    template_rule: str = ""
    transition_state_id: str | None = None
    review_status: str = "approved"
    description: str = ""
    #: Formal-charge changes that are part of the elementary step (e.g. nitrone
    #: N+/O- neutralisation).  Each entry is ``{"atom": <AtomUID>, "to": <int>}``.
    #: This is part of the chemistry: it enters :func:`core_graph_hash`.
    charge_changes: tuple[Mapping[str, Any], ...] = ()
    #: Optional *declared* standard-state convention of this elementary step
    #: (decision D-022: ``{state, concentration_molar?, declared_by?}``).  It is
    #: never inferred and stays out of :func:`core_graph_hash`; the compatibility
    #: projection passes it through verbatim when present.
    standard_state: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "step_id": self.step_id,
            "pathway_id": self.pathway_id,
            "reactants": list(self.reactants),
            "products": list(self.products),
            "bond_changes": [change.to_dict() for change in self.bond_changes],
            "charge_changes": [dict(item) for item in self.charge_changes],
            "site_id": self.site_id,
            "regio_id": self.regio_id,
            "stereo_id": self.stereo_id,
            "template_rule": self.template_rule,
            "transition_state_id": self.transition_state_id,
            "review_status": self.review_status,
            "description": self.description,
        }
        if self.standard_state is not None:
            payload["standard_state"] = dict(self.standard_state)
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "ReactionStep":
        raw_standard_state = payload.get("standard_state")
        return cls(
            step_id=_text(payload.get("step_id")),
            pathway_id=_text(payload.get("pathway_id")),
            reactants=tuple(str(item) for item in _seq(payload.get("reactants"))),
            products=tuple(str(item) for item in _seq(payload.get("products"))),
            bond_changes=tuple(
                BondChange.from_dict(item)
                for item in _seq(payload.get("bond_changes"))
                if _is_mapping(item)
            ),
            site_id=_text(payload.get("site_id")),
            regio_id=_text(payload.get("regio_id")),
            stereo_id=_text(payload.get("stereo_id")),
            template_rule=_text(payload.get("template_rule")),
            transition_state_id=_optional_text(payload.get("transition_state_id")),
            review_status=_text(payload.get("review_status"), "approved") or "approved",
            description=_text(payload.get("description")),
            charge_changes=tuple(
                dict(item) for item in _seq(payload.get("charge_changes")) if _is_mapping(item)
            ),
            standard_state=(
                dict(raw_standard_state) if isinstance(raw_standard_state, Mapping) else None
            ),
        )


def _optional_text(value: Any) -> str | None:
    text = _text(value)
    return text or None


@dataclass(frozen=True)
class ReactionPath:
    """An enumerated attack pathway to exactly one product species."""

    path_id: str
    kind: str
    product_species_id: str
    step_ids: tuple[str, ...]
    site_id: str = ""
    regio_id: str = ""
    stereo_id: str = ""
    degeneracy: int = 1
    constraints: Mapping[str, Any] = field(default_factory=dict)
    review_status: str = "approved"
    coverage: str = "complete"
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path_id": self.path_id,
            "kind": self.kind,
            "product_species_id": self.product_species_id,
            "step_ids": list(self.step_ids),
            "site_id": self.site_id,
            "regio_id": self.regio_id,
            "stereo_id": self.stereo_id,
            "degeneracy": int(self.degeneracy),
            "constraints": dict(self.constraints),
            "review_status": self.review_status,
            "coverage": self.coverage,
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "ReactionPath":
        return cls(
            path_id=_text(payload.get("path_id")),
            kind=_text(payload.get("kind")),
            product_species_id=_text(payload.get("product_species_id")),
            step_ids=tuple(str(item) for item in _seq(payload.get("step_ids"))),
            site_id=_text(payload.get("site_id")),
            regio_id=_text(payload.get("regio_id")),
            stereo_id=_text(payload.get("stereo_id")),
            degeneracy=_int(payload.get("degeneracy"), 1),
            constraints=dict(payload.get("constraints") or {}),
            review_status=_text(payload.get("review_status"), "approved") or "approved",
            coverage=_text(payload.get("coverage"), "complete") or "complete",
            evidence=dict(payload.get("evidence") or {}),
        )


@dataclass(frozen=True)
class CoreReactionGraph:
    """``core_reaction_graph.v1``: active species + core pathways only.

    Peripheral species, precursor routes and dissipation live in the completed
    graph; this object is the unique authority for core chemistry.
    """

    graph_id: str
    reaction_type: str
    activation_mode: str
    mode: str
    status: str
    species: tuple[Species, ...]
    steps: tuple[ReactionStep, ...]
    pathways: tuple[ReactionPath, ...]
    template_rule: str = ""
    core_graph_hash: str = ""
    rules: tuple[Mapping[str, Any], ...] = ()
    diagnostics: tuple[Mapping[str, Any], ...] = ()
    coverage: Mapping[str, Any] = field(default_factory=dict)
    source: Mapping[str, Any] = field(default_factory=dict)
    extras: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_CORE_GRAPH,
            "graph_id": self.graph_id,
            "core_graph_hash": self.core_graph_hash,
            "reaction_type": self.reaction_type,
            "template_rule": self.template_rule,
            "activation_mode": self.activation_mode,
            "mode": self.mode,
            "status": self.status,
            "species": [species.to_dict() for species in self.species],
            "steps": [step.to_dict() for step in self.steps],
            "pathways": [pathway.to_dict() for pathway in self.pathways],
            "rules": [dict(rule) for rule in self.rules],
            "diagnostics": [dict(diag) for diag in self.diagnostics],
            "coverage": dict(self.coverage),
            "source": dict(self.source),
            "extras": dict(self.extras),
        }
        payload["core_graph_hash"] = core_graph_hash(payload)
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "CoreReactionGraph":
        return cls(
            graph_id=_text(payload.get("graph_id")),
            reaction_type=_text(payload.get("reaction_type")),
            activation_mode=_text(payload.get("activation_mode"), "DIRECT") or "DIRECT",
            mode=_text(payload.get("mode"), "predict") or "predict",
            status=_text(payload.get("status")),
            species=tuple(
                Species.from_dict(item) for item in _seq(payload.get("species")) if _is_mapping(item)
            ),
            steps=tuple(
                ReactionStep.from_dict(item)
                for item in _seq(payload.get("steps"))
                if _is_mapping(item)
            ),
            pathways=tuple(
                ReactionPath.from_dict(item)
                for item in _seq(payload.get("pathways"))
                if _is_mapping(item)
            ),
            template_rule=_text(payload.get("template_rule")),
            core_graph_hash=_text(payload.get("core_graph_hash")),
            rules=tuple(dict(item) for item in _seq(payload.get("rules")) if _is_mapping(item)),
            diagnostics=tuple(
                dict(item) for item in _seq(payload.get("diagnostics")) if _is_mapping(item)
            ),
            coverage=dict(payload.get("coverage") or {}),
            source=dict(payload.get("source") or {}),
            extras=dict(payload.get("extras") or {}),
        )


def make_core_graph(**kwargs: Any) -> CoreReactionGraph:
    """Build a :class:`CoreReactionGraph`, deriving ``graph_id`` if omitted."""

    graph = CoreReactionGraph(**kwargs)
    payload = graph.to_dict()
    if not payload["graph_id"]:
        payload["graph_id"] = make_id("cg", {key: payload[key] for key in ("core_graph_hash",)})
    return CoreReactionGraph.from_dict(payload)


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


def diagnostic(
    code: str,
    message: str,
    *,
    severity: str = "warning",
    scope: str = "record",
    evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a diagnostic payload (frozen shape)."""

    if severity not in SEVERITIES:
        raise contracts.ContractError(f"unknown diagnostic severity {severity!r}")
    return {
        "code": str(code),
        "severity": severity,
        "message": str(message),
        "scope": str(scope),
        "evidence": dict(evidence or {}),
    }


# ---------------------------------------------------------------------------
# Inspection report
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InspectionReport:
    """``rph_p_inspection.v1``: diagnosis of one structure record."""

    report_id: str
    record_id: str
    mode: str
    status: str
    record: Mapping[str, Any] = field(default_factory=dict)
    components: tuple[Species, ...] = ()
    balance: Mapping[str, Any] = field(default_factory=dict)
    roles: Mapping[str, Any] = field(default_factory=dict)
    missing: tuple[Mapping[str, Any], ...] = ()
    candidate_rule_ids: tuple[str, ...] = ()
    diagnostics: tuple[Mapping[str, Any], ...] = ()
    coverage: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_INSPECTION,
            "report_id": self.report_id,
            "record_id": self.record_id,
            "mode": self.mode,
            "status": self.status,
            # Rule B1: a PREDICT artifact never carries the observed answer.
            "record": mode_safe_record(self.record, mode=self.mode),
            "components": [component.to_dict() for component in self.components],
            "balance": dict(self.balance),
            "roles": dict(self.roles),
            "missing": [dict(item) for item in self.missing],
            "candidate_rule_ids": list(self.candidate_rule_ids),
            "diagnostics": [dict(item) for item in self.diagnostics],
            "coverage": dict(self.coverage),
        }
        if not payload["report_id"]:
            payload["report_id"] = make_id(
                "insp",
                {"record_id": self.record_id, "mode": self.mode, "components": [
                    component.to_dict() for component in self.components
                ]},
            )
        return payload


# ---------------------------------------------------------------------------
# Species candidates
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SpeciesCandidates:
    """``rph_p_species_candidates.v1``: active-species reconstruction result."""

    candidates_id: str
    record_id: str
    mode: str
    status: str
    activation_mode: str
    candidates: tuple[Species, ...] = ()
    role_assignments: Mapping[str, Any] = field(default_factory=dict)
    recovery: Mapping[str, Any] = field(default_factory=dict)
    alternatives: tuple[Mapping[str, Any], ...] = ()
    diagnostics: tuple[Mapping[str, Any], ...] = ()
    coverage: Mapping[str, Any] = field(default_factory=dict)
    rules: tuple[Mapping[str, Any], ...] = ()
    #: Reaction family carried from the record.  ``identify_center`` uses it to
    #: restrict rule matching to the recorded family; empty means "unknown".
    reaction_type: str = ""
    #: EXPLAIN endpoint carried from the record (observed product), so that
    #: ``identify_center`` can match enumerated products without re-reading the
    #: record.  Empty for PREDICT.
    observed: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_SPECIES_CANDIDATES,
            "candidates_id": self.candidates_id,
            "record_id": self.record_id,
            "mode": self.mode,
            "status": self.status,
            "activation_mode": self.activation_mode,
            "reaction_type": self.reaction_type,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
            "role_assignments": dict(self.role_assignments),
            "recovery": dict(self.recovery),
            "alternatives": [dict(item) for item in self.alternatives],
            "diagnostics": [dict(item) for item in self.diagnostics],
            "coverage": dict(self.coverage),
            "rules": [dict(item) for item in self.rules],
            # Rule B1: a PREDICT artifact never carries the observed answer; the
            # EXPLAIN endpoint stays available to ``identify_center``.
            "observed": {} if self.mode == "predict" else dict(self.observed),
        }
        if not payload["candidates_id"]:
            payload["candidates_id"] = make_id(
                "cand",
                {
                    "record_id": self.record_id,
                    "mode": self.mode,
                    "activation_mode": self.activation_mode,
                    "candidates": [
                        {
                            "species_id": candidate.species_id,
                            "role": candidate.role,
                            "smiles": candidate.smiles,
                        }
                        for candidate in self.candidates
                    ],
                },
            )
        return payload


# ---------------------------------------------------------------------------
# Dissipation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DissipationSpec:
    """``dissipation_spec.v1``: first-order peripheral loss channels."""

    spec_id: str
    core_graph_hash: str
    status: str
    edges: tuple[Mapping[str, Any], ...] = ()
    masks: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: tuple[Mapping[str, Any], ...] = ()
    coverage: Mapping[str, Any] = field(default_factory=dict)
    rules: tuple[Mapping[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_DISSIPATION,
            "spec_id": self.spec_id,
            "core_graph_hash": self.core_graph_hash,
            "status": self.status,
            "edges": [dict(item) for item in self.edges],
            "masks": dict(self.masks),
            "diagnostics": [dict(item) for item in self.diagnostics],
            "coverage": dict(self.coverage),
            "rules": [dict(item) for item in self.rules],
        }
        if not payload["spec_id"]:
            payload["spec_id"] = make_id(
                "dsp",
                {
                    "core_graph_hash": self.core_graph_hash,
                    "edges": [dict(item) for item in self.edges],
                },
            )
        return payload


def dissipation_edge(
    *,
    edge_id: str,
    stage: int,
    loss_type: str,
    kind: str,
    reactants: Sequence[Mapping[str, Any]] = (),
    products: Sequence[Mapping[str, Any]] = (),
    trigger: Mapping[str, Any] | None = None,
    evidence: Mapping[str, Any] | None = None,
    descriptor_slots: Sequence[str] = (),
    compute_class: str = "DESCRIPTOR_ONLY",
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a validated dissipation-edge payload (frozen shape)."""

    if stage not in DISSIPATION_STAGES:
        raise contracts.ContractError(f"unknown dissipation stage {stage!r}")
    if loss_type not in DISSIPATION_STAGES[stage]:
        raise contracts.ContractError(
            f"loss type {loss_type!r} is not a stage-{stage} loss; expected {DISSIPATION_STAGES[stage]}"
        )
    if kind not in DISSIPATION_KINDS:
        raise contracts.ContractError(f"unknown dissipation kind {kind!r}")
    if compute_class not in JOB_CLASSES:
        raise contracts.ContractError(f"unknown compute_class {compute_class!r}")
    return {
        "edge_id": str(edge_id),
        "stage": int(stage),
        "loss_type": str(loss_type),
        "kind": str(kind),
        "trigger": dict(trigger or {}),
        "reactants": [dict(item) for item in reactants],
        "products": [dict(item) for item in products],
        "evidence": dict(evidence or {}),
        "descriptor_slots": [str(item) for item in descriptor_slots],
        "compute_class": str(compute_class),
        "details": dict(details or {}),
    }


# ---------------------------------------------------------------------------
# Completed graph
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompletedReactionGraph:
    """``completed_reaction_graph.v1``: full bipartite graph + three specs."""

    graph_id: str
    status: str
    core_graph: Mapping[str, Any]
    species: tuple[Species, ...] = ()
    reactions: tuple[Mapping[str, Any], ...] = ()
    compute_spec: Mapping[str, Any] = field(default_factory=dict)
    feature_spec: Mapping[str, Any] = field(default_factory=dict)
    model_spec: Mapping[str, Any] = field(default_factory=dict)
    validation: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: tuple[Mapping[str, Any], ...] = ()
    coverage: Mapping[str, Any] = field(default_factory=dict)
    rules: tuple[Mapping[str, Any], ...] = ()
    completed_graph_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        core = dict(self.core_graph)
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_COMPLETED_GRAPH,
            "graph_id": self.graph_id,
            "completed_graph_hash": self.completed_graph_hash,
            "core_graph_hash": _text(core.get("core_graph_hash")),
            "status": self.status,
            "core_graph": core,
            "species": [species.to_dict() for species in self.species],
            "reactions": [dict(item) for item in self.reactions],
            "compute_spec": dict(self.compute_spec),
            "feature_spec": dict(self.feature_spec),
            "model_spec": dict(self.model_spec),
            "validation": dict(self.validation),
            "diagnostics": [dict(item) for item in self.diagnostics],
            "coverage": dict(self.coverage),
            "rules": [dict(item) for item in self.rules],
        }
        payload["completed_graph_hash"] = completed_graph_hash(payload)
        if not payload["graph_id"]:
            payload["graph_id"] = make_id("crg", {"completed_graph_hash": payload["completed_graph_hash"]})
        return payload


def reaction_node(
    *,
    reaction_id: str,
    kind: str,
    reactants: Sequence[Mapping[str, Any]],
    products: Sequence[Mapping[str, Any]],
    stage: int | None = None,
    bond_changes: Sequence[Mapping[str, Any]] = (),
    path_ids: Sequence[str] = (),
    edge_ids: Sequence[str] = (),
    evidence_state: str = "confirmed",
    trigger: Mapping[str, Any] | None = None,
    description: str = "",
) -> dict[str, Any]:
    """Create a validated bipartite reaction-node payload (frozen shape)."""

    if kind not in REACTION_NODE_KINDS:
        raise contracts.ContractError(f"unknown reaction-node kind {kind!r}")
    return {
        "reaction_id": str(reaction_id),
        "kind": str(kind),
        "stage": None if stage is None else int(stage),
        "reactants": [dict(item) for item in reactants],
        "products": [dict(item) for item in products],
        "bond_changes": [dict(item) for item in bond_changes],
        "path_ids": [str(item) for item in path_ids],
        "edge_ids": [str(item) for item in edge_ids],
        "evidence_state": str(evidence_state),
        "trigger": dict(trigger or {}),
        "description": str(description),
    }


# ---------------------------------------------------------------------------
# Validation report
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ValidationReport:
    """``rph_p_validation.v1``: independent audit result."""

    report_id: str
    graph_id: str
    graph_hash: str
    status: str
    valid: bool
    checks: tuple[Mapping[str, Any], ...] = ()
    path_replays: tuple[Mapping[str, Any], ...] = ()
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    rules: tuple[Mapping[str, Any], ...] = ()
    coverage: Mapping[str, Any] = field(default_factory=dict)
    created_utc: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VALIDATION,
            "report_id": self.report_id,
            "graph_id": self.graph_id,
            "graph_hash": self.graph_hash,
            "status": self.status,
            "valid": bool(self.valid),
            "checks": [dict(item) for item in self.checks],
            "path_replays": [dict(item) for item in self.path_replays],
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "rules": [dict(item) for item in self.rules],
            "coverage": dict(self.coverage),
            "created_utc": self.created_utc,
        }
        if not payload["report_id"]:
            payload["report_id"] = make_id(
                "vr", {"graph_id": self.graph_id, "graph_hash": self.graph_hash, "checks": payload["checks"]}
            )
        return payload


def validation_check(
    check_id: str,
    status: str,
    *,
    scope: str = "graph",
    message: str = "",
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if status not in ("pass", "fail", "skip"):
        raise contracts.ContractError(f"unknown check status {status!r}")
    return {
        "check_id": str(check_id),
        "scope": str(scope),
        "status": str(status),
        "message": str(message),
        "details": dict(details or {}),
    }


# ---------------------------------------------------------------------------
# Structural validators (the contract proper)
# ---------------------------------------------------------------------------


def _require_schema(payload: Mapping[str, Any], expected: str, label: str) -> None:
    contracts.require_mapping(payload, label)
    contracts.validate_schema_version(payload, expected, label=label)


def _require_keys(payload: Mapping[str, Any], keys: Iterable[str], label: str) -> None:
    contracts.require_keys(payload, keys, label=label)


def _validate_diagnostics(value: Any, label: str) -> None:
    for index, item in enumerate(contracts.require_sequence(value, label)):
        contracts.require_mapping(item, f"{label}[{index}]")
        _require_keys(item, ("code", "severity", "message", "scope"), f"{label}[{index}]")
        if str(item["severity"]) not in SEVERITIES:
            raise contracts.ContractError(
                f"{label}[{index}] has unknown severity {item['severity']!r}"
            )


def _validate_rule_refs(value: Any, label: str) -> None:
    for index, item in enumerate(contracts.require_sequence(value, label)):
        contracts.require_mapping(item, f"{label}[{index}]")
        _require_keys(item, ("rule_id", "version", "content_hash"), f"{label}[{index}]")


def _validate_status(value: Any, label: str, *, allowed: Sequence[str] = STATUSES) -> None:
    if str(value) not in allowed:
        raise contracts.ContractError(f"{label} has unknown status {value!r}; expected {list(allowed)}")


def validate_species(payload: Mapping[str, Any], *, label: str = "species") -> None:
    contracts.require_mapping(payload, label)
    _require_keys(
        payload,
        ("species_id", "role", "smiles", "formula", "charge", "multiplicity"),
        label,
    )
    if str(payload["role"]) not in SPECIES_ROLES:
        raise contracts.ContractError(f"{label} has unknown role {payload['role']!r}")
    # Identity null semantics (design section 6.5): the keys stay required, the
    # values may be null, and anything else must be an integer.
    for field in ("charge", "multiplicity"):
        value = payload[field]
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int):
            raise contracts.ContractError(
                f"{label}.{field} must be an integer or null, got {value!r}"
            )
    if payload["multiplicity"] is not None and int(payload["multiplicity"]) < 1:
        raise contracts.ContractError(f"{label} multiplicity must be >= 1")
    atom_uids = contracts.require_sequence(payload.get("atom_uids", []), f"{label}.atom_uids")
    atom_maps = contracts.require_sequence(payload.get("atom_maps", []), f"{label}.atom_maps")
    if atom_uids and atom_maps and len(atom_uids) != len(atom_maps):
        raise contracts.ContractError(f"{label} atom_uids/atom_maps length mismatch")
    for index, uid in enumerate(atom_uids):
        parsed = AtomUID.parse(uid)
        if parsed.species_id != str(payload["species_id"]):
            raise contracts.ContractError(
                f"{label}.atom_uids[{index}]={uid!r} does not belong to species {payload['species_id']!r}"
            )
    seen: set[int] = set()
    for map_number in atom_maps:
        if map_number is None:
            continue
        number = int(map_number)
        if number in seen:
            raise contracts.ContractError(f"{label} has duplicate atom-map number {number}")
        seen.add(number)


def validate_bond_change(payload: Mapping[str, Any], *, label: str = "bond change") -> None:
    contracts.require_mapping(payload, label)
    _require_keys(payload, ("op", "a", "b"), label)
    if str(payload["op"]) not in ("form", "break", "change_order"):
        raise contracts.ContractError(f"{label} has unknown op {payload['op']!r}")
    left = AtomUID.parse(payload["a"])
    right = AtomUID.parse(payload["b"])
    if left == right:
        raise contracts.ContractError(f"{label} endpoints must differ")


def _compound_aliases(compound: Mapping[str, Any]) -> list[str]:
    """Declared aliases of one record compound (label/name/aliases)."""

    aliases: list[str] = []
    for field_name in ("label", "name"):
        text = _text(compound.get(field_name))
        if text:
            aliases.append(text)
    raw = compound.get("aliases")
    if isinstance(raw, str):
        raw = [raw]
    for item in _seq(raw):
        text = _text(item)
        if text:
            aliases.append(text)
    return aliases


def _canonical_structure_smiles(smiles: str) -> str:
    """Canonicalize a declared SMILES for alias comparison (best effort).

    ``molecule`` imports this module, so the import is local.  An unparsable
    SMILES keeps its declared text: two different texts still conflict.
    """

    try:
        from rph_core.v5.mechanism.minimal import molecule

        return molecule.canonical_smiles(smiles)
    except (ValueError, contracts.ContractError):  # pragma: no cover - invalid record
        return smiles


def _declared_structure_key(compound: Mapping[str, Any]) -> tuple[Any, ...]:
    """Structure identity used by the alias-conflict check (rule H-2)."""

    smiles = _text(compound.get("smiles"))
    return (
        _canonical_structure_smiles(smiles),
        _identity_int(compound.get("charge")),
        _identity_int(compound.get("multiplicity")),
    )


def _check_record_identity_aliases(compounds: Sequence[Any]) -> None:
    """Raise :class:`contracts.IdentityConflict` when one alias names two structures.

    Rule H-2 (design section 13): a label/alias is an identity claim; the same
    alias pointing at two different structures must never pass the validator.
    """

    owners: dict[str, tuple[str, tuple[Any, ...]]] = {}
    for index, compound in enumerate(compounds):
        if not isinstance(compound, Mapping):
            continue
        label = f"record.compounds[{index}]"
        structure = _declared_structure_key(compound)
        for alias in _compound_aliases(compound):
            key = alias.casefold()
            owner = owners.get(key)
            if owner is not None and owner[1] != structure:
                raise contracts.IdentityConflict(
                    f"identity_conflict: record alias {alias!r} names two different "
                    f"structures ({owner[0]} {owner[1]!r} vs {label} {structure!r})",
                    alias=alias,
                    members=[owner[0], label],
                )
            owners.setdefault(key, (label, structure))


def _validate_predict_whitelist(
    payload: Mapping[str, Any], compounds: Sequence[Any]
) -> None:
    """Enforce rule B1 on a PREDICT record (design sections 3 B1 / 6.4).

    The record may carry only the input side of the reaction: the record and
    compound key whitelists below, no product/byproduct participant and no
    observed block.  The E -> P boundary
    (``rph_e.mapping.predict_input``) applies the same rule to the native V2
    reaction; this function is the P-side gate for every manually built record.
    """

    allowed_record = set(PREDICT_RECORD_ALLOWED_KEYS)
    for key in payload:
        if key in allowed_record:
            continue
        reason = PREDICT_FORBIDDEN_KEYS.get(str(key))
        if reason is None:
            raise PredictInputLeakage(
                f"predict record field {key!r} is not part of the rule-B1 white list",
                path="record",
            )
        raise PredictInputLeakage(
            f"predict record field {key!r} carries {reason}", path=f"record.{key}"
        )
    observed = payload.get("observed")
    if observed is not None and observed != {}:
        raise PredictInputLeakage(
            "predict record must not carry observed product chemistry or an observed block",
            path="record.observed",
        )
    allowed_compound = set(PREDICT_COMPOUND_ALLOWED_KEYS)
    for index, compound in enumerate(compounds):
        if not isinstance(compound, Mapping):
            continue
        label = f"record.compounds[{index}]"
        role = str(compound.get("role"))
        if role in PREDICT_FORBIDDEN_ROLES:
            raise PredictInputLeakage(
                f"predict record must not carry a {role!r} participant",
                path=f"{label}.role",
            )
        for key in compound:
            if key in allowed_compound:
                continue
            reason = PREDICT_COMPOUND_FORBIDDEN_KEYS.get(str(key))
            if reason is None:
                raise PredictInputLeakage(
                    f"predict record field {key!r} is not part of the rule-B1 white list",
                    path=label,
                )
            raise PredictInputLeakage(
                f"predict record field {key!r} carries {reason}", path=f"{label}.{key}"
            )


def _validate_derivation(payload: Mapping[str, Any], mode: str) -> None:
    """Validate the optional rule-B2 ``derivation`` block of a P record."""

    derivation = payload.get("derivation")
    if derivation is None:
        return
    contracts.require_mapping(derivation, "record.derivation")
    unknown = sorted(set(derivation) - {"research_mode", "input_digest", "source_reaction_id"})
    if unknown:
        raise contracts.ContractError(f"record.derivation has unknown fields {unknown}")
    research_mode = str(derivation.get("research_mode") or "")
    if research_mode not in MODES:
        raise contracts.ContractError(
            f"record.derivation.research_mode must be one of {list(MODES)}, got {research_mode!r}"
        )
    if research_mode != mode:
        raise contracts.ContractError(
            f"record.derivation.research_mode {research_mode!r} does not match record mode {mode!r}"
        )
    digest = derivation.get("input_digest")
    if not isinstance(digest, str) or not digest.strip():
        raise contracts.ContractError(
            "record.derivation.input_digest must be a non-empty string"
        )
    source = derivation.get("source_reaction_id")
    if source is not None and not isinstance(source, str):
        raise contracts.ContractError(
            "record.derivation.source_reaction_id must be a string when present"
        )
    if research_mode == "explain" and source is None:
        raise contracts.ContractError(
            "explain record derivation must carry source_reaction_id (rule B2)"
        )


def validate_record(payload: Mapping[str, Any]) -> None:
    """Validate an ``rph_p_record.v1`` input record.

    ``predict`` records must not carry result chemistry (observed products, the
    outcome, yields/selectivity, evidence, product-aligned templates, review
    notes or observed atom maps); ``explain`` records may carry the observed
    outcome.  Rule B1 semantics (design section 3 B1): a PREDICT record is
    validated against the white list, anything else raises
    :class:`PredictInputLeakage` (``predict_input_leakage``).
    """

    _require_schema(payload, SCHEMA_RECORD, "record")
    _require_keys(payload, ("record_id", "reaction_type", "compounds"), "record")
    if str(payload["reaction_type"]) not in REACTION_TYPES:
        raise contracts.ContractError(f"record has unknown reaction_type {payload['reaction_type']!r}")
    mode = str(payload.get("mode") or "predict")
    if mode not in MODES:
        raise contracts.ContractError(f"record has unknown mode {mode!r}")
    compounds = contracts.require_sequence(payload["compounds"], "record.compounds")
    if not compounds:
        raise contracts.ContractError("record.compounds must not be empty")
    for index, compound in enumerate(compounds):
        label = f"record.compounds[{index}]"
        contracts.require_mapping(compound, label)
        _require_keys(compound, ("role", "smiles"), label)
        if str(compound["role"]) not in SPECIES_ROLES:
            raise contracts.ContractError(f"{label} has unknown role {compound['role']!r}")
        if not str(compound["smiles"]).strip():
            raise contracts.ContractError(f"{label} has no smiles")
    _check_record_identity_aliases(compounds)
    if mode == "predict":
        _validate_predict_whitelist(payload, compounds)
    _validate_derivation(payload, mode)


def mode_safe_record(record: Mapping[str, Any], *, mode: str) -> dict[str, Any]:
    """Return the record as it may appear inside a PREDICT/EXPLAIN artifact.

    A PREDICT artifact never carries the ``observed`` block: the prediction is
    the guess, not the answer.  EXPLAIN keeps the observed endpoint (rule B1 /
    S2-5); an unknown mode keeps the record verbatim.
    """

    view = dict(record)
    if mode == "predict":
        view["observed"] = {}
    return view


def record_input_digest(record: Mapping[str, Any], *, mode: str | None = None) -> str:
    """Deterministic digest of the input a P run consumes (rule B2 derivation).

    PREDICT hashes only the white-listed chemistry fields (reaction type plus the
    compounds' role/smiles/declared identity), so editing the real product or the
    reported yield can never change it (negative case B-1).  EXPLAIN hashes the
    full record, including the observed outcome, because the answer *is* part of
    an EXPLAIN input.
    """

    chosen = str(mode if mode is not None else record.get("mode") or "predict")
    if chosen not in MODES:
        raise contracts.ContractError(f"record has unknown mode {chosen!r}")
    if chosen == "predict":
        payload: Any = {
            "reaction_type": _text(record.get("reaction_type")),
            "compounds": [
                {
                    "role": _text(item.get("role")),
                    "smiles": _text(item.get("smiles")),
                    "charge": _identity_int(item.get("charge")),
                    "multiplicity": _identity_int(item.get("multiplicity")),
                }
                for item in _seq(record.get("compounds"))
                if isinstance(item, Mapping)
            ],
        }
    else:
        payload = {key: value for key, value in record.items() if key != "derivation"}
    return "sha256:" + contracts.hash_json(payload)


def validate_inspection(payload: Mapping[str, Any]) -> None:
    _require_schema(payload, SCHEMA_INSPECTION, "inspection")
    _require_keys(
        payload,
        ("report_id", "record_id", "mode", "status", "record", "components", "balance"),
        "inspection",
    )
    if str(payload["mode"]) not in MODES:
        raise contracts.ContractError(f"inspection has unknown mode {payload['mode']!r}")
    _validate_status(payload["status"], "inspection.status")
    contracts.require_mapping(payload["record"], "inspection.record")
    for index, component in enumerate(
        contracts.require_sequence(payload["components"], "inspection.components")
    ):
        validate_species(component, label=f"inspection.components[{index}]")
    _validate_diagnostics(payload.get("diagnostics", []), "inspection.diagnostics")


def validate_species_candidates(payload: Mapping[str, Any]) -> None:
    _require_schema(payload, SCHEMA_SPECIES_CANDIDATES, "species candidates")
    _require_keys(
        payload,
        ("candidates_id", "record_id", "mode", "status", "activation_mode", "candidates"),
        "species candidates",
    )
    if str(payload["mode"]) not in MODES:
        raise contracts.ContractError(f"species candidates has unknown mode {payload['mode']!r}")
    _validate_status(payload["status"], "species candidates.status")
    if str(payload["activation_mode"]) not in ACTIVATION_MODES:
        raise contracts.ContractError(
            f"species candidates has unknown activation_mode {payload['activation_mode']!r}"
        )
    for index, candidate in enumerate(
        contracts.require_sequence(payload["candidates"], "species candidates.candidates")
    ):
        validate_species(candidate, label=f"species candidates.candidates[{index}]")
    observed = payload.get("observed", {})
    contracts.require_mapping(observed, "species candidates.observed")
    reaction_type = _text(payload.get("reaction_type"))
    if reaction_type and reaction_type not in REACTION_TYPES:
        raise contracts.ContractError(
            f"species candidates.reaction_type must be one of {list(REACTION_TYPES)}"
        )
    _validate_diagnostics(payload.get("diagnostics", []), "species candidates.diagnostics")
    _validate_rule_refs(payload.get("rules", []), "species candidates.rules")


def _validate_core_graph_structure(payload: Mapping[str, Any], *, label: str) -> None:
    species = contracts.require_sequence(payload["species"], f"{label}.species")
    steps = contracts.require_sequence(payload["steps"], f"{label}.steps")
    pathways = contracts.require_sequence(payload["pathways"], f"{label}.pathways")
    species_ids: set[str] = set()
    for index, item in enumerate(species):
        validate_species(item, label=f"{label}.species[{index}]")
        species_id = str(item["species_id"])
        if species_id in species_ids:
            raise contracts.ContractError(f"{label} has duplicate species_id {species_id!r}")
        species_ids.add(species_id)
    step_ids: set[str] = set()
    step_by_id: dict[str, Mapping[str, Any]] = {}
    for index, item in enumerate(steps):
        step_label = f"{label}.steps[{index}]"
        contracts.require_mapping(item, step_label)
        _require_keys(
            item,
            ("step_id", "pathway_id", "reactants", "products", "bond_changes"),
            step_label,
        )
        step_id = str(item["step_id"])
        if step_id in step_ids:
            raise contracts.ContractError(f"{label} has duplicate step_id {step_id!r}")
        step_ids.add(step_id)
        step_by_id[step_id] = item
        reactants = contracts.require_sequence(item["reactants"], f"{step_label}.reactants")
        products = contracts.require_sequence(item["products"], f"{step_label}.products")
        if not reactants or not products:
            raise contracts.ContractError(f"{step_label} must declare reactants and products")
        unknown = (set(map(str, reactants)) | set(map(str, products))) - species_ids
        if unknown:
            raise contracts.ContractError(f"{step_label} references unknown species {sorted(unknown)}")
        changes = contracts.require_sequence(item["bond_changes"], f"{step_label}.bond_changes")
        if not changes:
            raise contracts.ContractError(f"{step_label} must declare at least one bond change")
        endpoint_species: set[str] = set()
        for change_index, change in enumerate(changes):
            validate_bond_change(change, label=f"{step_label}.bond_changes[{change_index}]")
            endpoint_species.add(AtomUID.parse(change["a"]).species_id)
            endpoint_species.add(AtomUID.parse(change["b"]).species_id)
        if not endpoint_species <= set(map(str, reactants)) | set(map(str, products)):
            raise contracts.ContractError(
                f"{step_label} bond-change endpoints reference undeclared species"
            )
        for charge_index, change in enumerate(
            contracts.require_sequence(item.get("charge_changes", []), f"{step_label}.charge_changes")
        ):
            change_label = f"{step_label}.charge_changes[{charge_index}]"
            contracts.require_mapping(change, change_label)
            _require_keys(change, ("atom", "to"), change_label)
            atom = AtomUID.parse(change["atom"])
            if atom.species_id not in (
                set(map(str, reactants)) | set(map(str, products))
            ):
                raise contracts.ContractError(
                    f"{change_label} references species {atom.species_id!r} outside the step"
                )
            try:
                int(change["to"])
            except (TypeError, ValueError):
                raise contracts.ContractError(f"{change_label}.to must be an integer") from None
        if str(item.get("review_status") or "approved") not in REVIEW_STATUSES:
            raise contracts.ContractError(f"{step_label} has unknown review_status")
        # Optional declared standard state (D-022): shape-checked here so a
        # malformed declaration fails before the compatibility projection.
        if "standard_state" in item:
            contracts.validate_standard_state_declaration(
                item["standard_state"], label=f"{step_label}.standard_state"
            )
    for index, item in enumerate(pathways):
        path_label = f"{label}.pathways[{index}]"
        contracts.require_mapping(item, path_label)
        _require_keys(
            item,
            ("path_id", "kind", "product_species_id", "step_ids", "review_status"),
            path_label,
        )
        if str(item["kind"]) not in PATHWAY_KINDS:
            raise contracts.ContractError(f"{path_label} has unknown kind {item['kind']!r}")
        if str(item["product_species_id"]) not in species_ids:
            raise contracts.ContractError(f"{path_label} references unknown product species")
        if str(item["review_status"]) not in REVIEW_STATUSES:
            raise contracts.ContractError(f"{path_label} has unknown review_status")
        for step_id in contracts.require_sequence(item["step_ids"], f"{path_label}.step_ids"):
            if str(step_id) not in step_by_id:
                raise contracts.ContractError(f"{path_label} references unknown step {step_id!r}")
    path_ids: set[str] = set()
    for item in pathways:
        path_id = str(item["path_id"])
        if path_id in path_ids:
            raise contracts.ContractError(f"{label} has duplicate path_id {path_id!r}")
        path_ids.add(path_id)


def validate_core_graph(payload: Mapping[str, Any]) -> None:
    _require_schema(payload, SCHEMA_CORE_GRAPH, "core graph")
    _require_keys(
        payload,
        (
            "graph_id",
            "core_graph_hash",
            "reaction_type",
            "activation_mode",
            "mode",
            "status",
            "species",
            "steps",
            "pathways",
        ),
        "core graph",
    )
    if str(payload["reaction_type"]) not in REACTION_TYPES:
        raise contracts.ContractError(f"core graph has unknown reaction_type {payload['reaction_type']!r}")
    if str(payload["activation_mode"]) not in ACTIVATION_MODES:
        raise contracts.ContractError(
            f"core graph has unknown activation_mode {payload['activation_mode']!r}"
        )
    if str(payload["mode"]) not in MODES:
        raise contracts.ContractError(f"core graph has unknown mode {payload['mode']!r}")
    _validate_status(payload["status"], "core graph.status")
    _validate_core_graph_structure(payload, label="core graph")
    _validate_diagnostics(payload.get("diagnostics", []), "core graph.diagnostics")
    _validate_rule_refs(payload.get("rules", []), "core graph.rules")
    expected = core_graph_hash(payload)
    if str(payload["core_graph_hash"]) != expected:
        raise contracts.ContractError(
            f"core graph core_graph_hash does not match its chemistry: "
            f"{payload['core_graph_hash']!r} != {expected!r}"
        )


def validate_dissipation(payload: Mapping[str, Any]) -> None:
    _require_schema(payload, SCHEMA_DISSIPATION, "dissipation")
    _require_keys(
        payload,
        ("spec_id", "core_graph_hash", "status", "edges", "masks"),
        "dissipation",
    )
    _validate_status(payload["status"], "dissipation.status")
    edge_ids: set[str] = set()
    for index, edge in enumerate(contracts.require_sequence(payload["edges"], "dissipation.edges")):
        label = f"dissipation.edges[{index}]"
        contracts.require_mapping(edge, label)
        _require_keys(
            edge,
            ("edge_id", "stage", "loss_type", "kind", "reactants", "products", "evidence"),
            label,
        )
        try:
            stage = int(edge["stage"])
        except (TypeError, ValueError):
            raise contracts.ContractError(f"{label} stage must be an integer") from None
        if stage not in DISSIPATION_STAGES:
            raise contracts.ContractError(f"{label} has unknown stage {stage}")
        if str(edge["loss_type"]) not in DISSIPATION_STAGES[stage]:
            raise contracts.ContractError(
                f"{label} loss_type {edge['loss_type']!r} is not a stage-{stage} loss"
            )
        if str(edge["kind"]) not in DISSIPATION_KINDS:
            raise contracts.ContractError(f"{label} has unknown kind {edge['kind']!r}")
        if str(edge.get("compute_class", "DESCRIPTOR_ONLY")) not in JOB_CLASSES:
            raise contracts.ContractError(f"{label} has unknown compute_class")
        edge_id = str(edge["edge_id"])
        if edge_id in edge_ids:
            raise contracts.ContractError(f"dissipation has duplicate edge_id {edge_id!r}")
        edge_ids.add(edge_id)
        for side in ("reactants", "products"):
            for ref_index, ref in enumerate(contracts.require_sequence(edge[side], f"{label}.{side}")):
                contracts.require_mapping(ref, f"{label}.{side}[{ref_index}]")
                _require_keys(ref, ("species_id",), f"{label}.{side}[{ref_index}]")
    _validate_diagnostics(payload.get("diagnostics", []), "dissipation.diagnostics")
    _validate_rule_refs(payload.get("rules", []), "dissipation.rules")


def _validate_compute_spec(spec: Any) -> None:
    contracts.require_mapping(spec, "completed graph.compute_spec")
    contracts.validate_schema_version(spec, SCHEMA_COMPUTE_SPEC, label="completed graph.compute_spec")
    pathways = contracts.require_sequence(spec.get("pathways"), "completed graph.compute_spec.pathways")
    for index, item in enumerate(pathways):
        label = f"completed graph.compute_spec.pathways[{index}]"
        contracts.require_mapping(item, label)
        _require_keys(item, ("path_id", "job_class"), label)
        if str(item["job_class"]) not in JOB_CLASSES:
            raise contracts.ContractError(f"{label} has unknown job_class {item['job_class']!r}")


def _validate_feature_spec(spec: Any) -> None:
    contracts.require_mapping(spec, "completed graph.feature_spec")
    contracts.validate_schema_version(spec, SCHEMA_FEATURE_SPEC, label="completed graph.feature_spec")
    contracts.require_sequence(spec.get("pathways"), "completed graph.feature_spec.pathways")
    contracts.require_sequence(spec.get("species"), "completed graph.feature_spec.species")


def _validate_model_spec(spec: Any) -> None:
    contracts.require_mapping(spec, "completed graph.model_spec")
    contracts.validate_schema_version(spec, SCHEMA_MODEL_SPEC, label="completed graph.model_spec")
    _require_keys(
        spec,
        ("equation", "stages", "denominator_sets", "masks"),
        "completed graph.model_spec",
    )
    if str(spec["equation"]) != MODEL_EQUATION:
        raise contracts.ContractError(
            f"completed graph.model_spec.equation must be {MODEL_EQUATION!r}, got {spec['equation']!r}"
        )
    stages = contracts.require_sequence(spec["stages"], "completed graph.model_spec.stages")
    if [int(item.get("stage", 0)) for item in stages if isinstance(item, Mapping)] != [1, 2, 3]:
        raise contracts.ContractError("completed graph.model_spec.stages must declare stages 1, 2, 3 in order")
    for index, set_item in enumerate(
        contracts.require_sequence(spec["denominator_sets"], "completed graph.model_spec.denominator_sets")
    ):
        contracts.require_mapping(set_item, f"completed graph.model_spec.denominator_sets[{index}]")
        _require_keys(
            set_item,
            ("set_id", "path_ids", "reference_state"),
            f"completed graph.model_spec.denominator_sets[{index}]",
        )


def validate_completed_graph(payload: Mapping[str, Any]) -> None:
    _require_schema(payload, SCHEMA_COMPLETED_GRAPH, "completed graph")
    _require_keys(
        payload,
        (
            "graph_id",
            "completed_graph_hash",
            "core_graph_hash",
            "status",
            "core_graph",
            "species",
            "reactions",
            "compute_spec",
            "feature_spec",
            "model_spec",
        ),
        "completed graph",
    )
    _validate_status(payload["status"], "completed graph.status")
    core = payload["core_graph"]
    validate_core_graph(core)
    if str(payload["core_graph_hash"]) != str(core["core_graph_hash"]):
        raise contracts.ContractError("completed graph.core_graph_hash does not match embedded core graph")
    for index, item in enumerate(contracts.require_sequence(payload["species"], "completed graph.species")):
        validate_species(item, label=f"completed graph.species[{index}]")
    reaction_ids: set[str] = set()
    for index, item in enumerate(
        contracts.require_sequence(payload["reactions"], "completed graph.reactions")
    ):
        label = f"completed graph.reactions[{index}]"
        contracts.require_mapping(item, label)
        _require_keys(item, ("reaction_id", "kind", "reactants", "products"), label)
        if str(item["kind"]) not in REACTION_NODE_KINDS:
            raise contracts.ContractError(f"{label} has unknown kind {item['kind']!r}")
        reaction_id = str(item["reaction_id"])
        if reaction_id in reaction_ids:
            raise contracts.ContractError(f"completed graph has duplicate reaction_id {reaction_id!r}")
        reaction_ids.add(reaction_id)
        for side in ("reactants", "products"):
            for ref_index, ref in enumerate(
                contracts.require_sequence(item[side], f"{label}.{side}")
            ):
                contracts.require_mapping(ref, f"{label}.{side}[{ref_index}]")
                _require_keys(ref, ("species_id", "stoichiometry"), f"{label}.{side}[{ref_index}]")
    _validate_compute_spec(payload["compute_spec"])
    _validate_feature_spec(payload["feature_spec"])
    _validate_model_spec(payload["model_spec"])
    _validate_diagnostics(payload.get("diagnostics", []), "completed graph.diagnostics")
    _validate_rule_refs(payload.get("rules", []), "completed graph.rules")
    expected = completed_graph_hash(payload)
    if str(payload["completed_graph_hash"]) != expected:
        raise contracts.ContractError(
            f"completed graph completed_graph_hash does not match its chemistry: "
            f"{payload['completed_graph_hash']!r} != {expected!r}"
        )


def validate_validation_report(payload: Mapping[str, Any]) -> None:
    _require_schema(payload, SCHEMA_VALIDATION, "validation report")
    _require_keys(
        payload,
        ("report_id", "graph_id", "graph_hash", "status", "valid", "checks", "path_replays"),
        "validation report",
    )
    _validate_status(payload["status"], "validation report.status")
    if not isinstance(payload["valid"], bool):
        raise contracts.ContractError("validation report.valid must be a boolean")
    counts = {"pass": 0, "fail": 0, "skip": 0}
    for index, check in enumerate(
        contracts.require_sequence(payload["checks"], "validation report.checks")
    ):
        label = f"validation report.checks[{index}]"
        contracts.require_mapping(check, label)
        _require_keys(check, ("check_id", "status", "scope"), label)
        status = str(check["status"])
        if status not in counts:
            raise contracts.ContractError(f"{label} has unknown status {status!r}")
        counts[status] += 1
    if bool(payload["valid"]) and counts["fail"]:
        raise contracts.ContractError("validation report claims valid=True but has failing checks")
    if not bool(payload["valid"]) and not counts["fail"]:
        raise contracts.ContractError("validation report claims valid=False but has no failing check")
    for index, replay in enumerate(
        contracts.require_sequence(payload["path_replays"], "validation report.path_replays")
    ):
        label = f"validation report.path_replays[{index}]"
        contracts.require_mapping(replay, label)
        _require_keys(replay, ("path_id", "status"), label)
    _validate_rule_refs(payload.get("rules", []), "validation report.rules")


#: Fields a ``projection_receipt.v1`` must carry.  Everything here is derived from
#: the run inputs: no timestamp and no run id may enter, so two runs over the same
#: record write byte-identical receipts (risk R8).
PROJECTION_RECEIPT_KEYS = (
    "record_id",
    "research_mode",
    "input_digest",
    "reaction_graph_id",
    "reaction_graph_content_hash",
    "completed_graph_id",
    "completed_graph_hash",
    "validation_report_id",
    "validation_graph_id",
    "validation_graph_hash",
    "mechanism_review_status",
    "projector",
    "rule_set_version",
)


def validate_projection_receipt(payload: Mapping[str, Any]) -> None:
    """Validate a deterministic ``projection_receipt.v1`` receipt (design 6.6)."""

    _require_schema(payload, SCHEMA_PROJECTION_RECEIPT, "projection receipt")
    _require_keys(payload, PROJECTION_RECEIPT_KEYS, "projection receipt")
    if str(payload["research_mode"]) not in MODES:
        raise contracts.ContractError(
            f"projection receipt.research_mode must be one of {list(MODES)}, "
            f"got {payload['research_mode']!r}"
        )
    for field_name in (
        "record_id",
        "input_digest",
        "reaction_graph_id",
        "reaction_graph_content_hash",
        "completed_graph_id",
        "completed_graph_hash",
        "validation_report_id",
        "validation_graph_id",
        "validation_graph_hash",
        "projector",
        "rule_set_version",
    ):
        if not isinstance(payload[field_name], str):
            raise contracts.ContractError(
                f"projection receipt.{field_name} must be a string, "
                f"got {type(payload[field_name]).__name__}"
            )
    if str(payload["mechanism_review_status"]) not in MECHANISM_REVIEW_STATUSES:
        raise contracts.ContractError(
            "projection receipt.mechanism_review_status must be one of "
            f"{list(MECHANISM_REVIEW_STATUSES)}, got {payload['mechanism_review_status']!r}"
        )
    if "reaction_graph_file" in payload and not isinstance(payload["reaction_graph_file"], str):
        raise contracts.ContractError("projection receipt.reaction_graph_file must be a string")


#: ``kind`` -> validator dispatch used by the CLI and the integration layer.
VALIDATORS = {
    "record": validate_record,
    "inspection": validate_inspection,
    "species_candidates": validate_species_candidates,
    "core_graph": validate_core_graph,
    "dissipation": validate_dissipation,
    "completed_graph": validate_completed_graph,
    "validation": validate_validation_report,
    # Automatic projection artifacts (design section 6.6).
    "reaction_graph": contracts.validate_reaction_graph,
    "projection_receipt": validate_projection_receipt,
}


def validate_payload(kind: str, payload: Mapping[str, Any]) -> None:
    """Validate ``payload`` against the frozen schema selected by ``kind``."""

    try:
        validator = VALIDATORS[kind]
    except KeyError:
        raise contracts.ContractError(f"unknown payload kind {kind!r}; expected {sorted(VALIDATORS)}") from None
    validator(payload)


#: Frozen executor families for core rules.  ``concerted_cycloaddition`` covers
#: both registered families; a new family must register a new executor id here
#: and in the executor package.
CORE_EXECUTOR_FAMILIES = ("concerted_cycloaddition",)

#: Allowed values of a core rule's ``stereo.product_stereo`` declaration.
CORE_PRODUCT_STEREO = ("unspecified", "defined")

#: Reference syntax inside core rule content: ``"<role>:<atom_label>"`` where
#: ``role`` is ``active_species`` or ``dipolarophile`` and ``atom_label`` names
#: one entry of that side's ``atom_labels`` list.
_CORE_RULE_ROLES = ("active_species", "dipolarophile")


def _core_rule_ref(value: Any, label: str, labels_by_side: Mapping[str, set[str]]) -> None:
    text = _text(value)
    side, separator, atom_label = text.partition(":")
    if not separator or side not in _CORE_RULE_ROLES or not atom_label:
        raise contracts.ContractError(
            f"{label} must be '<active_species|dipolarophile>:<atom_label>', got {value!r}"
        )
    if atom_label not in labels_by_side[side]:
        raise contracts.ContractError(
            f"{label} references unknown {side} atom label {atom_label!r}; "
            f"declared labels are {sorted(labels_by_side[side])}"
        )


def validate_core_rule_content(content: Mapping[str, Any], *, label: str = "core rule") -> None:
    """Validate the frozen content schema of a ``kind: core`` rule.

    A core rule describes one concerted cycloaddition executor invocation:
    which SMARTS patterns define the two reacting fragments, how they are
    labelled, which labelled atoms form sigma bonds, and which orders/charges
    change.  The executor is family-agnostic; chemistry lives entirely here.

    Required keys::

        reaction_type      nitrone_3_2 | oxyallyl_4_3
        executor           concerted_cycloaddition
        molecularity       [2] (intermolecular) and/or [1] (intramolecular)
        active_species     {role, smarts, atom_labels: [...]}
        dipolarophile      {role, smarts, atom_labels: [...]}
        site               {site_id, description}
        bond_formation     exactly two {between: [ref, ref], order: 1.0}
        bond_order_changes [ {between: [ref, ref], order} ]
        charge_changes     [ {atom: ref, to: int} ]
        stereo             {modes: [re, si, ...], product_stereo}
        regio              {enumerate_orientations, allowed_orientations: []}
        applicability      {description, counterexamples: [...]}
    """

    contracts.require_mapping(content, label)
    contracts.require_keys(
        content,
        (
            "reaction_type",
            "executor",
            "molecularity",
            "active_species",
            "dipolarophile",
            "site",
            "bond_formation",
            "bond_order_changes",
            "charge_changes",
            "stereo",
            "regio",
            "applicability",
        ),
        label=label,
    )
    if str(content["reaction_type"]) not in REACTION_TYPES:
        raise contracts.ContractError(
            f"{label}.reaction_type must be one of {list(REACTION_TYPES)}, "
            f"got {content['reaction_type']!r}"
        )
    if str(content["executor"]) not in CORE_EXECUTOR_FAMILIES:
        raise contracts.ContractError(
            f"{label}.executor must be one of {list(CORE_EXECUTOR_FAMILIES)}, "
            f"got {content['executor']!r}"
        )
    molecularity = contracts.require_sequence(content["molecularity"], f"{label}.molecularity")
    if not molecularity:
        raise contracts.ContractError(f"{label}.molecularity must not be empty")
    for value in molecularity:
        if int(value) not in (1, 2):
            raise contracts.ContractError(
                f"{label}.molecularity entries must be 1 (intramolecular) or 2 (intermolecular)"
            )

    labels_by_side: dict[str, set[str]] = {}
    for side in _CORE_RULE_ROLES:
        block = content[side]
        contracts.require_mapping(block, f"{label}.{side}")
        contracts.require_keys(block, ("role", "smarts", "atom_labels"), label=f"{label}.{side}")
        role = str(block["role"])
        allowed_roles = {
            "active_species": ("active_species",),
            "dipolarophile": ("dipolarophile",),
        }[side]
        if role not in allowed_roles:
            raise contracts.ContractError(
                f"{label}.{side}.role must be {allowed_roles[0]!r} for this executor, got {role!r}"
            )
        if not str(block["smarts"]).strip():
            raise contracts.ContractError(f"{label}.{side}.smarts must be a non-empty SMARTS")
        atom_labels = contracts.require_sequence(
            block["atom_labels"], f"{label}.{side}.atom_labels"
        )
        if not atom_labels:
            raise contracts.ContractError(f"{label}.{side}.atom_labels must not be empty")
        labels = [str(item).strip() for item in atom_labels]
        if any(not item for item in labels):
            raise contracts.ContractError(f"{label}.{side}.atom_labels entries must be non-empty")
        if len(set(labels)) != len(labels):
            raise contracts.ContractError(f"{label}.{side}.atom_labels must be unique")
        labels_by_side[side] = set(labels)

    site = content["site"]
    contracts.require_mapping(site, f"{label}.site")
    contracts.require_keys(site, ("site_id", "description"), label=f"{label}.site")
    if not _text(site["site_id"]):
        raise contracts.ContractError(f"{label}.site.site_id must be non-empty")

    formation = contracts.require_sequence(content["bond_formation"], f"{label}.bond_formation")
    if len(formation) != 2:
        raise contracts.ContractError(
            f"{label}.bond_formation must declare exactly two new sigma bonds, got {len(formation)}"
        )
    for index, item in enumerate(formation):
        item_label = f"{label}.bond_formation[{index}]"
        contracts.require_mapping(item, item_label)
        contracts.require_keys(item, ("between", "order"), label=item_label)
        pair = contracts.require_sequence(item["between"], f"{item_label}.between")
        if len(pair) != 2:
            raise contracts.ContractError(f"{item_label}.between must name exactly two atoms")
        for ref_index, ref in enumerate(pair):
            _core_rule_ref(ref, f"{item_label}.between[{ref_index}]", labels_by_side)
        if abs(float(item["order"]) - 1.0) > 1e-6:
            raise contracts.ContractError(f"{item_label}.order must be 1.0 (a new sigma bond)")

    for index, item in enumerate(
        contracts.require_sequence(content["bond_order_changes"], f"{label}.bond_order_changes")
    ):
        item_label = f"{label}.bond_order_changes[{index}]"
        contracts.require_mapping(item, item_label)
        contracts.require_keys(item, ("between", "order"), label=item_label)
        pair = contracts.require_sequence(item["between"], f"{item_label}.between")
        if len(pair) != 2:
            raise contracts.ContractError(f"{item_label}.between must name exactly two atoms")
        for ref_index, ref in enumerate(pair):
            _core_rule_ref(ref, f"{item_label}.between[{ref_index}]", labels_by_side)
        if float(item["order"]) not in (1.0, 2.0, 3.0):
            raise contracts.ContractError(f"{item_label}.order must be 1.0, 2.0 or 3.0")

    for index, item in enumerate(
        contracts.require_sequence(content["charge_changes"], f"{label}.charge_changes")
    ):
        item_label = f"{label}.charge_changes[{index}]"
        contracts.require_mapping(item, item_label)
        contracts.require_keys(item, ("atom", "to"), label=item_label)
        _core_rule_ref(item["atom"], f"{item_label}.atom", labels_by_side)
        int(item["to"])

    stereo = content["stereo"]
    contracts.require_mapping(stereo, f"{label}.stereo")
    contracts.require_keys(stereo, ("modes", "product_stereo"), label=f"{label}.stereo")
    modes = contracts.require_sequence(stereo["modes"], f"{label}.stereo.modes")
    if not modes or any(not _text(mode) for mode in modes):
        raise contracts.ContractError(f"{label}.stereo.modes must be a non-empty list of ids")
    if str(stereo["product_stereo"]) not in CORE_PRODUCT_STEREO:
        raise contracts.ContractError(
            f"{label}.stereo.product_stereo must be one of {list(CORE_PRODUCT_STEREO)}"
        )

    regio = content["regio"]
    contracts.require_mapping(regio, f"{label}.regio")
    contracts.require_keys(
        regio, ("enumerate_orientations", "allowed_orientations"), label=f"{label}.regio"
    )
    if not isinstance(regio["enumerate_orientations"], bool):
        raise contracts.ContractError(f"{label}.regio.enumerate_orientations must be a boolean")
    allowed = contracts.require_sequence(
        regio["allowed_orientations"], f"{label}.regio.allowed_orientations"
    )
    for value in allowed:
        if str(value) not in ("identity", "swapped"):
            raise contracts.ContractError(
                f"{label}.regio.allowed_orientations entries must be 'identity' or 'swapped'"
            )

    applicability = content["applicability"]
    contracts.require_mapping(applicability, f"{label}.applicability")
    contracts.require_keys(
        applicability, ("description", "counterexamples"), label=f"{label}.applicability"
    )
    if not _text(applicability["description"]):
        raise contracts.ContractError(f"{label}.applicability.description must be non-empty")
    contracts.require_sequence(
        applicability["counterexamples"], f"{label}.applicability.counterexamples"
    )


def validate_core_rule_document(document: Mapping[str, Any]) -> None:
    """Validate a loaded core rule document (envelope + frozen content schema)."""

    contracts.require_mapping(document, "core rule document")
    if str(document.get("kind")) != "core":
        raise contracts.ContractError(
            f"core rule {document.get('rule_id')!r} must declare kind: core"
        )
    content = document.get("content")
    contracts.require_mapping(content, f"core rule {document.get('rule_id')}.content")
    validate_core_rule_content(content, label=f"core rule {document.get('rule_id')}")


# ---------------------------------------------------------------------------
# JSON projection helpers
# ---------------------------------------------------------------------------


def to_json(payload: Any) -> str:
    """Serialize a payload deterministically (UTF-8, no NaN)."""

    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False, allow_nan=False)


__all__ = [
    "ACTIVATION_MODES",
    "AtomUID",
    "BondChange",
    "CORE_EXECUTOR_FAMILIES",
    "CORE_PRODUCT_STEREO",
    "CompletedReactionGraph",
    "CoreReactionGraph",
    "DIAG_COVERAGE_TRUNCATED",
    "DIAG_ELEMENT_DIFFERENCE",
    "DIAG_IDENTITY_UNRESOLVED",
    "DIAG_INVALID_STRUCTURE",
    "DIAG_MISSING_ACTIVE_SPECIES",
    "DIAG_MISSING_ROLE",
    "DIAG_MULTIPLE_CANDIDATES",
    "DIAG_NO_COMPATIBLE_RULE",
    "DIAG_PRODUCT_MISMATCH",
    "DIAG_SUSPECTED_MISSING_REAGENT",
    "DIAG_UNDEFINED_STEREOCHEMISTRY",
    "DEFAULT_MECHANISM_REVIEW_STATUS",
    "FILE_PROJECTION_RECEIPT",
    "MECHANISM_REVIEW_STATUSES",
    "PROJECTION_RECEIPT_KEYS",
    "PREDICT_COMPOUND_ALLOWED_KEYS",
    "PREDICT_COMPOUND_FORBIDDEN_KEYS",
    "PREDICT_FORBIDDEN_KEYS",
    "PREDICT_FORBIDDEN_ROLES",
    "PREDICT_RECORD_ALLOWED_KEYS",
    "PredictInputLeakage",
    "SCHEMA_PROJECTION_RECEIPT",
    "mode_safe_record",
    "record_input_digest",
    "validate_projection_receipt",
    "DISSIPATION_KINDS",
    "DISSIPATION_STAGES",
    "DissipationSpec",
    "FILE_COMPLETED_GRAPH",
    "FILE_CORE_GRAPH",
    "FILE_DISSIPATION",
    "FILE_INSPECTION",
    "FILE_REACTION_GRAPH",
    "FILE_SPECIES_CANDIDATES",
    "FILE_UNRESOLVED",
    "FILE_VALIDATION",
    "IDENTITY_EXCLUDE_KEYS",
    "InspectionReport",
    "JOB_CLASSES",
    "LOSS_TYPES",
    "MODEL_EQUATION",
    "MODEL_LOSS_EQ",
    "MODES",
    "PATHWAY_KINDS",
    "REACTION_TYPES",
    "REACTION_TYPE_TO_TEMPLATE",
    "REACTION_NODE_KINDS",
    "REVIEW_STATUSES",
    "RULE_SET_VERSION",
    "ReactionPath",
    "ReactionStep",
    "SCHEMA_COMPLETED_GRAPH",
    "SCHEMA_COMPUTE_SPEC",
    "SCHEMA_CORE_GRAPH",
    "SCHEMA_DISSIPATION",
    "SCHEMA_FEATURE_SPEC",
    "SCHEMA_INSPECTION",
    "SCHEMA_MODEL_SPEC",
    "SCHEMA_RECORD",
    "SCHEMA_RULE",
    "SCHEMA_SPECIES_CANDIDATES",
    "SCHEMA_VALIDATION",
    "SEVERITIES",
    "SPECIES_ROLES",
    "STATUSES",
    "Species",
    "SpeciesCandidates",
    "VALIDATORS",
    "ValidationReport",
    "atom_uid",
    "canonical_hash",
    "completed_graph_hash",
    "core_graph_hash",
    "diagnostic",
    "dissipation_edge",
    "make_core_graph",
    "make_id",
    "reaction_node",
    "species_id_for",
    "species_identity_hash",
    "to_json",
    "validate_bond_change",
    "validate_completed_graph",
    "validate_core_graph",
    "validate_core_rule_content",
    "validate_core_rule_document",
    "validate_dissipation",
    "validate_inspection",
    "validate_payload",
    "validate_record",
    "validate_species",
    "validate_species_candidates",
    "validate_validation_report",
    "validation_check",
]
