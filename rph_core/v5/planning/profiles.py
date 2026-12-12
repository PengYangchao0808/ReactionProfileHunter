"""V5 theory profiles (L4/L3/L2/L1) for the planning/execution workstream.

A V5 profile is deliberately **independent of the V4** :class:`FidelityProfile`
(V4 profile ids never appear on V5 assets) but it keeps the same field
organisation so that downstream code familiar with V4 can read it: the flat
``geometry_method`` / ``frequency_method`` / ``sp_method`` / resource fields are
derived from the per-level job specs.

Every method, basis set, route, solvent, resource limit and conformer/IRC
policy is read from the additive ``v5:`` section of ``config/defaults.yaml``.
This module never hardcodes a method name.

The public API (:func:`load_profile`) returns a plain JSON-compatible dict, as
required by the V5 exchange contract; the internal
:class:`V5TheoryProfile` dataclass only groups the fields.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any

from rph_core.utils.config_loader import load_config
from rph_core.v5 import contracts

PROFILE_SCHEMA = "v5_profile.v1"

#: Roles treated as stationary minima (R/INT/P and, where present, the
#: intermediate/complex/byproduct states) versus the transition-state roles.
MINIMUM_ROLES: tuple[str, ...] = (
    "precursor",
    "active_species",
    "dipolarophile",
    "complex",
    "intermediate",
    "product",
    "byproduct",
)
TS_ROLES: tuple[str, ...] = ("ts",)

#: Roles that get a conformer ensemble at L4.  Both ends of the transformation
#: need one: the reactant ensemble is what makes the F2 pre-organisation
#: descriptor (``n_hit``/``hit_ratio``/pre-organisation energy) meaningful, and a
#: product equilibrated over its own conformers is a different object from a
#: single RDKit embedding that happens to relax to *a* minimum.  Every extra role
#: here costs one CREST run per row, so this list is deliberately the minimal
#: chemically complete set (R and P), not all of :data:`MINIMUM_ROLES`.
L4_CONFORMER_ROLES: tuple[str, ...] = ("active_species", "dipolarophile", "product")

#: Expected artifact kinds per job type (``qc_asset.v1`` file kinds).  These are
#: the files a real executor must produce; the dry-run executor records the
#: same relative references as an auditable manifest without writing output.
EXPECTED_ARTIFACTS: dict[str, tuple[dict[str, Any], ...]] = {
    # GPU-only generation step: raw frames plus the manifest that proves what
    # produced them.  No energy, no geometry handoff -- F2 must never read it.
    "conformer_generate": (
        {"kind": "raw_xyz", "role": "raw"},
        {"kind": "accepted_xyz", "role": "accepted"},
        {"kind": "stereo_jsonl", "role": "stereo"},
        {"kind": "generation_manifest", "role": "manifest"},
        {"kind": "log", "role": "log"},
    ),
    "conformer_search": (
        {"kind": "input_xyz", "role": "input"},
        {"kind": "opt_xyz", "role": "best_conformer"},
        {"kind": "log", "role": "log"},
    ),
    "geometry_opt": (
        {"kind": "input_xyz", "role": "input"},
        {"kind": "opt_xyz", "role": "optimized"},
        {"kind": "log", "role": "log"},
    ),
    "ts_opt": (
        {"kind": "input_xyz", "role": "input"},
        {"kind": "opt_xyz", "role": "optimized"},
        {"kind": "log", "role": "log"},
    ),
    "frequency": (
        {"kind": "freq_out", "role": "frequencies"},
        {"kind": "log", "role": "log"},
    ),
    "single_point": (
        {"kind": "sp_out", "role": "energy"},
        {"kind": "log", "role": "log"},
    ),
    "irc": (
        {"kind": "irc_out", "role": "irc"},
        {"kind": "log", "role": "log"},
    ),
    "peb_scan": ({"kind": "log", "role": "scan"},),
    "path_scan": (
        {"kind": "input_xyz", "role": "product"},
        {"kind": "opt_xyz", "role": "ts_seed"},
        {"kind": "path_xyz", "role": "path"},
        {"kind": "path_manifest", "role": "manifest"},
        {"kind": "log", "role": "log"},
    ),
}

#: Algorithmic job plan per level (job spec *names*, resolved against the
#: ``v5.levels.<level>.jobs`` config block).  The method/basis values behind
#: each name come from config only.
_LEVEL_JOB_PLAN: dict[str, dict[str, Any]] = {
    "L4": {
        # L4 covers conformer generation for the independent minima that need an
        # ensemble: the active species (pre-organisation, F2) and the product
        # (its own conformational minimum, not one embedded guess).
        "minimum_roles": L4_CONFORMER_ROLES,
        # Two-job L4: the generation job (GPU AvgFlow or CPU CREST GFN-FF)
        # feeds the CPU refinement job.  ``minimum_single_point_dep`` still
        # points at conformer_search, so the ranking SP waits for the refined
        # ensemble, not for raw frames.
        "minimum_jobs": ("conformer_generate", "conformer_search"),
        "minimum_single_points": ("single_point",),
        # The ranking SP runs on the retained conformer ensemble, not on a
        # single geometry: the obligation records that scope explicitly.
        "minimum_single_point_scope": "ranked_retained_conformers",
        "ts_jobs": (),
        "ts_single_points": (),
        "edge_jobs": (),
        "edge_single_points": (),
        "minimum_single_point_dep": "conformer_search",
    },
    "L3": {
        "minimum_roles": MINIMUM_ROLES,
        # L3 references are single-point energies at the r2SCAN-3c EnGrad/SP
        # protocol, not new geometries.
        "minimum_jobs": ("single_point",),
        "minimum_single_points": (),
        "minimum_single_point_scope": None,
        "ts_jobs": ("ts_opt", "frequency"),
        "ts_single_points": ("single_point",),
        # Code default stays ``peb_scan`` so a config without the key (every
        # pre-V5.1 run config) re-plans the historical protocol; the shipped
        # defaults.yaml overrides L3 to ``[path_scan]``.
        "edge_jobs": ("peb_scan",),
        "edge_single_points": (),
        "minimum_single_point_dep": None,
    },
    "L2": {
        "minimum_roles": MINIMUM_ROLES,
        "minimum_jobs": ("geometry_opt", "frequency"),
        "minimum_single_points": ("single_point", "single_point_bridge"),
        "minimum_single_point_scope": None,
        "ts_jobs": ("ts_opt", "frequency", "irc"),
        "ts_single_points": ("single_point", "single_point_bridge"),
        "edge_jobs": ("peb_scan",),
        "edge_single_points": (),
        "minimum_single_point_dep": "geometry_opt",
    },
    "L1": {
        # L1 refines the L2 mechanism; it adds no new path search and no IRC
        # (IRC endpoint validation belongs to the level that defines the
        # mechanism, L2).  The anchor value is the electronic-energy pair.
        "minimum_roles": MINIMUM_ROLES,
        "minimum_jobs": ("geometry_opt", "frequency"),
        "minimum_single_points": ("single_point",),
        "minimum_single_point_scope": None,
        "ts_jobs": ("ts_opt", "frequency"),
        "ts_single_points": ("single_point",),
        "edge_jobs": (),
        "edge_single_points": (),
        "minimum_single_point_dep": "geometry_opt",
    },
}

#: Job spec fields carried into an obligation / cache key (order stable).
_JOB_SPEC_FIELDS: tuple[str, ...] = (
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
    # Nested stage parameters (generation/stereo/relaxation/thermochemistry).
    # Resolved as a JSON-safe deep copy, never flattened through ``str()``.
    "parameters",
    # Scheduler class (``gpu``/``cpu``); carried on the obligation but never
    # hashed into ``job_key`` -- moving a job to another node must not re-key it.
    "resource_class",
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> list[Any]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        return []
    return list(value)


def _json_safe_copy(value: Any) -> Any:
    """Deep-copy a config value into a JSON-safe structure.

    Used for nested job parameters.  ``str(dict)`` would put a Python repr into
    both the obligation and the job key; a recursive copy keeps the mapping a
    mapping so the executor can read ``n_seeds_raw`` and friends.
    """

    if isinstance(value, Mapping):
        return {str(key): _json_safe_copy(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_copy(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _optional_text(value: Any) -> str | None:
    text = _text(value)
    return text or None


def _int(value: Any, default: int) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float) -> float:
    try:
        if value is None or isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def job_plan(level: str) -> dict[str, Any]:
    """Return the algorithmic job plan for ``level`` (copy, safe to mutate)."""

    normalized = str(level).strip().upper()
    if normalized not in _LEVEL_JOB_PLAN:
        raise contracts.ContractError(
            f"unsupported V5 level {level!r}; expected one of {list(contracts.LEVELS)}"
        )
    plan = dict(_LEVEL_JOB_PLAN[normalized])
    for key, value in plan.items():
        if isinstance(value, tuple):
            plan[key] = tuple(value)
    return plan


def expected_evidence(
    level: str,
    plan: Mapping[str, Any],
    *,
    solvation: Mapping[str, Any],
    conformer_retention_rule: str | None = None,
) -> dict[str, Any]:
    """Build the expected-evidence requirements recorded on the profile.

    ``conformer_retention_rule`` is taken from the job spec so switching the L4
    caliber back to ``free_energy_only`` stays a config-only change: a
    hardcoded value here would silently disagree with the executed job.
    """

    irc_cfg = _mapping(solvation.get("irc"))
    # Validate here, at profile-build time: a silent relabel would let the
    # produced ensemble disagree with what the obligation advertises.
    retention_rule = contracts.validate_conformer_retention_rule(
        conformer_retention_rule or contracts.DEFAULT_CONFORMER_RETENTION_RULE
    )
    evidence: dict[str, Any] = {
        "conformer_search": {
            "retention_rule": retention_rule,
            "relative_energy_unit": contracts.UNITS["relative_energy_kcal"],
        },
        "geometry_opt": {"converged": True, "imaginary_modes": "none"},
        "ts_opt": {"converged": True, "imaginary_modes": "exactly_one", "ts_mode_valid": True},
        "frequency": {"imaginary_modes": "role_dependent"},
        "single_point": {"energy_unit": contracts.UNITS["energy_hartree"]},
        "irc": {
            "directions": _text(irc_cfg.get("directions"), "both"),
            "endpoint_identity": "graph_reactants_products",
            "require_endpoint_ok": True,
        },
        "peb_scan": {"scan_kind": "peb", "initial_guess_only": True},
        "path_scan": {
            "scan_kind": "reverse_single_ended_gsm",
            "path_search_engine": "reverse_se_gsm",
            "path_direction": "product_to_reactants",
            "initial_guess_only": True,
            "candidate_only": True,
            "validated_ts": False,
        },
    }
    present: dict[str, Any] = {}
    for job_name in list(plan.get("minimum_jobs", ())) + list(plan.get("ts_jobs", ())):
        if job_name in evidence:
            present[job_name] = dict(evidence[job_name])
    for job_name in list(plan.get("minimum_single_points", ())) + list(plan.get("ts_single_points", ())):
        if "single_point" not in present:
            present["single_point"] = dict(evidence["single_point"])
    for job_name in plan.get("edge_jobs", ()):
        if job_name in evidence:
            present[job_name] = dict(evidence[job_name])
    present.setdefault("single_point", dict(evidence["single_point"]))
    return present


@dataclass(frozen=True)
class V5TheoryProfile:
    """Immutable V5 theory profile for one level.

    The flat fields mirror :class:`rph_core.steps.fidelity_profile.FidelityProfile`
    (field organisation only; V4 code is never touched).  ``jobs`` keeps the
    full per-level job specs so obligations are rendered from config values.
    """

    level: str
    profile_id: str
    description: str
    jobs: dict[str, dict[str, Any]]
    optional_jobs: dict[str, dict[str, Any]]
    job_plan: dict[str, Any]
    expected_evidence: dict[str, Any]
    units: dict[str, str]
    reference_phase: str
    engine_versions: dict[str, str]
    resources: dict[str, Any]
    conformer: dict[str, Any]
    irc: dict[str, Any]

    geometry_method: str
    geometry_basis: str
    geometry_aux_basis: str
    route_minimum: str
    route_ts: str
    frequency_method: str
    frequency_basis: str
    sp_method: str
    sp_basis: str
    sp_aux_basis: str
    bridge_sp_method: str | None
    bridge_sp_basis: str | None
    solvent: str
    solvent_model: str

    irc_enabled: bool
    irc_max_iter: int
    irc_direction: str

    cores_per_worker: int
    memory_gb_per_worker: int
    max_workers: int
    timeout_seconds: int

    required_job_types: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_config(cls, level: str, config: Mapping[str, Any]) -> "V5TheoryProfile":
        normalized = str(level).strip().upper()
        if normalized not in contracts.LEVELS:
            raise contracts.ContractError(
                f"unsupported V5 level {level!r}; expected one of {list(contracts.LEVELS)}"
            )
        if not isinstance(config, Mapping):
            raise contracts.ContractError("config must be a mapping")
        v5_cfg = _mapping(config.get("v5"))
        if not v5_cfg:
            raise contracts.ContractError(
                "config is missing the additive 'v5:' section required for V5 profiles"
            )
        levels_cfg = _mapping(v5_cfg.get("levels"))
        if normalized not in levels_cfg:
            raise contracts.ContractError(
                f"config v5.levels is missing level {normalized!r}"
            )
        level_cfg = _mapping(levels_cfg.get(normalized))
        profile_id = _text(level_cfg.get("profile_id"))
        if not profile_id:
            raise contracts.ContractError(
                f"config v5.levels.{normalized}.profile_id must be a non-empty string"
            )
        jobs_cfg = _mapping(level_cfg.get("jobs"))
        if not jobs_cfg:
            raise contracts.ContractError(
                f"config v5.levels.{normalized}.jobs must declare at least one job spec"
            )
        jobs: dict[str, dict[str, Any]] = {}
        for name in sorted(jobs_cfg):
            spec = _mapping(jobs_cfg[name])
            jobs[name] = _resolve_job_spec(spec)
        optional_jobs: dict[str, dict[str, Any]] = {}
        for name in sorted(_mapping(level_cfg.get("optional_jobs"))):
            optional_jobs[name] = _resolve_job_spec(
                _mapping(_mapping(level_cfg.get("optional_jobs"))[name])
            )

        # AvgFlow launcher configuration is part of the generation job's
        # identity: another checkpoint / step count / solver must never reuse
        # a raw seed bank produced under a different model configuration.
        avgflow_cfg = _mapping(v5_cfg.get("avgflow"))
        generate_job = jobs.get("conformer_generate")
        # Only the AvgFlow engine consumes this block: hashing an unused GPU
        # checkpoint into a CREST job key would force a full L4 recomputation
        # with identical CREST inputs.
        avgflow_engine = (
            str(generate_job.get("engine") or "").strip().lower() == "avgflow"
            if generate_job is not None
            else False
        )
        if generate_job is not None and avgflow_cfg and avgflow_engine:
            parameters = dict(generate_job.get("parameters") or {})
            for key in (
                "model",
                "n_steps",
                "solver",
                "t_schedule",
                "batch_size",
                "checkpoint",
                "generation_config",
            ):
                value = avgflow_cfg.get(key)
                if key not in parameters and value not in (None, ""):
                    parameters[key] = _json_safe_copy(value)
            # Paths alone are not identity: replacing the checkpoint or the
            # generation YAML in place must invalidate the GPU job.  Hash only
            # files that exist; a missing checkpoint is caught by preflight.
            checkpoint_path = Path(str(parameters.get("checkpoint") or ""))
            if checkpoint_path.is_file():
                parameters.setdefault(
                    "checkpoint_sha256", contracts.sha256_file(checkpoint_path)
                )
            generation_path = Path(str(parameters.get("generation_config") or ""))
            if generation_path.is_file():
                parameters.setdefault(
                    "generation_config_sha256", contracts.sha256_file(generation_path)
                )
            generate_job["parameters"] = parameters

        # Product-driven reaction-path search: the level's path_scan job spec
        # receives the shared v5.pathway.gsm budget and the PEB fallback spec.
        # Both are copied into ``parameters`` so the primary *and* fallback
        # protocol enter the obligation's job key.  A per-level override in
        # ``jobs.path_scan.parameters`` wins over the shared block.
        pathway_cfg = _mapping(v5_cfg.get("pathway"))
        path_job = jobs.get("path_scan")
        if path_job is not None:
            if not pathway_cfg:
                raise contracts.ContractError(
                    f"config v5.levels.{normalized}.jobs.path_scan requires the "
                    "shared 'v5.pathway' block (search budget and fallback engine)"
                )
            path_parameters = dict(_mapping(path_job.get("parameters")))
            for key, value in _mapping(pathway_cfg.get("gsm")).items():
                if key not in path_parameters and value not in (None, ""):
                    path_parameters[str(key)] = _json_safe_copy(value)
            path_parameters.setdefault(
                "fallback_engine", _text(pathway_cfg.get("fallback"), "peb")
            )
            path_parameters.setdefault(
                "direction",
                _text(pathway_cfg.get("direction"), "product_to_reactants"),
            )
            if "peb_scan" in jobs:
                path_parameters.setdefault(
                    "peb_fallback",
                    {key: _json_safe_copy(value) for key, value in jobs["peb_scan"].items()},
                )
            # Fail at profile-build time for protocol values the executor would
            # otherwise reject only after a job has already been planned.
            backend = _text(path_parameters.get("backend"), "pygsm").lower()
            if backend not in {"pygsm"}:
                raise contracts.ContractError(
                    f"config v5.pathway.gsm.backend={backend!r} is not implemented; "
                    "expected 'pygsm'"
                )
            fallback = _text(path_parameters.get("fallback_engine"), "peb").lower()
            if fallback not in {"peb", "none", "off", "disabled"}:
                raise contracts.ContractError(
                    f"config v5.pathway.fallback={fallback!r} is not implemented; "
                    "expected 'peb' or 'none'"
                )
            direction = _text(
                path_parameters.get("direction"), "product_to_reactants"
            ).lower()
            if direction != "product_to_reactants":
                raise contracts.ContractError(
                    f"config v5.pathway.direction={direction!r} is not implemented; "
                    "expected 'product_to_reactants'"
                )
            path_job["parameters"] = path_parameters

        plan = job_plan(normalized)
        # A level may trim its minimum-job chain.  L3 uses this to drop the
        # reactant/product single points that would exactly repeat L4 (same
        # geometry, same r2SCAN-3c protocol); the TS barrier gate then falls
        # back to the prior-level energies (executor._ts_barrier_ok).
        configured_minimum_jobs = level_cfg.get("minimum_jobs")
        if configured_minimum_jobs is not None:
            if isinstance(configured_minimum_jobs, (str, bytes)) or not isinstance(
                configured_minimum_jobs, Sequence
            ):
                raise contracts.ContractError(
                    f"config v5.levels.{normalized}.minimum_jobs must be a list of job names"
                )
            minimum_names = tuple(
                str(item).strip() for item in configured_minimum_jobs if str(item).strip()
            )
            unknown_minimum = [name for name in minimum_names if name not in jobs]
            if unknown_minimum:
                raise contracts.ContractError(
                    f"config v5.levels.{normalized}.minimum_jobs references job specs "
                    f"that are not declared: {unknown_minimum}"
                )
            plan["minimum_jobs"] = minimum_names
        # A level may override its planned edge seed job.  ``[path_scan]``
        # selects the product-driven reverse SE-GSM, ``[peb_scan]`` (or an
        # absent key, which is what every pre-V5.1 run config has) keeps the
        # historical relaxed scan, and ``[]`` plans no edge seed at all so the
        # TS chain inherits the previous level's saddle.  Names are validated
        # here so a typo fails at profile-build time, not mid-run.
        configured_edge_jobs = level_cfg.get("edge_jobs")
        if configured_edge_jobs is not None:
            if isinstance(configured_edge_jobs, (str, bytes)) or not isinstance(
                configured_edge_jobs, Sequence
            ):
                raise contracts.ContractError(
                    f"config v5.levels.{normalized}.edge_jobs must be a list of job names"
                )
            edge_names = tuple(
                str(item).strip()
                for item in configured_edge_jobs
                if str(item).strip()
            )
            unknown = [name for name in edge_names if name not in jobs]
            if unknown:
                raise contracts.ContractError(
                    f"config v5.levels.{normalized}.edge_jobs references job specs "
                    f"that are not declared: {unknown}"
                )
            plan["edge_jobs"] = edge_names
        # L4 only: which roles get a CREST conformer ensemble.  The default set
        # is the minimal single-reactant choice; a bimolecular step must list
        # every reactant role here, otherwise the partner's reference energy
        # comes from a single RDKit embedding instead of its conformer minimum.
        configured_roles = level_cfg.get("conformer_roles")
        if configured_roles is not None:
            roles = tuple(
                str(item).strip() for item in _sequence(configured_roles) if str(item).strip()
            )
            if not roles:
                raise contracts.ContractError(
                    f"config v5.levels.{normalized}.conformer_roles must not be empty"
                )
            plan["minimum_roles"] = roles
        planning_cfg = _mapping(v5_cfg.get("planning"))
        resources = _resolve_profile_resources(v5_cfg)
        units_cfg = _mapping(v5_cfg.get("units"))
        units = {
            "energy": _text(units_cfg.get("energy"), contracts.UNITS["energy_hartree"]),
            "distance": _text(units_cfg.get("distance"), contracts.UNITS["distance_angstrom"]),
        }
        conformer = dict(_mapping(planning_cfg.get("conformer")))
        conformer_job = jobs.get("conformer_search")
        if conformer_job:
            for key in ("retention_rule", "energy_window_kcal", "deduplicate", "solvent", "solvent_model"):
                if conformer_job.get(key) is not None:
                    conformer[key] = conformer_job[key]
        irc_cfg = dict(_mapping(_mapping(planning_cfg.get("irc"))))
        irc_job = jobs.get("irc")
        if irc_job:
            for key in ("directions", "max_iter", "method", "basis", "engine", "task"):
                if irc_job.get(key) is not None:
                    irc_cfg[key] = irc_job[key]

        geometry_spec = (
            jobs.get("geometry_opt")
            or jobs.get("ts_opt")
            or jobs.get("conformer_search")
            or {}
        )
        frequency_spec = jobs.get("frequency") or geometry_spec
        single_point_spec = jobs.get("single_point") or {}
        bridge_spec = jobs.get("single_point_bridge") or {}
        # Gas phase is the default: an absent/empty solvent means no implicit
        # solvation at all, and `solvent_model` only matters when a solvent is
        # named.  Both values come from config; nothing here hardcodes acetone.
        solvent = _text(
            geometry_spec.get("solvent"),
            _text(planning_cfg.get("default_solvent"), ""),
        )
        solvent_model = _text(
            geometry_spec.get("solvent_model"),
            _text(planning_cfg.get("default_solvent_model"), "CPCM"),
        )

        required: list[str] = []
        for name in (
            list(plan.get("minimum_jobs", ()))
            + list(plan.get("minimum_single_points", ()))
            + list(plan.get("ts_jobs", ()))
            + list(plan.get("ts_single_points", ()))
            + list(plan.get("edge_jobs", ()))
            + list(plan.get("edge_single_points", ()))
        ):
            if name in jobs and name not in required:
                required.append(name)

        return cls(
            level=normalized,
            profile_id=profile_id,
            description=_text(level_cfg.get("description")),
            jobs=jobs,
            optional_jobs=optional_jobs,
            job_plan=plan,
            expected_evidence=expected_evidence(
                normalized,
                plan,
                solvation={"irc": irc_cfg},
                conformer_retention_rule=_text(
                    _mapping(jobs.get("conformer_search")).get("retention_rule"),
                    contracts.DEFAULT_CONFORMER_RETENTION_RULE,
                ),
            ),
            units=units,
            reference_phase=_text(planning_cfg.get("reference_phase"), "gas"),
            engine_versions={
                str(key): _text(value)
                for key, value in _mapping(v5_cfg.get("engine_versions")).items()
                if _text(value)
            },
            resources=resources,
            conformer=conformer,
            irc=irc_cfg,
            geometry_method=_text(geometry_spec.get("method")),
            geometry_basis=_text(geometry_spec.get("basis")),
            geometry_aux_basis=_text(geometry_spec.get("aux_basis")),
            route_minimum=_text(geometry_spec.get("route_minimum") or geometry_spec.get("route"), "Opt"),
            route_ts=_text(jobs.get("ts_opt", {}).get("route") or geometry_spec.get("route_ts"), "OptTS"),
            frequency_method=_text(frequency_spec.get("method")),
            frequency_basis=_text(frequency_spec.get("basis")),
            sp_method=_text(single_point_spec.get("method")),
            sp_basis=_text(single_point_spec.get("basis")),
            sp_aux_basis=_text(single_point_spec.get("aux_basis")),
            bridge_sp_method=_optional_text(bridge_spec.get("method")),
            bridge_sp_basis=_optional_text(bridge_spec.get("basis")),
            solvent=solvent,
            solvent_model=solvent_model,
            irc_enabled="irc" in jobs,
            irc_max_iter=_int(irc_cfg.get("max_iter"), 50),
            irc_direction=_text(irc_cfg.get("directions"), "both"),
            cores_per_worker=_int(resources.get("cores_per_worker"), 1),
            memory_gb_per_worker=_int(resources.get("memory_gb_per_worker"), 1),
            max_workers=_int(resources.get("max_workers"), 1),
            timeout_seconds=_int(resources.get("timeout_seconds"), 864000),
            required_job_types=tuple(required),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-compatible public profile (contract API)."""

        jobs = {
            name: dict(spec) for name, spec in self.jobs.items()
        }
        optional_jobs = {
            name: dict(spec) for name, spec in self.optional_jobs.items()
        }
        return {
            "schema_version": PROFILE_SCHEMA,
            "level": self.level,
            "profile_id": self.profile_id,
            "description": self.description,
            "units": dict(self.units),
            "reference_phase": self.reference_phase,
            "engine_versions": dict(self.engine_versions),
            "resources": dict(self.resources),
            "jobs": jobs,
            "optional_jobs": optional_jobs,
            "job_plan": {
                key: (list(value) if isinstance(value, tuple) else value)
                for key, value in self.job_plan.items()
            },
            "expected_evidence": {
                name: dict(value) for name, value in self.expected_evidence.items()
            },
            "conformer": dict(self.conformer),
            "irc": dict(self.irc),
            "required_job_types": list(self.required_job_types),
            # FidelityProfile-style flattened view (same field organisation).
            "geometry_method": self.geometry_method,
            "geometry_basis": self.geometry_basis,
            "geometry_aux_basis": self.geometry_aux_basis,
            "route_minimum": self.route_minimum,
            "route_ts": self.route_ts,
            "frequency_method": self.frequency_method,
            "frequency_basis": self.frequency_basis,
            "sp_method": self.sp_method,
            "sp_basis": self.sp_basis,
            "sp_aux_basis": self.sp_aux_basis,
            "bridge_sp_method": self.bridge_sp_method,
            "bridge_sp_basis": self.bridge_sp_basis,
            "solvent": self.solvent,
            "solvent_model": self.solvent_model,
            "irc_enabled": self.irc_enabled,
            "irc_max_iter": self.irc_max_iter,
            "irc_direction": self.irc_direction,
            "cores_per_worker": self.cores_per_worker,
            "memory_gb_per_worker": self.memory_gb_per_worker,
            "max_workers": self.max_workers,
            "timeout_seconds": self.timeout_seconds,
        }


