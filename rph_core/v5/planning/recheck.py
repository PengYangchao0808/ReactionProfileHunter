"""Re-judge preserved IRC attempts without launching any new QC job.

A real IRC run can be *chemically complete* while an earlier attempt in the same
reused job directory made the first verdict fail (ORCA aborted, or the endpoint
discovery picked stale files from a previous attempt).  The run directory keeps
everything needed to re-judge it:

* ``qc_asset.v1.json`` -- the recorded assets, including the ``failed`` IRC one;
* ``run_manifest.v1.json`` -- the obligation ledger (optional, for provenance);
* ``work/jobs/<obligation_id>/`` -- every ORCA artefact of every attempt:
  ``<base>.out``, ``<base>_IRC_F.xyz``, ``<base>_IRC_B.xyz`` and the
  trajectories.

:func:`recheck_run` finds the newest ``.out`` of that job directory that
contains ``ORCA TERMINATED NORMALLY``, resolves its two endpoints with the
job-scoped, ORCA-aware discovery in :mod:`rph_core.utils.orca_interface` (never
an alphabetical fallback over stale files), perceives their heavy-atom identity
against the step's reactant/product species and -- on success -- appends a new
``done`` asset with ``attempt = previous + 1`` and marks the old failed asset
``superseded`` (``evidence.superseded_by``).

Everything written by ``--apply`` is traceable to files that already exist:
energies come from the judged ``.out``, endpoint geometries from the preserved
``_IRC_F.xyz``/``_IRC_B.xyz`` (or the last frame of their trajectory when the
final geometry is absent).  Nothing is fabricated; when the preserved data is
insufficient the finding is reported as unrecoverable and the asset file is not
touched.

The default mode is a dry run that writes nothing except a temporary staging
directory.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from rph_core.utils import orca_interface
from rph_core.v5 import contracts
from rph_core.v5.planning import assets as asset_module
from rph_core.v5.planning.assets import _sequence
from rph_core.v5.planning.executor import (
    JobOutcome,
    build_real_asset,
    identify_irc_endpoints,
    last_scf_energy,
)

logger = logging.getLogger(__name__)

RECHECK_SCHEMA = "irc_recheck.v1"
NORMAL_TERMINATION_MARKER = "ORCA TERMINATED NORMALLY"
_ASSET_FILENAME = contracts.FILE_QC_ASSET
_RUN_MANIFEST_FILENAME = contracts.FILE_RUN_MANIFEST
#: How far up the directory tree the reaction graph auto-discovery searches.
_MAX_GRAPH_SEARCH_DEPTH = 6
#: Attempt directory name of the rule-C2 per-attempt layout.
_ATTEMPT_DIR_RE = re.compile(r"^attempt-(\d+)$")
#: Input-deck suffixes the QC layer may have rendered for a preserved attempt.
_DECK_SUFFIXES = (".inp", ".gjf", ".com")


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


# ---------------------------------------------------------------------------
# Run-directory loading
# ---------------------------------------------------------------------------


def _asset_path(run_dir: Path) -> Path:
    path = Path(run_dir) / _ASSET_FILENAME
    if not path.is_file():
        raise contracts.ContractError(f"no {_ASSET_FILENAME} in run directory {Path(run_dir)}")
    return path


def find_reaction_graph(run_dir: Path, explicit: str | Path | None = None) -> Path:
    """Locate ``reaction_graph.v1.json`` for a run directory.

    An explicit path wins.  Otherwise the graph is searched for next to the run
    directory and its ancestors (``<root>/graph/reaction_graph.v1.json`` is the
    conventional local layout), so the standard ``row_039`` run works without
    repeating ``--graph``.
    """

    if explicit is not None:
        path = Path(explicit)
        if not path.is_file():
            raise contracts.ContractError(f"reaction graph not found: {path}")
        return path

    run_dir = Path(run_dir).resolve()
    # ``Path.parents`` slicing only works on Python 3.10+; the repository still
    # runs 3.9, so materialise the parents before truncating.
    bases = [run_dir, *list(run_dir.parents)[:_MAX_GRAPH_SEARCH_DEPTH]]
    for base in bases:
        for candidate in (base / "reaction_graph.v1.json", base / "graph" / "reaction_graph.v1.json"):
            if candidate.is_file():
                return candidate
    raise contracts.ContractError(
        f"could not find reaction_graph.v1.json near {run_dir}; pass --graph explicitly"
    )


def _read_run_manifest(run_dir: Path) -> dict[str, Any]:
    path = Path(run_dir) / _RUN_MANIFEST_FILENAME
    if not path.is_file():
        return {}
    try:
        payload = contracts.read_json(path)
    except contracts.ContractError:
        return {}
    return dict(payload) if isinstance(payload, Mapping) else {}


def _obligation_record(run_manifest: Mapping[str, Any], obligation_id: str) -> dict[str, Any]:
    for item in _sequence(run_manifest.get("obligations")):
        if isinstance(item, Mapping) and _text(item.get("obligation_id")) == obligation_id:
            return dict(item)
    return {}


def _preserved_input(run_dir: Path, old_asset: Mapping[str, Any]) -> Path | None:
    for entry in _sequence(old_asset.get("files")):
        if not isinstance(entry, Mapping) or _text(entry.get("kind")) != "input_xyz":
            continue
        relative = _text(entry.get("path"))
        if not relative:
            continue
        candidate = Path(run_dir) / relative
        if candidate.is_file():
            return candidate
    return None


# ---------------------------------------------------------------------------
# Job-directory judgement
# ---------------------------------------------------------------------------


def _contains_normal_termination(path: Path) -> bool:
    try:
        content = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return NORMAL_TERMINATION_MARKER in content


def _latest_terminated_output(job_dir: Path) -> Path | None:
    """Newest ``*.out`` in *job_dir* that ORCA terminated normally."""

    if not job_dir.is_dir():
        return None
    candidates = [
        path
        for path in job_dir.glob("*.out")
        if path.is_file() and _contains_normal_termination(path)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda path: (path.stat().st_mtime, path.name))
    return candidates[-1]


def _candidate_job_dirs(run_dir: Path, obligation_id: str) -> list[Path]:
    """Return the job directories to inspect for one obligation, newest first.

    The rule-C2 layout is ``work/jobs/<obligation_id>/attempt-<n>/``; runs made
    before the attempt-directory change kept everything in
    ``work/jobs/<obligation_id>/`` directly, which stays readable as a legacy
    fallback (historical runs are never rewritten).  Attempt directories are
    ordered by their numeric attempt, not by mtime.
    """

    base = Path(run_dir) / "work" / "jobs" / obligation_id
    if not base.is_dir():
        return []
    attempts: list[tuple[int, Path]] = []
    for child in base.iterdir():
        if not child.is_dir():
            continue
        match = _ATTEMPT_DIR_RE.match(child.name)
        if match:
            attempts.append((int(match.group(1)), child))
    attempts.sort(key=lambda item: item[0], reverse=True)
    return [path for _index, path in attempts] + [base]


def _find_input_deck(job_dir: Path, out_file: Path) -> Path | None:
    """Locate the rendered input deck that produced ``out_file``.

    ORCA names the input file after the output base name
    (``<base>.inp`` next to ``<base>.out``); when that exact file is gone the
    newest rendered input file of the attempt directory is used instead.  The
    deck is required for a rule-A2 real asset, so a missing deck makes the
    finding unrecoverable rather than producing a done asset without provenance.
    """

    job_dir = Path(job_dir)
    preferred = job_dir / f"{Path(out_file).stem}.inp"
    if preferred.is_file():
        return preferred
    candidates = [
        path
        for suffix in _DECK_SUFFIXES
        for path in job_dir.glob(f"*{suffix}")
        if path.is_file()
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda path: (path.stat().st_mtime, path.name))
    return candidates[-1]


def _endpoint_sources(out_file: Path) -> list[Path]:
    """Resolve this attempt's endpoint files with the fixed ORCA discovery."""

    job_dir = out_file.parent
    return orca_interface._resolve_irc_endpoint_sources(
        job_dir,
        direction="both",
        exclude_names=(out_file.name,),
        base_name=out_file.stem,
    )


