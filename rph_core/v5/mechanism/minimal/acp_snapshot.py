"""Export a neutral ``rphp.acp-snapshot.v1`` snapshot for the ACP workspace.

The snapshot is a *data and geometry pointer* document only: it never contains
HTML, SVG or PNG.  ACP owns depiction and graph projection; RPH-P keeps the
scientific record and the evidence pointers.

Input is a real ``rph-p run`` batch directory (``run_summary.json`` plus one
folder per record with the Minimal V1.0 artifacts).  Missing or unreadable
artifacts never abort the export: the affected field is written as ``null`` or
an empty array instead of being guessed.

Guiding contracts (ACP-NEXT implementation contract, 2026-12-03):

* ``rphp.acp-snapshot.v1`` -- section 2 "数据契约 B";
* identity is canonical isomeric SMILES + charge + multiplicity;
* ``initial_guess`` geometry is **not** a conformer: it only appears in
  ``geometries`` with ``kind=initial_guess`` and never in ``key_conformers``;
* DFT is reported as ``not_connected`` until a real adapter exists.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rph_core.v5 import contracts
from rph_core.v5.mechanism.minimal import molecule

logger = logging.getLogger(__name__)

SCHEMA = "rphp.acp-snapshot.v1"
GENERATOR_NAME = "rph-p"
DFT_NOT_CONNECTED: Mapping[str, str] = {
    "status": "not_connected",
    "label": "DFT 结果尚未接入",
}
SYSTEM_STATUSES = ("READY", "REVIEW_REQUIRED", "UNSUPPORTED")
ROLES = ("reactant", "product", "intermediate", "observed_product")
COMPARISONS = ("match", "connectivity", "mismatch", "unknown")
SEVERITIES = ("error", "warning", "info")
GEOMETRY_KINDS = ("initial_guess", "conformer", "ts", "int", "irc")

RECORD_FILES = (
    "inspection.json",
    "species_candidates.json",
    "core_graph.json",
    "completed_graph.json",
    "dissipation.json",
    "validation.json",
    "unresolved.jsonl",
)
JSON_ARTIFACTS = tuple(name for name in RECORD_FILES if name.endswith(".json"))

_SAFE_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_ROLE_PRIORITY = {"observed_product": 0, "reactant": 1, "product": 2, "intermediate": 3}
_DISPLAY_ORDER = {"reactant": 0, "product": 1, "observed_product": 2, "intermediate": 3}


# ---------------------------------------------------------------------------
# small IO helpers (tolerant reads, atomic binary writes)
# ---------------------------------------------------------------------------


def _safe_name(value: Any) -> str | None:
    text = str(value or "")
    if not text or text in {".", ".."} or _SAFE_NAME.fullmatch(text) is None:
        return None
    return text


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.debug("cannot read %s: %s", path, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return []
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def _write_bytes_atomic(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(data)
        os.replace(temporary, path)
        return path
    except BaseException:
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass
        raise


def _is_within(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:  # pragma: no cover - defensive
        return False


def _git_revision() -> str:
    """Read the checked-out commit without spawning a subprocess."""

    root = Path(__file__).resolve().parents[4]
    git = root / ".git"
    try:
        if git.is_file():
            git = (root / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()).resolve()
        head = (git / "HEAD").read_text(encoding="ascii").strip()
        if not head.startswith("ref: "):
            return head or "unknown"
        name = head.removeprefix("ref: ")
        if (git / name).is_file():
            return (git / name).read_text(encoding="ascii").strip() or "unknown"
        common = git / "commondir"
        if common.is_file():
            git = (git / common.read_text(encoding="utf-8").strip()).resolve()
        if (git / name).is_file():
            return (git / name).read_text(encoding="ascii").strip() or "unknown"
        packed = git / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="ascii").splitlines():
                if line.endswith(" " + name):
                    return line.split()[0]
    except OSError:
        pass
    return "unknown"


# ---------------------------------------------------------------------------
# batch loading
# ---------------------------------------------------------------------------


def _load_batch(root: Path, expected_mode: str | None = None) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Load one batch directory into record dicts plus ``relative -> sha256`` digests."""

    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"batch directory does not exist: {root}")
    summary_path = root / "run_summary.json"
    summary: dict[str, Any] | None = None
    rows: dict[str, dict[str, Any]] = {}
    if summary_path.is_file():
        summary = _read_json(summary_path)
        if summary is None:
            raise ValueError(f"unreadable run summary: {summary_path}")
        declared = summary.get("mode")
        if expected_mode is not None and declared not in (None, expected_mode):
            article = "an" if expected_mode[:1] in "aeiou" else "a"
            raise ValueError(f"expected {article} {expected_mode} batch, got mode={declared!r}: {root}")
        for row in summary.get("rows") or []:
            if not isinstance(row, dict):
                continue
            rid = _safe_name(row.get("record_id"))
            if rid is None:
                raise ValueError(f"unsafe record id in {summary_path}: {row.get('record_id')!r}")
            rows[rid] = dict(row)
        mode = str(declared or expected_mode or "explain")
    elif any((root / name).is_file() for name in JSON_ARTIFACTS):
        mode = expected_mode or _single_record_mode(root) or "explain"
        rid = _single_record_id(root) or _safe_name(root.name) or "record"
        rows = {rid: {"record_id": rid}}
    else:
        raise ValueError(f"missing run_summary.json or record artifacts: {root}")
    if not rows:
        raise ValueError(f"no records declared in batch: {root}")

    digests: dict[str, str] = {}
    if summary_path.is_file():
        digests["run_summary.json"] = contracts.sha256_file(summary_path)

    records: list[dict[str, Any]] = []
    for rid in sorted(rows):
        folder = (root / rid) if summary_path.is_file() else root
        if not _is_within(folder, root):
            raise ValueError(f"record directory escapes the batch: {rid!r}")
        record: dict[str, Any] = {
            "id": rid,
            "mode": mode,
            "status": str(rows[rid].get("status") or "UNKNOWN"),
            "error": rows[rid].get("error"),
            "artifact_dir": folder,
            "files": {},
            "unresolved": [],
        }
        for name in RECORD_FILES:
            path = folder / name
            if not path.is_file() or not _is_within(path, root):
                continue
            digests[f"{rid}/{name}"] = contracts.sha256_file(path)
            if name.endswith(".jsonl"):
                record["unresolved"] = _read_jsonl(path)
            else:
                payload = _read_json(path)
                if payload is not None:
                    record["files"][name] = payload
        artifacts_mode = _record_mode(record)
        if artifacts_mode:
            if expected_mode is not None and artifacts_mode != expected_mode:
                raise ValueError(f"expected a {expected_mode} record, got {artifacts_mode!r}: {rid}")
            record["mode"] = artifacts_mode
        if record["status"] == "UNKNOWN":
            record["status"] = _record_status(record)
        records.append(record)
    return records, digests