def _resolve_job_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    resolved: dict[str, Any] = {}
    for name in _JOB_SPEC_FIELDS:
        if name not in spec:
            continue
        value = spec[name]
        if value is None:
            continue
        if isinstance(value, bool):
            resolved[name] = value
        elif isinstance(value, (int, float)):
            resolved[name] = value
        elif isinstance(value, (Mapping, list, tuple)):
            # Nested parameter blocks must survive unchanged: flattening a
            # mapping through ``_text`` would turn ``{"n_seeds_raw": 4096}``
            # into the string ``"{'n_seeds_raw': 4096}"`` and silently break
            # both the job key and every consumer of ``job_options``.
            resolved[name] = _json_safe_copy(value)
        else:
            text = _text(value)
            # An explicit empty string is meaningful for ``solvent``: it states
            # gas phase instead of leaving the key absent (which would look like
            # a configuration omission in the obligation's audit trail).
            if text or name in {"basis", "aux_basis", "route_extras", "solvent"}:
                resolved[name] = text
    if "task" not in resolved:
        raise contracts.ContractError(
            "V5 job spec is missing required 'task': "
            f"{dict(resolved)!r}"
        )
    return resolved


def _resolve_profile_resources(v5_cfg: Mapping[str, Any]) -> dict[str, Any]:
    resources = dict(_mapping(v5_cfg.get("resources")))
    return {
        "total_cores": _int(resources.get("total_cores"), 1),
        "total_memory_gb": _int(resources.get("total_memory_gb"), 1),
        "cores_per_worker": _int(resources.get("cores_per_worker"), 1),
        "memory_gb_per_worker": _int(resources.get("memory_gb_per_worker"), 1),
        "max_workers": _int(resources.get("max_workers"), 1),
        "timeout_seconds": _int(resources.get("timeout_seconds"), 864000),
        "max_attempts": _int(resources.get("max_attempts"), 1),
        "lease_seconds": _int(resources.get("lease_seconds"), 600),
    }