def _materialize_endpoints(sources: Sequence[Path], staging_dir: Path) -> tuple[Path | None, Path | None]:
    if len(sources) < 2:
        return None, None
    endpoint_a = staging_dir / "endpoint_a.xyz"
    endpoint_b = staging_dir / "endpoint_b.xyz"
    materialized_a = orca_interface._materialize_irc_endpoint(sources[0], endpoint_a)
    materialized_b = orca_interface._materialize_irc_endpoint(sources[1], endpoint_b)
    return materialized_a, materialized_b


def _attempt_number(payload: Mapping[str, Any], job_key: str) -> int:
    """Next attempt number for *job_key* (old real assets may omit ``attempt``)."""

    highest = 0
    for asset in _sequence(payload.get("assets")):
        if not isinstance(asset, Mapping) or _text(asset.get("job_key")) != job_key:
            continue
        recorded = asset.get("attempt")
        if isinstance(recorded, int) and not isinstance(recorded, bool):
            highest = max(highest, recorded)
        asset_id = _text(asset.get("asset_id"))
        for attempt in range(1, 64):
            if asset_id and asset_id == asset_module.asset_id_for(job_key, attempt=attempt):
                highest = max(highest, attempt)
                break
    return highest + 1


def _identity_opt(value: Any) -> int | None:
    """Parse a preserved charge/spin, keeping an explicit null (identity null)."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _step_charge(graph: Mapping[str, Any], step_id: str) -> int | None:
    """Total declared charge of a step's reactants (``None`` if any is unresolved)."""

    species = {
        _text(item.get("species_id")): item
        for item in _sequence(graph.get("species"))
        if isinstance(item, Mapping)
    }
    step = next(
        (
            item
            for item in _sequence(graph.get("steps"))
            if isinstance(item, Mapping) and _text(item.get("step_id")) == step_id
        ),
        {},
    )
    ids = [str(item) for item in _sequence(_mapping(step).get("reactants"))]
    if not ids:
        ids = [str(item) for item in _sequence(_mapping(step).get("products"))]
    total = 0
    for species_id in ids:
        payload = species.get(species_id)
        if payload is None:
            continue
        charge = _identity_opt(payload.get("charge"))
        if charge is None:
            # Identity null semantics: never silently sum a null charge as 0.
            return None
        total += charge
    return total


