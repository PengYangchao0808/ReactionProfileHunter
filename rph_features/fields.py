"""Field-asset index (design section 8.2) and ``field_asset_manifest.v1``.

RPH-F separates *scientific metadata* from *large files*: a field artifact
(wavefunction, orbital/ESP/NCI/IGM/density cube, vibration mode) is recorded by
reference -- kind, relative path, sha256, size, mime type -- and never inlined
into an exchange object (design section 8.6).

Two hard rules implemented here:

* **Read boundary (rule A5 / J-1).**  The manifest is built exclusively from what
  a ``qc_asset.v1`` entry *declares* (``files[]`` or ``evidence.field_assets``).
  It never scans a run directory and never guesses a filename.
* **Generation is post-processing (design section 8.2; plan section 11.1).**
  Generating a field is not a new quantum-chemistry calculation, but it is still
  an external tool launch.  This module is therefore the **only signing site of
  ``postprocess`` launch permits** in the repository (together with
  ``RealExecutor`` for ``qc`` permits):

  * the *generation* path is the single future-launch entry point
    (:func:`build_field_asset_manifest` with a ``generator`` callback): it mints
    one ``postprocess`` permit around the generator call, so the injected
    generator can call :func:`rph_core.utils.launch_guard.require_launch_permit`
    for its real launch site;
  * the *registration-only* path (no ``generator``) never launches and therefore
    only performs a read-only `require_launch_permit` check when a caller already
    holds a permit context (planning/pre-flight mode);
  * ``tests/test_launch_guard.py`` enforces the direction statically:
    ``mint_qc_permit`` may only be called by ``RealExecutor`` and
    ``mint_postprocess_permit`` only by this module; any other source file is a
    violation, and there is no environment-variable / test-mode bypass.

  Only source assets that pass the rule-A5 gate (``real`` + integrity verified)
  may be indexed or generated from.

The manifest is a read-only projection (decision D-025): it is returned by
:func:`build_field_asset_manifest` and only written on demand through
:func:`write_field_asset_manifest`.  It is not a second authoritative store.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from rph_core.utils import launch_guard
from rph_core.v5 import contracts

from rph_features import schema, sources

logger = logging.getLogger(__name__)

#: Field artifact kinds (design section 8.2, closed vocabulary).
FIELD_KINDS: tuple[str, ...] = (
    "wavefunction",
    "orbital_cube",
    "esp_cube",
    "nci_cube",
    "igm_cube",
    "density_cube",
    "vibration_mode",
)

#: Detail levels of a field artifact and their byte ceilings (design section 8.3).
DETAIL_LEVELS: tuple[str, ...] = ("coarse", "medium", "fine")
DETAIL_LEVEL_MAX_BYTES: Mapping[str, int] = {
    "coarse": 32 * 1024 * 1024,
    "medium": 256 * 1024 * 1024,
    "fine": 2 * 1024 * 1024 * 1024,
}

#: Default detail level per field kind when an asset does not declare one.
DEFAULT_DETAIL_LEVEL: Mapping[str, str] = {
    "wavefunction": "fine",
    "orbital_cube": "medium",
    "esp_cube": "medium",
    "nci_cube": "coarse",
    "igm_cube": "coarse",
    "density_cube": "medium",
    "vibration_mode": "coarse",
}

#: The permit class of field generation (rule R2-2: ``postprocess``).
PERMIT_KIND = launch_guard.POSTPROCESS
#: Default registered post-processing site used to resolve the active permit.
#: ``MultiwfnRunner._run_multiwfn_script`` is the field (wavefunction/cube)
#: generator of the design document, i.e. the site whose permit this module
#: signs.
DEFAULT_POSTPROCESS_SITE = "utils.multiwfn_runner.MultiwfnRunner._run_multiwfn_script"

#: Registered post-processing launch sites a field generation request may use.
FIELD_POSTPROCESS_SITES: tuple[str, ...] = tuple(launch_guard.POSTPROCESS_LAUNCH_SITES)

#: Version of the deterministic field-index builder (recorded in the manifest).
FIELD_GENERATOR_VERSION = "rph-fields.1"

#: Evidence keys that may declare field artifacts.
_FIELD_EVIDENCE_KEYS = ("field_assets", "field_manifest", "fields")


def _require_permit(site: str = DEFAULT_POSTPROCESS_SITE) -> Mapping[str, Any]:
    """Read-only check: return the active ``postprocess`` permit or raise.

    Used by the registration-only path (``generator=None``), which does not
    launch anything but must not even allow a *requested* generation without the
    permit context the caller declared.  The actual future-launch path
    (:func:`build_field_asset_manifest` with a ``generator``) does not need this
    helper: it **mints** the permit itself (see :func:`_mint_generation_permit`).
    """

    return launch_guard.require_launch_permit(site, PERMIT_KIND)


def _validate_field_site(site: Any) -> str:
    """Return a registered ``postprocess`` site or raise a contract error."""

    text = str(site or "").strip()
    if text not in FIELD_POSTPROCESS_SITES:
        raise contracts.ContractError(
            f"field generation site {text!r} is not a registered postprocess launch "
            f"site; expected one of {list(FIELD_POSTPROCESS_SITES)} (rule R2-2/D-5)"
        )
    return text


def _generation_permit_fields(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    request: Mapping[str, Any],
    *,
    site: str,
) -> dict[str, Any]:
    """Derive the exactly-required ``mint_postprocess_permit`` fields.

    The permit identifies *what* is being post-processed (run/obligation/job
    keys + attempt) and the execution mode of its source.  Identifiers come from
    the generation request first, then the asset, then the asset index
    (``run_id``), with deterministic fallbacks so the signing data is never
    invented silently.  A real generation always runs on a real source (rule
    A5), so the permit mode is fixed to ``real``.
    """

    def pick(*keys: str) -> Any:
        for source in (request, asset):
            if not isinstance(source, Mapping):
                continue
            for key in keys:
                value = source.get(key)
                if value not in (None, ""):
                    return value
        return None

    run_id = pick("run_id") or ctx.run_id or "unknown-run"
    obligation_id = (
        pick("obligation_id")
        or sources.asset_step_id(asset)
        or sources.asset_species_id(asset)
        or sources.asset_id(asset)
    )
    job_key = pick("job_key") or sources.asset_id(asset)
    attempt = pick("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        attempt = 1
    return {
        "site": _validate_field_site(site),
        "run_id": str(run_id),
        "obligation_id": str(obligation_id),
        "job_key": str(job_key),
        "attempt": int(attempt),
        "execution_mode": "real",
    }


def _mint_generation_permit(
    fields: Mapping[str, Any],
) -> Any:
    """Mint the ``postprocess`` permit for the single field-generation entry.

    Kept as one named helper so the signing site is explicit and statically
    auditable (``tests/test_launch_guard.py`` asserts that the only
    ``mint_postprocess_permit`` call site is ``rph_features/fields.py``).
    """

    return launch_guard.mint_postprocess_permit(**dict(fields))


def _normalize_kind(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in FIELD_KINDS else None


def _normalize_detail_level(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    return text if text in DETAIL_LEVELS else None


def _field_entries(asset: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Collect the field artifacts one asset *declares* (no directory scan)."""

    declared: list[dict[str, Any]] = []
    evidence = sources.asset_evidence(asset)
    for key in _FIELD_EVIDENCE_KEYS:
        raw = evidence.get(key)
        if isinstance(raw, Mapping):
            raw = [raw]
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            continue
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            kind = _normalize_kind(item.get("kind"))
            path = str(item.get("path") or item.get("relative_path") or "").strip()
            if kind is None or not path:
                continue
            declared.append(
                {
                    "kind": kind,
                    "path": path,
                    "detail_level": _normalize_detail_level(item.get("detail_level")),
                    "declared_sha256": item.get("sha256"),
                    "declared_size": item.get("size_bytes"),
                }
            )
    for entry in asset.get("files") or ():
        if not isinstance(entry, Mapping):
            continue
        kind = _normalize_kind(entry.get("kind") or entry.get("field_kind"))
        if kind is None:
            continue
        path = str(entry.get("path") or "").strip()
        if not path:
            continue
        declared.append(
            {
                "kind": kind,
                "path": path,
                "detail_level": _normalize_detail_level(entry.get("detail_level")),
                "declared_sha256": entry.get("sha256"),
                "declared_size": entry.get("size_bytes"),
            }
        )
    return declared