def _single_record_mode(root: Path) -> str | None:
    for name in ("inspection.json", "core_graph.json"):
        payload = _read_json(root / name) or {}
        mode = payload.get("mode")
        if mode in ("explain", "predict"):
            return str(mode)
    return None


def _single_record_id(root: Path) -> str | None:
    for name in ("inspection.json", "core_graph.json", "species_candidates.json"):
        payload = _read_json(root / name) or {}
        rid = payload.get("record_id") or (payload.get("record") or {}).get("record_id")
        if rid:
            return _safe_name(rid)
    return None


def _record_mode(record: Mapping[str, Any]) -> str | None:
    files = record["files"]
    for name in ("inspection.json", "core_graph.json", "species_candidates.json"):
        mode = (files.get(name) or {}).get("mode")
        if mode in ("explain", "predict"):
            return str(mode)
    return None


def _record_status(record: Mapping[str, Any]) -> str:
    files = record["files"]
    for name in ("completed_graph.json", "core_graph.json", "inspection.json", "species_candidates.json"):
        status = (files.get(name) or {}).get("status")
        if status:
            return str(status)
    return "UNKNOWN"


def _mapped_status(raw: str) -> str:
    if raw in SYSTEM_STATUSES:
        return raw
    # NEEDS_COMPLETION / INVALID / PARTIAL are not READY and must be reviewed.
    return "REVIEW_REQUIRED"


# ---------------------------------------------------------------------------
# species identity and per-record view
# ---------------------------------------------------------------------------


def _canonical_smiles(smiles: Any) -> str | None:
    text = str(smiles or "").strip()
    if not text:
        return None
    try:
        return molecule.canonical_smiles(text)
    except (ValueError, RuntimeError):
        return None


def _connectivity_smiles(smiles: Any) -> str | None:
    text = str(smiles or "").strip()
    if not text:
        return None
    try:
        mol = molecule.parse_smiles(text)
        from rdkit import Chem  # local import keeps the module importable without RDKit

        plain = Chem.MolFromSmiles(Chem.MolToSmiles(mol, isomericSmiles=False))
        if plain is None:
            return None
        return Chem.MolToSmiles(plain, isomericSmiles=False)
    except (ValueError, RuntimeError):
        return None


def _species_formula(smiles: Any, declared: Any) -> str | None:
    if declared:
        return str(declared)
    text = str(smiles or "").strip()
    if not text:
        return None
    try:
        return molecule.molecule_formula(text)
    except (ValueError, RuntimeError):
        return None


def _species_charge(smiles: Any, declared: Any) -> int | None:
    if declared is not None:
        try:
            return int(declared)
        except (TypeError, ValueError):
            return None
    text = str(smiles or "").strip()
    if not text:
        return None
    try:
        return molecule.formal_charge(text)
    except (ValueError, RuntimeError):
        return None