def _energy_payload(
    old_asset: Mapping[str, Any],
    job_options: Mapping[str, Any],
    hartree: float,
) -> dict[str, Any]:
    """Energy record derived from preserved evidence only."""

    old_energy = _mapping(old_asset.get("energy"))
    method = _text(old_energy.get("method")) or _text(job_options.get("method"))
    basis = old_energy.get("basis")
    if basis is None:
        basis = job_options.get("basis") or None
    reference = _text(old_energy.get("reference"))
    if not reference:
        solvent = _text(job_options.get("solvent"))
        if solvent:
            model = _text(job_options.get("solvent_model")).lower() or "cpcm"
            reference = f"{model}({solvent})"
        else:
            reference = "gas"
    return {
        # Rule-A2 shape: the value plus what the number is (kind/reference/
        # ensemble scope).  The legacy method/basis/hartree keys stay so the
        # existing F reader keeps working until R3-5.
        "value": float(hartree),
        "unit": contracts.UNITS["energy_hartree"],
        "kind": "electronic_energy",
        "model_profile_ref": _text(old_asset.get("profile_id"))
        or _text(old_asset.get("job_spec")),
        "reference": reference,
        "ensemble_scope": "single_conformer",
        "method": method,
        "basis": basis,
        "hartree": float(hartree),
    }


