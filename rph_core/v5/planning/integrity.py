"""Integrity, asset-contract and reuse checks for real V5 computation assets.

This module implements rules A2/A3/A7 of the design document (sections 2 and 9.4)
without making any scientific judgement:

* **A2 -- asset contract fields**: a newly written ``real`` asset must carry
  ``execution_mode``, ``input_digest``, ``output_digest``, ``input_fingerprint``,
  ``observed_engine_version`` (``null`` is legal), ``electronic_state``,
  ``engine_reported``, ``energy{value,unit,kind,model_profile_ref,reference,
  ensemble_scope}``, ``geometry_ref``/``atom_order_ref`` and complete
  ``files[]`` entries.  Historical assets are adapted, never rejected (D-016).
* **A7 -- file integrity**: every file an asset declares must exist inside the
  run directory and match the recorded SHA-256.  A ``done`` asset also owes a
  normal termination record and its declared files ("done" means the engine
  finished and the bytes are there -- it says nothing about whether the numbers
  are scientifically usable, which belongs to F/ML admission, G-1).
* **A3 -- deterministic input fingerprint**: the fingerprint decides reuse and
  is computed only from pre-dispatch declarations (job key, effective job
  options, electronic state, input geometry SHA-256, upstream asset refs, engine
  label + configured expected version).  A run-time observed version is stored
  separately on the asset and never enters the fingerprint (decision D-017).

The module is deliberately read-only: it never launches a process, never mints a
launch permit and never writes an asset.  It also has no scientific-verdict
field (G-1); a consumer decides what a verified number is worth.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from rph_core.v5 import contracts
from rph_core.v5.planning.assets import _sequence

# thin re-export of acp_chem_core.identity (single implementation since 2026-12-10)
from acp_chem_core.identity import computation_fingerprint as _computation_fingerprint
from acp_chem_core.identity import (
    computation_fingerprint_payload as _computation_fingerprint_payload,
)

logger = logging.getLogger(__name__)

#: Schema of the structured integrity report (contract C10).
INTEGRITY_REPORT_SCHEMA = contracts.SCHEMA_INTEGRITY_REPORT
#: Version of the deterministic input-fingerprint payload (rule A3).
INPUT_FINGERPRINT_SCHEMA = "input_fingerprint.v1"

#: Rule-A2 error codes (contract C10).
ERROR_MISSING_FILE = "missing_file"
ERROR_HASH_MISMATCH = "hash_mismatch"
ERROR_MISSING_HASH = "missing_hash"
ERROR_NOT_TERMINATED = "not_terminated"
ERROR_INTEGRITY_ERROR = "integrity_error"
#: Recorded as a *warning*: A2 allows ``observed_engine_version = null`` (the
#: engine may not print a version); A6/F decides whether that is acceptable.
WARNING_VERSION_UNOBSERVED = "version_unobserved"
#: Recorded as a *warning*: historical asset adapted through the D-016 path.
WARNING_LEGACY_UNVERIFIED = "legacy_unverified"

#: Integrity status values of one asset entry in ``integrity_report.v1``.
STATUS_VERIFIED = "verified"
STATUS_FAILED = "failed"
STATUS_LEGACY_UNVERIFIED = "legacy_unverified"
STATUS_NOT_REAL = "not_real"

#: Top-level fields a newly written ``real`` asset must declare (rule A2).
REAL_REQUIRED_FIELDS = (
    "execution_mode",
    "input_digest",
    "output_digest",
    "input_fingerprint",
    "observed_engine_version",
    "electronic_state",
    "engine_reported",
    "energy",
    "geometry_ref",
    "atom_order_ref",
    "files",
)

#: File roles a ``done`` real asset must declare: the exact input, the rendered
#: input deck and the engine output that documents the normal termination.
REQUIRED_DONE_FILE_ROLES = ("input", "deck", "log")

#: Job types whose input geometry stays in the upstream asset (rule A3 hashes it
#: in place; see ``rph_core.v5.planning.executor.REFERENCE_ONLY_INPUT_JOB_TYPES``).
REFERENCE_ONLY_INPUT_JOB_TYPES = ("conformer_search",)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _error(errors: list[dict[str, Any]], code: str, asset_id: Any, message: str) -> None:
    errors.append({"code": code, "asset_id": asset_id, "message": message})


def _warning(warnings: list[dict[str, Any]], code: str, asset_id: Any, message: str) -> None:
    warnings.append({"code": code, "asset_id": asset_id, "message": message})


# ---------------------------------------------------------------------------
# Rule A3 -- deterministic input fingerprint
# ---------------------------------------------------------------------------


def _normalized_upstream(upstream_assets: Sequence[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """Normalize upstream dependency assets to deterministic references."""

    entries: list[dict[str, Any]] = []
    for asset in upstream_assets:
        if not isinstance(asset, Mapping):
            continue
        entries.append(
            {
                "obligation_id": _text(asset.get("obligation_id")) or None,
                "asset_id": _text(asset.get("asset_id")) or None,
                "output_digest": _text(asset.get("output_digest")) or None,
            }
        )
    entries.sort(key=lambda entry: (entry["obligation_id"] or "", entry["asset_id"] or ""))
    return entries


def input_fingerprint_payload(
    obligation: Mapping[str, Any],
    *,
    input_geometry_sha256: str | None,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Return the canonical rule-A3 fingerprint payload of one obligation.

    Every field is known *before* dispatch (decision D-017):

    * the job identity (``job_key``/``job_type``/``job_spec``/``level``),
    * the effective job options (method/basis/solvent/route/max cycles...),
    * the declared electronic state (charge/multiplicity, rule A4),
    * the input geometry SHA-256,
    * the upstream asset ids + output digests,
    * the engine label and the *configured expected* version (``engine_version``
      on the obligation); the run-time observed version stays off the
      fingerprint and is stored on the asset itself.

    The rendered input deck is a deterministic function of exactly these
    fields, so the fingerprint stays computable before dispatch; the exact deck
    bytes are covered separately by ``input_digest`` and the A7 hash check.
    """

    # thin re-export of acp_chem_core.identity (single implementation since 2026-12-10)
    return _computation_fingerprint_payload(
        obligation,
        input_geometry_sha256=input_geometry_sha256,
        upstream_assets=upstream_assets,
    )