def _species_multiplicity(declared: Any, spin_units: Any = None) -> int | None:
    if declared is not None:
        try:
            return int(declared)
        except (TypeError, ValueError):
            return None
    if spin_units is not None:
        try:
            return int(spin_units) + 1
        except (TypeError, ValueError):
            return None
    return None


def _identity_key(canonical: str | None, smiles: Any, charge: int | None, multiplicity: int | None) -> tuple:
    text = canonical or str(smiles or "")
    return (text, charge, multiplicity)


def _species_entry(raw: Mapping[str, Any]) -> dict[str, Any]:
    smiles = raw.get("smiles")
    canonical = _canonical_smiles(smiles)
    charge = _species_charge(smiles, raw.get("charge"))
    multiplicity = _species_multiplicity(raw.get("multiplicity"))
    return {
        "smiles": str(smiles) if smiles else None,
        "canonical": canonical,
        "connectivity": _connectivity_smiles(smiles),
        "formula": _species_formula(smiles, raw.get("formula")),
        "charge": charge,
        "multiplicity": multiplicity,
        "raw_roles": {raw.get("role")} if raw.get("role") else set(),
    }


def _species_catalog(record: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    files = record["files"]
    raw_species: list[Mapping[str, Any]] = []
    core = files.get("core_graph.json") or {}
    completed = files.get("completed_graph.json") or {}
    inspection = files.get("inspection.json") or {}
    candidates = files.get("species_candidates.json") or {}
    raw_species.extend(item for item in core.get("species") or [] if isinstance(item, dict))
    raw_species.extend(item for item in completed.get("species") or [] if isinstance(item, dict))
    raw_species.extend(item for item in inspection.get("components") or [] if isinstance(item, dict))
    raw_species.extend(item for item in candidates.get("candidates") or [] if isinstance(item, dict))
    catalog: dict[str, dict[str, Any]] = {}
    for item in raw_species:
        sid = _safe_name(item.get("species_id"))
        if sid is None:
            continue
        entry = catalog.get(sid)
        if entry is None:
            catalog[sid] = _species_entry(item)
        else:
            for key in ("smiles", "canonical", "connectivity", "formula"):
                if entry.get(key) is None and _species_entry(item).get(key) is not None:
                    entry[key] = _species_entry(item)[key]
            entry["raw_roles"].update({item.get("role")} if item.get("role") else set())
            if entry.get("charge") is None:
                entry["charge"] = _species_charge(item.get("smiles"), item.get("charge"))
            if entry.get("multiplicity") is None:
                entry["multiplicity"] = _species_multiplicity(item.get("multiplicity"))
    return catalog


def _observed_product(record: Mapping[str, Any]) -> dict[str, Any] | None:
    files = record["files"]
    inspection = files.get("inspection.json") or {}
    candidates = files.get("species_candidates.json") or {}
    balance = inspection.get("balance") or {}
    observed = balance.get("observed_product") if isinstance(balance, dict) else None
    if not isinstance(observed, dict) or not observed.get("smiles"):
        fallback = candidates.get("observed") or (inspection.get("record") or {}).get("observed") or {}
        if isinstance(fallback, dict) and fallback.get("product_smiles"):
            observed = {"smiles": fallback["product_smiles"]}
    if not isinstance(observed, dict) or not observed.get("smiles"):
        return None
    return dict(observed)


def _reference(record: Mapping[str, Any], catalog: Mapping[str, Mapping[str, Any]]) -> dict[str, Any] | None:
    """Reference/comparison state used to group records into one system."""

    files = record["files"]
    core = files.get("core_graph.json") or {}
    completed = files.get("completed_graph.json") or {}
    specs = completed.get("model_spec") or {}
    references = [
        item.get("reference_state")
        for item in specs.get("denominator_sets") or []
        if isinstance(item, dict) and item.get("reference_state")
    ]
    if references:
        first = references[0]
        if any(item != first for item in references[1:]):
            return None
        reactants = list(first.get("reactants") or [])
        extras = {key: value for key, value in first.items() if key != "reactants"}
    else:
        states = {
            tuple(sorted(step.get("reactants") or []))
            for step in core.get("steps") or []
            if isinstance(step, dict)
        }
        if len(states) != 1:
            return None
        reactants = list(next(iter(states)))
        if not reactants:
            return None
        extras = {"approximation": "parallel_competition"}
    if not reactants or any(_safe_name(sid) is None or sid not in catalog for sid in reactants):
        return None
    identities = []
    for sid in reactants:
        entry = catalog[sid]
        identities.append(_identity_key(entry["canonical"], entry["smiles"], entry["charge"], entry["multiplicity"]))
    reaction_type = core.get("reaction_type") or (record.get("files").get("inspection.json") or {}).get("record", {}).get(
        "reaction_type"
    )
    return {
        "reactants": sorted(identities),
        "details": extras,
        "reaction_type": reaction_type,
        "stage": 2,
    }


def _reference_label(reference: Mapping[str, Any] | None) -> str | None:
    if not reference:
        return None
    reaction_type = reference.get("reaction_type")
    approximation = (reference.get("details") or {}).get("approximation")
    parts = [str(item) for item in (reaction_type, approximation) if item]
    return " / ".join(parts) if parts else None


# ---------------------------------------------------------------------------
# system manifest
# ---------------------------------------------------------------------------


def _record_family(record: Mapping[str, Any]) -> str | None:
    files = record["files"]
    core = files.get("core_graph.json") or {}
    inspection = files.get("inspection.json") or {}
    for value in (
        core.get("reaction_type"),
        (inspection.get("record") or {}).get("reaction_type"),
        (files.get("species_candidates.json") or {}).get("reaction_type"),
    ):
        if value:
            return _family_label(str(value))
    return None


def _family_label(reaction_type: str) -> str:
    """Contract family labels: ``nitrone`` (3+2) and ``oxyallyl_4_3``."""

    if reaction_type.startswith("nitrone"):
        return "nitrone"
    return reaction_type


def _merged_species(records: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, dict[str, Any]]]:
    """Build system species, deduplicated by chemical identity.

    Returns ``(species, old_id -> new_id, catalog_by_new_id)``.  Observed
    products are always kept distinct from generated products; they are related
    only through ``observations[].comparison``.
    """

    catalog: dict[str, dict[str, Any]] = {}
    for record in records:
        for sid, entry in _species_catalog(record).items():
            if sid not in catalog:
                catalog[sid] = entry
            else:
                existing = catalog[sid]
                for key in ("smiles", "canonical", "connectivity", "formula", "charge", "multiplicity"):
                    if existing.get(key) is None and entry.get(key) is not None:
                        existing[key] = entry[key]
                existing["raw_roles"].update(entry.get("raw_roles") or set())

    reactant_ids: set[str] = set()
    product_ids: set[str] = set()
    for record in records:
        core = record["files"].get("core_graph.json") or {}
        for step in core.get("steps") or []:
            if isinstance(step, dict):
                reactant_ids.update(sid for sid in step.get("reactants") or [] if sid in catalog)
        for pathway in core.get("pathways") or []:
            if isinstance(pathway, dict) and pathway.get("product_species_id") in catalog:
                product_ids.add(str(pathway["product_species_id"]))

    roles: dict[str, str] = {}
    for sid, entry in catalog.items():
        if sid in reactant_ids:
            roles[sid] = "reactant"
        elif sid in product_ids:
            roles[sid] = "product"
        elif "active_species" in entry["raw_roles"]:
            roles[sid] = "reactant"
        elif "product" in entry["raw_roles"]:
            roles[sid] = "product"
        else:
            roles[sid] = "intermediate"

    observations: list[dict[str, Any]] = []
    for record in records:
        observed = _observed_product(record)
        if observed is None:
            continue
        obs_sid = _safe_name(observed.get("species_id"))
        if obs_sid is None:
            text = str(observed.get("smiles") or "")
            obs_sid = f"sp_obs_{contracts.hash_json({'observed': text})[:12]}"
        if obs_sid not in catalog:
            catalog[obs_sid] = _species_entry(
                {
                    "species_id": obs_sid,
                    "smiles": observed.get("smiles"),
                    "formula": observed.get("formula"),
                    "charge": observed.get("charge"),
                    "multiplicity": observed.get("spin_units"),
                }
            )
            catalog[obs_sid]["multiplicity"] = _species_multiplicity(observed.get("multiplicity"), observed.get("spin_units"))
        elif obs_sid not in reactant_ids and obs_sid not in product_ids:
            roles[obs_sid] = "observed_product"
        observations.append(
            {
                "record": record,
                "observed_id": obs_sid,
                "observed": observed,
            }
        )
    for item in observations:
        roles.setdefault(item["observed_id"], "observed_product")
        if roles.get(item["observed_id"]) != "observed_product" and item["observed_id"] not in reactant_ids | product_ids:
            roles[item["observed_id"]] = "observed_product"

    # Deduplicate generated species by canonical identity; observed species stay separate.
    remap: dict[str, str] = {}
    groups: dict[tuple, list[str]] = defaultdict(list)
    for sid, entry in catalog.items():
        if roles.get(sid) == "observed_product":
            continue
        key = _identity_key(entry["canonical"], entry["smiles"], entry["charge"], entry["multiplicity"])
        groups[key].append(sid)
    merged_entries: dict[str, dict[str, Any]] = {}
    for key, ids in groups.items():
        representative = sorted(ids)[0]
        entry = dict(catalog[representative])
        entry["role"] = min((roles.get(sid, "intermediate") for sid in ids), key=lambda role: _ROLE_PRIORITY.get(role, 9))
        merged_entries[representative] = entry
        for sid in ids:
            remap[sid] = representative
    for sid, entry in catalog.items():
        if roles.get(sid) == "observed_product":
            entry = dict(entry)
            entry["role"] = "observed_product"
            merged_entries[sid] = entry
            remap[sid] = sid

    ordered = sorted(
        merged_entries.items(),
        key=lambda item: (_DISPLAY_ORDER.get(item[1]["role"], 9), item[0]),
    )
    species: list[dict[str, Any]] = []
    for sid, entry in ordered:
        species.append(
            {
                "id": sid,
                "role": entry["role"],
                "name": None,
                "smiles": entry.get("smiles"),
                "canonical_isomeric_smiles": entry.get("canonical"),
                "formula": entry.get("formula"),
                "charge": entry.get("charge"),
                "multiplicity": entry.get("multiplicity"),
                "identity_kind": "molecule_identity" if entry.get("canonical") else "unidentified",
                "metadata": {
                    "conformer_status": "not_registered",
                    "key_conformers": [],
                    "dft": dict(DFT_NOT_CONNECTED),
                    "initial_guess_geometries": [],
                },
            }
        )
    by_new_id = {item["id"]: catalog[remap.get(item["id"], item["id"])] for item in species}
    return species, remap, by_new_id