def _recheck_reason(
    out_file: Path,
    old_asset: Mapping[str, Any],
    endpoints: Mapping[str, Any],
) -> str:
    old_evidence = _mapping(old_asset.get("evidence"))
    old_error = _text(old_evidence.get("error")) or "old verdict was not chemically conclusive"
    forward = _text(endpoints.get("forward"))
    reverse = _text(endpoints.get("reverse"))
    return (
        f"attempt {out_file.name} contains '{NORMAL_TERMINATION_MARKER}'; "
        f"job-scoped ORCA discovery matched {_text(endpoints.get('forward_file'))} -> {forward} "
        f"and {_text(endpoints.get('reverse_file'))} -> {reverse} "
        f"(old verdict: {old_error})"
    )


def _judge_asset(
    *,
    run_dir: Path,
    graph: Mapping[str, Any],
    payload: Mapping[str, Any],
    run_manifest: Mapping[str, Any],
    old_asset: Mapping[str, Any],
    staging_dir: Path,
) -> dict[str, Any]:
    obligation_id = _text(old_asset.get("obligation_id"))
    old_asset_id = _text(old_asset.get("asset_id"))
    finding: dict[str, Any] = {
        "obligation_id": obligation_id,
        "old_asset_id": old_asset_id,
        "recoverable": False,
        "reason": None,
        "job_dir": None,
        "irc_attempt": None,
        "forward": None,
        "reverse": None,
        "identity_ok": False,
        "match_kind": None,
        "endpoint_files": {"forward": None, "reverse": None},
        "energy_hartree": None,
        "attempt": None,
        "new_asset_id": None,
    }
    if not obligation_id:
        finding["reason"] = "asset_has_no_obligation_id"
        return finding

    job_dirs = _candidate_job_dirs(run_dir, obligation_id)
    base_dir = Path(run_dir) / "work" / "jobs" / obligation_id
    finding["job_dir"] = str(base_dir)
    if not job_dirs:
        finding["reason"] = "job_directory_missing"
        return finding

    job_dir: Path | None = None
    out_file: Path | None = None
    for candidate in job_dirs:
        terminated = _latest_terminated_output(candidate)
        if terminated is not None:
            job_dir, out_file = candidate, terminated
            break
    if job_dir is None or out_file is None:
        finding["reason"] = "no_normally_terminated_output"
        return finding
    finding["job_dir"] = str(job_dir)
    finding["irc_attempt"] = out_file.name

    sources = _endpoint_sources(out_file)
    if len(sources) < 2:
        finding["reason"] = (
            f"endpoint_discovery_failed (found {len(sources)} job-scoped endpoint file(s) "
            f"for {out_file.stem})"
        )
        return finding

    endpoint_a, endpoint_b = _materialize_endpoints(sources, staging_dir)
    if endpoint_a is None or endpoint_b is None:
        finding["reason"] = "endpoint_geometry_unreadable"
        return finding

    step_id = _text(old_asset.get("step_id"))
    if not step_id:
        finding["reason"] = "asset_has_no_step_id"
        return finding
    job_options = dict(_mapping(old_asset.get("job_spec_options")))
    # Identity null semantics: the preserved asset is authoritative when it
    # declares an electronic state; otherwise the step's declared species decide.
    stored_charge = _identity_opt(old_asset.get("charge"))
    charge = stored_charge if stored_charge is not None else _step_charge(graph, step_id)
    if charge is None:
        finding["reason"] = (
            "identity_unresolved: neither the old asset nor the step graph declares "
            "a charge; the IRC endpoints cannot be re-judged"
        )
        return finding
    endpoints = identify_irc_endpoints(
        graph,
        step_id,
        endpoint_a,
        endpoint_b,
        charge=charge,
        source_names={"a": sources[0].name, "b": sources[1].name},
    )
    finding.update(
        {
            "forward": endpoints.get("forward"),
            "reverse": endpoints.get("reverse"),
            "identity_ok": bool(endpoints.get("identity_ok")),
            "match_kind": endpoints.get("match_kind"),
            "endpoint_files": {
                "forward": endpoints.get("forward_file"),
                "reverse": endpoints.get("reverse_file"),
            },
            "ir_endpoint_evidence": endpoints,
        }
    )
    if not endpoints.get("identity_ok"):
        finding["reason"] = "endpoints_do_not_identify_as_the_step_reactant_and_product"
        return finding

    energy_hartree = last_scf_energy(out_file)
    if energy_hartree is None:
        finding["reason"] = f"judged output {out_file.name} records no FINAL SINGLE POINT ENERGY"
        return finding
    input_deck = _find_input_deck(job_dir, out_file)
    if input_deck is None:
        # Rule A2 / D-017: a done real asset must record the exact input deck;
        # without it the preserved output cannot be turned into a verifiable asset.
        finding["reason"] = "input_deck_missing_for_the_judged_attempt"
        return finding
    finding["input_deck"] = str(input_deck)
    if _preserved_input(run_dir, old_asset) is None:
        # The new asset must also declare the exact input geometry; recheck never
        # reconstructs it from the output.
        finding["reason"] = "preserved_input_geometry_missing"
        return finding
    energy = _energy_payload(old_asset, job_options, energy_hartree)
    if not energy["method"]:
        finding["reason"] = "no_preserved_energy_method"
        return finding
    finding["energy_hartree"] = energy_hartree
    finding["energy"] = energy

    job_key = _text(old_asset.get("job_key"))
    if not job_key:
        finding["reason"] = "asset_has_no_job_key"
        return finding
    attempt = _attempt_number(payload, job_key)
    finding["attempt"] = attempt
    finding["new_asset_id"] = asset_module.asset_id_for(job_key, attempt=attempt)
    finding["recheck_reason"] = _recheck_reason(out_file, old_asset, endpoints)
    finding["out_file"] = out_file
    finding["endpoint_paths"] = {"a": endpoint_a, "b": endpoint_b}
    finding["job_options"] = job_options
    finding["charge"] = charge
    finding["obligation_record"] = _obligation_record(run_manifest, obligation_id)
    finding["recoverable"] = True
    return finding