def _artifact_ref(asset_id: str, kind: str, relative_path: str) -> str:
    return contracts.stable_id(
        "art", {"asset_id": asset_id, "kind": kind, "path": relative_path}
    )


def _relative_path(
    ctx: sources.AssetContext, asset: Mapping[str, Any], raw_path: str
) -> str:
    path = sources.resolve_asset_path(ctx, asset, raw_path)
    if path is None:
        return raw_path
    for base in sources.asset_work_dirs(ctx, asset):
        try:
            return path.relative_to(base).as_posix()
        except ValueError:
            continue
    return Path(path).name


def _index_entry(
    ctx: sources.AssetContext,
    asset: Mapping[str, Any],
    declared: Mapping[str, Any],
    *,
    status_override: str | None = None,
) -> dict[str, Any]:
    asset_id = sources.asset_id(asset)
    kind = str(declared["kind"])
    relative_path = _relative_path(ctx, asset, str(declared["path"]))
    detail_level = declared.get("detail_level") or DEFAULT_DETAIL_LEVEL.get(kind, "medium")
    size_limit = DETAIL_LEVEL_MAX_BYTES[detail_level]
    resolved = sources.resolve_asset_path(ctx, asset, str(declared["path"]), must_exist=True)

    problems: list[str] = []
    sha256: str | None = None
    size_bytes: int | None = None
    mime_type = contracts.mime_type_for(relative_path)
    if resolved is None:
        problems.append("missing_file")
    else:
        size_bytes = int(resolved.stat().st_size)
        try:
            sha256 = contracts.sha256_file(resolved)
        except OSError:  # pragma: no cover - unreadable file
            problems.append("unreadable_file")
        declared_sha = str(declared.get("declared_sha256") or "").replace("sha256:", "").strip()
        if declared_sha and sha256 and declared_sha.lower() != sha256:
            problems.append("hash_mismatch")
        if size_bytes > size_limit:
            problems.append("size_limit_exceeded")
    status = status_override or (
        "available" if not problems else ("missing" if "missing_file" in problems else "rejected")
    )
    return {
        "artifact_ref": _artifact_ref(asset_id, kind, relative_path),
        "source_asset_id": asset_id,
        "species_id": sources.asset_species_id(asset) or None,
        "step_id": sources.asset_step_id(asset) or None,
        "kind": kind,
        "relative_path": relative_path,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "mime_type": mime_type,
        "status": status,
        "reason": problems[0] if problems else None,
        "detail_level": detail_level,
        "size_limit_bytes": size_limit,
        "source_execution_mode": sources.asset_execution_mode(asset),
        "source_integrity_status": sources.asset_integrity_status(ctx, asset)[0],
        "integrity_ok": not problems,
        "permit_kind": PERMIT_KIND,
        "generator": {
            "component": "rph_features.fields",
            "version": FIELD_GENERATOR_VERSION,
        },
    }