def _steps(records: Sequence[Mapping[str, Any]], remap: Mapping[str, str]) -> list[dict[str, Any]]:
    steps: dict[str, dict[str, Any]] = {}
    for record in records:
        core = record["files"].get("core_graph.json") or {}
        for index, step in enumerate(core.get("steps") or []):
            if not isinstance(step, dict):
                continue
            step_id = _safe_name(step.get("step_id")) or f"step_{index + 1}"
            if step_id in steps:
                continue
            refs: list[str] = []
            for sid in list(step.get("reactants") or []) + list(step.get("products") or []):
                mapped = remap.get(str(sid))
                if mapped and mapped not in refs:
                    refs.append(mapped)
            label = step.get("template_rule") or step.get("description") or "[3+2]"
            steps[step_id] = {
                "id": step_id,
                "label": str(label),
                "species_refs": refs,
                "claim_status": "not_evaluated",
            }
    return [steps[key] for key in sorted(steps)]


def _paths(records: Sequence[Mapping[str, Any]], system_status: str) -> list[dict[str, Any]]:
    paths: dict[str, dict[str, Any]] = {}
    for record in records:
        core = record["files"].get("core_graph.json") or {}
        for index, pathway in enumerate(core.get("pathways") or []):
            if not isinstance(pathway, dict):
                continue
            path_id = _safe_name(pathway.get("path_id")) or f"path_{index + 1}"
            if path_id in paths:
                continue
            label_parts = [
                str(part)
                for part in (pathway.get("site_id"), pathway.get("regio_id"), pathway.get("stereo_id"))
                if part
            ]
            label = " / ".join(label_parts) or str(pathway.get("kind") or "path")
            paths[path_id] = {
                "id": path_id,
                "label": label,
                "status": _mapped_status(system_status),
                "notes": [],
            }
    return [paths[key] for key in sorted(paths)]