# ---------------------------------------------------------------------------
# New asset construction / write-back
# ---------------------------------------------------------------------------


def _build_new_asset(
    *,
    run_dir: Path,
    graph: Mapping[str, Any],
    payload: Mapping[str, Any],
    old_asset: Mapping[str, Any],
    finding: Mapping[str, Any],
) -> dict[str, Any]:
    endpoints = dict(_mapping(finding.get("ir_endpoint_evidence")))
    job_options = dict(_mapping(finding.get("job_options")))
    input_geometry = _preserved_input(run_dir, old_asset)
    out_file: Path = finding["out_file"]
    input_deck = Path(str(finding.get("input_deck"))) if finding.get("input_deck") else None
    outcome = JobOutcome(
        status="done",
        job_type="irc",
        level=_text(old_asset.get("level")),
        obligation_id=_text(old_asset.get("obligation_id")),
        input_geometry=input_geometry,
        result_geometry=input_geometry,
        output_file=out_file,
        energy_hartree=finding["energy_hartree"],
        converged=True,
        orca_version=orca_interface.extract_orca_version_from_output(out_file),
        charge=_identity_opt(finding.get("charge")),
        multiplicity=_identity_opt(old_asset.get("multiplicity")),
        # Rule A2 / D-017: the preserved rendered input deck and the normal
        # termination record of the judged attempt are part of the new asset.
        input_deck=input_deck,
        job_directory=Path(str(finding.get("job_dir"))) if finding.get("job_dir") else None,
        terminated_normally=True,
        engine_status="complete",
    )
    outcome.evidence.update(
        {
            "irc_endpoints": endpoints,
            "endpoint_ok": True,
            "identity_ok": True,
            "irc_attempt": _text(finding.get("irc_attempt")),
            "endpoint_files": dict(_mapping(finding.get("endpoint_files"))),
            "match_kind": endpoints.get("match_kind"),
            "recheck_reason": _text(finding.get("recheck_reason")),
            "supersedes": _text(old_asset.get("asset_id")),
            "recheck": {
                "schema_version": RECHECK_SCHEMA,
                "checked_utc": _utc_iso(),
                "judged_output": _text(finding.get("irc_attempt")),
                "job_directory": _text(finding.get("job_dir")),
                "discovery": "job-scoped ORCA _IRC_F/_IRC_B endpoint files",
            },
        }
    )
    endpoint_paths = _mapping(finding.get("endpoint_paths"))
    forward_label = _text(endpoints.get("forward_label"))
    reverse_label = _text(endpoints.get("reverse_label"))
    for name, label in (
        ("endpoint_forward.xyz", forward_label),
        ("endpoint_reverse.xyz", reverse_label),
    ):
        path = endpoint_paths.get(label) if label else None
        if path is not None and Path(path).is_file():
            outcome.extra_files[name] = Path(path)
    if set(outcome.extra_files) != {"endpoint_forward.xyz", "endpoint_reverse.xyz"}:
        raise contracts.ContractError(
            "cannot preserve rechecked IRC endpoint geometries: staged endpoint files "
            f"are missing ({sorted(outcome.extra_files)})"
        )

    obligation = {
        "obligation_id": _text(old_asset.get("obligation_id")),
        "job_key": _text(old_asset.get("job_key")),
        "level": _text(old_asset.get("level")),
        "profile_id": _text(old_asset.get("profile_id")),
        "job_type": "irc",
        "job_spec": _text(old_asset.get("job_spec")) or "irc",
        "role": _text(old_asset.get("role")) or "ts",
        "species_id": old_asset.get("species_id"),
        "step_id": old_asset.get("step_id"),
        "pathway_id": old_asset.get("pathway_id"),
        "conformer_id": old_asset.get("conformer_id"),
        "job_options": job_options,
        "charge": _identity_opt(finding.get("charge")),
        "multiplicity": _identity_opt(old_asset.get("multiplicity")),
    }
    asset = build_real_asset(
        obligation=obligation,
        graph=graph,
        run_id=_text(payload.get("run_id")),
        attempt=int(finding["attempt"]),
        outcome=outcome,
        out_dir=Path(run_dir),
        asset_id=_text(finding["new_asset_id"]),
    )
    # The energy record must describe the preserved calculation, not a default.
    asset["energy"] = dict(_mapping(finding.get("energy")))
    asset["attempt"] = int(finding["attempt"])
    asset["supersedes"] = _text(old_asset.get("asset_id"))
    evidence = dict(_mapping(asset.get("evidence")))
    evidence["match_kind"] = endpoints.get("match_kind")
    evidence["supersedes"] = _text(old_asset.get("asset_id"))
    asset["evidence"] = evidence
    return asset


