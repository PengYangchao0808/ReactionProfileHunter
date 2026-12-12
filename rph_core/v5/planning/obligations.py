"""Expand a ``reaction_graph.v1`` + V5 profile into deterministic obligations.

``plan_jobs`` is pure planning: it never runs QC, never touches the filesystem
and never consults a cache.  It expands, in a fixed order,

1. the **species phase** -- the reference/minimum species of the approved
   chemistry and, per level, their ``geometry_opt``/``frequency``/``single_point``
   jobs (L4 uses ``conformer_search`` followed by a ranked single point for each
   independent active species),
2. the **pathway/edge phase** -- every approved pathway's steps in order, each
   getting its seed job (PEB/PATH initial guess) followed by the edge-bound TS
   chain (``ts_opt`` -> ``frequency`` -> ``irc``) and same-geometry single
   points, and
3. orphan transition states that are declared as graph species but not bound to
   an approved step (stationarity chain, no IRC: endpoint identity is only
   defined for a graph edge).

Steps whose ``transition_state_id`` is null -- the normal P output for
``[3+2]`` graphs where the TS is produced by S2 -- still get a full edge-bound
TS chain: the obligations carry ``step_id``, ``role="ts"`` and
``species_id=None``.  When the graph names an explicit TS species it is reused
instead.

Every obligation carries ``job_key = contracts.hash_json(cache_key)`` where
``cache_key`` is the auditable cache identity (graph content hash, level,
profile id, job spec, species/step identity, units).  Two ``plan_jobs`` calls on
the same graph+profile are therefore byte-identical, and unrelated graph
provenance/label/review edits do not change the keys (``content_hash`` excludes
those fields).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from rph_core.v5 import contracts
from rph_core.v5.planning.assets import _sequence
from rph_core.v5.planning.profiles import EXPECTED_ARTIFACTS, MINIMUM_ROLES

#: v2: the graph identity left the key (chemistry only).  v1 keys embedded the
#: graph content hash, so approving one pathway re-keyed the whole batch.
JOB_KEY_SCHEMA = "v5_job_key.v2"
OBLIGATIONS_SCHEMA = "obligations.v1"

_SINGLE_POINT_SPECS = {"single_point", "single_point_bridge"}
_JOB_SPEC_CACHE_FIELDS: tuple[str, ...] = (
    "engine",
    "task",
    "method",
    "basis",
    "aux_basis",
    "route",
    "route_minimum",
    "route_ts",
    "route_extras",
    "grid",
    "scf",
    "max_cycles",
    "initial_hessian",
    "trust",
    "max_step",
    "step",
    "convergence",
    "hess_min_ev",
    "timeout",
    "solvent",
    "solvent_model",
    "energy_window_kcal",
    "retention_rule",
    "deduplicate",
    "stretch_end_angstrom",
    "points",
    "directions",
    "max_iter",
    "label",
    # Nested stage parameters are part of the job's identity: changing
    # ``n_seeds_raw`` or a thermo scope must invalidate the cached job.
    "parameters",
)
_FORMING_EDIT_OPS = {"form", "change_order"}
_FORMULA_TOKEN = re.compile(r"([A-Z][a-z]?)(\d*)")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _optional_text(value: Any) -> str | None:
    text = _text(value)
    return text or None


def _unique(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def formula_atom_count(formula: Any) -> int:
    """Return the atom count of a formula string like ``C5H11NO`` (0 if unknown)."""

    text = _text(formula)
    if not text:
        return 0
    total = 0
    for match in _FORMULA_TOKEN.finditer(text):
        count = match.group(2)
        total += int(count) if count else 1
    return total


def _edit_atoms(step: Mapping[str, Any]) -> tuple[list[int], list[tuple[int, int]]]:
    atoms: list[int] = []
    bonds: list[tuple[int, int]] = []
    for raw in _sequence(step.get("bond_edits")):
        edit = _mapping(raw)
        try:
            atom_a = int(edit.get("a"))
            atom_b = int(edit.get("b"))
        except (TypeError, ValueError):
            continue
        if atom_a == atom_b:
            continue
        for atom in (atom_a, atom_b):
            if atom not in atoms:
                atoms.append(atom)
        if str(edit.get("op")) in _FORMING_EDIT_OPS:
            pair = (atom_a, atom_b)
            if pair not in bonds and (pair[1], pair[0]) not in bonds:
                bonds.append(pair)
    return atoms, bonds


def _graph_content_hash(graph: Mapping[str, Any]) -> str:
    existing = _text(graph.get("content_hash"))
    if existing:
        return existing
    return f"sha256:{contracts.content_hash(graph)}"


def _job_spec_payload(spec: Mapping[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for name in _JOB_SPEC_CACHE_FIELDS:
        if name not in spec:
            continue
        value = spec[name]
        if value is None:
            continue
        payload[name] = value
    return payload


def _identity_int(value: Any) -> int | None:
    """Normalize a declared charge/multiplicity without collapsing null to 0/1."""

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


def _species_identity(species: Mapping[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "species_id": _text(species.get("species_id")),
        "role": _text(species.get("role")),
        # Identity null semantics (design section 6.5): an undeclared charge or
        # spin stays ``None`` in the cache identity, so the resulting obligation
        # carries the unresolved state to the rule-A4 dispatch gate.
        "charge": _identity_int(species.get("charge")),
        "multiplicity": _identity_int(species.get("multiplicity")),
    }
    identity = (
        species.get("identity_hash")
        or species.get("canonical_smiles")
        or species.get("mapped_smiles")
        or species.get("smiles")
    )
    if identity:
        payload["identity"] = identity
    formula = _text(species.get("formula"))
    if formula:
        payload["formula"] = formula
    return payload


def _step_identity(step: Mapping[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "step_id": _text(step.get("step_id")),
        "pathway_id": _text(step.get("pathway_id")),
        "reactants": [str(item) for item in _sequence(step.get("reactants"))],
        "products": [str(item) for item in _sequence(step.get("products"))],
    }
    transition_state_id = _text(step.get("transition_state_id"))
    if transition_state_id:
        payload["transition_state_id"] = transition_state_id
    bond_edits = _sequence(step.get("bond_edits"))
    if bond_edits:
        payload["bond_edits"] = [dict(_mapping(edit)) for edit in bond_edits]
    atom_map_pairs = _sequence(step.get("atom_map_pairs"))
    if atom_map_pairs:
        payload["atom_map_pairs"] = [list(pair) for pair in atom_map_pairs]
    template_rule = _text(step.get("template_rule"))
    if template_rule:
        payload["template_rule"] = template_rule
    return payload


def _job_type_for_spec(spec_name: str) -> str:
    return "single_point" if spec_name in _SINGLE_POINT_SPECS else spec_name


class _Planner:
    _RECOMPUTE_SCOPES = frozenset({"", "generate", "search", "thermo", "all"})

    def __init__(
        self,
        graph: Mapping[str, Any],
        profile: Mapping[str, Any],
        *,
        recompute: str | None = None,
        recompute_epoch: int = 0,
        recompute_epochs: Mapping[str, int] | None = None,
    ):
        contracts.validate_reaction_graph(graph)
        if not isinstance(profile, Mapping):
            raise contracts.ContractError("profile must be a mapping")
        level = _text(profile.get("level")).upper()
        if level not in contracts.LEVELS:
            raise contracts.ContractError(
                f"profile.level must be one of {list(contracts.LEVELS)}, got {profile.get('level')!r}"
            )
        self.graph = graph
        self.profile = profile
        self.level = level
        self.profile_id = _text(profile.get("profile_id"))
        if not self.profile_id:
            raise contracts.ContractError("profile.profile_id must be a non-empty string")
        self.jobs = {
            str(name): dict(_mapping(spec))
            for name, spec in _mapping(profile.get("jobs")).items()
        }
        self.plan_data = _mapping(profile.get("job_plan"))
        self.expected_evidence = {
            str(name): dict(_mapping(value))
            for name, value in _mapping(profile.get("expected_evidence")).items()
        }
        self.engine_versions = {
            str(key): _text(value)
            for key, value in _mapping(profile.get("engine_versions")).items()
        }
        self.units = dict(_mapping(profile.get("units")))
        self.reference_phase = _text(profile.get("reference_phase"), "gas") or "gas"
        self.conformer_policy = dict(_mapping(profile.get("conformer")))
        self.species = [
            dict(_mapping(item)) for item in _sequence(graph.get("species"))
        ]
        self.species_by_id = {
            _text(item.get("species_id")): item
            for item in self.species
            if _text(item.get("species_id"))
        }
        self.steps = [dict(_mapping(item)) for item in _sequence(graph.get("steps"))]
        self.steps_by_id = {
            _text(item.get("step_id")): item
            for item in self.steps
            if _text(item.get("step_id"))
        }
        self.pathways = [
            dict(_mapping(item)) for item in _sequence(graph.get("pathways"))
        ]
        self.obligations: list[dict[str, Any]] = []
        self.by_job_key: dict[str, dict[str, Any]] = {}
        # Obligation id -> emitted obligation.  Used to fold the upstream job
        # key into a dependent job's cache key: both jobs share the same
        # ``obligations.json``, so a dependent job must be re-keyed when its
        # provenance chain is restarted (``--recompute generate``).
        self.by_obligation_id: dict[str, dict[str, Any]] = {}
        self.species_base_job: dict[str, str] = {}
        self.covered_ts: set[str] = set()
        self.graph_hash = _graph_content_hash(graph)
        self.recompute = str(recompute or "").strip().lower()
        if self.recompute not in self._RECOMPUTE_SCOPES:
            raise contracts.ContractError(
                f"recompute scope must be one of {sorted(self._RECOMPUTE_SCOPES - {''})}, "
                f"got {recompute!r}"
            )
        if recompute_epochs is not None:
            self.recompute_epochs = {
                str(scope): max(0, int(value))
                for scope, value in recompute_epochs.items()
                if str(scope) in self._RECOMPUTE_SCOPES and int(value) > 0
            }
        elif self.recompute and int(recompute_epoch or 0) > 0:
            self.recompute_epochs = {self.recompute: int(recompute_epoch)}
        else:
            self.recompute_epochs = {}
        self._approved_steps: list[tuple[dict[str, Any], dict[str, Any]]] = []
        self._reaction_centers: dict[str, tuple[list[int], list[tuple[int, int]]]] = {}

    # -- identity / cache ---------------------------------------------------
    def _cache_key(
        self,
        *,
        spec_name: str,
        job_type: str,
        spec: Mapping[str, Any],
        species: Mapping[str, Any] | None = None,
        step: Mapping[str, Any] | None = None,
        conformer_scope: str | None = None,
        dependency_keys: Sequence[str] = (),
    ) -> dict[str, Any]:
        # The graph identity is provenance, not physics: a cache key must not
        # depend on it.  Including it meant that approving one pathway (which
        # changes the graph content hash) invalidated every other job, and it
        # defeated the plan's "an isolated new side edge still hits the cache"
        # rule.  The chemistry below -- level, profile, spec, species identity,
        # step edits -- is what actually decides whether a job is the same job.
        payload: dict[str, Any] = {
            "schema_version": JOB_KEY_SCHEMA,
            "reaction_type": _text(self.graph.get("reaction_type")),
            "level": self.level,
            "profile_id": self.profile_id,
            "job_type": job_type,
            "job_spec": spec_name,
            "job": _job_spec_payload(spec),
            "units": dict(self.units),
        }
        engine = _text(spec.get("engine"))
        if engine:
            payload["engine_version"] = self.engine_versions.get(engine)
        if job_type == "conformer_search" and self.conformer_policy:
            payload["conformer"] = dict(self.conformer_policy)
        if conformer_scope:
            payload["conformer_scope"] = str(conformer_scope)
        if species is not None:
            payload["species"] = _species_identity(species)
        if step is not None:
            payload["step"] = _step_identity(step)
        # A dependent job's identity includes the provenance chain it consumed.
        # Planned upstream job keys are stable; this lets ``--recompute`` on an
        # upstream job invalidate its dependents without hashing any file.
        if dependency_keys:
            payload["depends_on_job_keys"] = [str(key) for key in dependency_keys]
        salt = self._recompute_salt(job_type)
        if salt is not None:
            payload["recompute_epoch"] = salt
        return payload

    def _recompute_salt(self, job_type: str) -> int | None:
        """Per-scope re-key salt so ``--recompute`` invalidates only its layer.

        Epochs are kept **per scope** and read together on every plan, so
        ``plan --recompute generate`` followed by ``plan --recompute search``
        leaves the generation keys stable (the CPU node must still match the
        GPU assets it is waiting for).  ``all`` salts every layer; ``thermo``
        currently re-keys the CPU job as well (stage-level reuse is Phase 2).
        """

        if not self.recompute_epochs:
            return None
        all_epoch = int(self.recompute_epochs.get("all", 0))
        if job_type == "conformer_generate":
            salt = max(int(self.recompute_epochs.get("generate", 0)), all_epoch)
        elif job_type == "conformer_search":
            salt = max(
                int(self.recompute_epochs.get("search", 0)),
                int(self.recompute_epochs.get("thermo", 0)),
                all_epoch,
            )
        elif job_type == "path_scan":
            # The edge seed shares the "search" scope: re-running it after a
            # PEB fallback (e.g. pyGSM was installed later) re-keys the path job
            # and, through the dependency-chain key, the OptTS/FREQ/IRC chain --
            # without forcing the minimum/reference jobs to recompute.
            salt = max(int(self.recompute_epochs.get("search", 0)), all_epoch)
        else:
            salt = all_epoch
        return salt or None

    # -- approved chemistry -------------------------------------------------
    def _collect_approved_steps(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        ordered: list[tuple[dict[str, Any], dict[str, Any]]] = []
        seen: set[str] = set()
        for pathway in self.pathways:
            pathway_id = _text(pathway.get("pathway_id"))
            if _text(pathway.get("review_status")) != "approved":
                continue
            for step_id in _sequence(pathway.get("step_ids")):
                step_id = str(step_id)
                if step_id in seen:
                    continue
                step = self.steps_by_id.get(step_id)
                if step is None:
                    raise contracts.ContractError(
                        f"pathway {pathway_id!r} references unknown step {step_id!r}"
                    )
                step_pathway = _text(step.get("pathway_id"))
                if step_pathway and step_pathway != pathway_id:
                    raise contracts.ContractError(
                        f"step {step_id!r} declares pathway {step_pathway!r} but is listed by {pathway_id!r}"
                    )
                seen.add(step_id)
                ordered.append((pathway, step))
        return ordered

    def _collect_reaction_centers(self) -> None:
        atoms_by_species: dict[str, list[int]] = {}
        bonds_by_species: dict[str, list[tuple[int, int]]] = {}
        for _pathway, step in self._approved_steps:
            atoms, bonds = _edit_atoms(step)
            participants = _unique(
                [
                    str(item)
                    for item in _sequence(step.get("reactants")) + _sequence(step.get("products"))
                ]
                + ([_text(step.get("transition_state_id"))] if _text(step.get("transition_state_id")) else [])
            )
            for species_id in participants:
                species_atoms = atoms_by_species.setdefault(species_id, [])
                for atom in atoms:
                    if atom not in species_atoms:
                        species_atoms.append(atom)
                species_bonds = bonds_by_species.setdefault(species_id, [])
                for pair in bonds:
                    if pair not in species_bonds:
                        species_bonds.append(pair)
        self._reaction_centers = {
            species_id: (atoms_by_species.get(species_id, []), bonds_by_species.get(species_id, []))
            for species_id in set(atoms_by_species) | set(bonds_by_species)
        }

    def _reaction_center(self, species_id: str | None) -> tuple[list[int], list[tuple[int, int]]]:
        if not species_id:
            return [], []
        atoms, bonds = self._reaction_centers.get(str(species_id), ([], []))
        return list(atoms), list(bonds)

    def _species_atom_count(self, species: Mapping[str, Any]) -> int:
        count = formula_atom_count(species.get("formula"))
        if count > 0:
            return count
        species_id = _text(species.get("species_id"))
        atoms, _bonds = self._reaction_center(species_id)
        if atoms:
            return max(atoms) + 1
        return 1

    def _step_atom_count(self, step: Mapping[str, Any]) -> int:
        total = 0
        for species_id in _sequence(step.get("reactants")):
            species = self.species_by_id.get(str(species_id))
            if species is not None:
                total += formula_atom_count(species.get("formula"))
        if total > 0:
            return total
        total = 0
        for species_id in _sequence(step.get("products")):
            species = self.species_by_id.get(str(species_id))
            if species is not None:
                total += formula_atom_count(species.get("formula"))
        if total > 0:
            return total
        atoms, _bonds = _edit_atoms(step)
        return max(atoms) + 1 if atoms else 1

    def _step_declared_identity(
        self, step: Mapping[str, Any]
    ) -> tuple[int | None, int | None]:
        """Electronic state of a step complex, derived only from declared species.

        A step has no species identity of its own, so its complex inherits the
        declared state of its reactant species (the side the TS complex belongs
        to): the charge is the arithmetic sum of the declared reactant charges
        and the multiplicity is 1 only when every reactant is declared singlet.
        Any undeclared or open-shell combination stays ``None`` -- the rule-A4
        gate then refuses the real dispatch instead of adopting 0/1.
        """

        for field in ("reactants", "products"):
            species_ids = [str(item) for item in _sequence(step.get(field))]
            if not species_ids:
                continue
            species_list = [self.species_by_id.get(species_id) for species_id in species_ids]
            if any(item is None for item in species_list):
                return None, None
            charges = [_identity_int((item or {}).get("charge")) for item in species_list]
            multiplicities = [
                _identity_int((item or {}).get("multiplicity")) for item in species_list
            ]
            if any(charge is None for charge in charges):
                return None, None
            if any(multiplicity is None for multiplicity in multiplicities):
                return None, None
            multiplicity = 1 if all(int(value) == 1 for value in multiplicities) else None
            return sum(int(value) for value in charges), multiplicity
        return None, None

    # -- obligation construction -------------------------------------------
    def _emit(
        self,
        *,
        spec_name: str,
        species: Mapping[str, Any] | None,
        step: Mapping[str, Any] | None,
        depends_on: Sequence[str],
        priority: int,
        optional: bool = False,
        role: str | None = None,
        conformer_id: str | None = None,
        conformer_scope: str | None = None,
        expected_atom_count: int | None = None,
        reaction_center_atoms: Sequence[int] | None = None,
        reaction_center_bonds: Sequence[Sequence[int]] | None = None,
    ) -> dict[str, Any]:
        spec = self.jobs.get(spec_name)
        if spec is None:
            raise contracts.ContractError(
                f"profile {self.profile_id} is missing job spec {spec_name!r} required by level {self.level}"
            )
        job_type = _job_type_for_spec(spec_name)
        dependency_keys: list[str] = []
        for dependency in depends_on:
            upstream = self.by_obligation_id.get(str(dependency))
            if upstream is not None:
                dependency_keys.append(str(upstream.get("job_key")))
        cache_key = self._cache_key(
            spec_name=spec_name,
            job_type=job_type,
            spec=spec,
            species=species,
            step=step,
            conformer_scope=conformer_scope,
            dependency_keys=dependency_keys,
        )
        job_key = contracts.hash_json(cache_key)
        existing = self.by_job_key.get(job_key)
        if existing is not None:
            return existing
        resolved_role = _text(role or (species or {}).get("role"))
        if not resolved_role:
            resolved_role = "complex"
        species_id = _text((species or {}).get("species_id")) or None
        step_id = _text((step or {}).get("step_id")) or None
        pathway_id = _text((step or {}).get("pathway_id")) or None
        if reaction_center_atoms is None:
            default_atoms, default_bonds = self._reaction_center(species_id)
            reaction_center_atoms = default_atoms
            if reaction_center_bonds is None:
                reaction_center_bonds = default_bonds
        if expected_atom_count is None:
            if species is not None:
                expected_atom_count = self._species_atom_count(species)
            elif step is not None:
                expected_atom_count = self._step_atom_count(step)
            else:
                expected_atom_count = 1
        if species is not None:
            step_charge: int | None = None
            step_multiplicity: int | None = None
        elif step is not None:
            step_charge, step_multiplicity = self._step_declared_identity(step)
        else:  # pragma: no cover - every emitted obligation carries species or step
            step_charge, step_multiplicity = None, None
        obligation: dict[str, Any] = {
            "obligation_id": contracts.stable_id("ob", cache_key),
            "job_key": job_key,
            "level": self.level,
            "profile_id": self.profile_id,
            "job_type": job_type,
            "job_spec": spec_name,
            "engine": _text(spec.get("engine")) or None,
            "engine_version": self.engine_versions.get(_text(spec.get("engine"))) or None,
            # Scheduler class only; never part of ``cache_key``.
            "resource_class": _optional_text(spec.get("resource_class")),
            "task": _text(spec.get("task")) or None,
            "method": _text(spec.get("method")) or None,
            "basis": _optional_text(spec.get("basis")),
            "aux_basis": _optional_text(spec.get("aux_basis")),
            "route": _optional_text(spec.get("route")),
            "route_extras": _optional_text(spec.get("route_extras")),
            "label": _optional_text(spec.get("label")),
            "job_options": _job_spec_payload(spec),
            "units": dict(self.units),
            "reference_phase": self.reference_phase,
            "species_id": species_id,
            "role": resolved_role,
            "step_id": step_id,
            "pathway_id": pathway_id,
            "conformer_id": conformer_id,
            "conformer_scope": conformer_scope,
            "expected_atom_count": int(expected_atom_count or 1),
            "reaction_center_atoms": [int(atom) for atom in reaction_center_atoms or []],
            "reaction_center_bonds": [
                [int(pair[0]), int(pair[1])] for pair in reaction_center_bonds or []
            ],
            # Identity null semantics (design section 6.5): a species-backed
            # obligation carries the *declared* charge/spin -- including an
            # explicit ``null`` (unresolved) -- so the rule-A4 dispatch gate can
            # refuse it.  A step-complex obligation has no species identity of
            # its own: it inherits the arithmetic state of its declared reactant
            # species (or stays null when that is unresolved) -- never 0/1.
            "charge": (
                _identity_int((species or {}).get("charge"))
                if species is not None
                else step_charge
            ),
            "multiplicity": (
                _identity_int((species or {}).get("multiplicity"))
                if species is not None
                else step_multiplicity
            ),
            "expected_artifacts": [
                dict(item) for item in EXPECTED_ARTIFACTS.get(job_type, ())
            ],
            "expected_evidence": dict(self.expected_evidence.get(job_type, {})),
            "depends_on": _unique([str(item) for item in depends_on]),
            "status": "pending",
            "priority": int(priority),
            "optional": bool(optional),
            "cache_key": cache_key,
            # Provenance only (never hashed into ``job_key``): which revision of
            # which graph produced this obligation.
            "graph_id": _text(self.graph.get("graph_id")) or None,
            "graph_content_hash": self.graph_hash,
        }
        if step is not None:
            obligation["reactants"] = [str(item) for item in _sequence(step.get("reactants"))]
            obligation["products"] = [str(item) for item in _sequence(step.get("products"))]
        self.obligations.append(obligation)
        self.by_job_key[job_key] = obligation
        self.by_obligation_id[str(obligation["obligation_id"])] = obligation
        return obligation

    def _emit_species_chain(
        self,
        species: Mapping[str, Any],
        job_names: Sequence[str],
        *,
        priority: int,
        base_job_name: str | None,
    ) -> str | None:
        previous: str | None = None
        base_id: str | None = None
        for job_name in job_names:
            conformer_id = "conf_0001" if job_name == "conformer_search" else None
            obligation = self._emit(
                spec_name=job_name,
                species=species,
                step=None,
                depends_on=[previous] if previous else [],
                priority=priority,
                conformer_id=conformer_id,
            )
            if base_id is None or (base_job_name and job_name == base_job_name):
                base_id = obligation["obligation_id"]
            previous = obligation["obligation_id"]
        if base_id is None:
            base_id = previous
        if base_id:
            self.species_base_job[_text(species.get("species_id"))] = base_id
        return base_id

    def _emit_edge_ts_chain(
        self,
        ts_species: Mapping[str, Any] | None,
        *,
        step: Mapping[str, Any],
        role: str,
        ts_jobs: Sequence[str],
        ts_single_points: Sequence[str],
        seed_dep: str | None,
        expected_atom_count: int,
        reaction_center_atoms: Sequence[int],
        reaction_center_bonds: Sequence[Sequence[int]],
    ) -> str | None:
        previous: str | None = seed_dep
        ts_opt_id: str | None = None
        species_id = _text((ts_species or {}).get("species_id")) or None
        # IRC endpoint identity is only defined for a real graph edge; every
        # chain here is edge-bound, so IRC is planned whenever the level asks.
        for job_name in ts_jobs:
            obligation = self._emit(
                spec_name=job_name,
                species=ts_species,
                step=step,
                depends_on=[previous] if previous else [],
                priority=10,
                role=role,
                expected_atom_count=expected_atom_count,
                reaction_center_atoms=reaction_center_atoms,
                reaction_center_bonds=reaction_center_bonds,
            )
            if job_name == "ts_opt":
                ts_opt_id = obligation["obligation_id"]
            previous = obligation["obligation_id"]
        base_id = ts_opt_id or previous
        for spec_name in ts_single_points:
            self._emit(
                spec_name=spec_name,
                species=ts_species,
                step=step,
                depends_on=[base_id] if base_id else [],
                priority=10,
                role=role,
                expected_atom_count=expected_atom_count,
                reaction_center_atoms=reaction_center_atoms,
                reaction_center_bonds=reaction_center_bonds,
            )
        if species_id and base_id:
            self.species_base_job.setdefault(species_id, base_id)
        return base_id

    def plan(self) -> list[dict[str, Any]]:
        minimum_roles = tuple(self.plan_data.get("minimum_roles", ()))
        minimum_jobs = tuple(self.plan_data.get("minimum_jobs", ()))
        minimum_single_points = tuple(self.plan_data.get("minimum_single_points", ()))
        minimum_dep_name = _optional_text(self.plan_data.get("minimum_single_point_dep"))
        minimum_sp_scope = _optional_text(self.plan_data.get("minimum_single_point_scope"))
        ts_jobs = tuple(self.plan_data.get("ts_jobs", ()))
        ts_single_points = tuple(self.plan_data.get("ts_single_points", ()))
        edge_jobs = tuple(self.plan_data.get("edge_jobs", ()))
        edge_single_points = tuple(self.plan_data.get("edge_single_points", ()))

        self._approved_steps = self._collect_approved_steps()
        self._collect_reaction_centers()
        approved_species: set[str] = set()
        all_referenced_ts: set[str] = set()
        for step in self.steps:
            transition_state_id = _text(step.get("transition_state_id"))
            if transition_state_id:
                all_referenced_ts.add(transition_state_id)
        for pathway, step in self._approved_steps:
            product_species_id = _text(pathway.get("product_species_id"))
            if product_species_id:
                approved_species.add(product_species_id)
            for item in _sequence(step.get("reactants")) + _sequence(step.get("products")):
                approved_species.add(str(item))
            transition_state_id = _text(step.get("transition_state_id"))
            if transition_state_id:
                approved_species.add(transition_state_id)
        always_planned_roles = {"precursor", "active_species", "dipolarophile"}

        # -- phase 1: species references / conformer ensembles ---------------
        for species in self.species:
            species_id = _text(species.get("species_id"))
            role = _text(species.get("role"))
            if role not in minimum_roles:
                continue
            if role not in always_planned_roles and species_id not in approved_species:
                continue
            base_id = self._emit_species_chain(
                species,
                minimum_jobs,
                priority=0,
                base_job_name=minimum_dep_name,
            )
            single_point_dep = self.species_base_job.get(species_id) or base_id
            for spec_name in minimum_single_points:
                self._emit(
                    spec_name=spec_name,
                    species=species,
                    step=None,
                    depends_on=[single_point_dep] if single_point_dep else [],
                    priority=0,
                    conformer_scope=minimum_sp_scope,
                )

        # -- phase 2: approved pathways, step by step ------------------------
        for _pathway, step in self._approved_steps:
            step_id = _text(step.get("step_id"))
            transition_state_id = _text(step.get("transition_state_id"))
            ts_species = self.species_by_id.get(transition_state_id) if transition_state_id else None
            if transition_state_id and ts_species is None:
                raise contracts.ContractError(
                    f"step {step_id!r} references unknown transition_state_id {transition_state_id!r}"
                )
            step_atoms, step_bonds = _edit_atoms(step)
            expected_atom_count = self._step_atom_count(step)
            seed_deps: list[str] = []
            for species_id in _unique(
                [
                    str(item)
                    for item in _sequence(step.get("reactants")) + _sequence(step.get("products"))
                ]
            ):
                base = self.species_base_job.get(species_id)
                if base:
                    seed_deps.append(base)
            previous: str | None = None
            for job_name in edge_jobs:
                seed = self._emit(
                    spec_name=job_name,
                    species=None,
                    step=step,
                    depends_on=seed_deps if previous is None else [previous],
                    priority=10,
                    role="ts" if transition_state_id else "complex",
                    expected_atom_count=expected_atom_count,
                    reaction_center_atoms=step_atoms,
                    reaction_center_bonds=step_bonds,
                )
                previous = seed["obligation_id"]
            chain_role = "ts"
            if ts_species is not None:
                self.covered_ts.add(transition_state_id)
            self._emit_edge_ts_chain(
                ts_species,
                step=step,
                role=chain_role,
                ts_jobs=ts_jobs,
                ts_single_points=ts_single_points,
                seed_dep=previous,
                expected_atom_count=expected_atom_count,
                reaction_center_atoms=step_atoms,
                reaction_center_bonds=step_bonds,
            )
            for spec_name in edge_single_points:
                self._emit(
                    spec_name=spec_name,
                    species=None,
                    step=step,
                    depends_on=seed_deps,
                    priority=10,
                    role="ts" if transition_state_id else "complex",
                    expected_atom_count=expected_atom_count,
                    reaction_center_atoms=step_atoms,
                    reaction_center_bonds=step_bonds,
                )

        # -- phase 3: orphan TS species (not bound to any graph step) --------
        for species in self.species:
            if _text(species.get("role")) != "ts":
                continue
            species_id = _text(species.get("species_id"))
            if species_id in self.covered_ts or species_id in all_referenced_ts:
                # TS of an unapproved/unknown pathway is intentionally not run.
                continue
            self._emit_edge_ts_chain(
                species,
                step={"step_id": "", "pathway_id": "", "reactants": [], "products": [], "bond_edits": []},
                role="ts",
                ts_jobs=tuple(name for name in ts_jobs if name != "irc"),
                ts_single_points=ts_single_points,
                seed_dep=None,
                expected_atom_count=self._species_atom_count(species),
                reaction_center_atoms=self._reaction_center(species_id)[0],
                reaction_center_bonds=self._reaction_center(species_id)[1],
            )

        self._validate_dependencies()
        return self.obligations

    def _validate_dependencies(self) -> None:
        known = {item["obligation_id"] for item in self.obligations}
        for obligation in self.obligations:
            for dependency in obligation["depends_on"]:
                if dependency not in known:
                    raise contracts.ContractError(
                        f"obligation {obligation['obligation_id']} depends on unknown obligation {dependency}"
                    )
                if dependency == obligation["obligation_id"]:
                    raise contracts.ContractError(
                        f"obligation {obligation['obligation_id']} depends on itself"
                    )
        position = {
            item["obligation_id"]: index for index, item in enumerate(self.obligations)
        }
        for obligation in self.obligations:
            for dependency in obligation["depends_on"]:
                if position[dependency] >= position[obligation["obligation_id"]]:
                    raise contracts.ContractError(
                        f"obligation {obligation['obligation_id']} depends on a later obligation {dependency}"
                    )


def plan_jobs(
    graph: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    recompute: str | None = None,
    recompute_epoch: int = 0,
    recompute_epochs: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Expand ``graph`` into the level's obligation list (deterministic).

    ``recompute_epochs`` maps scope (``generate``/``search``/``thermo``/``all``)
    to its persisted epoch; a layer's salt is the max of the scopes that own
    it.  The single-scope ``recompute``/``recompute_epoch`` pair is kept for
    callers that only need one bump.
    """

    return _Planner(
        graph,
        profile,
        recompute=recompute,
        recompute_epoch=recompute_epoch,
        recompute_epochs=recompute_epochs,
    ).plan()


def job_type_counts(obligations: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Return a stable job-type histogram for CLI/reporting."""

    counts: dict[str, int] = {}
    for obligation in obligations:
        job_type = str(obligation.get("job_type", ""))
        counts[job_type] = counts.get(job_type, 0) + 1
    return {key: counts[key] for key in sorted(counts)}


__all__ = [
    "JOB_KEY_SCHEMA",
    "OBLIGATIONS_SCHEMA",
    "formula_atom_count",
    "job_type_counts",
    "plan_jobs",
]