def _comparison(
    observed: Mapping[str, Any],
    species: Sequence[Mapping[str, Any]],
) -> str:
    """Compare an observed product with generated products, never merging them."""

    obs_canonical = _canonical_smiles(observed.get("smiles"))
    obs_connectivity = _connectivity_smiles(observed.get("smiles"))
    generated = [item for item in species if item["role"] == "product"]
    if not generated:
        return "unknown"
    if obs_canonical:
        for item in generated:
            if item["canonical_isomeric_smiles"] == obs_canonical:
                return "match"
    if obs_connectivity:
        for item in generated:
            if item["canonical_isomeric_smiles"] and _connectivity_smiles(item["canonical_isomeric_smiles"]) == obs_connectivity:
                return "connectivity"
    return "mismatch"


def _observations(
    records: Sequence[Mapping[str, Any]],
    species: Sequence[Mapping[str, Any]],
    remap: Mapping[str, str],
) -> list[dict[str, Any]]:
    observations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in records:
        observed = _observed_product(record)
        if observed is None:
            continue
        obs_sid = _safe_name(observed.get("species_id"))
        if obs_sid is None:
            text = str(observed.get("smiles") or "")
            obs_sid = f"sp_obs_{contracts.hash_json({'observed': text})[:12]}"
        mapped = remap.get(obs_sid, obs_sid)
        if mapped not in {item["id"] for item in species}:
            continue
        obs_id = f"obs_{record['id']}"
        if obs_id in seen:
            continue
        seen.add(obs_id)
        observations.append(
            {
                "id": obs_id,
                "label": "实验观测",
                "product_species_refs": [mapped],
                "comparison": _comparison(observed, species),
            }
        )
    return observations