_PUBLIC_FINDING_KEYS = (
    "obligation_id",
    "old_asset_id",
    "recoverable",
    "reason",
    "job_dir",
    "irc_attempt",
    "forward",
    "reverse",
    "identity_ok",
    "match_kind",
    "endpoint_files",
    "energy_hartree",
    "energy",
    "attempt",
    "new_asset_id",
    "recheck_reason",
)


def _public_finding(finding: Mapping[str, Any]) -> dict[str, Any]:
    """JSON-safe view of one judgement (internal paths stay out of summaries)."""

    return {key: finding.get(key) for key in _PUBLIC_FINDING_KEYS}


def _write_back(
    *,
    run_dir: Path,
    asset_path: Path,
    payload: dict[str, Any],
    graph: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]],
) -> tuple[Path, list[dict[str, Any]], list[dict[str, Any]]]:
    """Append the new assets, validate, back up the original and rewrite it."""

    assets_by_id = {
        _text(asset.get("asset_id")): asset
        for asset in _sequence(payload.get("assets"))
        if isinstance(asset, dict) and _text(asset.get("asset_id"))
    }
    applied: list[dict[str, Any]] = []
    touched_asset_ids: set[str] = set()

    def _old_attempt(finding: Mapping[str, Any]) -> int:
        old = assets_by_id.get(_text(finding.get("old_asset_id"))) or {}
        try:
            return int(old.get("attempt") or 0)
        except (TypeError, ValueError):
            return 0

    def _job_key(finding: Mapping[str, Any]) -> str:
        old = assets_by_id.get(_text(finding.get("old_asset_id"))) or {}
        return _text(old.get("job_key"))

    # One done asset per obligation: when several attempts of the same IRC
    # job failed, re-judge only the latest one (the others are superseded).
    ordered_findings = sorted(
        (item for item in findings if item.get("recoverable")),
        key=lambda item: (_job_key(item), -_old_attempt(item)),
    )
    seen_job_keys: set[str] = set()
    for finding in ordered_findings:
        old_asset = assets_by_id.get(_text(finding.get("old_asset_id")))
        if old_asset is None:
            raise contracts.ContractError(
                f"old IRC asset {finding.get('old_asset_id')!r} disappeared while rechecking"
            )
        job_key_for_skip = _text(old_asset.get("job_key"))
        if job_key_for_skip and job_key_for_skip in seen_job_keys:
            continue
        # Several failed attempts of the same obligation are all re-judged from
        # their own preserved artefacts; each appended asset must get a fresh
        # attempt number or the payload would carry a duplicate asset_id.
        job_key = _text(old_asset.get("job_key"))
        if job_key:
            finding = dict(finding)
            finding["attempt"] = _attempt_number(payload, job_key)
            finding["new_asset_id"] = asset_module.asset_id_for(
                job_key, attempt=finding["attempt"]
            )
        new_asset = _build_new_asset(
            run_dir=run_dir,
            graph=graph,
            payload=payload,
            old_asset=old_asset,
            finding=finding,
        )
        if job_key_for_skip:
            seen_job_keys.add(job_key_for_skip)
        payload["assets"].append(new_asset)

        old_asset_id = _text(old_asset.get("asset_id"))
        new_asset_id = _text(new_asset.get("asset_id"))
        touched_asset_ids.update({old_asset_id, new_asset_id})
        old_asset["status"] = "superseded"
        old_asset["superseded_by"] = new_asset_id
        old_evidence = dict(_mapping(old_asset.get("evidence")))
        old_evidence["superseded_by"] = new_asset_id
        old_evidence["superseded_reason"] = (
            "re-judged by rph-c recheck from preserved ORCA artefacts"
        )
        old_asset["evidence"] = old_evidence
        applied.append(
            {
                "obligation_id": _text(finding.get("obligation_id")),
                "old_asset_id": old_asset_id,
                "new_asset_id": new_asset_id,
                "attempt": int(finding.get("attempt") or 0),
                "irc_attempt": _text(finding.get("irc_attempt")),
                "forward": finding.get("forward"),
                "reverse": finding.get("reverse"),
                "match_kind": finding.get("match_kind"),
                "energy_hartree": finding.get("energy_hartree"),
            }
        )

    # Structural contract: always hard-fail (the file would be unusable).
    contracts.validate_qc_asset(payload)
    # Evidence validation: only the rechecked assets are in scope.  The real
    # run may already carry unrelated evidence warnings (e.g. a TS frequency
    # asset written before ``ts_mode_valid`` existed); rechecking one IRC asset
    # must not pretend to fix -- or be blocked by -- those.
    report = asset_module.validate_asset_file(payload, graph)
    blocking = [
        error
        for error in report.get("errors", [])
        if _text(error.get("asset_id")) in touched_asset_ids
    ]
    if blocking:
        raise contracts.ContractError(
            "rechecked qc_asset.v1.json failed evidence validation: " f"{blocking}"
        )
    pre_existing = [
        error
        for error in report.get("errors", [])
        if _text(error.get("asset_id")) not in touched_asset_ids
    ]
    warnings = list(report.get("warnings", [])) + pre_existing

    # The original is untouched until here; copy it byte-for-byte immediately
    # before the atomic rewrite so a failed judgement never loses evidence.
    stamp = _utc_stamp()
    backup_path = asset_path.with_name(f"{asset_path.name}.pre-recheck-{stamp}")
    shutil.copyfile(asset_path, backup_path)
    logger.info("backed up %s -> %s", asset_path, backup_path)

    contracts.write_json(asset_path, payload)
    logger.info("rewrote %s with %d rechecked IRC asset(s)", asset_path, len(applied))
    return backup_path, applied, warnings


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def recheck_run(
    run_dir: Path | str,
    *,
    obligation: str | None = None,
    apply: bool = False,
    graph_path: str | Path | None = None,
) -> dict[str, Any]:
    """Re-judge failed IRC assets of one run directory.

    Parameters
    ----------
    run_dir:
        A completed (or partially failed) V5 run directory containing
        ``qc_asset.v1.json`` and ``work/jobs/<obligation_id>/``.
    obligation:
        Only recheck this obligation id (default: every failed IRC asset).
    apply:
        ``False`` (default) is a dry run; ``True`` writes the new asset and
        marks the old one ``superseded`` after backing up the original file.
    graph_path:
        Override the reaction-graph auto-discovery.
    """

    run_dir = Path(run_dir)
    asset_path = _asset_path(run_dir)
    payload = contracts.read_json_mapping(asset_path)
    contracts.validate_qc_asset(payload)
    graph_path = find_reaction_graph(run_dir, graph_path)
    graph = contracts.read_json_mapping(graph_path)
    contracts.validate_reaction_graph(graph)
    run_manifest = _read_run_manifest(run_dir)

    wanted = _text(obligation)
    targets = [
        dict(asset)
        for asset in _sequence(payload.get("assets"))
        if isinstance(asset, Mapping)
        and _text(asset.get("job_type")) == "irc"
        and _text(asset.get("status")) == "failed"
        and (not wanted or _text(asset.get("obligation_id")) == wanted)
    ]

    findings: list[dict[str, Any]] = []
    # The staging directory lives until the write-back has copied the endpoint
    # geometries into the asset directory; dry runs remove it on return.
    staging_dir = Path(tempfile.mkdtemp(prefix="rph_irc_recheck_"))
    try:
        for index, old_asset in enumerate(targets):
            per_asset_dir = staging_dir / f"asset_{index}"
            per_asset_dir.mkdir(parents=True, exist_ok=True)
            findings.append(
                _judge_asset(
                    run_dir=run_dir,
                    graph=graph,
                    payload=payload,
                    run_manifest=run_manifest,
                    old_asset=old_asset,
                    staging_dir=per_asset_dir,
                )
            )

        recoverable = [item for item in findings if item.get("recoverable")]
        summary: dict[str, Any] = {
            "schema_version": RECHECK_SCHEMA,
            "command": "recheck",
            "run_dir": str(run_dir),
            "graph": str(graph_path),
            "apply": bool(apply),
            "checked": len(findings),
            "recoverable": [_public_finding(item) for item in recoverable],
            "unrecoverable": [
                _public_finding(item) for item in findings if not item.get("recoverable")
            ],
            "applied": [],
            "backup": None,
        }
        if not findings:
            summary["status"] = "nothing_to_recheck"
            return summary
        if not recoverable:
            summary["status"] = "no_recoverable_irc_asset"
            return summary
        if not apply:
            summary["status"] = "dry_run"
            return summary

        backup_path, applied, warnings = _write_back(
            run_dir=run_dir,
            asset_path=asset_path,
            payload=payload,
            graph=graph,
            findings=recoverable,
        )
        summary["applied"] = applied
        summary["backup"] = str(backup_path)
        summary["validation_warnings"] = [
            {
                "asset_id": _text(warning.get("asset_id")),
                "code": _text(warning.get("code")),
                "message": _text(warning.get("message")),
            }
            for warning in warnings
        ]
        summary["status"] = "applied"
        return summary
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


__all__ = ["NORMAL_TERMINATION_MARKER", "RECHECK_SCHEMA", "find_reaction_graph", "recheck_run"]