def resolve_resources(
    resources: Mapping[str, Any] | None = None,
    *,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve a safe batch-width resource plan.

    The plan never oversubscribes the configured total cores or memory: the
    per-worker demand is clamped to the totals and the effective worker count
    is the smallest of ``max_workers``, ``total_cores // cores_per_worker`` and
    ``total_memory_gb // memory_gb_per_worker`` (always at least one worker).
    """

    config_mapping = config if isinstance(config, Mapping) else load_config()
    v5_cfg = _mapping(config_mapping.get("v5"))
    defaults = _resolve_profile_resources(v5_cfg)
    overrides = dict(resources or {})
    merged = dict(defaults)
    for key, value in overrides.items():
        merged[str(key)] = value
    total_cores = max(1, _int(merged.get("total_cores"), defaults["total_cores"]))
    total_memory = max(1, _int(merged.get("total_memory_gb"), defaults["total_memory_gb"]))
    cores_per_worker = max(1, min(_int(merged.get("cores_per_worker"), 1), total_cores))
    memory_per_worker = max(
        1, min(_int(merged.get("memory_gb_per_worker"), 1), total_memory)
    )
    max_workers = max(1, _int(merged.get("max_workers"), 1))
    by_cores = max(1, total_cores // cores_per_worker)
    by_memory = max(1, total_memory // memory_per_worker)
    effective_workers = max(1, min(max_workers, by_cores, by_memory))
    return {
        "total_cores": total_cores,
        "total_memory_gb": total_memory,
        "cores_per_worker": cores_per_worker,
        "memory_gb_per_worker": memory_per_worker,
        "max_workers": max_workers,
        "effective_workers": effective_workers,
        "timeout_seconds": max(1, _int(merged.get("timeout_seconds"), 864000)),
        "max_attempts": max(1, _int(merged.get("max_attempts"), 1)),
        "lease_seconds": max(1, _int(merged.get("lease_seconds"), 600)),
    }


def load_profile(
    level: str,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load the public V5 theory profile dict for ``level``."""

    resolved_config = config if isinstance(config, Mapping) else load_config()
    return V5TheoryProfile.from_config(level, resolved_config).to_dict()


__all__ = [
    "EXPECTED_ARTIFACTS",
    "L4_CONFORMER_ROLES",
    "MINIMUM_ROLES",
    "PROFILE_SCHEMA",
    "TS_ROLES",
    "V5TheoryProfile",
    "expected_evidence",
    "job_plan",
    "load_profile",
    "resolve_resources",
]