def _denominators(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    variants: dict[str, set[tuple[str, ...]]] = defaultdict(set)
    for record in records:
        completed = record["files"].get("completed_graph.json") or {}
        specs = completed.get("model_spec") or {}
        for item in specs.get("denominator_sets") or []:
            if not isinstance(item, dict):
                continue
            set_id = _safe_name(item.get("set_id"))
            if set_id is None:
                continue
            members = tuple(sorted(str(member) for member in item.get("path_ids") or []))
            variants[set_id].add(members)
    return [
        {
            "id": set_id,
            "members": sorted({member for members in members_list for member in members}),
            "conflict": len(members_list) > 1,
        }
        for set_id, members_list in sorted(variants.items())
    ]


def _diagnostics(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    collected: dict[tuple, dict[str, Any]] = {}
    for record in records:
        for artifact in JSON_ARTIFACTS:
            payload = record["files"].get(artifact)
            if not isinstance(payload, dict):
                continue
            for field in ("diagnostics", "errors", "warnings"):
                items = payload.get(field)
                if not isinstance(items, list):
                    continue
                for index, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    code = str(item.get("code") or field.upper().rstrip("S"))
                    severity = item.get("severity")
                    if severity not in SEVERITIES:
                        severity = "error" if field == "errors" else "warning" if field == "warnings" else "info"
                    pointer = f"{artifact}#/{field}/{index}"
                    diagnostic = {
                        "code": code,
                        "severity": severity,
                        "message": str(item.get("message") or ""),
                        "record": record["id"],
                        "pointer": pointer,
                    }
                    collected[(code, severity, diagnostic["message"], record["id"], pointer)] = diagnostic
        for line_index, line in enumerate(record["unresolved"]):
            for index, item in enumerate(line.get("diagnostics") or []):
                if not isinstance(item, dict):
                    continue
                code = str(item.get("code") or "UNRESOLVED")
                severity = item.get("severity") if item.get("severity") in SEVERITIES else "warning"
                pointer = f"unresolved.jsonl#/{line_index}/diagnostics/{index}"
                diagnostic = {
                    "code": code,
                    "severity": severity,
                    "message": str(item.get("message") or ""),
                    "record": record["id"],
                    "pointer": pointer,
                }
                collected[(code, severity, diagnostic["message"], record["id"], pointer)] = diagnostic
        if record.get("error"):
            pointer = "run_summary.json#/rows"
            diagnostic = {
                "code": "BATCH_INPUT_ERROR",
                "severity": "error",
                "message": str(record["error"]),
                "record": record["id"],
                "pointer": pointer,
            }
            collected[(diagnostic["code"], "error", diagnostic["message"], record["id"], pointer)] = diagnostic
    return sorted(collected.values(), key=lambda item: (item["record"], item["pointer"], item["code"]))


# ---------------------------------------------------------------------------
# geometries
# ---------------------------------------------------------------------------


def _geometry_candidates(record: Mapping[str, Any], species_ids: Iterable[str], geometry_root: Path | None) -> list[tuple[str, Path]]:
    roots: list[tuple[Path, str]] = []
    if geometry_root is not None:
        roots.append((Path(geometry_root) / record["id"], "geometry"))
    roots.append((Path(record["artifact_dir"]), ""))
    found: list[tuple[str, Path]] = []
    for sid in sorted(set(species_ids)):
        if _safe_name(sid) is None:
            continue
        for root, prefix in roots:
            relative = Path("work") / "geometry" / "species" / sid / "start.xyz"
            path = root / relative
            if not path.is_file() or not _is_within(path, root):
                continue
            pointer = f"{record['id']}/{relative.as_posix()}"
            if prefix:
                pointer = f"{prefix}/{pointer}"
            found.append((pointer, path))
            break
    return found


def _system_geometries(
    records: Sequence[Mapping[str, Any]],
    species: Sequence[Mapping[str, Any]],
    remap: Mapping[str, str],
    out_dir: Path,
    geometry_root: Path | None,
    source_digests: dict[str, str],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    known_species = {item["id"] for item in species}
    geometries: list[dict[str, Any]] = []
    metadata: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, str]] = set()
    for record in records:
        raw_catalog = _species_catalog(record)
        for pointer, source in _geometry_candidates(record, raw_catalog.keys(), geometry_root):
            sid = source.parent.name
            owner = remap.get(sid, sid)
            if owner not in known_species:
                continue
            if (record["id"], sid) in seen:
                continue
            seen.add((record["id"], sid))
            digest = contracts.sha256_file(source)
            filename = f"{record['id']}__{sid}.xyz"
            target = out_dir / "geometries" / filename
            if not _is_within(target, out_dir / "geometries"):
                raise ValueError(f"unsafe geometry target: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_bytes_atomic(target, source.read_bytes())
            source_digests[pointer] = digest
            asset_id = "asset_" + contracts.hash_json(
                {"record": record["id"], "species": sid, "sha256": digest}
            )[:16]
            geometry = {
                "owner": owner,
                "kind": "initial_guess",
                "asset_id": asset_id,
                "conformer_id": None,
                "xyz_file": f"geometries/{filename}",
                "geometry_sha256": digest,
                "method": None,
                "status": "available",
                "evidence_kind": "real",
                "provenance": {"record": record["id"], "pointer": pointer},
            }
            geometries.append(geometry)
            metadata[owner].append(
                {
                    "geometry_ref": geometry["xyz_file"],
                    "label": "初猜几何",
                    "source": "RPH-P initial_guess",
                    "status": "available",
                }
            )
    geometries.sort(key=lambda item: (item["provenance"]["record"], item["owner"], item["xyz_file"]))
    for entries in metadata.values():
        entries.sort(key=lambda item: item["geometry_ref"])
    return geometries, metadata


# ---------------------------------------------------------------------------
# system assembly and snapshot export
# ---------------------------------------------------------------------------


def _system_manifest(
    records: Sequence[Mapping[str, Any]],
    reference: Mapping[str, Any] | None,
    out_dir: Path,
    geometry_root: Path | None,
    source_digests: dict[str, str],
) -> dict[str, Any]:
    primary = next((record for record in records if record["mode"] == "explain"), records[0])
    status = _mapped_status(primary["status"])
    species, remap, _ = _merged_species(records)
    steps = _steps(records, remap)
    paths = _paths(records, status)
    observations = _observations(records, species, remap)
    denominators = _denominators(records)
    diagnostics = _diagnostics(records)
    geometries, initial_guess = _system_geometries(
        records, species, remap, out_dir, geometry_root, source_digests
    )
    for item in species:
        item["metadata"]["initial_guess_geometries"] = initial_guess.get(item["id"], [])
    return {
        "system_id": primary["id"],
        "records": sorted(record["id"] for record in records),
        "family": _record_family(primary),
        "status": status,
        "reference_state": {
            "hash": contracts.hash_json(reference) if reference else None,
            "label": _reference_label(reference),
        },
        "species": species,
        "steps": steps,
        "paths": paths,
        "observations": observations,
        "geometries": geometries,
        "dft": dict(DFT_NOT_CONNECTED),
        "diagnostics": diagnostics,
        "denominators": denominators,
    }


def _validate_snapshot(snapshot: Mapping[str, Any]) -> None:
    """Lightweight structural check of the frozen contract before writing."""

    if snapshot.get("schema") != SCHEMA:
        raise ValueError("snapshot schema mismatch")
    systems = snapshot.get("systems")
    if not isinstance(systems, list):
        raise ValueError("snapshot.systems must be a list")
    batch = snapshot.get("batch") or {}
    if batch.get("records") != sum(len(system.get("records") or []) for system in systems):
        raise ValueError("snapshot.batch.records does not match systems[].records")
    if batch.get("systems") != len(systems):
        raise ValueError("snapshot.batch.systems does not match len(systems)")
    for system in systems:
        if system.get("status") not in SYSTEM_STATUSES:
            raise ValueError(f"invalid system status: {system.get('status')!r}")
        if not system.get("system_id") or not system.get("records"):
            raise ValueError("system is missing system_id or records")
        if system.get("dft", {}).get("status") != "not_connected":
            raise ValueError("DFT must be not_connected until a real adapter exists")
        species_ids = {item["id"] for item in system.get("species") or []}
        path_ids = {item["id"] for item in system.get("paths") or []}
        for item in system.get("species") or []:
            if item.get("role") not in ROLES:
                raise ValueError(f"invalid species role: {item.get('role')!r}")
            if item.get("identity_kind") not in ("molecule_identity", "unidentified"):
                raise ValueError(f"invalid identity_kind: {item.get('identity_kind')!r}")
            metadata = item.get("metadata") or {}
            if metadata.get("conformer_status") not in ("not_registered", "available", "not_connected"):
                raise ValueError("invalid conformer_status")
            if metadata.get("key_conformers"):
                raise ValueError("initial guesses must never populate key_conformers")
        for observation in system.get("observations") or []:
            if observation.get("comparison") not in COMPARISONS:
                raise ValueError(f"invalid comparison: {observation.get('comparison')!r}")
            if not set(observation.get("product_species_refs") or []).issubset(species_ids):
                raise ValueError("observation references an unknown species")
        for step in system.get("steps") or []:
            if not set(step.get("species_refs") or []).issubset(species_ids):
                raise ValueError("step references an unknown species")
        for pathway in system.get("paths") or []:
            if pathway.get("status") not in SYSTEM_STATUSES:
                raise ValueError(f"invalid path status: {pathway.get('status')!r}")
        for denominator in system.get("denominators") or []:
            if not set(denominator.get("members") or []).issubset(path_ids):
                raise ValueError("denominator references an unknown path")
        for geometry in system.get("geometries") or []:
            if geometry.get("kind") not in GEOMETRY_KINDS:
                raise ValueError(f"invalid geometry kind: {geometry.get('kind')!r}")
            if geometry.get("owner") not in species_ids:
                raise ValueError("geometry owner is not a system species")
            if not geometry.get("xyz_file") or not geometry.get("geometry_sha256"):
                raise ValueError("geometry is missing xyz_file or geometry_sha256")


def export_snapshot(
    batch: Path,
    out: Path,
    *,
    predict_batch: Path | None = None,
    geometry_root: Path | None = None,
) -> dict[str, Any]:
    """Export ``rphp.acp-snapshot.v1`` from real ``rph-p`` batch artifacts.

    Returns the written snapshot document.  Raises :class:`ValueError` for
    invalid input paths or unsafe output locations; unreadable per-record
    artifacts are tolerated and represented as ``null``/empty data.
    """

    batch = Path(batch)
    out = Path(out)
    predict_batch = Path(predict_batch) if predict_batch is not None else None
    geometry_root = Path(geometry_root) if geometry_root is not None else None

    explain_records, digests = _load_batch(batch, "explain")
    records = list(explain_records)
    predict_digests: dict[str, str] = {}
    if predict_batch is not None:
        predict_records, predict_digests = _load_batch(predict_batch, "predict")
        for record in predict_records:
            record["mode"] = "predict"
        records.extend(predict_records)

    out = out.resolve()
    for source_root in (batch, predict_batch, geometry_root):
        if source_root is None:
            continue
        if out == source_root.resolve() or out.is_relative_to(source_root.resolve()):
            raise ValueError(f"output directory must not be inside the source batch: {out}")
    if geometry_root is not None and not geometry_root.is_dir():
        raise ValueError(f"geometry root does not exist: {geometry_root}")
    if out.exists() and not out.is_dir():
        raise ValueError(f"output path is not a directory: {out}")
    out.mkdir(parents=True, exist_ok=True)

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    references: dict[str, dict[str, Any] | None] = {}
    for record in records:
        catalog = _species_catalog(record)
        reference = _reference(record, catalog)
        key = contracts.hash_json(reference) if reference else f"record:{record['id']}"
        groups[key].append(record)
        references[key] = reference

    systems: list[dict[str, Any]] = []
    for key in sorted(groups, key=lambda item: min(record["id"] for record in groups[item])):
        group = sorted(groups[key], key=lambda record: (record["mode"] != "explain", record["id"]))
        systems.append(_system_manifest(group, references[key], out, geometry_root, digests))

    if predict_batch is not None:
        digests.update({f"predict/{name}": digest for name, digest in predict_digests.items()})
    status_counts = {status: 0 for status in SYSTEM_STATUSES}
    families: dict[str, int] = defaultdict(int)
    for system in systems:
        status_counts[system["status"]] = status_counts.get(system["status"], 0) + 1
        families[str(system["family"] or "unknown")] += 1

    snapshot = {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": {
            "name": GENERATOR_NAME,
            "version": contracts.V5_VERSION,
            "revision": _git_revision(),
        },
        "source": {
            "batch_dir": str(batch.resolve()),
            "predict_batch_dir": str(predict_batch.resolve()) if predict_batch is not None else None,
            "mode": "explain",
            "digests": dict(sorted(digests.items())),
        },
        "batch": {
            "records": len(records),
            "systems": len(systems),
            "families": dict(sorted(families.items())),
        },
        "systems": systems,
        "summary": {
            "status_counts": status_counts,
            "geometries": sum(len(system["geometries"]) for system in systems),
        },
    }
    _validate_snapshot(snapshot)
    contracts.write_json(out / "snapshot.json", snapshot)
    logger.info(
        "exported %s records / %s systems to %s",
        snapshot["batch"]["records"],
        snapshot["batch"]["systems"],
        out,
    )
    return snapshot


def export_summary(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Small, deterministic summary for CLI output and tests."""

    status_counts = dict.fromkeys(SYSTEM_STATUSES, 0)
    for system in snapshot.get("systems") or []:
        status_counts[system["status"]] = status_counts.get(system["status"], 0) + 1
    return {
        "records": (snapshot.get("batch") or {}).get("records", 0),
        "systems": (snapshot.get("batch") or {}).get("systems", 0),
        "families": dict((snapshot.get("batch") or {}).get("families") or {}),
        "status_counts": status_counts,
        "geometries": sum(len(system.get("geometries") or []) for system in snapshot.get("systems") or []),
    }


__all__ = [
    "DFT_NOT_CONNECTED",
    "GENERATOR_NAME",
    "SCHEMA",
    "export_snapshot",
    "export_summary",
]