def build_field_asset_manifest(
    ctx: sources.AssetContext,
    *,
    assets: Sequence[Mapping[str, Any]] | None = None,
    generation_requests: Iterable[Mapping[str, Any]] = (),
    generator: Callable[[Mapping[str, Any]], Any] | None = None,
    site: str = DEFAULT_POSTPROCESS_SITE,
) -> dict[str, Any]:
    """Build ``field_asset_manifest.v1`` from declared artifacts (rule A5 read).

    * Only source assets that pass the rule-A5 gate (``real`` + integrity) are
      indexed; the others are counted under ``summary.excluded_assets`` with
      their gate reason -- the manifest never points at non-real provenance.
    * ``generation_requests`` entries (``{"asset_id", "kind", "detail_level"?,
      "site"?, "run_id"?, "obligation_id"?, "job_key"?, "attempt"?}``) are the
      *post-processing* path.  When a ``generator`` callback is supplied this
      function is the **single future-launch entry point**: it mints one
      ``postprocess`` permit with :func:`rph_core.utils.launch_guard.mint_postprocess_permit`
      around the generator call, so the generator's real launch site can call
      :func:`require_launch_permit`.  The permit is revoked when the call
      returns (also on error).
    * Without a ``generator`` the request is planning/pre-flight only: nothing
      launches, and a caller-held permit context is checked read-only.

    ``site`` must be a registered ``postprocess`` launch site (rule R2-2/D-5);
    a request may override it per entry.  Referencing any other kind of launch
    site is a contract error.
    """

    candidate_assets = list(assets if assets is not None else ctx.assets)
    entries: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for asset in candidate_assets:
        gate_reason = sources.feature_gate_reason(ctx, asset)
        declared = _field_entries(asset)
        if gate_reason is not None:
            if declared:
                excluded.append(
                    {
                        "asset_id": sources.asset_id(asset),
                        "reason": gate_reason,
                        "n_declared": len(declared),
                    }
                )
            continue
        for item in declared:
            entries.append(_index_entry(ctx, asset, item))

    requested_entries: list[dict[str, Any]] = []
    for request in generation_requests:
        asset_id = str(request.get("asset_id") or "")
        kind = _normalize_kind(request.get("kind"))
        if not asset_id or kind is None:
            raise contracts.ContractError(
                "a field generation request requires asset_id and a valid kind"
            )
        asset = next(
            (item for item in candidate_assets if sources.asset_id(item) == asset_id),
            None,
        )
        if asset is None:
            raise contracts.ContractError(
                f"field generation request references unknown asset {asset_id!r}"
            )
        gate_reason = sources.feature_gate_reason(ctx, asset)
        if gate_reason is not None:
            raise contracts.ContractError(
                f"field generation requires a real, integrity-verified source asset; "
                f"{asset_id!r} is refused ({gate_reason})"
            )
        permit_site = _validate_field_site(request.get("site") or site)
        detail_level = _normalize_detail_level(request.get("detail_level")) or DEFAULT_DETAIL_LEVEL[kind]
        entry: dict[str, Any] = {
            "artifact_ref": contracts.stable_id(
                "art", {"asset_id": asset_id, "kind": kind, "detail_level": detail_level}
            ),
            "source_asset_id": asset_id,
            "species_id": sources.asset_species_id(asset) or None,
            "step_id": sources.asset_step_id(asset) or None,
            "kind": kind,
            "relative_path": None,
            "sha256": None,
            "size_bytes": None,
            "mime_type": None,
            "status": "requested",
            "reason": None,
            "detail_level": detail_level,
            "size_limit_bytes": DETAIL_LEVEL_MAX_BYTES[detail_level],
            "source_execution_mode": sources.asset_execution_mode(asset),
            "source_integrity_status": sources.asset_integrity_status(ctx, asset)[0],
            "integrity_ok": True,
            "permit_kind": PERMIT_KIND,
            "permit_site": permit_site,
            "generator": {
                "component": "rph_features.fields",
                "version": FIELD_GENERATOR_VERSION,
            },
        }
        generated: Any = None
        if generator is not None:
            # The single future-launch entry point.  ``rph_features.fields`` is
            # the postprocess signing site (plan section 11.1): mint one permit
            # around the injected generator call so its real launch site can
            # call require_launch_permit.  The context manager revokes the
            # permit on return and on error.
            permit_fields = _generation_permit_fields(
                ctx, asset, request, site=permit_site
            )
            with _mint_generation_permit(permit_fields) as permit:
                logger.debug(
                    "field generation %s/%s under %s permit for site %s",
                    asset_id,
                    kind,
                    permit["kind"],
                    permit["site"],
                )
                generated = generator(entry)
        else:
            # Planning/pre-flight mode: nothing launches here.  A caller-held
            # permit context is still required so a "requested" entry can never
            # be produced outside the postprocess path.
            _require_permit(permit_site)
        if isinstance(generated, Mapping):
            entry["relative_path"] = generated.get("relative_path")
            entry["sha256"] = generated.get("sha256")
            entry["size_bytes"] = generated.get("size_bytes")
            entry["mime_type"] = generated.get("mime_type") or contracts.mime_type_for(
                entry["relative_path"] or ""
            )
            entry["status"] = "generated"
        requested_entries.append(entry)
    entries.extend(requested_entries)

    entries.sort(key=lambda item: (str(item["source_asset_id"]), str(item["kind"]), str(item["artifact_ref"])))
    summary: dict[str, Any] = {
        "entries": len(entries),
        "available": sum(1 for entry in entries if entry["status"] == "available"),
        "generated": sum(1 for entry in entries if entry["status"] == "generated"),
        "requested": sum(1 for entry in entries if entry["status"] == "requested"),
        "rejected": sum(1 for entry in entries if entry["status"] == "rejected"),
        "missing": sum(1 for entry in entries if entry["status"] == "missing"),
        "by_kind": {
            kind: sum(1 for entry in entries if entry["kind"] == kind)
            for kind in FIELD_KINDS
        },
        "excluded_assets": len(excluded),
        "detail_levels": list(DETAIL_LEVELS),
        "detail_level_max_bytes": dict(DETAIL_LEVEL_MAX_BYTES),
    }
    payload: dict[str, Any] = {
        "schema_version": schema.SCHEMA_FIELD_ASSET_MANIFEST,
        "generated_by": {
            "component": "rph_features.fields",
            "version": FIELD_GENERATOR_VERSION,
            "permit_kind": PERMIT_KIND,
        },
        "kinds": list(FIELD_KINDS),
        "entries": entries,
        "excluded_assets": excluded,
        "summary": summary,
        "projection_of": {"schema_version": contracts.SCHEMA_QC_ASSET},
    }
    schema.validate_field_asset_manifest(payload, kinds=FIELD_KINDS)
    return payload


def write_field_asset_manifest(payload: Mapping[str, Any], out_dir: Path) -> Path:
    """Write ``field_asset_manifest.v1.json`` next to the feature bundle."""

    schema.validate_field_asset_manifest(payload, kinds=FIELD_KINDS)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    path = out_path / schema.FILE_FIELD_ASSET_MANIFEST
    contracts.write_json(path, payload)
    return path


__all__ = [
    "DEFAULT_DETAIL_LEVEL",
    "DEFAULT_POSTPROCESS_SITE",
    "DETAIL_LEVELS",
    "DETAIL_LEVEL_MAX_BYTES",
    "FIELD_GENERATOR_VERSION",
    "FIELD_KINDS",
    "FIELD_POSTPROCESS_SITES",
    "PERMIT_KIND",
    "build_field_asset_manifest",
    "write_field_asset_manifest",
]