def input_fingerprint_from_sha256(
    obligation: Mapping[str, Any],
    *,
    input_geometry_sha256: str | None,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Return ``sha256:<digest>`` for the rule-A3 fingerprint, or ``None``.

    ``None`` means the input geometry could not be resolved before dispatch, so
    the runner must not reuse anything (a conservative fail-closed decision).
    """

    # thin re-export of acp_chem_core.identity (single implementation since 2026-12-10)
    return _computation_fingerprint(
        obligation,
        input_geometry_sha256=input_geometry_sha256,
        upstream_assets=upstream_assets,
    )


def input_fingerprint(
    obligation: Mapping[str, Any],
    *,
    input_geometry: Path | str | None = None,
    input_geometry_sha256: str | None = None,
    upstream_assets: Sequence[Mapping[str, Any]] = (),
) -> str | None:
    """Return the rule-A3 input fingerprint of ``obligation``.

    ``input_geometry`` (a file) and ``input_geometry_sha256`` (an already
    computed digest) are alternatives; when neither is available the function
    returns ``None`` instead of hashing an unknown input.
    """

    digest = input_geometry_sha256
    if digest is None and input_geometry is not None:
        path = Path(input_geometry)
        if not path.is_file():
            return None
        digest = contracts.sha256_file(path)
    return input_fingerprint_from_sha256(
        obligation,
        input_geometry_sha256=digest,
        upstream_assets=upstream_assets,
    )


# ---------------------------------------------------------------------------
# Rule A2 -- field contract of a real asset
# ---------------------------------------------------------------------------


def check_asset_fields(asset: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return rule-A2 field errors for one *real* asset (empty for legacy)."""

    errors: list[dict[str, Any]] = []
    asset_id = asset.get("asset_id")
    mode = contracts.execution_mode_of(asset)
    if mode != "real":
        return errors
    for key in REAL_REQUIRED_FIELDS:
        if key not in asset:
            _error(
                errors,
                ERROR_INTEGRITY_ERROR,
                asset_id,
                f"real asset is missing the rule-A2 field {key!r}",
            )
    status = _text(asset.get("status"))
    for key in ("input_digest", "input_fingerprint"):
        value = asset.get(key)
        if status == "done":
            if not contracts.is_sha256(value):
                _error(
                    errors,
                    ERROR_INTEGRITY_ERROR,
                    asset_id,
                    f"real asset field {key!r} must be a SHA-256 digest",
                )
        elif value is not None and not contracts.is_sha256(value):
            _error(
                errors,
                ERROR_INTEGRITY_ERROR,
                asset_id,
                f"real asset field {key!r} must be null or a SHA-256 digest",
            )
    if status == "done":
        if not contracts.is_sha256(asset.get("output_digest")):
            _error(
                errors,
                ERROR_INTEGRITY_ERROR,
                asset_id,
                "done real asset must declare a SHA-256 output_digest",
            )
    state = _mapping(asset.get("electronic_state"))
    for name in ("charge", "multiplicity"):
        value = state.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            _error(
                errors,
                ERROR_INTEGRITY_ERROR,
                asset_id,
                f"real asset electronic_state.{name} must be an integer (rule A4)",
            )
    geometry_ref = asset.get("geometry_ref")
    if status == "done":
        if not contracts.is_sha256(_text(geometry_ref)):
            # geometry_ref uses the existing geometry_sha256 semantics (C1); a
            # malformed value means the geometry cannot be addressed deterministically.
            _error(
                errors,
                ERROR_INTEGRITY_ERROR,
                asset_id,
                "real asset geometry_ref must be a SHA-256 digest",
            )
    elif geometry_ref is not None and not contracts.is_sha256(_text(geometry_ref)):
        _error(
            errors,
            ERROR_INTEGRITY_ERROR,
            asset_id,
            "real asset geometry_ref must be null or a SHA-256 digest for a failed attempt",
        )
    if not _text(asset.get("atom_order_ref")):
        _error(
            errors,
            ERROR_INTEGRITY_ERROR,
            asset_id,
            "real asset must declare a non-empty atom_order_ref",
        )
    observed = asset.get("observed_engine_version", "")
    if observed is None:
        pass
    elif not _text(observed):
        _error(
            errors,
            ERROR_INTEGRITY_ERROR,
            asset_id,
            "observed_engine_version must be null or a non-empty string",
        )
    return errors


# ---------------------------------------------------------------------------
# Rule A7 -- declared file integrity
# ---------------------------------------------------------------------------


def _sha256_of(path: Path) -> str:
    return contracts.sha256_file(Path(path))


def check_files(
    asset: Mapping[str, Any],
    *,
    run_dir: Path,
    report_missing_hashes: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Check every declared file exists and matches its recorded SHA-256 (A7).

    A missing file is an error for a ``done`` asset and a warning for a failed
    one (a failed attempt is not expected to have produced every artifact).  A
    missing recorded hash is reported as ``missing_hash``: the entry is readable
    but can never be admitted as verified real data (D-016).
    """

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    asset_id = asset.get("asset_id")
    status = _text(asset.get("status"))
    run_dir = Path(run_dir)
    entries = [entry for entry in _sequence(asset.get("files")) if isinstance(entry, Mapping)]
    for entry in entries:
        relative = _text(entry.get("path"))
        recorded = entry.get("sha256")
        if not relative:
            _error(errors, ERROR_INTEGRITY_ERROR, asset_id, "file entry has no path")
            continue
        try:
            contracts.ensure_relative_path(relative, label=f"{asset_id}.files.path")
        except contracts.ContractError as exc:
            _error(errors, ERROR_INTEGRITY_ERROR, asset_id, str(exc))
            continue
        path = run_dir / relative
        has_hash = contracts.is_sha256(recorded)
        if not path.is_file():
            if status == "done":
                _error(
                    errors,
                    ERROR_MISSING_FILE,
                    asset_id,
                    f"declared file {relative!r} does not exist under the run directory",
                )
            else:
                _warning(
                    warnings,
                    ERROR_MISSING_FILE,
                    asset_id,
                    f"failed asset declares missing file {relative!r}",
                )
            continue
        if not has_hash:
            if report_missing_hashes:
                _error(
                    errors,
                    ERROR_MISSING_HASH,
                    asset_id,
                    f"declared file {relative!r} has no SHA-256; it cannot be verified",
                )
            continue
        expected = str(recorded).replace("sha256:", "")
        actual = _sha256_of(path)
        if actual != expected:
            _error(
                errors,
                ERROR_HASH_MISMATCH,
                asset_id,
                f"declared file {relative!r} hash {actual} != recorded {expected}",
            )
    return errors, warnings


def check_done_semantics(asset: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the rule-A7 ``done`` semantics errors (normal termination + files)."""

    errors: list[dict[str, Any]] = []
    asset_id = asset.get("asset_id")
    if _text(asset.get("status")) != "done":
        return errors
    reported = _mapping(asset.get("engine_reported"))
    if reported.get("terminated_normally") is not True:
        _error(
            errors,
            ERROR_NOT_TERMINATED,
            asset_id,
            "done asset must record engine_reported.terminated_normally=true",
        )
    entries = [entry for entry in _sequence(asset.get("files")) if isinstance(entry, Mapping)]
    if not entries:
        _error(
            errors,
            ERROR_MISSING_FILE,
            asset_id,
            "done asset declares no output files; completion cannot be shown",
        )
        return errors
    kinds = {_text(entry.get("kind")) for entry in entries}
    roles = {_text(entry.get("role")) for entry in entries}
    # A job whose input is owned by an upstream asset fingerprints the input in
    # place instead of copying it, so it declares no 'input' artifact of its own
    # (its provenance is the upstream asset id + digest inside input_fingerprint).
    reference_only_input = _text(asset.get("job_type")) in REFERENCE_ONLY_INPUT_JOB_TYPES
    for role in REQUIRED_DONE_FILE_ROLES:
        if role == "input" and reference_only_input:
            continue
        if role not in roles and role not in kinds:
            _error(
                errors,
                ERROR_MISSING_FILE,
                asset_id,
                f"done asset must declare its {role!r} artifact (rule A2)",
            )
    return errors


# ---------------------------------------------------------------------------
# Per-asset and per-run reports
# ---------------------------------------------------------------------------


def _asset_report(asset: Mapping[str, Any], *, run_dir: Path) -> dict[str, Any]:
    asset_id = asset.get("asset_id")
    mode = contracts.execution_mode_of(asset)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if mode == contracts.LEGACY_EXECUTION_MODE:
        status = STATUS_LEGACY_UNVERIFIED
        _warning(
            warnings,
            WARNING_LEGACY_UNVERIFIED,
            asset_id,
            "historical asset has no execution_mode; inferred legacy_unverified and "
            "excluded from real training (D-016/A8)",
        )
        # The legacy adapter only reads: files may still be inspected, but a
        # missing hash never rejects the asset.
        _file_errors, file_warnings = check_files(asset, run_dir=run_dir)
        warnings.extend(file_warnings)
        for entry in [entry for entry in _sequence(asset.get("files")) if isinstance(entry, Mapping)]:
            if not contracts.is_sha256(entry.get("sha256")):
                _warning(
                    warnings,
                    ERROR_MISSING_HASH,
                    asset_id,
                    f"legacy file {_text(entry.get('path'))!r} has no SHA-256",
                )
    elif mode != "real":
        status = STATUS_NOT_REAL
        _warning(
            warnings,
            "synthetic_asset",
            asset_id,
            f"{mode} asset was not computed by a QC program; it is not real data",
        )
        return {
            "asset_id": asset_id,
            "status": _text(asset.get("status")),
            "execution_mode": mode,
            "integrity_status": status,
            "input_fingerprint": asset.get("input_fingerprint"),
            "observed_engine_version": None,
            "errors": errors,
            "warnings": warnings,
        }
    else:
        errors.extend(check_asset_fields(asset))
        file_errors, file_warnings = check_files(asset, run_dir=run_dir)
        errors.extend(file_errors)
        warnings.extend(file_warnings)
        errors.extend(check_done_semantics(asset))
        observed = asset.get("observed_engine_version")
        if observed is None or not _text(observed):
            _warning(
                warnings,
                WARNING_VERSION_UNOBSERVED,
                asset_id,
                "observed_engine_version is null: the run-time engine version was not "
                "recorded; A6/F decides whether the value is admissible",
            )
        status = STATUS_FAILED if errors else STATUS_VERIFIED
    return {
        "asset_id": asset_id,
        "status": _text(asset.get("status")),
        "execution_mode": mode,
        "integrity_status": status,
        "input_fingerprint": asset.get("input_fingerprint"),
        "observed_engine_version": asset.get("observed_engine_version"),
        "errors": errors,
        "warnings": warnings,
    }


def verify_asset(asset: Mapping[str, Any], *, run_dir: Path) -> dict[str, Any]:
    """Return the ``integrity_report.v1`` entry of one asset."""

    return _asset_report(asset, run_dir=Path(run_dir))


def asset_integrity_status(asset: Mapping[str, Any], *, run_dir: Path) -> str:
    """Return the integrity status of one asset (see ``STATUS_*``)."""

    return str(_asset_report(asset, run_dir=Path(run_dir))["integrity_status"])


def verify_run(
    run_dir: Path | str,
    *,
    asset_file: Path | str | None = None,
) -> dict[str, Any]:
    """Verify a whole run directory and return an ``integrity_report.v1`` dict.

    The report is deterministic (no timestamps): the same run directory always
    yields the same document.  A structural contract error of the asset file is
    recorded as a top-level ``integrity_error`` while the individual assets are
    still inspected.
    """

    run_dir = Path(run_dir)
    asset_path = Path(asset_file) if asset_file is not None else run_dir / contracts.FILE_QC_ASSET
    report: dict[str, Any] = {
        "schema_version": INTEGRITY_REPORT_SCHEMA,
        "run_id": None,
        "asset_file": str(asset_path),
        "checked": 0,
        "ok": False,
        "summary": {
            "total": 0,
            STATUS_VERIFIED: 0,
            STATUS_FAILED: 0,
            STATUS_LEGACY_UNVERIFIED: 0,
            STATUS_NOT_REAL: 0,
        },
        "errors": [],
        "warnings": [],
        "assets": [],
    }
    try:
        payload = contracts.read_json_mapping(asset_path)
    except contracts.ContractError as exc:
        _error(report["errors"], ERROR_MISSING_FILE, None, str(exc))
        return report
    report["run_id"] = payload.get("run_id")
    structural_error = None
    try:
        contracts.validate_qc_asset(payload)
    except contracts.ContractError as exc:
        structural_error = str(exc)
        _error(report["errors"], ERROR_INTEGRITY_ERROR, None, structural_error)
    assets = [asset for asset in _sequence(payload.get("assets")) if isinstance(asset, Mapping)]
    report["checked"] = len(assets)
    report["summary"]["total"] = len(assets)
    for asset in assets:
        entry = verify_asset(asset, run_dir=run_dir)
        report["assets"].append(entry)
        report["summary"][entry["integrity_status"]] = (
            report["summary"].get(entry["integrity_status"], 0) + 1
        )
        for item in entry["errors"]:
            report["errors"].append({**item, "asset_id": entry["asset_id"]})
        for item in entry["warnings"]:
            report["warnings"].append({**item, "asset_id": entry["asset_id"]})
    report["ok"] = not report["errors"]
    return report


def asset_is_reusable(
    asset: Mapping[str, Any],
    *,
    run_dir: Path,
    expected_fingerprint: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Return whether *asset* may satisfy a real job without recomputation (A3).

    All three conditions of the runner reuse gate are checked here:

    1. ``execution_mode == "real"`` (a dry-run/synthetic asset is never reused
       for a real request -- negative case F-1),
    2. the stored ``input_fingerprint`` equals the fingerprint recomputed from
       the current declarations (``expected_fingerprint``; ``None`` means the
       input could not be resolved so reuse is refused),
    3. the integrity report has no blocking errors (A7).
    """

    report = verify_asset(asset, run_dir=Path(run_dir))
    if contracts.execution_mode_of(asset) != "real":
        return False, {**report, "reuse_reason": "not_a_real_asset"}
    if _text(asset.get("status")) != "done":
        return False, {**report, "reuse_reason": "asset_not_done"}
    stored = _text(asset.get("input_fingerprint"))
    if not expected_fingerprint or stored != expected_fingerprint:
        return False, {**report, "reuse_reason": "input_fingerprint_changed"}
    if report["errors"]:
        return False, {**report, "reuse_reason": "integrity_failed"}
    return True, report


__all__ = [
    "INPUT_FINGERPRINT_SCHEMA",
    "INTEGRITY_REPORT_SCHEMA",
    "REAL_REQUIRED_FIELDS",
    "REQUIRED_DONE_FILE_ROLES",
    "STATUS_FAILED",
    "STATUS_LEGACY_UNVERIFIED",
    "STATUS_NOT_REAL",
    "STATUS_VERIFIED",
    "ERROR_HASH_MISMATCH",
    "ERROR_INTEGRITY_ERROR",
    "ERROR_MISSING_FILE",
    "ERROR_MISSING_HASH",
    "ERROR_NOT_TERMINATED",
    "WARNING_LEGACY_UNVERIFIED",
    "WARNING_VERSION_UNOBSERVED",
    "asset_integrity_status",
    "asset_is_reusable",
    "check_asset_fields",
    "check_done_semantics",
    "check_files",
    "input_fingerprint",
    "input_fingerprint_from_sha256",
    "input_fingerprint_payload",
    "verify_asset",
    "verify_run",
]
